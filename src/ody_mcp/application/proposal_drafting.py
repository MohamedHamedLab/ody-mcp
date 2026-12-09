import sqlite3
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..domain.delivery import DeliveryStoryPlan
from ..domain.implementation import ImplementationScopeArgumentError
from ..domain.proposals import (
    ChangeOperation,
    OpenQuestion,
    ProposalProvenance,
    ProposalReviewBrief,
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
from ..request_receipt_store import (
    RequestConflictError,
    RequestReceipt,
    get_receipt,
    insert_receipt,
    request_digest,
    require_request_receipts_schema,
)
from ..store import ProjectStore
from .proposal_queries import ProposalDraftResult, draft_result
from .proposal_workflow import current_graph_revision


class ProposalDraftingError(Exception):
    pass


class StaleGraphRevisionError(ProposalDraftingError):
    pass


class DraftChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["draft_change"] = "draft_change"
    title: str
    summary: str
    rationale: str
    expected_graph_revision: int
    operations: tuple[ChangeOperation, ...] = Field(min_length=1)
    open_questions: tuple[OpenQuestion, ...] = ()
    provenance: ProposalProvenance | None = None
    review_brief: ProposalReviewBrief | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    delivery_story: DeliveryStoryPlan | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ReviseProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["revise_proposal"] = "revise_proposal"
    proposal_id: UUID
    expected_proposal_revision: int
    expected_graph_revision: int
    title: str
    summary: str
    rationale: str
    operations: tuple[ChangeOperation, ...] = Field(min_length=1)
    open_questions: tuple[OpenQuestion, ...] = ()
    provenance: ProposalProvenance | None = None
    review_brief: ProposalReviewBrief | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    delivery_story: DeliveryStoryPlan | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


def _replayed_revision(receipt: RequestReceipt, digest: str) -> ProposalRevision:
    if receipt.request_digest != digest:
        raise RequestConflictError(
            f"Request {receipt.request_id} was already used with a different payload."
        )

    return ProposalDraftResult.model_validate_json(receipt.result_payload).payload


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
    review_brief: ProposalReviewBrief | None = None,
    delivery_story: DeliveryStoryPlan | None = None,
    request_id: UUID | None = None,
) -> ProposalRevision:
    """
    Create revision 1 of a draft proposal without touching the graph.

    Blocking open questions and structurally inapplicable operations are
    accepted: drafting is proposal preparation, not applicability
    validation or approval.

    Reusing a request id replays the original proposal instead of writing
    a second one; reusing it with different content raises a conflict.
    """

    request = None
    digest = None
    if request_id is not None:
        request = DraftChangeRequest(
            title=title,
            summary=summary,
            rationale=rationale,
            expected_graph_revision=expected_graph_revision,
            operations=tuple(operations),
            open_questions=tuple(open_questions),
            provenance=provenance,
            review_brief=review_brief,
            delivery_story=delivery_story,
        )
        digest = request_digest(request)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        if request_id is not None:
            require_request_receipts_schema(connection)
            receipt = get_receipt(connection, request_id)
            if receipt is not None:
                return _replayed_revision(receipt, digest)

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
            review_brief=review_brief,
            delivery_story=delivery_story,
        )

        insert_proposal(connection, revision)
        insert_proposal_revision(connection, revision)

        if request_id is not None:
            insert_receipt(
                connection,
                RequestReceipt(
                    request_id=request_id,
                    operation=request.operation,
                    request_digest=digest,
                    result_payload=draft_result(revision).model_dump_json(),
                    created_at=datetime.now(UTC),
                ),
            )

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
    review_brief: ProposalReviewBrief | None = None,
    delivery_story: DeliveryStoryPlan | None = None,
    request_id: UUID | None = None,
) -> ProposalRevision:
    """
    Append a new draft revision only when the caller names the current
    revision and graph revision it reviewed.

    Existing revisions are immutable; only draft proposals may be
    revised. No applicability validation runs here.

    Reusing a request id replays the original appended revision before
    checking the now-advanced revision, so a retried request is safe.
    """

    request = None
    digest = None
    if request_id is not None:
        request = ReviseProposalRequest(
            proposal_id=proposal_id,
            expected_proposal_revision=expected_proposal_revision,
            expected_graph_revision=expected_graph_revision,
            title=title,
            summary=summary,
            rationale=rationale,
            operations=tuple(operations),
            open_questions=tuple(open_questions),
            provenance=provenance,
            review_brief=review_brief,
            delivery_story=delivery_story,
        )
        digest = request_digest(request)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        if request_id is not None:
            require_request_receipts_schema(connection)
            receipt = get_receipt(connection, request_id)
            if receipt is not None:
                return _replayed_revision(receipt, digest)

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

        prior = load_revision(connection, proposal_id, expected_proposal_revision)
        if (prior.delivery_story is None) != (delivery_story is None):
            raise ImplementationScopeArgumentError(
                "Revise delivery stories through save_delivery_story and proposals through "
                "revise_proposal."
            )
        if provenance is None:
            provenance = prior.provenance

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
            review_brief=review_brief,
            delivery_story=delivery_story,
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
            raise ProposalRevisionConflictError("Proposal revision changed concurrently.")

        if request_id is not None:
            insert_receipt(
                connection,
                RequestReceipt(
                    request_id=request_id,
                    operation=request.operation,
                    request_digest=digest,
                    result_payload=draft_result(revision).model_dump_json(),
                    created_at=datetime.now(UTC),
                ),
            )

        return revision
