"""Render and verify a digest-bound Markdown brief for one proposal revision.

The brief is the read-then-decide document for the most important decision in
the system: whether to approve an exact proposal revision. It is generated, not
edited. Its front matter carries the proposal digest, and ``approve --file``
refuses a brief whose digest no longer matches the stored revision, so approval
binds to the recorded revision rather than to editable prose.

Rendering uses the same preview the interactive CLI prints, so the digest,
eligibility, field changes and criterion changes are the same objects the owner
sees in the terminal.

Verbatim record text is the substance the owner approves. It is reproduced in
full and marked as verbatim; it is never truncated, paraphrased or reflowed.
Wrapping breaks only at isolated single spaces, greedily to at most 96 columns
including the four-space indent, and joins the chunks with exactly one space, so
re-joining the chunks reproduces the stored value character for character. An
unbreakable run too long to fit in 100 characters raises
``ProposalDocumentError`` naming the field instead of cutting it.

Composed prose — the "what this changes" bullets, relationship bullets,
questions, verdicts and explanations — keeps the two-line limit and may shorten
quoted values with an ellipsis because the verbatim block carries the full text.

A revised record is rendered as a pair of verbatim blocks for each changed
field, naming the version in the label ("Statement was" / "Statement now"),
plus one "Unchanged" line naming the fields that did not change. Acceptance
criteria are printed exactly once each: unchanged as "Criterion 1", changed as
"Criterion 1 was" and "Criterion 1 now", added or removed with that label.
Wrapped composed messages continue under the text start instead of repeating
the bullet marker.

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
from ..domain.knowledge import Behavior, Decision, Requirement, UserStory
from ..domain.proposals import (
    AddRelationship,
    CreateRecord,
    ReviseRecord,
)
from ..domain.relationships import RelationshipKind
from ..proposal_store import load_revision
from ..store import ProjectStore
from .generated_markdown import (
    MAX_LINE_LENGTH,
    PROPOSAL_BRIEF_BODY_BOUNDS,
    VERBATIM_INDENT,
    VERBATIM_INTRO,
    WRAPPED_CONTINUATION_INDENT,
    GeneratedMarkdownError,
    shorten_single_line,
    single_line_value,
    validate_generated_markdown,
)
from .proposal_approval import (
    PreviewRecordRevision,
    PreviewRelationshipAddition,
    PreviewRelationshipRetirement,
    ProposalPreview,
    preview_proposal,
)

_NOTE = "Generated file. Editing it changes nothing. Approval binds to the digest."
_FRONT_KEYS = (
    "kind",
    "proposal",
    "revision",
    "status",
    "digest",
    "base_graph_revision",
    "current_graph_revision",
    "eligible",
    "generated",
    "note",
)
_FIXED_SECTIONS = (
    "## What this changes",
    "## The full text of each record",
    "## Questions still open",
    "## Is this ready for approval",
    "## Not verified by this document",
)
_RELATIONSHIP_SECTION = "## Relationships"
_DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")
_STATUSES = {"draft", "applied", "withdrawn"}
_RELATIONSHIP_VERBS = {
    RelationshipKind.SATISFIES: "satisfies",
    RelationshipKind.BELONGS_TO: "belongs to",
    RelationshipKind.CONSTRAINS: "constrains",
    RelationshipKind.DEPENDS_ON: "depends on",
}
_STRUCTURAL_FIELD_NAMES = frozenset(
    {
        "id",
        "kind",
        "revision",
        "acceptance_criteria",
    }
)
_FIELD_LABELS = {
    "requirement_kind": "Kind",
    "selected_option_id": "Selected option",
}


class ProposalDocumentError(GeneratedMarkdownError):
    """A rendered proposal brief would violate the locked document format."""


class ProposalBriefError(ImplementationScopeArgumentError):
    """A proposal brief file is missing, unreadable or has malformed front matter."""


class ProposalBriefStaleError(ProposalBriefError):
    """A proposal brief does not describe the revision it was checked against."""


class ProposalBriefHeader(BaseModel):
    """The machine-readable front matter of a rendered proposal brief."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    proposal: UUID
    revision: int
    status: str
    digest: str
    base_graph_revision: int
    current_graph_revision: int
    eligible: bool
    generated: str
    note: str


