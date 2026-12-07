"""Render and verify a locked Markdown brief for one checkpoint plan.

A brief is a generated, human-readable rendering of the plan the owner is asked
to approve. It is not editable source: the front matter carries the digest of
the canonical plan JSON, and ``approve-checkpoint --file`` refuses a brief whose
digest no longer matches the stored plan. Approval therefore binds to the
recorded plan rather than to prose that could be edited afterwards.

The document format is fixed. The renderer validates its own output before
returning it, so a caller never receives a brief that breaks the shape: no
tables, no line over 100 characters, every required section in order, and a
body length between 30 and 90 lines. Violations raise ``BriefRenderError``.

Reading a brief needs no YAML dependency: the front matter is simple
``key: value`` lines between two ``---`` delimiters.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.checkpoints import ImplementationCheckpoint, plan_digest
from ..domain.implementation import (
    ImplementationContract,
    ImplementationScopeArgumentError,
)
from ..domain.knowledge import AcceptanceCriterion, Behavior
from ..implementation_store import load_contract
from ..store import ProjectStore
from .implementation_checkpoints import (
    _checkpoint_from_row,
    _require_schema,
    _select_checkpoint,
)

_MAX_LINE_LENGTH = 100
_MIN_BODY_LINES = 30
_MAX_BODY_LINES = 90
_CONCEPT_PREFIX = "## New in this checkpoint — "
_GENERATED_NOTE = (
    "note: Generated file. Editing it changes nothing. Approval binds to the plan digest."
)
_FRONT_KEYS = (
    "kind",
    "checkpoint",
    "contract",
    "contract_revision",
    "baseline",
    "plan_digest",
    "generated",
    "note",
)
_FIXED_SECTIONS = (
    "## What this does",
    "## How it behaves and how we prove it",
    "## How this becomes code",
    "## What we do not build",
    "## What you authorise",
    "## What could break",
    "## One decision needed",
)
_DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")
_OBJECTIVE_SPLIT = re.compile(r";|\.|\?|!| and |,")


class BriefRenderError(ImplementationScopeArgumentError):
    """A rendered brief would violate the locked document format."""


class CheckpointBriefError(ImplementationScopeArgumentError):
    """A brief file is missing, unreadable or has malformed front matter."""


class BriefStaleError(CheckpointBriefError):
    """A brief does not describe the checkpoint or plan it was checked against."""


class BriefHeader(BaseModel):
    """The machine-readable front matter of a rendered checkpoint brief."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    checkpoint: UUID
    contract: UUID
    contract_revision: int
    baseline: str
    plan_digest: str
    generated: str
    note: str


def _escape(value: str) -> str:
    """Escape a substituted value so it can never start a Markdown table."""
    return value.replace("|", "\\|")


def _value(value: str, field: str) -> str:
    """Refuse a substituted value containing any control character, then escape it.

    Model validation rejects control characters in our own structured content,
    but a stored value may predate that validation. The renderer is the last
    line of defence: it refuses the whole document rather than emitting a value
    that could fabricate a heading or table.
    """
    for character in value:
        code = ord(character)
        if code < 0x20 or 0x7F <= code <= 0x9F:
            raise BriefRenderError(
                f"The brief cannot render {field}: it contains a control character."
            )
    return _escape(value)


def _objective_fragments(objective: str) -> list[str]:
    fragments = [part.strip() for part in _OBJECTIVE_SPLIT.split(objective)]
    fragments = [part for part in fragments if part]

    if not fragments:
        fragments = [objective.strip()]

    if len(fragments) > 4:
        fragments = [*fragments[:3], "; ".join(fragments[3:])]

    return fragments


def _function_bullet(function, index: int) -> str:
    criterion = (
        _value(function.proves, f"plan.functions[{index}].proves")
        if function.proves
        else "no criterion"
    )
    name = _value(function.name, f"plan.functions[{index}].name")
    purpose = _value(function.purpose, f"plan.functions[{index}].purpose")
    return f"- **{name}:** {purpose} (proves {criterion})"


