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
_NOT_YET_IMPLEMENTED_CLOSE = "This document records no acceptance or approval."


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
        contract_id = _value(str(contract.contract_id), "contract.id")
        revision = _value(str(contract.revision), "contract.revision")
        revision_state = _value(str(contract.revision_state), "contract.revision_state")
        block.append(f"- Active contract: {contract_id} revision {revision} ({revision_state}).")
    else:
        block.append("- Active contract: none.")

    freshness = (
        _value(contract.freshness_state.value, "contract.freshness_state")
        if contract.freshness_state
        else "not applicable"
    )
    block.append(f"- Freshness: {freshness}.")

    checkpoint = handoff.checkpoint
    if checkpoint.exists and checkpoint.checkpoint_id is not None:
        checkpoint_id = _value(str(checkpoint.checkpoint_id), "checkpoint.id")
        status = _value(str(checkpoint.status), "checkpoint.status")
        block.append(f"- Active checkpoint: {checkpoint_id} ({status}).")
    else:
        block.append("- Active checkpoint: none.")

    candidate = handoff.candidate
    if candidate.exists and candidate.is_attached_to_checkpoint and candidate.commit:
        commit = _value(candidate.commit, "candidate.commit")
        block.append(f"- Attached candidate: {commit}.")
    else:
        block.append("- Attached candidate: none.")

    total = _value(str(handoff.approved_context.total_count), "approved_context.total_count")
    omitted = _value(str(handoff.approved_context.omitted_count), "approved_context.omitted_count")
    block.append(f"- Approved records: {total} (omitted {omitted}).")
    block.append(
        "- The contract records the exact authorized scope; freshness is derived, not stored."
    )
    if candidate.exists and not candidate.is_attached_to_checkpoint and candidate.commit:
        commit = _value(candidate.commit, "candidate.commit")
        block.append(f"- Unattached candidate: {commit}.")
        block.append(
            "- " + _value("It is not attached to the active checkpoint.", "candidate.attachment")
        )
    else:
        block.append(
            "- Verification and scope are derived from recorded evidence at the candidate commit."
        )

    review = handoff.review
    if review.required and review.available:
        block.append(
            f"- Reviews: {len(review.reviews)} recorded; {review.finding_count} finding(s), "
            f"{review.blocking_finding_count} blocking."
        )
    elif review.required:
        block.append("- Reviews: required, but no review is recorded.")
    else:
        block.append("- Reviews: not required; no candidate is attached.")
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
        state = _value(
            "available" if action.available else "unavailable",
            "next_action.available",
        )
        prefix = f"- {_value(action.action, 'next_action.action')}: {state} — "
        block.append(prefix + _fit(prefix, action.reason, "", "next_action.reason"))
    return block


def _not_implemented_block(handoff: EngineeringHandoff) -> list[str]:
    block = ["## Not yet implemented"]
    for statement, field in (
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
    schema = _value(str(handoff.project.schema_version), "project.schema_version")
    graph = _value(str(handoff.project.graph_revision), "project.graph_revision")
    ody_version = _value(handoff.project.ody_version, "project.ody_version")
    blocks = [
        [f"# {title} — status"],
        ["**Generated file.** Editing it changes nothing."],
        [
            f"generated: {_value(generated.isoformat(), 'generated')}",
            f"- Schema {schema}, graph revision {graph}, Ody {ody_version}.",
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
