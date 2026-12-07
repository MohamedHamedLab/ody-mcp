"""Render the engineering handoff as a generated project status document.

The status document is a readable projection of ``get_engineering_handoff``: it
adds no facts of its own and writes nothing. It says where the work stands, what
is blocking, what the owner or implementer can do next, and which capabilities
this release does not implement. It never claims acceptance, approval, review
findings or drift detection.
"""

from datetime import UTC, datetime

from ..store import ProjectStore
from .engineering_handoff import EngineeringHandoff, get_engineering_handoff
from .generated_markdown import (
    MAX_LINE_LENGTH,
    GeneratedMarkdownError,
    single_line_value,
    validate_generated_markdown,
)

_DRIFT_ABSENCE = (
    "Drift detection: not implemented; Ody does not detect drift between recorded "
    "knowledge and the repository."
)
_NOT_YET_IMPLEMENTED_CLOSE = "This document records no acceptance, review finding or approval."


class ProjectStatusError(GeneratedMarkdownError):
    """A project status document cannot be rendered honestly."""


def _value(value: str, field: str) -> str:
    return single_line_value(value, field, error_type=ProjectStatusError)


def _fit(prefix: str, value: str, suffix: str, field: str) -> str:
    escaped = _value(value, field)
    room = MAX_LINE_LENGTH - len(prefix) - len(suffix)

    if len(escaped) <= room:
        return escaped
    if room <= 1:
        return "…"
    return escaped[: room - 1].rstrip() + "…"


def _where_block(handoff: EngineeringHandoff) -> list[str]:
    block = ["## Where the work stands"]
    contract = handoff.contract

    if contract.exists and contract.contract_id is not None:
        block.append(
            f"- Active contract: {contract.contract_id} revision {contract.revision} "
            f"({contract.revision_state})."
        )
    else:
        block.append("- Active contract: none.")

    freshness = contract.freshness_state.value if contract.freshness_state else "not applicable"
    block.append(f"- Freshness: {freshness}.")

    checkpoint = handoff.checkpoint
    if checkpoint.exists and checkpoint.checkpoint_id is not None:
        block.append(f"- Active checkpoint: {checkpoint.checkpoint_id} ({checkpoint.status}).")
    else:
        block.append("- Active checkpoint: none.")

    candidate = handoff.candidate
    if candidate.exists and candidate.is_attached_to_checkpoint and candidate.commit:
        block.append(f"- Attached candidate: {candidate.commit}.")
    else:
        block.append("- Attached candidate: none.")

    block.append(
        f"- Approved records: {handoff.approved_context.total_count} "
        f"(omitted {handoff.approved_context.omitted_count})."
    )
    block.append(
        "- The contract records the exact authorized scope; freshness is derived, not stored."
    )
    if candidate.exists and not candidate.is_attached_to_checkpoint and candidate.commit:
        block.append(
            f"- A candidate commit {candidate.commit} is recorded but is not attached to "
            "the active checkpoint."
        )
    else:
        block.append(
            "- Verification and scope are derived from recorded evidence at the candidate commit."
        )
    return block


def _blockers_block(handoff: EngineeringHandoff) -> list[str]:
    block = ["## What is blocking"]

    if not handoff.blockers.blockers:
        block.append("- Nothing is blocking recorded work.")
        return block

    for blocker in handoff.blockers.blockers:
        source = _value(blocker.source, "blocker.source")
        code = _value(blocker.code, "blocker.code")
        prefix = f"- {source}/{code}: "
        block.append(prefix + _fit(prefix, blocker.message, "", "blocker.message"))
    block.append(
        "- Full blocker text is in the handoff JSON; long messages here may be shortened "
        "with an ellipsis."
    )
    return block


def _next_block(handoff: EngineeringHandoff) -> list[str]:
    block = ["## What you can do next"]

    if not handoff.next_actions:
        block.append("- No next action is recorded.")
        return block

    for action in handoff.next_actions:
        state = "available" if action.available else "unavailable"
        prefix = f"- {_value(action.action, 'next_action.action')}: {state} — "
        block.append(prefix + _fit(prefix, action.reason, "", "next_action.reason"))
    return block


def _not_implemented_block(handoff: EngineeringHandoff) -> list[str]:
    block = ["## Not yet implemented"]
    for statement, field in (
        (handoff.review.statement, "handoff.review.statement"),
        (handoff.acceptance.statement, "handoff.acceptance.statement"),
        (_DRIFT_ABSENCE, "drift_absence"),
        (_NOT_YET_IMPLEMENTED_CLOSE, "not_yet_implemented_close"),
    ):
        prefix = "- "
        block.append(prefix + _fit(prefix, statement, "", field))
    return block


def render_project_status(handoff: EngineeringHandoff, *, generated: datetime) -> str:
    """Render one project status document from an existing handoff."""
    title = _fit("# ", handoff.project.name, " — status", "project.name")
    blocks = [
        [f"# {title} — status"],
        ["**Generated file.** Editing it changes nothing."],
        [
            f"generated: {_value(generated.isoformat(), 'generated')}",
            f"- Schema {handoff.project.schema_version}, graph revision "
            f"{handoff.project.graph_revision}, Ody "
            f"{_value(handoff.project.ody_version, 'project.ody_version')}.",
            "- This document is derived from recorded state; it is not source.",
        ],
        _where_block(handoff),
        _blockers_block(handoff),
        _next_block(handoff),
        _not_implemented_block(handoff),
    ]

    document = "\n\n".join("\n".join(block) for block in blocks) + "\n"
    validate_generated_markdown(
        document,
        error_type=ProjectStatusError,
        require_front_matter=False,
    )
    return document


def render_project_status_for(
    store: ProjectStore,
    *,
    generated: datetime | None = None,
) -> str:
    """Render a stored project status document without writing anything."""
    handoff = get_engineering_handoff(store)
    return render_project_status(
        handoff,
        generated=generated if generated is not None else datetime.now(UTC),
    )