def _resolved_criteria(contract: ImplementationContract) -> dict[UUID, AcceptanceCriterion]:
    criteria: dict[UUID, AcceptanceCriterion] = {}
    for record in contract.scope.records:
        if isinstance(record, Behavior):
            for criterion in record.acceptance_criteria:
                criteria[criterion.id] = criterion
    return criteria


def _check_heading(check, index: int, criterion: AcceptanceCriterion | None) -> str:
    if check.name:
        return _value(check.name, f"plan.checks[{index}].name")
    title = getattr(criterion, "title", None)
    if title:
        return _value(title, "criterion.title")
    return f"Check {index}"


def _check_blocks(plan, contract: ImplementationContract) -> list[list[str]]:
    blocks: list[list[str]] = []
    criteria = _resolved_criteria(contract)

    for index, check in enumerate(plan.checks, start=1):
        criterion = criteria.get(UUID(check.criterion_id))
        proves = criterion.statement if criterion is not None else "<unresolved criterion>"
        blocks.append(
            [
                f"### {_check_heading(check, index, criterion)}",
                f"- **Given:** {_value(check.given, f'plan.checks[{index}].given')}",
                f"- **When:** {_value(check.when, f'plan.checks[{index}].when')}",
                f"- **Then:** {_value(check.then, f'plan.checks[{index}].then')}",
                f"- **Proves:** {_value(proves, 'criterion.statement')} "
                f"({_value(check.criterion_id, f'plan.checks[{index}].criterion_id')})",
                f"- **Runs as:** `{_value(check.command, f'plan.checks[{index}].command')}`",
            ]
        )
    return blocks


def _code_blocks(plan) -> list[list[str]]:
    blocks: list[list[str]] = [["## How this becomes code", _value(plan.approach, "plan.approach")]]
    planned_paths = {file.path for file in plan.files}

    for file_index, file in enumerate(plan.files, start=1):
        block = [f"### {_value(file.path, f'plan.files[{file_index}].path')}"]
        for function_index, function in enumerate(plan.functions, start=1):
            if function.file == file.path:
                block.append(_function_bullet(function, function_index))
        block.append(
            f"- **Why this file:** {_value(file.purpose, f'plan.files[{file_index}].purpose')}"
        )
        blocks.append(block)

    absent_seen: list[str] = []
    for function_index, function in enumerate(plan.functions, start=1):
        if function.file in planned_paths or function.file in absent_seen:
            continue
        absent_seen.append(function.file)
        block = [f"### {_value(function.file, f'plan.functions[{function_index}].file')}"]
        for item_index, item in enumerate(plan.functions, start=1):
            if item.file == function.file:
                block.append(_function_bullet(item, item_index))
        blocks.append(block)

    connect = ["### How the pieces connect"]
    if plan.functions:
        for index, function in enumerate(plan.functions, start=1):
            supports = (
                _value(function.proves, f"plan.functions[{index}].proves")
                if function.proves
                else "the checkpoint approach"
            )
            name = _value(function.name, f"plan.functions[{index}].name")
            file = _value(function.file, f"plan.functions[{index}].file")
            connect.append(f"- **{name}** in {file} supports {supports}.")
    else:
        connect.append("- **No new functions.**")
    blocks.append(connect)
    return blocks


def _concept_blocks(plan) -> list[list[str]]:
    blocks: list[list[str]] = []
    for index, concept in enumerate(plan.new_concepts, start=1):
        blocks.append(
            [
                f"{_CONCEPT_PREFIX}{_value(concept.name, f'plan.new_concepts[{index}].name')}",
                f"- **What it is:** {_value(concept.what, f'plan.new_concepts[{index}].what')}",
                f"- **Why we need it:** {_value(concept.why, f'plan.new_concepts[{index}].why')}",
                f"- **What it costs:** {_value(concept.cost, f'plan.new_concepts[{index}].cost')}",
                "- **Alternative rejected:** "
                + _value(
                    concept.alternative_rejected,
                    f"plan.new_concepts[{index}].alternative_rejected",
                ),
            ]
        )
    return blocks


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and set(stripped) <= set("-|: ")


