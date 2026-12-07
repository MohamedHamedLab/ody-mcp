"""Render and verify a digest-bound acceptance brief for one candidate.

The brief is a generated, human-readable snapshot of what an acceptance decision
would cover. Its front matter carries the readiness digest, and
``accept-implementation --file`` refuses a brief whose candidate or digest no
longer matches the freshly previewed readiness. Acceptance therefore binds to
the recorded candidate and readiness facts rather than to editable prose.

The document format is fixed and validated by the renderer: no tables, no line
over 100 characters, every required section in order and a body between 30 and
90 lines. Reading it writes nothing.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.implementation import ImplementationScopeArgumentError
from ..domain.knowledge import Behavior
from ..store import ProjectStore
from .acceptance import ReadinessSeverity
from .generated_markdown import (
    MAX_LINE_LENGTH,
    BodyLineBounds,
    single_line_value,
    validate_generated_markdown,
)
from .implementation_acceptance import AcceptancePreview, preview_implementation_acceptance

ACCEPTANCE_BRIEF_BODY_BOUNDS = BodyLineBounds(30, 90)

_FRONT_KEYS = (
    "kind",
    "candidate",
    "contract",
    "contract_revision",
    "candidate_commit",
    "readiness_digest",
    "generated",
    "note",
)
_HEADINGS = (
    "## What is being accepted",
    "## How it behaves and how we prove it",
    "## Results",
    "## Findings and accepted risks",
    "## What is not checked",
    "## What acceptance means and does not mean",
)
_GENERATED_NOTE = (
    "note: Generated file. Editing it changes nothing. Acceptance binds to the readiness digest."
)
_DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")


class AcceptanceBriefError(ImplementationScopeArgumentError):
    """An acceptance brief is missing, unreadable or malformed."""


class AcceptanceBriefRenderError(AcceptanceBriefError):
    """A rendered acceptance brief would violate the locked document format."""


class AcceptanceBriefStaleError(AcceptanceBriefError):
    """A brief does not describe the candidate and readiness it was checked against."""


class AcceptanceBriefHeader(BaseModel):
    """The machine-readable front matter of a rendered acceptance brief."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    candidate: UUID
    contract: UUID
    contract_revision: int
    candidate_commit: str
    readiness_digest: str
    generated: str
    note: str


def _value(value: str, field: str) -> str:
    return single_line_value(value, field, error_type=AcceptanceBriefRenderError)


def _fit(prefix: str, value: str, suffix: str, field: str) -> str:
    escaped = _value(value, field)
    room = MAX_LINE_LENGTH - len(prefix) - len(suffix)
    if len(escaped) <= room:
        return escaped
    if room <= 1:
        return "…"
    return escaped[: room - 1].rstrip() + "…"


def _records_block(preview: AcceptancePreview) -> list[str]:
    block = [
        "## What is being accepted",
        f"- Candidate commit: {_value(preview.candidate.candidate_commit, 'candidate.commit')}",
        f"- Candidate id: {_value(str(preview.candidate.id), 'candidate.id')}",
        "- Contract: "
        f"{_value(str(preview.contract.id), 'contract.id')} "
        f"revision {_value(str(preview.candidate.contract_revision), 'contract.revision')}",
        f"- Baseline: {_value(preview.candidate.baseline_commit, 'candidate.baseline_commit')}",
        "- Scoped records:",
    ]

    records = sorted(preview.contract.scope.records, key=lambda item: str(item.id))
    for record in records:
        prefix = "  - "
        label = f"{record.kind.value} {record.id} revision {record.revision}: {record.title}"
        block.append(prefix + _fit(prefix, label, "", "contract.scope.record"))

    block.append(f"- Readiness digest: {_value(preview.readiness_digest, 'readiness_digest')}")
    return block


def _behavior_block(preview: AcceptancePreview) -> list[str]:
    block = ["## How it behaves and how we prove it"]
    behaviors = [
        record for record in preview.contract.scope.records if isinstance(record, Behavior)
    ]

    if not behaviors:
        block.append("- No behaviour is scoped by this contract.")
        return block

    for behavior in behaviors:
        block.append(
            f"### {_value(behavior.title, 'behavior.title')} "
            f"({_value(str(behavior.id), 'behavior.id')}, revision {behavior.revision})"
        )
        block.append(f"- Statement: {_value(behavior.statement, 'behavior.statement')}")
        for criterion in behavior.acceptance_criteria:
            block.append(
                f"- Criterion {_value(str(criterion.id), 'criterion.id')}: "
                f"{_value(criterion.statement, 'criterion.statement')}"
            )
    return block


