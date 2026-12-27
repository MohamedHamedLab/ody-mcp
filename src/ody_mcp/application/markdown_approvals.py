"""Markdown-first approval, verification-result, and acceptance helpers."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .generated_markdown import write_atomically
from .markdown_delivery import read_markdown_delivery
from .story_build_readiness import _field, checkpoint_plan_digest

_STATUS_LINE = re.compile(r"^\*\*Status\*\* — (.+)$", re.M)
_RESULT_HEADING = re.compile(r"^## Result\s*$", re.M)
_NEXT_HEADING = re.compile(r"^## ", re.M)


class PendingMarkdownAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["approve_plan", "accept_checkpoint"]
    milestone: str
    story_path: str
    story_title: str
    checkpoint_path: str
    checkpoint_title: str
    status: str
    plan_digest: str
    verified_commit: str | None = None
    reason: str = ""


class MarkdownDecisionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    checkpoint_path: str
    action: str
    status: str
    plan_digest: str
    verified_commit: str | None = None
    actor: str = ""
    recorded_at: str = ""


def resolve_checkpoint_file(project: Path, checkpoint_path: str) -> Path:
    """Resolve a project-relative Markdown checkpoint strictly inside ``delivery/``."""
    root = project.resolve()
    delivery = root / "delivery"
    candidate = root / checkpoint_path
    if not checkpoint_path or candidate.is_absolute() and not candidate.is_relative_to(delivery):
        raise ValueError("Checkpoint path must be inside delivery/.")
    if candidate.is_symlink():
        raise ValueError("Checkpoint path must not be a symlink.")
    resolved = candidate.resolve()
    if resolved != candidate or not resolved.is_relative_to(delivery):
        raise ValueError("Checkpoint path must reside inside delivery/ without symlinks.")
    if resolved.suffix != ".md" or not resolved.is_file():
        raise ValueError(f"Checkpoint file not found: {checkpoint_path}")
    return resolved


def _today_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _upsert_result_bullets(
    text: str,
    updates: dict[str, str],
    removals: tuple[str, ...] = (),
) -> str:
    """Update or remove ``- **Label** — value`` bullets under ``## Result``."""
    match = _RESULT_HEADING.search(text)
    if match is None:
        lines = [f"- **{label}** — {value}" for label, value in updates.items()]
        if not lines:
            return text
        separator = "\n" if text.endswith("\n") else "\n\n"
        if text.endswith("\n") and not text.endswith("\n\n"):
            separator = "\n"
        return text.rstrip("\n") + separator + "\n## Result\n\n" + "\n".join(lines) + "\n"

    section_start = match.end()
    next_heading = _NEXT_HEADING.search(text, section_start)
    section_end = next_heading.start() if next_heading is not None else len(text)
    body = text[section_start:section_end]
    prefix = text[:section_start]
    suffix = text[section_end:]

    remove_set = set(removals)
    updated_labels: set[str] = set()
    kept_lines: list[str] = []

    for line in body.splitlines():
        bullet_match = re.match(r"^(?:- )?\*\*([^*]+)\*\* — .*$", line)
        if bullet_match:
            label = bullet_match.group(1)
            if label in remove_set:
                continue
            if label in updates:
                if label not in updated_labels:
                    kept_lines.append(f"- **{label}** — {updates[label]}")
                    updated_labels.add(label)
                continue
        kept_lines.append(line)

    for label, value in updates.items():
        if label not in updated_labels:
            kept_lines.append(f"- **{label}** — {value}")

    # Normalize surrounding blank lines inside ## Result cleanly.
    while kept_lines and not kept_lines[0].strip():
        kept_lines.pop(0)
    while kept_lines and not kept_lines[-1].strip():
        kept_lines.pop()

    if kept_lines:
        new_body = "\n\n" + "\n".join(kept_lines) + ("\n\n" if suffix else "\n")
    else:
        new_body = "\n\n" if suffix else "\n"
    return prefix + new_body + suffix