def _validate_brief(document: str) -> None:
    front = re.match(r"\A---\n.*?\n---\n", document, re.DOTALL)
    if front is None:
        raise BriefRenderError("The brief must start with front matter delimited by '---'.")

    for character in document:
        code = ord(character)
        if (code < 0x20 and code != 0x0A) or 0x7F <= code <= 0x9F:
            raise BriefRenderError(
                "The brief contains a control character that cannot be rendered."
            )

    for number, line in enumerate(document.splitlines(), start=1):
        if len(line) > _MAX_LINE_LENGTH:
            raise BriefRenderError(
                f"The brief violates the {_MAX_LINE_LENGTH}-character line limit on line "
                f"{number}: {line!r}."
            )
        if line != line.rstrip():
            raise BriefRenderError(f"The brief has trailing whitespace on line {number}.")

    if not document.endswith("\n") or document.endswith("\n\n"):
        raise BriefRenderError("The brief must end with exactly one trailing newline.")

    body = document[front.end() :]
    lines = body.splitlines()

    if not (_MIN_BODY_LINES <= len(lines) <= _MAX_BODY_LINES):
        raise BriefRenderError(
            f"The brief body is {len(lines)} lines; the body must be {_MIN_BODY_LINES} to "
            f"{_MAX_BODY_LINES} lines."
        )

    plain_run = 0
    for number, line in enumerate(lines, start=1):
        if not line:
            plain_run = 0
            continue
        if line.startswith("|"):
            raise BriefRenderError(
                f"The brief has a table row beginning with '|' on body line {number}: {line!r}."
            )
        if _is_table_separator(line):
            raise BriefRenderError(
                f"The brief has a table separator on body line {number}: {line!r}."
            )
        if line.startswith("#") or line.startswith("- ") or re.match(r"\d+\. ", line):
            plain_run = 0
            continue
        plain_run += 1
        if plain_run > 2:
            raise BriefRenderError(
                f"The brief has more than two consecutive plain text lines on body line "
                f"{number}: {line!r}."
            )

    non_blank = [line for line in lines if line.strip()]
    if not non_blank or not non_blank[0].startswith("# Checkpoint "):
        raise BriefRenderError("The brief must open with a '# Checkpoint N — title' heading.")
    if len(non_blank) < 2 or not non_blank[1].startswith("**Generated file.**"):
        raise BriefRenderError(
            "The brief must follow the checkpoint heading with the generated-file line."
        )

    section_headings = [line for line in lines if line.startswith("## ")]
    fixed = [line for line in section_headings if not line.startswith(_CONCEPT_PREFIX)]
    if fixed != list(_FIXED_SECTIONS):
        raise BriefRenderError(
            "The brief sections are missing, duplicated or out of order; expected "
            f"{list(_FIXED_SECTIONS)}."
        )

    code_index = section_headings.index("## How this becomes code")
    not_build_index = section_headings.index("## What we do not build")
    for index, heading in enumerate(section_headings):
        if heading.startswith(_CONCEPT_PREFIX) and not (code_index < index < not_build_index):
            raise BriefRenderError(
                f"The brief has a concept section outside its allowed position: {heading!r}."
            )