def _results_block(preview: AcceptancePreview) -> list[str]:
    block = ["## Results"]
    by_id = {
        record.id: record
        for record in preview.contract.scope.records
        if isinstance(record, Behavior)
    }

    if not preview.verification:
        block.append("- No behaviour is scoped, so no behaviour verification is derived.")
        return block

    for item in preview.verification:
        behavior = by_id.get(item.record_id)
        title = behavior.title if behavior is not None else str(item.record_id)
        prefix = "- "
        suffix = f": {item.status}."
        block.append(prefix + _fit(prefix, title, suffix, "behavior.title") + suffix)
        if item.uncovered_criterion_ids:
            for criterion_id in item.uncovered_criterion_ids:
                block.append(
                    f"  - Uncovered criterion {_value(str(criterion_id), 'criterion.id')}: "
                    "no passing observation at the candidate commit."
                )
        else:
            block.append("  - Every scoped criterion has a passing observation.")
    return block


def _findings_block(preview: AcceptancePreview) -> list[str]:
    block = ["## Findings and accepted risks"]

    if not preview.findings:
        block.append("- No finding is recorded for this candidate.")
    else:
        for finding in preview.findings:
            severity = _value(finding.severity, "finding.severity")
            blocking = "blocking" if finding.blocking else "non-blocking"
            status = _value(finding.status, "finding.status")
            description = " ".join(finding.description.replace("\t", " ").splitlines())
            prefix = f"- {severity}, {blocking}, {status}: "
            suffix = f" ({_value(str(finding.id), 'finding.id')})"
            block.append(prefix + _fit(prefix, description, suffix, "finding.description") + suffix)
            if finding.blocking and finding.status == "accepted_risk":
                prefix = "  - Previously waived during review: "
                waiver = (
                    f"{finding.closed_by}. Reason: {finding.accepted_risk_reason}. "
                    f"Scope: {finding.accepted_risk_scope}."
                )
                value = " ".join(waiver.replace("\t", " ").splitlines())
                block.append(prefix + _fit(prefix, value, "", "finding.waiver"))

    if preview.existing is not None and preview.existing.accepted_risk_finding_ids:
        recorded = ", ".join(str(item) for item in preview.existing.accepted_risk_finding_ids)
        block.append(f"- Risks accepted by the recorded acceptance: {recorded}.")
    else:
        block.append("- No risk is accepted by a recorded acceptance for this candidate.")

    block.append("- Accepting a risk waives only BLOCKING_FINDINGS_OPEN for that exact finding id.")
    block.append("- It waives no other blocking condition.")
    return block


def _not_checked_block(preview: AcceptancePreview) -> list[str]:
    block = ["## What is not checked"]
    for issue in preview.readiness.not_checked:
        if issue.severity is not ReadinessSeverity.NOT_CHECKED:
            continue
        prefix = f"- {_value(issue.code.value, 'readiness.not_checked.code')}: "
        block.append(prefix + _fit(prefix, issue.message, "", "readiness.not_checked.message"))
    if len(block) == 1:
        block.append("- No unchecked boundary is recorded.")
    return block


def _meaning_block() -> list[str]:
    return [
        "## What acceptance means and does not mean",
        "- Acceptance is the owner's judgement about this exact candidate.",
        "- It does not mean the code is correct.",
        (
            "- Eligibility means no known blocker was found; Ody did not run the tests, "
            "scans or builds."
        ),
        (
            "- Evidence provenance is asserted by the caller and names are unauthenticated "
            "local input."
        ),
        "- Revisiting accepted work means a new authorized contract revision.",
        "- No acceptance is reopened in place.",
    ]


def render_acceptance_brief(
    preview: AcceptancePreview,
    *,
    generated: datetime,
) -> str:
    """Render one candidate's acceptance preview as the locked Markdown brief."""
    front = [
        "---",
        "kind: acceptance-brief",
        f"candidate: {_value(str(preview.candidate.id), 'candidate.id')}",
        f"contract: {_value(str(preview.contract.id), 'contract.id')}",
        "contract_revision: "
        f"{_value(str(preview.candidate.contract_revision), 'contract.revision')}",
        f"candidate_commit: {_value(preview.candidate.candidate_commit, 'candidate.commit')}",
        f"readiness_digest: {_value(preview.readiness_digest, 'readiness_digest')}",
        f"generated: {_value(generated.isoformat(), 'generated')}",
        _value(_GENERATED_NOTE, "note"),
        "---",
    ]

    blocks: list[list[str]] = [
        ["# Acceptance decision"],
        ["**Generated file.** This describes what acceptance would cover. It is not acceptance."],
        _records_block(preview),
        _behavior_block(preview),
        _results_block(preview),
        _findings_block(preview),
        _not_checked_block(preview),
        _meaning_block(),
    ]

    document = "\n\n".join("\n".join(block) for block in [front, *blocks]) + "\n"
    body = validate_generated_markdown(
        document,
        error_type=AcceptanceBriefRenderError,
        min_body_lines=ACCEPTANCE_BRIEF_BODY_BOUNDS.minimum,
        max_body_lines=ACCEPTANCE_BRIEF_BODY_BOUNDS.maximum,
    )
    headings = [line for line in body.splitlines() if line.startswith("## ")]
    if headings != list(_HEADINGS):
        raise AcceptanceBriefRenderError(
            "The acceptance brief sections are missing, duplicated or out of order; "
            f"expected {list(_HEADINGS)}."
        )
    return document


