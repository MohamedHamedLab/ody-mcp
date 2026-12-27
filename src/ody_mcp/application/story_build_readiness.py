"""Read build readiness for a repository's Markdown delivery story."""

import hashlib
import re
import subprocess
from pathlib import Path

from pydantic import BaseModel

from .markdown_delivery import DeliveryRecord, _read, _section, read_markdown_delivery

_LINK = re.compile(r"\[[^\]]+\]\(([^)\s]+)\)")
_COMMIT = re.compile(r"^[0-9a-f]{7,40}$")


class BuildStep(BaseModel):
    checkpoint: str
    status: str
    reason: str
    plan_digest: str = ""
    commit: str | None = None
    base: str | None = None


def _git(project: Path, *args: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(project), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _commit(project: Path, value: str) -> str | None:
    if not _COMMIT.fullmatch(value):
        return None
    return _git(project, "rev-parse", "--verify", f"{value}^{{commit}}")


def _field(text: str, label: str) -> str:
    match = re.search(rf"^(?:- )?\*\*{re.escape(label)}\*\* — (.+)$", text, re.M)
    return match[1].strip() if match else ""


def checkpoint_plan_digest(text: str) -> str:
    """Compute the stable SHA-256 digest for the plan portion of a checkpoint Markdown file."""
    plan = re.split(r"^## Result\s*$", text, maxsplit=1, flags=re.M)[0]
    # Status and publication metadata can change after verification.
    stable_plan = re.sub(r"^\*\*(Status|Pull request)\*\* — .*\n", "", plan, flags=re.M)
    return hashlib.sha256(stable_plan.rstrip().encode()).hexdigest()


def _result_commit(project: Path, record: DeliveryRecord) -> str | None:
    # The explicit field is written after checks finish on the exact commit.
    candidate = _field(record.result, "Verified commit").strip("\x60")
    if not candidate and record.status.lower().startswith("accepted by the owner"):
        match = re.search(r"\bat \x60([0-9a-f]{7,40})\x60", record.status)
        candidate = match[1] if match else ""
    return _commit(project, candidate)


def resolve_feature(project: Path, feature: str, *, must_exist: bool = True) -> Path:
    """Resolve a feature slug, directory or saved requirements path."""
    delivery = project.resolve() / "delivery"
    requested = Path(feature)
    folder = delivery / requested if len(requested.parts) == 1 else project / requested
    if folder.name == "REQUIREMENTS.md":
        folder = folder.parent
    if (
        folder.resolve() != folder
        or folder.parent != delivery
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", folder.name)
    ):
        raise ValueError("Select a feature under delivery/, or supply its feature slug.")
    if must_exist and not (folder / "REQUIREMENTS.md").is_file():
        raise ValueError(f"Save requirements for {folder.name} before building the feature.")
    return folder


def story_build_readiness(
    project: Path, story: str | None = None, *, feature: str | None = None
) -> list[BuildStep]:
    project = project.resolve()
    delivery = read_markdown_delivery(project)
    if feature is not None:
        folder = resolve_feature(project, feature)
        selected = [entry for entry in delivery.stories if entry.milestone == folder.name]
    elif story is not None:
        path = (project / story).resolve()
        selected = [
            entry
            for entry in delivery.stories
            if project / entry.story.path in {path, path / "STORY.md"}
        ]
        if len(selected) != 1:
            raise ValueError("Supply the saved STORY.md path or its directory.")
    else:
        raise ValueError("Supply a story or feature.")
    records = {
        project / item.path: item for entry in delivery.stories for item in entry.checkpoints
    }
    dependencies: dict[Path, list[Path]] = {}
    problems: dict[Path, str] = {}
    for checkpoint, record in records.items():
        links = _LINK.findall(record.builds_on)
        targets = [(checkpoint.parent / link).resolve() for link in links]
        dependencies[checkpoint] = targets
        if any(target not in records for target in targets):
            problems[checkpoint] = "Builds on links to an unknown checkpoint."
        elif not targets and record.builds_on.casefold().rstrip(".") != "independent":
            problems[checkpoint] = (
                "Link the prerequisite checkpoints in Builds on, or mark it Independent."
            )

    cached: dict[Path, BuildStep] = {}

    def assess(checkpoint: Path, visiting: frozenset[Path]) -> BuildStep:
        record = records[checkpoint]
        if checkpoint in visiting:
            return BuildStep(
                checkpoint=record.path, status="blocked", reason="Circular checkpoint dependency."
            )
        if checkpoint in cached:
            return cached[checkpoint]
        text = _read(checkpoint)
        plan = re.split(r"^## Result\s*$", text, maxsplit=1, flags=re.M)[0]
        digest = checkpoint_plan_digest(text)

        def report(status: str, reason: str, **details: str) -> BuildStep:
            step = BuildStep(
                checkpoint=record.path,
                status=status,
                reason=reason,
                plan_digest=digest,
                **details,
            )
            cached[checkpoint] = step
            return step

        if checkpoint in problems:
            return report("blocked", problems[checkpoint])
        prereqs = [assess(dep, visiting | {checkpoint}) for dep in dependencies[checkpoint]]
        if any("Circular checkpoint dependency" in step.reason for step in prereqs):
            return report("blocked", "Circular checkpoint dependency.")
        state = record.status.casefold()
        if re.search(r"\b(on hold|withdrawn|superseded|blocked)\b", state):
            return report("blocked", "The saved checkpoint is on hold, blocked, or withdrawn.")
        if _field(record.result, "Build outcome").casefold() == "failed":
            return report("blocked", "The saved build failed. Review its checks before retrying.")
        if _field(record.result, "Verified commit"):
            verified_digest = _field(record.result, "Verified plan digest").strip("\x60")
            if verified_digest != digest:
                return report("blocked", "The verified result does not match the saved plan.")
        if commit := _result_commit(project, record):
            return report(
                "verified", "The recorded result resolves to a local Git commit.", commit=commit
            )
        if state.startswith("accepted") or _field(record.result, "Verified commit"):
            return report(
                "blocked", "The recorded candidate is missing or does not resolve locally."
            )

        approval = _field(_section(plan, "What you authorise"), "Plan approval")
        batch = _field(record.result, "Batch approval")
        approved_digest = _field(record.result, "Approved plan digest").strip("\x60")
        if (batch or approved_digest) and (not batch or approved_digest != digest):
            return report("needs_decision", "The saved plan changed after batch approval.")
        individually_approved = re.search(r"\bapproved\b", approval, re.I) and not re.search(
            r"\b(not|pending|awaiting|conditional)\b", approval, re.I
        )
        if not batch and not individually_approved:
            return report("needs_decision", "The saved plan needs explicit owner approval.")
        if _field(plan, "Run by").casefold().rstrip(".") in {"owner", "you"}:
            return report("needs_decision", "The owner runs this step. Open its setup guide.")
        for step in prereqs:
            if not step.commit:
                return report("waiting", f"Waiting for a verified result from {step.checkpoint}.")

        commits = {step.commit for step in prereqs if step.commit}
        # A single base must include every prerequisite. Never merge the bases implicitly.
        for base in sorted(commits):
            if all(
                _git(project, "merge-base", "--is-ancestor", other, base) is not None
                for other in commits
            ):
                return report("ready", "Approved prerequisites are available.", base=base)
        if commits:
            return report("blocked", "Prerequisite commits need a common integrated base.")
        return report("ready", "Approved independent checkpoint. Verify its saved baseline.")

    return [
        assess(project / item.path, frozenset()) for entry in selected for item in entry.checkpoints
    ]