def render_checkpoint_brief(
    *,
    checkpoint: ImplementationCheckpoint,
    contract: ImplementationContract,
    ordinal: int,
    generated: datetime,
) -> str:
    """Render one checkpoint plan as the locked Markdown brief."""
    plan = checkpoint.plan
    digest = plan_digest(plan)
    baseline = contract.scope.baseline_commit
    front = [
        "---",
        "kind: checkpoint-brief",
        f"checkpoint: {_value(str(checkpoint.id), 'checkpoint.id')}",
        f"contract: {_value(str(contract.id), 'contract.id')}",
        "contract_revision: "
        f"{_value(str(checkpoint.contract_revision), 'checkpoint.contract_revision')}",
        "baseline: "
        f"{_value(baseline, 'contract.scope.baseline_commit') if baseline else 'not-recorded'}",
        f"plan_digest: {_value(digest, 'plan_digest')}",
        f"generated: {_value(generated.isoformat(), 'generated')}",
        _value(_GENERATED_NOTE, "note"),
        "---",
    ]

    blocks: list[list[str]] = [
        [f"# Checkpoint {ordinal} — {_value(checkpoint.title, 'checkpoint.title')}"],
        [
            "**Generated file.** Editing it changes nothing. Approval binds to digest "
            f"{digest[:12]}…"
        ],
    ]

    fragments = _objective_fragments(checkpoint.objective)
    objective_bullets = [f"- {_value(fragment, 'checkpoint.objective')}" for fragment in fragments]
    if len(objective_bullets) < 2:
        objective_bullets.append("- Scope is limited to this checkpoint plan.")
    blocks.append(["## What this does", *objective_bullets])

    blocks.append(["## How it behaves and how we prove it"])
    blocks.extend(_check_blocks(plan, contract))

    blocks.extend(_code_blocks(plan))
    blocks.extend(_concept_blocks(plan))

    exclusion_bullets = [
        f"- {_value(item, f'plan.exclusions[{index}]')}"
        for index, item in enumerate(plan.exclusions, start=1)
    ] or ["- None recorded."]
    blocks.append(["## What we do not build", *exclusion_bullets])

    allowed = (
        ", ".join(
            _value(path, "contract.scope.allowed_paths") for path in contract.scope.allowed_paths
        )
        or "No paths were recorded."
    )
    prohibited = (
        ", ".join(
            _value(path, "contract.scope.prohibited_paths")
            for path in contract.scope.prohibited_paths
        )
        or "Anything outside the allowed paths."
    )
    blocks.append(
        [
            "## What you authorise",
            f"- **May change:** {allowed}",
            f"- **May not change:** {prohibited}",
            "- **Baseline:** "
            f"{_value(baseline, 'contract.scope.baseline_commit') if baseline else 'not recorded'}",
            "- **If scope is exceeded:** The work is outside the approved scope and must stop",
            "  for a new contract revision.",
        ]
    )

    risk_bullets = [
        f"- {_value(item, f'plan.risks[{index}]')}"
        for index, item in enumerate(plan.risks, start=1)
    ] or ["- None recorded."]
    blocks.append(["## What could break", *risk_bullets])

    decision_bullets = [
        f"- {_value(item, f'plan.decisions_needed[{index}]')}"
        for index, item in enumerate(plan.decisions_needed, start=1)
    ] or ["- None. I can proceed as described."]
    blocks.append(["## One decision needed", *decision_bullets])

    document = "\n\n".join("\n".join(block) for block in [front, *blocks]) + "\n"
    _validate_brief(document)
    return document


