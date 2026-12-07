"""Render and verify a digest-bound Markdown brief for one contract revision.

The brief is the read-then-decide document for authorising implementation. It
renders the exact scope the owner would authorise: the scoped records, the
behaviour the work must satisfy, the active decisions that constrain it, the
scope boundaries, how the revision will be checked and what is not checked. Its
front matter carries the revision digest, and
``authorize-implementation --file`` refuses a brief whose digest no longer
matches the stored revision.

Verbatim record text is reproduced in full and marked as verbatim. Wrapping
breaks only at isolated single spaces, greedily to at most 96 columns including
the four-space indent, and joins the chunks with exactly one space, so
re-joining the chunks reproduces the stored value character for character. An
unbreakable run too long to fit in 100 characters raises
``ContractDocumentError`` naming the field instead of cutting it. Composed prose
keeps the two-line limit; a wrapped message continues under the text start
rather than repeating the bullet marker.

Format rules: no tables, no line over 100 characters, exactly one trailing
newline, and a body between 20 and 140 lines. Reading the front matter needs no
YAML dependency: it is simple ``key: value`` lines between two ``---``
delimiters.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.implementation import ImplementationScopeArgumentError
from ..domain.knowledge import Behavior, Decision
from ..knowledge_store import RecordNotFoundError, load_record
from ..store import ProjectStore
from .generated_markdown import (
    CONTRACT_BRIEF_BODY_BOUNDS,
    MAX_LINE_LENGTH,
    VERBATIM_INDENT,
    VERBATIM_INTRO,
    WRAPPED_CONTINUATION_INDENT,
    GeneratedMarkdownError,
    shorten_single_line,
    single_line_value,
    validate_generated_markdown,
)
from .implementation_contract_authorization import preview_contract_revision_authorization
from .implementation_contract_validation import ContractIssueSeverity

_NOTE = "Generated file. Editing it changes nothing. Authorisation binds to the digest."
_FRONT_KEYS = (
    "kind",
    "contract",
    "revision",
    "state",
    "digest",
    "baseline",
    "eligible",
    "generated",
    "note",
)
_FIXED_SECTIONS = (
    "## What this authorises",
    "## The behaviour being implemented",
    "## Decisions that constrain it",
    "## The scope you are authorising",
    "## How this will be checked",
    "## What this does not check",
    "## What this does not do",
)
_DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")
_STATES = {"draft", "authorized", "revoked", "superseded", "unreadable"}


class ContractDocumentError(GeneratedMarkdownError):
    """A rendered contract brief would violate the locked document format."""


class ContractBriefError(ImplementationScopeArgumentError):
    """A contract brief file is missing, unreadable or has malformed front matter."""


class ContractBriefStaleError(ContractBriefError):
    """A contract brief does not describe the revision it was checked against."""


class ContractBriefHeader(BaseModel):
    """The machine-readable front matter of a rendered contract brief."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    contract: UUID
    revision: int
    state: str
    digest: str
    baseline: str
    eligible: bool
    generated: str
    note: str


def _value(value: str, field: str) -> str:
    """Refuse a substituted value containing a control character, then escape it."""
    return single_line_value(value, field, error_type=ContractDocumentError)


def _verbatim_tokens(value: str) -> list[str]:
    """Split at isolated single spaces only, preserving every other character."""
    tokens: list[str] = []
    start = 0
    length = len(value)

    for index in range(length):
        if (
            value[index] == " "
            and index > 0
            and value[index - 1] != " "
            and index + 1 < length
            and value[index + 1] != " "
        ):
            tokens.append(value[start:index])
            start = index + 1

    tokens.append(value[start:])
    return tokens


def _verbatim_lines(value: str, field: str) -> list[str]:
    """Wrap one stored value verbatim over indented lines that lose nothing."""
    checked = _value(value, field)
    tokens = _verbatim_tokens(checked)
    limit = 96 - len(VERBATIM_INDENT)
    lines: list[str] = []
    current = tokens[0]

    for token in tokens[1:]:
        candidate = f"{current} {token}"
        if len(candidate) <= limit:
            current = candidate
        else:
            lines.append(VERBATIM_INDENT + current)
            current = token

    lines.append(VERBATIM_INDENT + current)

    for line in lines:
        if len(line) > MAX_LINE_LENGTH:
            raise ContractDocumentError(
                f"The value for {field} contains an unbreakable run that cannot fit "
                f"within {MAX_LINE_LENGTH} characters."
            )

    return lines


def _verbatim_block(label: str, value: str, field: str) -> list[str]:
    return [f"- **{label}:**", VERBATIM_INTRO, *_verbatim_lines(value, field)]