def render_acceptance_brief_for(
    store: ProjectStore,
    candidate_id: UUID,
    *,
    generated: datetime | None = None,
) -> str:
    """Render a stored candidate's acceptance brief without writing anything."""
    preview = preview_implementation_acceptance(store, candidate_id)
    return render_acceptance_brief(
        preview,
        generated=generated if generated is not None else datetime.now(UTC),
    )


def _front_matter_block(text: str) -> str:
    if not text.startswith("---\n"):
        raise AcceptanceBriefError("The brief front matter must start with '---'.")

    rest = text[4:]
    marker = rest.find("\n---\n")
    if marker != -1:
        return rest[:marker]
    if rest.endswith("\n---"):
        return rest[: -len("\n---")]
    raise AcceptanceBriefError("The brief front matter is not closed by a '---' line.")


def read_acceptance_brief_header(path: Path) -> AcceptanceBriefHeader:
    """Read and validate an acceptance brief's front matter without YAML."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise AcceptanceBriefError(f"The brief file could not be read: {path}") from error

    block = _front_matter_block(text)
    values: dict[str, str] = {}
    order: list[str] = []

    for line in block.split("\n"):
        if not line.strip():
            raise AcceptanceBriefError("The brief front matter contains an empty line.")
        key, separator, value = line.partition(":")
        if not separator:
            raise AcceptanceBriefError(
                f"The brief front matter line {line!r} is not a 'key: value' line."
            )
        key = key.strip()
        value = value.strip()
        if key in values:
            raise AcceptanceBriefError(f"The brief front matter repeats the key {key!r}.")
        if key not in _FRONT_KEYS:
            raise AcceptanceBriefError(f"The brief front matter has an unknown key {key!r}.")
        values[key] = value
        order.append(key)

    if tuple(order) != _FRONT_KEYS:
        raise AcceptanceBriefError(
            "The brief front matter must contain exactly the keys "
            f"{list(_FRONT_KEYS)} in that order."
        )

    if values["kind"] != "acceptance-brief":
        raise AcceptanceBriefError(
            f"The brief front matter has kind {values['kind']!r}; expected 'acceptance-brief'."
        )

    try:
        candidate = UUID(values["candidate"])
        contract = UUID(values["contract"])
    except (ValueError, AttributeError, TypeError):
        raise AcceptanceBriefError(
            "The brief front matter must record a candidate and contract UUID."
        ) from None

    try:
        contract_revision = int(values["contract_revision"])
    except (ValueError, TypeError):
        raise AcceptanceBriefError(
            "The brief front matter must record an integer contract revision."
        ) from None
    if contract_revision < 1:
        raise AcceptanceBriefError("The brief front matter contract revision must be at least 1.")

    if not _DIGEST_PATTERN.fullmatch(values["readiness_digest"]):
        raise AcceptanceBriefError(
            "The brief front matter readiness digest must be 64 lowercase hexadecimal characters."
        )

    for key in ("candidate_commit", "generated", "note"):
        if not values[key]:
            raise AcceptanceBriefError(f"The brief front matter {key!r} value is empty.")

    return AcceptanceBriefHeader(
        kind=values["kind"],
        candidate=candidate,
        contract=contract,
        contract_revision=contract_revision,
        candidate_commit=values["candidate_commit"],
        readiness_digest=values["readiness_digest"],
        generated=values["generated"],
        note=values["note"],
    )


def verify_acceptance_brief(
    path: Path,
    candidate_id: UUID,
    stored_readiness_digest: str,
) -> None:
    """Refuse a brief that does not describe the exact candidate and digest."""
    header = read_acceptance_brief_header(path)

    if header.candidate != candidate_id:
        raise AcceptanceBriefStaleError(
            f"The brief file describes candidate {header.candidate}, not {candidate_id}."
        )

    if header.readiness_digest != stored_readiness_digest:
        raise AcceptanceBriefStaleError(
            "The brief file is stale: its readiness digest "
            f"{header.readiness_digest} does not match the recorded readiness digest "
            f"{stored_readiness_digest}."
        )
