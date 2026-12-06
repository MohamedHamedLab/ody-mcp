import sqlite3
from datetime import UTC, datetime
from uuid import UUID, uuid4

from ..domain.proposals import (
    ChangeOperation,
    OpenQuestion,
    ProposalProvenance,
    ProposalRevision,
    ProposalStatus,
)
from ..proposal_store import (
    ProposalNotFoundError,
    ProposalRevisionConflictError,
    ProposalStateError,
    insert_proposal,
    insert_proposal_revision,
    load_revision,
    update_proposal_current_revision,
)
from ..store import ProjectStore
from .proposal_workflow import current_graph_revision


class ProposalDraftingError(Exception):
    pass


class StaleGraphRevisionError(ProposalDraftingError):
    pass


def draft_proposal(
    project_store: ProjectStore,
    *,
    title: str,
    summary: str,
    rationale: str,
    operations: tuple[ChangeOperation, ...],
    open_questions: tuple[OpenQuestion, ...] = (),
    expected_graph_revision: int,
    provenance: ProposalProvenance | None = None,
) -> ProposalRevision:
    """
    Create revision 1 of a draft proposal without touching the graph.

    Blocking open questions and structurally inapplicable operations are
    accepted: drafting is proposal preparation, not applicability
    validation or approval.
    """

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        graph_revision = current_graph_revision(connection)

        if graph_revision != expected_graph_revision:
            raise StaleGraphRevisionError(
                f"Expected graph revision {expected_graph_revision}, "
                f"but the graph is at revision {graph_revision}."
            )

        revision = ProposalRevision(
            proposal_id=uuid4(),
            revision=1,
            base_graph_revision=graph_revision,
            title=title,
            summary=summary,
            rationale=rationale,
            operations=tuple(operations),
            open_questions=tuple(open_questions),
            created_at=datetime.now(UTC),
            provenance=provenance,
        )

        insert_proposal(connection, revision)
        insert_proposal_revision(connection, revision)

        return revision


def revise_proposal(
    project_store: ProjectStore,
    proposal_id: UUID,
    *,
    expected_proposal_revision: int,
    expected_graph_revision: int,
    title: str,
    summary: str,
    rationale: str,
    operations: tuple[ChangeOperation, ...],
    open_questions: tuple[OpenQuestion, ...] = (),
    provenance: ProposalProvenance | None = None,
) -> ProposalRevision:
    """
    Append a new draft revision only when the caller names the current
    revision and graph revision it reviewed.

    Existing revisions are immutable; only draft proposals may be
    revised. No applicability validation runs here.
    """

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        graph_revision = current_graph_revision(connection)

        if graph_revision != expected_graph_revision:
            raise StaleGraphRevisionError(
                f"Expected graph revision {expected_graph_revision}, "
                f"but the graph is at revision {graph_revision}."
            )

        proposal = connection.execute(
            """
            SELECT status, current_revision
            FROM change_proposals
            WHERE id = ?
            """,
            (str(proposal_id),),
        ).fetchone()

        if proposal is None:
            raise ProposalNotFoundError(f"Change proposal not found: {proposal_id}")

        if proposal["status"] != ProposalStatus.DRAFT.value:
            raise ProposalStateError(f"Proposal {proposal_id} is not a draft.")

        if proposal["current_revision"] != expected_proposal_revision:
            raise ProposalRevisionConflictError(
                f"Expected proposal revision {expected_proposal_revision}, "
                f"but current revision is {proposal['current_revision']}."
            )

        if provenance is None:
            provenance = load_revision(
                connection, proposal_id, expected_proposal_revision
            ).provenance

        revision = ProposalRevision(
            proposal_id=proposal_id,
            revision=expected_proposal_revision + 1,
            base_graph_revision=graph_revision,
            title=title,
            summary=summary,
            rationale=rationale,
            operations=tuple(operations),
            open_questions=tuple(open_questions),
            created_at=datetime.now(UTC),
            provenance=provenance,
        )

        try:
            insert_proposal_revision(connection, revision)

        except sqlite3.IntegrityError as error:
            raise ProposalRevisionConflictError(
                f"Proposal revision {revision.revision} already exists."
            ) from error

        updated = update_proposal_current_revision(
            connection,
            proposal_id,
            expected_revision=expected_proposal_revision,
            new_revision=revision.revision,
        )

        if updated != 1:
            raise ProposalRevisionConflictError(
                "Proposal revision changed concurrently."
            )

        return revision