def _value(value: str, field: str) -> str:
    """Refuse a substituted value containing a control character, then escape it."""
    return single_line_value(value, field, error_type=ProposalDocumentError)


def _kind_word(record) -> str:
    return record.kind.value.title()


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
            raise ProposalDocumentError(
                f"The value for {field} contains an unbreakable run that cannot fit "
                f"within {MAX_LINE_LENGTH} characters."
            )

    return lines


def _verbatim_block(label: str, value: str, field: str) -> list[str]:
    return [f"- **{label}:**", VERBATIM_INTRO, *_verbatim_lines(value, field)]


def _short_bullet(text: str, field: str) -> str:
    """Return one composed bullet line, shortening an over-long value with an ellipsis."""
    return "- " + shorten_single_line(
        text,
        "- ",
        field,
        error_type=ProposalDocumentError,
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
            raise ProposalDocumentError(
                f"The value for {field} cannot be wrapped within {MAX_LINE_LENGTH} characters."
            )
        if len(remaining) <= room:
            lines.append(current_prefix + remaining)
            break
        cut = remaining.rfind(" ", 0, room + 1)
        if cut <= 0:
            raise ProposalDocumentError(
                f"The value for {field} contains an unbreakable run that cannot fit "
                f"within {MAX_LINE_LENGTH} characters."
            )
        lines.append(current_prefix + remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
        current_prefix = " " * len(prefix)

    return lines


def _record_field_lines(record) -> list[str]:
    """Render one record's fields as composed labels over verbatim blocks."""
    lines: list[str] = []

    if isinstance(record, Requirement):
        lines.append(f"- **kind:** {record.requirement_kind.value}")
        lines.extend(_verbatim_block("Statement", record.statement, "requirement.statement"))
        if record.rationale is None:
            lines.append("- **Rationale:** none recorded.")
        else:
            lines.extend(_verbatim_block("Rationale", record.rationale, "requirement.rationale"))

    elif isinstance(record, UserStory):
        lines.extend(_verbatim_block("Actor", record.actor, "story.actor"))
        lines.extend(_verbatim_block("Need", record.need, "story.need"))
        lines.extend(_verbatim_block("Benefit", record.benefit, "story.benefit"))

    elif isinstance(record, Behavior):
        lines.extend(_verbatim_block("Statement", record.statement, "behavior.statement"))
        for index, criterion in enumerate(record.acceptance_criteria, start=1):
            lines.append(f"- **Criterion {index}** ({criterion.id}):")
            lines.append(VERBATIM_INTRO)
            lines.extend(
                _verbatim_lines(
                    criterion.statement,
                    f"behavior.acceptance_criteria[{index}].statement",
                )
            )

    elif isinstance(record, Decision):
        lines.extend(_verbatim_block("Question", record.question, "decision.question"))
        lines.append("- **Options:**")
        for index, option in enumerate(record.options, start=1):
            selected = " — selected:" if option.id == record.selected_option_id else ":"
            lines.append(f"{index}. Option {index} ({option.id}){selected}")
            lines.append(VERBATIM_INTRO)
            lines.extend(
                _verbatim_lines(
                    option.description,
                    f"decision.options[{index}].description",
                )
            )
        lines.extend(_verbatim_block("Rationale", record.rationale, "decision.rationale"))

    return lines


def _selected_option(decision: Decision):
    return next(
        (option for option in decision.options if option.id == decision.selected_option_id),
        None,
    )


def _creation_bullet(creation) -> str:
    record = creation.record
    title = _value(record.title, "record.title")

    if isinstance(record, Requirement):
        text = f'Add requirement "{title}": {record.statement}'
    elif isinstance(record, UserStory):
        text = (
            f'Add story "{title}": As {record.actor}, I need {record.need}, '
            f"so that {record.benefit}."
        )
    elif isinstance(record, Behavior):
        count = len(record.acceptance_criteria)
        text = f'Add behavior "{title}": {record.statement} ({count} criteria)'
    else:
        selected = _selected_option(record)
        description = selected.description if selected is not None else "unresolved option"
        text = f'Add decision "{title}": {record.question} — selected: {description}'

    return _short_bullet(text, "record.creation")


def _comparable_fields(record) -> list[str]:
    """Return the record's own fields minus identity, revision and criteria."""
    return [name for name in type(record).model_fields if name not in _STRUCTURAL_FIELD_NAMES]


def _field_label(name: str) -> str:
    return _FIELD_LABELS.get(name, name)


def _field_heading(name: str) -> str:
    return _field_label(name).capitalize()


def _field_value(value: str | None) -> str:
    return value if value is not None else "none recorded"


def _revision_field_lines(revision: PreviewRecordRevision) -> list[str]:
    """Pair each changed field's before and after text, naming the rest once."""
    changes = {change.field: change for change in revision.field_changes}
    lines: list[str] = []

    for name in _comparable_fields(revision.proposed):
        change = changes.get(name)
        if change is None:
            continue
        label = _field_heading(name)
        lines.extend(
            _verbatim_block(
                f"{label} was",
                _field_value(change.before),
                f"record.{name}.before",
            )
        )
        lines.extend(
            _verbatim_block(
                f"{label} now",
                _field_value(change.after),
                f"record.{name}.after",
            )
        )

    unchanged = [name for name in _comparable_fields(revision.proposed) if name not in changes]
    if unchanged:
        labelled = ", ".join(_field_label(name) for name in unchanged)
        lines.append(f"- **Unchanged:** {labelled}.")

    return lines


def _criterion_lines(revision: PreviewRecordRevision) -> list[str]:
    """Print each criterion once, labelled was/now, added or removed."""
    changes = revision.criterion_changes
    if not (changes.added or changes.removed or changes.changed):
        return ["- **Criteria:** no added, removed or changed criteria."]

    added = {change.criterion_id: change for change in changes.added}
    changed = {change.criterion_id: change for change in changes.changed}
    lines: list[str] = []

    for index, criterion in enumerate(revision.proposed.acceptance_criteria, start=1):
        criterion_id = criterion.id
        if criterion.id in changed:
            change = changed[criterion.id]
            lines.append(f"- **Criterion {index} was** ({criterion_id}):")
            lines.append(VERBATIM_INTRO)
            lines.extend(
                _verbatim_lines(
                    change.before or "",
                    f"criterion[{criterion.id}].before",
                )
            )
            lines.append(f"- **Criterion {index} now** ({criterion_id}):")
            lines.append(VERBATIM_INTRO)
            lines.extend(
                _verbatim_lines(
                    change.after or "",
                    f"criterion[{criterion.id}].after",
                )
            )
        elif criterion.id in added:
            lines.append(f"- **Criterion added** ({criterion_id}):")
            lines.append(VERBATIM_INTRO)
            lines.extend(
                _verbatim_lines(
                    criterion.statement,
                    f"criterion[{criterion.id}].after",
                )
            )
        else:
            lines.append(f"- **Criterion {index}** ({criterion_id}):")
            lines.append(VERBATIM_INTRO)
            lines.extend(
                _verbatim_lines(
                    criterion.statement,
                    f"criterion[{criterion.id}].statement",
                )
            )

    for change in changes.removed:
        lines.append(f"- **Criterion removed** ({change.criterion_id}):")
        lines.append(VERBATIM_INTRO)
        lines.extend(
            _verbatim_lines(
                change.before or "",
                f"criterion[{change.criterion_id}].before",
            )
        )

    return lines


def _revision_bullet(revision: PreviewRecordRevision) -> str:
    record = revision.proposed
    kind = record.kind.value
    title = _value(record.title, "record.title")
    clauses: list[str] = []

    for change in revision.field_changes:
        clauses.append(f"{change.field} changed")

    changes = revision.criterion_changes
    if changes.added or changes.removed or changes.changed:
        clauses.append(
            "criteria changed "
            f"({len(changes.added)} added, {len(changes.removed)} removed, "
            f"{len(changes.changed)} changed)"
        )

    if revision.problem is not None:
        clauses.append(f"problem: {revision.problem}")

    if not clauses:
        clauses.append("no field or criterion changes")

    suffix = '": ' + "; ".join(clauses)
    if not suffix.endswith("."):
        suffix += "."
    prefix = f'Revise {kind} "'
    room = MAX_LINE_LENGTH - len("- ") - len(prefix) - len(suffix)
    if room >= 1 and len(title) > room:
        title = title[: room - 1].rstrip() + "…"

    return _short_bullet(prefix + title + suffix, "record.revision")


def _addition_bullet(addition: PreviewRelationshipAddition) -> list[str]:
    verb = _RELATIONSHIP_VERBS[addition.kind]
    source_title = _value(addition.source_title or "unresolved", "relationship.source_title")
    target_title = _value(addition.target_title or "unresolved", "relationship.target_title")
    text = (
        f'Add relationship: {addition.source.kind.value} "{source_title}" {verb} '
        f'{addition.target.kind.value} "{target_title}"'
    )
    if addition.problem is not None:
        text += f" — problem: {addition.problem}"
    return _wrap_text_bullet("- ", text, "relationship.addition")


def _retirement_bullet(retirement: PreviewRelationshipRetirement) -> list[str]:
    if (
        retirement.kind is not None
        and retirement.source is not None
        and retirement.target is not None
    ):
        verb = _RELATIONSHIP_VERBS[retirement.kind]
        source_title = _value(retirement.source_title or "unresolved", "relationship.source_title")
        target_title = _value(retirement.target_title or "unresolved", "relationship.target_title")
        text = (
            f'Retire relationship: {retirement.source.kind.value} "{source_title}" '
            f'{verb} {retirement.target.kind.value} "{target_title}"'
        )
    else:
        text = f"Retire relationship: {retirement.relationship_id}"

    if retirement.problem is not None:
        text += f" — problem: {retirement.problem}"
    return _wrap_text_bullet("- ", text, "relationship.retirement")


def _ordered_operations(store: ProjectStore, preview: ProposalPreview):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        stored = load_revision(connection, preview.proposal_id, preview.revision)
    return stored.operations


def _change_bullets(store: ProjectStore, preview: ProposalPreview) -> list[str]:
    creations = {creation.record.id: creation for creation in preview.record_creations}
    revisions = {revision.record_id: revision for revision in preview.record_revisions}
    additions = {addition.relationship_id: addition for addition in preview.relationship_additions}
    retirements = {
        retirement.relationship_id: retirement for retirement in preview.relationship_retirements
    }

    bullets: list[str] = []
    for operation in _ordered_operations(store, preview):
        if isinstance(operation, CreateRecord):
            bullets.append(_creation_bullet(creations[operation.record.id]))
        elif isinstance(operation, ReviseRecord):
            bullets.append(_revision_bullet(revisions[operation.record.id]))
        elif isinstance(operation, AddRelationship):
            bullets.extend(_addition_bullet(additions[operation.relationship.id]))
        else:
            bullets.extend(_retirement_bullet(retirements[operation.relationship_id]))
    return bullets


def _record_blocks(store: ProjectStore, preview: ProposalPreview) -> list[str]:
    creations = {creation.record.id: creation for creation in preview.record_creations}
    revisions = {revision.record_id: revision for revision in preview.record_revisions}
    blocks: list[list[str]] = []

    for operation in _ordered_operations(store, preview):
        if isinstance(operation, CreateRecord):
            creation = creations[operation.record.id]
            record = creation.record
            block = [f"### {_kind_word(record)} — {_value(record.title, 'record.title')}"]
            block.extend(_record_field_lines(record))
            blocks.append(block)
            continue

        if not isinstance(operation, ReviseRecord):
            continue

        revision = revisions[operation.record.id]
        record = revision.proposed
        block = [
            f"### {_kind_word(record)} — {_value(record.title, 'record.title')}",
            f"- **Record:** {revision.record_id}",
            f"- **Revision:** {revision.expected_revision} → {revision.proposed_revision}",
        ]

        if revision.current is None:
            problem = revision.problem or "unknown reason"
            block.extend(
                _wrap_text_bullet(
                    "- **Previous revision:** not available (",
                    f"{problem}).",
                    "record.revision",
                )
            )
            block.extend(_record_field_lines(revision.proposed))
        else:
            block.extend(_revision_field_lines(revision))
            if isinstance(revision.proposed, Behavior):
                block.extend(_criterion_lines(revision))

        blocks.append(block)

    lines: list[str] = []
    for block in blocks:
        if lines:
            lines.append("")
        lines.extend(block)
    return lines


def _relationship_endpoint(reference, title: str | None) -> str:
    if reference is None:
        return "unresolved record"
    return f'{reference.kind.value} "{title if title is not None else "unresolved title"}"'


def _relationship_bullets(preview: ProposalPreview) -> list[str]:
    bullets: list[str] = []

    for addition in preview.relationship_additions:
        verb = _RELATIONSHIP_VERBS[addition.kind]
        text = (
            f"Add: {_relationship_endpoint(addition.source, addition.source_title)} {verb} "
            f"{_relationship_endpoint(addition.target, addition.target_title)} "
            f"({addition.source.id}, {addition.target.id})."
        )
        if addition.problem is not None:
            text += f" Problem: {addition.problem}"
        bullets.extend(_wrap_text_bullet("- ", text, "relationship.addition"))

    for retirement in preview.relationship_retirements:
        if (
            retirement.kind is not None
            and retirement.source is not None
            and retirement.target is not None
        ):
            verb = _RELATIONSHIP_VERBS[retirement.kind]
            text = (
                f"Retire: {_relationship_endpoint(retirement.source, retirement.source_title)} "
                f"{verb} "
                f"{_relationship_endpoint(retirement.target, retirement.target_title)}"
            )
        else:
            text = f"Retire: relationship {retirement.relationship_id}"

        ids = [str(retirement.relationship_id)]
        if retirement.source is not None:
            ids.append(str(retirement.source.id))
        if retirement.target is not None:
            ids.append(str(retirement.target.id))
        text += f" ({', '.join(ids)})."

        if retirement.problem is not None:
            text += f" Problem: {retirement.problem}"
        bullets.extend(_wrap_text_bullet("- ", text, "relationship.retirement"))

    return bullets


def _question_bullets(preview: ProposalPreview) -> list[str]:
    bullets = [
        _short_bullet(f"{question.question} (blocking)", "open_question")
        for question in preview.blocking_questions
    ]
    bullets.extend(
        _short_bullet(question.question, "open_question")
        for question in preview.non_blocking_questions
    )
    return bullets or ["- None."]


def _readiness(preview: ProposalPreview) -> list[str]:
    if preview.status.value == "applied":
        verdict = "Already applied."
    elif preview.status.value == "withdrawn":
        verdict = "Withdrawn."
    elif preview.eligible_for_approval:
        verdict = "Eligible for approval."
    else:
        verdict = "Not eligible for approval."

    if preview.status.value in {"applied", "withdrawn"}:
        return [verdict, "- Nothing further can be approved for this revision."]

    if preview.eligible_for_approval:
        return [verdict, "- Yes. Nothing blocks approval."]

    lines = [verdict]
    for issue in preview.validation.issues:
        lines.extend(
            _wrap_text_bullet(
                f"- [{issue.category.value}] {issue.code.value}: ",
                issue.message,
                "validation.issue",
            )
        )
    for question in preview.blocking_questions:
        lines.extend(_wrap_text_bullet("- Blocking question: ", question.question, "open_question"))

    if len(lines) == 1:
        lines.append(
            "- The validation reported no specific issue; treat the proposal as not ready."
        )

    return lines


def _not_verified() -> list[str]:
    lines: list[str] = []
    lines.extend(
        _wrap_text_bullet(
            "- ",
            "This file is not what gets applied: approval applies the recorded revision "
            "with the digest above.",
            "not_verified",
        )
    )
    lines.append("- Whether the change is semantically right is your judgement, not Ody's.")
    lines.append("- Validation checks applicability and eligibility, not intent.")
    return lines


def _validate_document(document: str) -> None:
    body = validate_generated_markdown(
        document,
        error_type=ProposalDocumentError,
        min_body_lines=PROPOSAL_BRIEF_BODY_BOUNDS.minimum,
        max_body_lines=PROPOSAL_BRIEF_BODY_BOUNDS.maximum,
        verbatim_indent=VERBATIM_INDENT,
        continuation_indent=WRAPPED_CONTINUATION_INDENT,
    )
    lines = body.splitlines()
    non_blank = [line for line in lines if line.strip()]

    if not non_blank or not non_blank[0].startswith("# "):
        raise ProposalDocumentError("The proposal brief must open with the proposal title heading.")
    if len(non_blank) < 2 or not non_blank[1].startswith("**Generated file.**"):
        raise ProposalDocumentError(
            "The proposal brief must follow the title with the generated-file line."
        )

    headings = [line for line in lines if line.startswith("## ")]
    expected = ["## What this changes", "## The full text of each record"]
    if _RELATIONSHIP_SECTION in headings:
        expected.append(_RELATIONSHIP_SECTION)
    expected.extend(_FIXED_SECTIONS[2:])

    if headings != expected:
        raise ProposalDocumentError(
            "The proposal brief sections are missing, duplicated or out of order; "
            f"expected {expected}."
        )


def render_proposal_document(
    store: ProjectStore,
    proposal_id: UUID,
    revision: int,
    *,
    generated: datetime | None = None,
) -> str:
    """Render one stored proposal revision as the digest-bound Markdown brief."""
    preview = preview_proposal(store, proposal_id, revision)
    timestamp = generated if generated is not None else datetime.now(UTC)
    digest = _value(preview.digest, "proposal.digest")

    front = [
        "---",
        "kind: proposal-brief",
        f"proposal: {_value(str(preview.proposal_id), 'proposal.id')}",
        f"revision: {preview.revision}",
        f"status: {preview.status.value}",
        f"digest: {digest}",
        f"base_graph_revision: {preview.base_graph_revision}",
        f"current_graph_revision: {preview.current_graph_revision}",
        f"eligible: {'true' if preview.eligible_for_approval else 'false'}",
        f"generated: {_value(timestamp.isoformat(), 'generated')}",
        f"note: {_value(_NOTE, 'note')}",
        "---",
    ]

    blocks: list[list[str]] = [
        [f"# {_value(preview.title, 'proposal.title')}"],
        [f"**Generated file.** Approval binds to digest {digest[:12]}…"],
        ["## What this changes", *_change_bullets(store, preview)],
        ["## The full text of each record", *_record_blocks(store, preview)],
    ]

    relationship_bullets = _relationship_bullets(preview)
    if relationship_bullets:
        blocks.append([_RELATIONSHIP_SECTION, *relationship_bullets])

    blocks.append(["## Questions still open", *_question_bullets(preview)])
    blocks.append(["## Is this ready for approval", *_readiness(preview)])
    blocks.append(["## Not verified by this document", *_not_verified()])

    document = "\n\n".join("\n".join(block) for block in [front, *blocks]) + "\n"
    _validate_document(document)
    return document


def _front_matter_block(text: str) -> str:
    if not text.startswith("---\n"):
        raise ProposalBriefError("The proposal brief front matter must start with '---'.")

    rest = text[4:]
    marker = rest.find("\n---\n")
    if marker != -1:
        return rest[:marker]
    if rest.endswith("\n---"):
        return rest[: -len("\n---")]
    raise ProposalBriefError("The proposal brief front matter is not closed by a '---' line.")


def read_proposal_brief_header(path: Path) -> ProposalBriefHeader:
    """Read and validate a proposal brief's front matter without a YAML dependency."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ProposalBriefError(f"The proposal brief file could not be read: {path}") from error

    block = _front_matter_block(text)
    values: dict[str, str] = {}
    order: list[str] = []

    for line in block.split("\n"):
        if not line.strip():
            raise ProposalBriefError("The proposal brief front matter contains an empty line.")
        key, separator, value = line.partition(":")
        if not separator:
            raise ProposalBriefError(
                f"The proposal brief front matter line {line!r} is not a 'key: value' line."
            )
        key = key.strip()
        value = value.strip()
        if key in values:
            raise ProposalBriefError(f"The proposal brief front matter repeats the key {key!r}.")
        if key not in _FRONT_KEYS:
            raise ProposalBriefError(f"The proposal brief front matter has an unknown key {key!r}.")
        values[key] = value
        order.append(key)

    if tuple(order) != _FRONT_KEYS:
        raise ProposalBriefError(
            "The proposal brief front matter must contain exactly the keys "
            f"{list(_FRONT_KEYS)} in that order."
        )

    if values["kind"] != "proposal-brief":
        raise ProposalBriefError(
            f"The proposal brief front matter has kind {values['kind']!r}; "
            "expected 'proposal-brief'."
        )

    try:
        proposal = UUID(values["proposal"])
    except (ValueError, AttributeError, TypeError):
        raise ProposalBriefError(
            "The proposal brief front matter must record a proposal UUID."
        ) from None

    try:
        revision = int(values["revision"])
    except (ValueError, TypeError):
        raise ProposalBriefError(
            "The proposal brief front matter must record an integer revision."
        ) from None
    if revision < 1:
        raise ProposalBriefError("The proposal brief front matter revision must be at least 1.")

    if values["status"] not in _STATUSES:
        raise ProposalBriefError(
            "The proposal brief front matter status must be draft, applied or withdrawn."
        )

    if not _DIGEST_PATTERN.fullmatch(values["digest"]):
        raise ProposalBriefError(
            "The proposal brief front matter digest must be 64 lowercase hexadecimal characters."
        )

    graph_revisions: dict[str, int] = {}
    for key in ("base_graph_revision", "current_graph_revision"):
        try:
            graph_revisions[key] = int(values[key])
        except (ValueError, TypeError):
            raise ProposalBriefError(
                f"The proposal brief front matter must record an integer {key}."
            ) from None
        if graph_revisions[key] < 0:
            raise ProposalBriefError(f"The proposal brief front matter {key} must not be negative.")

    if values["eligible"] not in {"true", "false"}:
        raise ProposalBriefError(
            "The proposal brief front matter eligible value must be true or false."
        )

    for key in ("generated", "note"):
        if not values[key]:
            raise ProposalBriefError(f"The proposal brief front matter {key!r} value is empty.")

    return ProposalBriefHeader(
        kind=values["kind"],
        proposal=proposal,
        revision=revision,
        status=values["status"],
        digest=values["digest"],
        base_graph_revision=graph_revisions["base_graph_revision"],
        current_graph_revision=graph_revisions["current_graph_revision"],
        eligible=values["eligible"] == "true",
        generated=values["generated"],
        note=values["note"],
    )


def verify_proposal_brief_matches(
    path: Path,
    proposal_id: UUID,
    revision: int,
    stored_digest: str,
) -> None:
    """Refuse a brief that does not describe the exact stored proposal revision."""
    header = read_proposal_brief_header(path)

    if header.proposal != proposal_id:
        raise ProposalBriefStaleError(
            "The proposal brief is stale: it describes proposal "
            f"{header.proposal}, not {proposal_id}."
        )

    if header.revision != revision:
        raise ProposalBriefStaleError(
            f"The proposal brief is stale: it describes revision {header.revision}, not {revision}."
        )

    if header.digest != stored_digest:
        raise ProposalBriefStaleError(
            "The proposal brief is stale: its digest "
            f"{header.digest} does not match the recorded digest {stored_digest}."
        )