def _short_bullet(text: str, field: str) -> str:
    return "- " + shorten_single_line(
        text,
        "- ",
        field,
        error_type=ContractDocumentError,
    )


def _wrap_text_bullet(prefix: str, text: str, field: str) -> list[str]:
    """Wrap a composed bullet without losing any word over indented continuations."""
    checked = _value(text, field)
    if len(prefix) + len(checked) <= MAX_LINE_LENGTH:
        return [prefix + checked]

    lines: list[str] = []
    remaining = checked
    current_prefix = prefix

    while remaining:
        room = MAX_LINE_LENGTH - len(current_prefix)
        if room < 1:
            raise ContractDocumentError(
                f"The value for {field} cannot be wrapped within {MAX_LINE_LENGTH} characters."
            )
        if len(remaining) <= room:
            lines.append(current_prefix + remaining)
            break
        cut = remaining.rfind(" ", 0, room + 1)
        if cut <= 0:
            raise ContractDocumentError(
                f"The value for {field} contains an unbreakable run that cannot fit "
                f"within {MAX_LINE_LENGTH} characters."
            )
        lines.append(current_prefix + remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
        current_prefix = " " * len(prefix)

    return lines


def _constraining_decisions(store: ProjectStore, record_ids: list[UUID]):
    """Load active decisions that constrain any scoped record, deterministically."""
    if not record_ids:
        return []

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        placeholders = ", ".join("?" for _ in record_ids)
        rows = connection.execute(
            f"""
            SELECT DISTINCT source_id
            FROM engineering_relationships
            WHERE kind = 'constrains'
              AND retired_at_revision IS NULL
              AND target_id IN ({placeholders})
            ORDER BY source_id
            """,
            tuple(str(record_id) for record_id in record_ids),
        ).fetchall()

        decisions = []
        for row in rows:
            decision_id = UUID(row["source_id"])
            try:
                record = load_record(connection, decision_id)
            except RecordNotFoundError:
                decisions.append((decision_id, None))
            else:
                decisions.append((decision_id, record if isinstance(record, Decision) else None))

    return decisions


def _selected_option(decision: Decision):
    return next(
        (option for option in decision.options if option.id == decision.selected_option_id),
        None,
    )


def _record_bullets(contract) -> list[str]:
    if contract is None:
        return ["- The contract document could not be decoded."]

    return [
        _short_bullet(
            f'{record.kind.value.title()} "{record.title}" — revision '
            f"{record.revision} ({record.id}).",
            "scope.records",
        )
        for record in contract.scope.records
    ]


def _behaviour_blocks(contract) -> list[str]:
    if contract is None:
        return ["- None recorded."]

    behaviours = [record for record in contract.scope.records if isinstance(record, Behavior)]
    if not behaviours:
        return ["- None recorded."]

    blocks: list[list[str]] = []
    for behaviour in behaviours:
        block = [
            f"### Behavior — {_value(behaviour.title, 'behavior.title')}",
            *_verbatim_block("Statement", behaviour.statement, "behavior.statement"),
        ]
        for index, criterion in enumerate(behaviour.acceptance_criteria, start=1):
            block.append(f"- **Criterion {index}** ({criterion.id}):")
            block.append(VERBATIM_INTRO)
            block.extend(
                _verbatim_lines(
                    criterion.statement,
                    f"behavior.acceptance_criteria[{index}].statement",
                )
            )
        blocks.append(block)

    lines: list[str] = []
    for block in blocks:
        if lines:
            lines.append("")
        lines.extend(block)
    return lines


def _decision_bullets(store: ProjectStore, contract) -> list[str]:
    if contract is None:
        return ["- None recorded."]

    decisions = _constraining_decisions(
        store,
        [record.id for record in contract.scope.records],
    )
    if not decisions:
        return ["- None recorded."]

    bullets: list[str] = []
    for decision_id, decision in decisions:
        if decision is None:
            bullets.append(
                _short_bullet(
                    f"Decision {decision_id} could not be read.",
                    "constraining_decision",
                )
            )
            continue

        selected = _selected_option(decision)
        description = selected.description if selected is not None else "unresolved option"
        text = f"{decision.question} — selected: {description} ({decision.selected_option_id})"
        bullets.extend(
            _wrap_text_bullet(
                f"- **{_value(decision.title, 'decision.title')}**: ",
                text,
                "constraining_decision",
            )
        )

    return bullets


def _scope_bullets(contract) -> list[str]:
    if contract is None:
        return [
            "- **May change:** unknown",
            "- **May not change:** unknown",
            "- **Baseline:** unknown",
            "- **Excluded:** unknown",
            "- **Work type:** unknown",
        ]

    scope = contract.scope
    allowed = ", ".join(scope.allowed_paths) or "none recorded"
    if scope.prohibited_paths:
        prohibited = (
            ", ".join(scope.prohibited_paths) + ", and anything not listed under May change."
        )
    else:
        prohibited = "anything not listed under May change."
    baseline = scope.baseline_commit or "not recorded"

    lines: list[str] = []
    lines.extend(_wrap_text_bullet("- **May change:** ", allowed, "scope.allowed_paths"))
    lines.extend(_wrap_text_bullet("- **May not change:** ", prohibited, "scope.prohibited_paths"))
    lines.extend(_wrap_text_bullet("- **Baseline:** ", baseline, "scope.baseline_commit"))

    if scope.exclusions:
        lines.append("- **Excluded:**")
        for statement in scope.exclusions:
            lines.extend(_wrap_text_bullet("  - ", statement, "scope.exclusions"))
    else:
        lines.append("- **Excluded:** none recorded.")

    lines.extend(_wrap_text_bullet("- **Work type:** ", scope.work_type, "scope.work_type"))
    return lines


def _validation_bullets(validation) -> list[str]:
    if validation.eligible:
        return ["Eligible for authorisation.", "- Nothing blocks authorisation."]

    lines = ["Not eligible for authorisation."]
    for issue in validation.issues:
        if issue.severity != ContractIssueSeverity.ERROR:
            continue
        lines.extend(
            _wrap_text_bullet(
                f"- [{issue.category.value}] {issue.code.value}: ",
                issue.message,
                "validation.issue",
            )
        )
    if len(lines) == 1:
        lines.append(
            "- The validation reported no specific issue; treat the revision as not ready."
        )
    return lines


def _not_checked_bullets(validation) -> list[str]:
    lines: list[str] = []
    for issue in validation.issues:
        if issue.severity != ContractIssueSeverity.NOT_CHECKED:
            continue
        lines.extend(
            _wrap_text_bullet(
                f"- {issue.code.value}: ",
                issue.message,
                "validation.not_checked",
            )
        )
    return lines or ["- None reported."]


def _not_do_bullets() -> list[str]:
    return [
        "- It does not verify the commit exists.",
        "- It does not check a diff at authorisation.",
        "- It does not restrict symbols.",
    ]


def _validate_document(document: str) -> None:
    body = validate_generated_markdown(
        document,
        error_type=ContractDocumentError,
        min_body_lines=CONTRACT_BRIEF_BODY_BOUNDS.minimum,
        max_body_lines=CONTRACT_BRIEF_BODY_BOUNDS.maximum,
        verbatim_indent=VERBATIM_INDENT,
        continuation_indent=WRAPPED_CONTINUATION_INDENT,
    )
    lines = body.splitlines()
    non_blank = [line for line in lines if line.strip()]

    if not non_blank or not non_blank[0].startswith("# "):
        raise ContractDocumentError("The contract brief must open with the contract title heading.")
    if len(non_blank) < 2 or not non_blank[1].startswith("**Generated file.**"):
        raise ContractDocumentError(
            "The contract brief must follow the title with the generated-file line."
        )

    headings = [line for line in lines if line.startswith("## ")]
    if headings != list(_FIXED_SECTIONS):
        raise ContractDocumentError(
            "The contract brief sections are missing, duplicated or out of order; "
            f"expected {list(_FIXED_SECTIONS)}."
        )


def render_contract_document(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
    *,
    generated: datetime | None = None,
) -> str:
    """Render one stored contract revision as the digest-bound Markdown brief."""
    preview = preview_contract_revision_authorization(store, contract_id, revision)
    if preview.digest is None:
        raise ContractDocumentError(
            f"Implementation contract {contract_id} revision {revision} has no digest."
        )

    contract = preview.contract
    timestamp = generated if generated is not None else datetime.now(UTC)
    digest = _value(preview.digest, "contract.digest")
    baseline = (
        contract.scope.baseline_commit
        if contract is not None and contract.scope.baseline_commit
        else "not-recorded"
    )

    front = [
        "---",
        "kind: contract-brief",
        f"contract: {_value(str(preview.contract_id), 'contract.id')}",
        f"revision: {preview.requested_revision}",
        f"state: {preview.state or 'unreadable'}",
        f"digest: {digest}",
        f"baseline: {_value(baseline, 'contract.baseline')}",
        f"eligible: {'true' if preview.validation.eligible else 'false'}",
        f"generated: {_value(timestamp.isoformat(), 'generated')}",
        f"note: {_value(_NOTE, 'note')}",
        "---",
    ]

    if contract is not None:
        title = f"# Implementation contract — {_value(contract.scope.title, 'scope.title')}"
    else:
        title = f"# Implementation contract {preview.contract_id}"

    blocks: list[list[str]] = [
        [title],
        [f"**Generated file.** Authorisation binds to digest {digest[:12]}…"],
        ["## What this authorises", *_record_bullets(contract)],
        ["## The behaviour being implemented", *_behaviour_blocks(contract)],
        ["## Decisions that constrain it", *_decision_bullets(store, contract)],
        ["## The scope you are authorising", *_scope_bullets(contract)],
        ["## How this will be checked", *_validation_bullets(preview.validation)],
        ["## What this does not check", *_not_checked_bullets(preview.validation)],
        ["## What this does not do", *_not_do_bullets()],
    ]

    document = "\n\n".join("\n".join(block) for block in [front, *blocks]) + "\n"
    _validate_document(document)
    return document


def _front_matter_block(text: str) -> str:
    if not text.startswith("---\n"):
        raise ContractBriefError("The contract brief front matter must start with '---'.")

    rest = text[4:]
    marker = rest.find("\n---\n")
    if marker != -1:
        return rest[:marker]
    if rest.endswith("\n---"):
        return rest[: -len("\n---")]
    raise ContractBriefError("The contract brief front matter is not closed by a '---' line.")


def read_contract_brief_header(path: Path) -> ContractBriefHeader:
    """Read and validate a contract brief's front matter without a YAML dependency."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ContractBriefError(f"The contract brief file could not be read: {path}") from error

    block = _front_matter_block(text)
    values: dict[str, str] = {}
    order: list[str] = []

    for line in block.split("\n"):
        if not line.strip():
            raise ContractBriefError("The contract brief front matter contains an empty line.")
        key, separator, value = line.partition(":")
        if not separator:
            raise ContractBriefError(
                f"The contract brief front matter line {line!r} is not a 'key: value' line."
            )
        key = key.strip()
        value = value.strip()
        if key in values:
            raise ContractBriefError(f"The contract brief front matter repeats the key {key!r}.")
        if key not in _FRONT_KEYS:
            raise ContractBriefError(f"The contract brief front matter has an unknown key {key!r}.")
        values[key] = value
        order.append(key)

    if tuple(order) != _FRONT_KEYS:
        raise ContractBriefError(
            "The contract brief front matter must contain exactly the keys "
            f"{list(_FRONT_KEYS)} in that order."
        )

    if values["kind"] != "contract-brief":
        raise ContractBriefError(
            f"The contract brief front matter has kind {values['kind']!r}; "
            "expected 'contract-brief'."
        )

    try:
        contract = UUID(values["contract"])
    except (ValueError, AttributeError, TypeError):
        raise ContractBriefError(
            "The contract brief front matter must record a contract UUID."
        ) from None

    try:
        revision = int(values["revision"])
    except (ValueError, TypeError):
        raise ContractBriefError(
            "The contract brief front matter must record an integer revision."
        ) from None
    if revision < 1:
        raise ContractBriefError("The contract brief front matter revision must be at least 1.")

    if values["state"] not in _STATES:
        raise ContractBriefError(
            "The contract brief front matter state must be draft, authorized, revoked, "
            "superseded or unreadable."
        )

    if not _DIGEST_PATTERN.fullmatch(values["digest"]):
        raise ContractBriefError(
            "The contract brief front matter digest must be 64 lowercase hexadecimal characters."
        )

    if values["eligible"] not in {"true", "false"}:
        raise ContractBriefError(
            "The contract brief front matter eligible value must be true or false."
        )

    for key in ("baseline", "generated", "note"):
        if not values[key]:
            raise ContractBriefError(f"The contract brief front matter {key!r} value is empty.")

    return ContractBriefHeader(
        kind=values["kind"],
        contract=contract,
        revision=revision,
        state=values["state"],
        digest=values["digest"],
        baseline=values["baseline"],
        eligible=values["eligible"] == "true",
        generated=values["generated"],
        note=values["note"],
    )


def verify_contract_brief_matches(
    path: Path,
    contract_id: UUID,
    revision: int,
    stored_digest: str,
) -> None:
    """Refuse a brief that does not describe the exact stored contract revision."""
    header = read_contract_brief_header(path)

    if header.contract != contract_id:
        raise ContractBriefStaleError(
            "The contract brief is stale: it describes contract "
            f"{header.contract}, not {contract_id}."
        )

    if header.revision != revision:
        raise ContractBriefStaleError(
            f"The contract brief is stale: it describes revision {header.revision}, not {revision}."
        )

    if header.digest != stored_digest:
        raise ContractBriefStaleError(
            "The contract brief is stale: its digest "
            f"{header.digest} does not match the recorded digest {stored_digest}."
        )