def _replace_status(text: str, new_status: str) -> str:
    if _STATUS_LINE.search(text):
        return _STATUS_LINE.sub(f"**Status** — {new_status}", text, count=1)
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        return "\n".join([lines[0], "", f"**Status** — {new_status}", *lines[1:]]) + (
            "\n" if text.endswith("\n") else ""
        )
    return f"**Status** — {new_status}\n\n{text}"


def _read_status(text: str) -> str:
    match = _STATUS_LINE.search(text)
    return match.group(1).strip() if match else ""


def _clean_commit(value: str) -> str | None:
    stripped = value.strip().strip("`")
    if re.fullmatch(r"[0-9a-f]{7,40}", stripped):
        return stripped
    return None


def list_pending_markdown_actions(
    project: Path, *, milestone: str | None = None
) -> list[PendingMarkdownAction]:
    """Return pending plan approvals and checkpoint acceptances across Markdown delivery."""
    root = project.resolve()
    delivery = read_markdown_delivery(root, milestone)
    actions: list[PendingMarkdownAction] = []

    for entry in delivery.stories:
        for record in entry.checkpoints:
            status_lower = record.status.casefold()
            if status_lower.startswith("accepted"):
                continue
            if re.search(r"\b(on hold|withdrawn|superseded|blocked)\b", status_lower):
                continue

            file_path = root / record.path
            if file_path.resolve() != file_path or not file_path.is_file():
                continue
            text = file_path.read_text(encoding="utf-8")
            digest = checkpoint_plan_digest(text)
            verified_commit = _clean_commit(_field(record.result, "Verified commit"))
            verified_digest = _field(record.result, "Verified plan digest").strip("`")
            approved_digest = _field(record.result, "Approved plan digest").strip("`")

            awaiting_acceptance = bool(
                verified_commit and verified_digest == digest
            ) or bool(
                re.search(
                    r"\b(awaiting review|implemented|candidate ready|ready for acceptance)\b",
                    status_lower,
                )
            )
            if awaiting_acceptance:
                reason = (
                    f"Verified at {verified_commit[:8]}; awaiting owner acceptance."
                    if verified_commit
                    else "Implemented; awaiting owner review and acceptance."
                )
                actions.append(
                    PendingMarkdownAction(
                        kind="accept_checkpoint",
                        milestone=entry.milestone,
                        story_path=entry.story.path,
                        story_title=entry.story.title,
                        checkpoint_path=record.path,
                        checkpoint_title=record.title,
                        status=record.status,
                        plan_digest=digest,
                        verified_commit=verified_commit,
                        reason=reason,
                    )
                )
                continue

            if approved_digest != digest:
                if approved_digest:
                    reason = "Plan changed since last approval; re-approval needed."
                else:
                    reason = "Draft plan awaiting owner approval."
                actions.append(
                    PendingMarkdownAction(
                        kind="approve_plan",
                        milestone=entry.milestone,
                        story_path=entry.story.path,
                        story_title=entry.story.title,
                        checkpoint_path=record.path,
                        checkpoint_title=record.title,
                        status=record.status,
                        plan_digest=digest,
                        reason=reason,
                    )
                )

    return actions


def approve_markdown_checkpoint(
    project: Path,
    checkpoint_path: str,
    *,
    approver: str,
    note: str = "",
    story_or_feature: str = "",
) -> MarkdownDecisionResult:
    """Stamp owner approval and current plan digest on one Markdown checkpoint."""
    actor = approver.strip()
    if not actor:
        raise ValueError("Approver name is required.")
    file_path = resolve_checkpoint_file(project, checkpoint_path)
    text = file_path.read_text(encoding="utf-8")
    digest = checkpoint_plan_digest(text)
    today = _today_iso()

    details = [f"Approved by {actor} on {today}"]
    if story_or_feature.strip():
        details.append(f"({story_or_feature.strip()})")
    if note.strip():
        details.append(f"— {note.strip()}")
    batch_value = " ".join(details)

    updated = _upsert_result_bullets(
        text,
        {
            "Batch approval": batch_value,
            "Approved plan digest": f"`{digest}`",
        },
    )

    current_status = _read_status(updated)
    if re.match(
        r"^(draft|proposed|outline|ready for approval|planned|awaiting approval)\b",
        current_status,
        re.I,
    ):
        updated = _replace_status(updated, "Approved")
        new_status = "Approved"
    else:
        new_status = current_status or "Approved"

    write_atomically(file_path, updated, prefix=".ody-approve-")
    rel = file_path.relative_to(project.resolve()).as_posix()
    return MarkdownDecisionResult(
        checkpoint_path=rel,
        action="approve_plan",
        status=new_status,
        plan_digest=digest,
        actor=actor,
        recorded_at=today,
    )