def render_checkpoint_brief_for(
    store: ProjectStore,
    checkpoint_id: UUID,
    *,
    generated: datetime | None = None,
) -> str:
    """Render a stored checkpoint without writing anything."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        row = _select_checkpoint(connection, checkpoint_id)
        _value(row["title"], "checkpoint.title")
        _value(row["objective"], "checkpoint.objective")
        checkpoint = _checkpoint_from_row(row)
        contract = load_contract(
            connection,
            checkpoint.contract_id,
            checkpoint.contract_revision,
        )
        ordinal = (
            connection.execute(
                """
                SELECT COUNT(*)
                FROM implementation_checkpoints
                WHERE contract_id = ? AND contract_revision = ?
                  AND (created_at < ? OR (created_at = ? AND id < ?))
                """,
                (
                    str(checkpoint.contract_id),
                    checkpoint.contract_revision,
                    row["created_at"],
                    row["created_at"],
                    str(checkpoint.id),
                ),
            ).fetchone()[0]
            + 1
        )
        return render_checkpoint_brief(
            checkpoint=checkpoint,
            contract=contract,
            ordinal=ordinal,
            generated=generated if generated is not None else datetime.now(UTC),
        )


def _front_matter_block(text: str) -> str:
    if not text.startswith("---\n"):
        raise CheckpointBriefError("The brief front matter must start with '---'.")

    rest = text[4:]
    marker = rest.find("\n---\n")
    if marker != -1:
        return rest[:marker]
    if rest.endswith("\n---"):
        return rest[: -len("\n---")]
    raise CheckpointBriefError("The brief front matter is not closed by a '---' line.")


def read_brief_header(path: Path) -> BriefHeader:
    """Read and validate a brief's front matter without a YAML dependency."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise CheckpointBriefError(f"The brief file could not be read: {path}") from error

    block = _front_matter_block(text)
    values: dict[str, str] = {}
    order: list[str] = []

    for line in block.split("\n"):
        if not line.strip():
            raise CheckpointBriefError("The brief front matter contains an empty line.")
        key, separator, value = line.partition(":")
        if not separator:
            raise CheckpointBriefError(
                f"The brief front matter line {line!r} is not a 'key: value' line."
            )
        key = key.strip()
        value = value.strip()
        if key in values:
            raise CheckpointBriefError(f"The brief front matter repeats the key {key!r}.")
        if key not in _FRONT_KEYS:
            raise CheckpointBriefError(f"The brief front matter has an unknown key {key!r}.")
        values[key] = value
        order.append(key)

    if tuple(order) != _FRONT_KEYS:
        raise CheckpointBriefError(
            "The brief front matter must contain exactly the keys "
            f"{list(_FRONT_KEYS)} in that order."
        )

    if values["kind"] != "checkpoint-brief":
        raise CheckpointBriefError(
            f"The brief front matter has kind {values['kind']!r}; expected 'checkpoint-brief'."
        )

    try:
        checkpoint = UUID(values["checkpoint"])
        contract = UUID(values["contract"])
    except (ValueError, AttributeError, TypeError):
        raise CheckpointBriefError(
            "The brief front matter must record a checkpoint and contract UUID."
        ) from None

    try:
        contract_revision = int(values["contract_revision"])
    except (ValueError, TypeError):
        raise CheckpointBriefError(
            "The brief front matter must record an integer contract revision."
        ) from None
    if contract_revision < 1:
        raise CheckpointBriefError("The brief front matter contract revision must be at least 1.")

    if not _DIGEST_PATTERN.fullmatch(values["plan_digest"]):
        raise CheckpointBriefError(
            "The brief front matter plan digest must be 64 lowercase hexadecimal characters."
        )

    for key in ("baseline", "generated", "note"):
        if not values[key]:
            raise CheckpointBriefError(f"The brief front matter {key!r} value is empty.")

    return BriefHeader(
        kind=values["kind"],
        checkpoint=checkpoint,
        contract=contract,
        contract_revision=contract_revision,
        baseline=values["baseline"],
        plan_digest=values["plan_digest"],
        generated=values["generated"],
        note=values["note"],
    )


def verify_brief_matches_checkpoint(
    path: Path,
    checkpoint_id: UUID,
    stored_plan_digest: str,
) -> None:
    """Refuse a brief that does not describe the exact stored plan digest."""
    header = read_brief_header(path)

    if header.checkpoint != checkpoint_id:
        raise BriefStaleError(
            f"The brief file describes checkpoint {header.checkpoint}, not {checkpoint_id}."
        )

    if header.plan_digest != stored_plan_digest:
        raise BriefStaleError(
            "The brief file is stale: its plan digest "
            f"{header.plan_digest} does not match the recorded plan digest "
            f"{stored_plan_digest}."
        )