def approve_markdown_story_batch(
    project: Path,
    story_path: str,
    *,
    approver: str,
    note: str = "",
) -> list[MarkdownDecisionResult]:
    """Approve all pending ``approve_plan`` checkpoints for one story in order."""
    root = project.resolve()
    target = (root / story_path).resolve()
    normalized = {target}
    if target.name != "STORY.md":
        normalized.add((target / "STORY.md").resolve())

    pending = [
        item
        for item in list_pending_markdown_actions(root)
        if item.kind == "approve_plan" and (root / item.story_path).resolve() in normalized
    ]
    return [
        approve_markdown_checkpoint(
            root,
            item.checkpoint_path,
            approver=approver,
            note=note,
            story_or_feature=item.story_title,
        )
        for item in pending
    ]


def accept_markdown_checkpoint(
    project: Path,
    checkpoint_path: str,
    *,
    owner: str,
    note: str = "",
) -> MarkdownDecisionResult:
    """Record owner acceptance on one Markdown checkpoint, preserving verification fields."""
    actor = owner.strip()
    if not actor:
        raise ValueError("Owner name is required.")
    file_path = resolve_checkpoint_file(project, checkpoint_path)
    text = file_path.read_text(encoding="utf-8")
    digest = checkpoint_plan_digest(text)
    today = _today_iso()
    verified_commit = _clean_commit(_field(text, "Verified commit"))

    new_status = (
        f"Accepted by the owner at `{verified_commit}`"
        if verified_commit
        else "Accepted by the owner"
    )
    acceptance_value = f"Accepted by {actor} on {today}"
    if note.strip():
        acceptance_value += f" — {note.strip()}"

    updated = _replace_status(text, new_status)
    updated = _upsert_result_bullets(
        updated,
        {"Owner acceptance": acceptance_value},
    )
    write_atomically(file_path, updated, prefix=".ody-accept-")
    rel = file_path.relative_to(project.resolve()).as_posix()
    return MarkdownDecisionResult(
        checkpoint_path=rel,
        action="accept_checkpoint",
        status=new_status,
        plan_digest=digest,
        verified_commit=verified_commit,
        actor=actor,
        recorded_at=today,
    )


def update_markdown_verification_result(
    project: Path,
    checkpoint_path: str,
    *,
    commit: str | None,
    plan_digest: str,
    passed: bool,
    failure_summary: str = "",
    built_summary: str | None = None,
    how_summary: str | None = None,
) -> None:
    """Atomically record trusted runner verification state while preserving approval fields."""
    file_path = resolve_checkpoint_file(project, checkpoint_path)
    text = file_path.read_text(encoding="utf-8")

    summary_updates: dict[str, str] = {}
    if built_summary and built_summary.strip():
        summary_updates["Built"] = built_summary.strip()
    if how_summary and how_summary.strip():
        summary_updates["How"] = how_summary.strip()

    if passed and commit:
        updated = _upsert_result_bullets(
            text,
            {
                **summary_updates,
                "Verified commit": f"`{commit}`",
                "Verified plan digest": f"`{plan_digest}`",
            },
            removals=("Build outcome",),
        )
    elif not passed:
        label = f"failed ({failure_summary})" if failure_summary else "failed"
        updated = _upsert_result_bullets(
            text,
            {
                **summary_updates,
                "Build outcome": label,
            },
            removals=("Verified commit", "Verified plan digest"),
        )
    elif summary_updates:
        updated = _upsert_result_bullets(text, summary_updates)
    else:
        return

    write_atomically(file_path, updated, prefix=".ody-verify-")
