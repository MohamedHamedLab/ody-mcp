from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from ..domain.proposals import (
    Approval,
    OpenQuestion,
    ProposalRevision,
    ProposalStatus,
)
from ..proposal_store import ProposalStore, proposal_digest
from ..store import ProjectStore
from .proposal_approval import get_existing_approval
from .proposal_workflow import ProposalIssue, ProposalValidation
from .queries import QueryError


class ProposalDraftResult(BaseModel):
    proposal_id: UUID
    revision: int
    status: ProposalStatus
    base_graph_revision: int
    digest: str
    created_at: datetime
    payload: ProposalRevision


class ProposalListEntry(BaseModel):
    proposal_id: UUID
    status: ProposalStatus
    current_revision: int
    created_at: datetime


class ProposalListPage(BaseModel):
    proposals: list[ProposalListEntry]
    total: int
    limit: int
    offset: int
    graph_revision: int


class ProposalDetail(BaseModel):
    proposal_id: UUID
    status: ProposalStatus
    current_revision: int
    requested_revision: int
    is_current: bool
    base_graph_revision: int
    digest: str
    revision: ProposalRevision
    approval: Approval | None = None


class ProposalValidationResult(BaseModel):
    proposal_id: UUID
    revision: int
    structurally_applicable: bool
    stale: bool
    engineering_integrity_ok: bool
    eligible_for_approval: bool
    blocking_questions: tuple[OpenQuestion, ...] = ()
    issues: tuple[ProposalIssue, ...] = ()


class ProposalHistoryEntry(BaseModel):
    revision: int
    is_current: bool
    digest: str
    created_at: datetime
    title: str
    summary: str


def validation_result(
    validation: ProposalValidation,
) -> ProposalValidationResult:
    return ProposalValidationResult(
        proposal_id=validation.proposal_id,
        revision=validation.revision,
        structurally_applicable=validation.structurally_applicable,
        stale=validation.stale,
        engineering_integrity_ok=validation.engineering_integrity_ok,
        eligible_for_approval=validation.eligible_for_approval,
        blocking_questions=validation.blocking_questions,
        issues=validation.issues,
    )


def draft_result(revision: ProposalRevision) -> ProposalDraftResult:
    return ProposalDraftResult(
        proposal_id=revision.proposal_id,
        revision=revision.revision,
        status=ProposalStatus.DRAFT,
        base_graph_revision=revision.base_graph_revision,
        digest=proposal_digest(revision),
        created_at=revision.created_at,
        payload=revision,
    )


def get_proposal_detail(
    project_store: ProjectStore,
    proposal_id: UUID,
    revision: int | None = None,
) -> ProposalDetail:
    proposals = ProposalStore(project_store)
    proposal = proposals.get_proposal(proposal_id)

    requested_revision = proposal.current_revision if revision is None else revision
    stored = proposals.get_revision(proposal_id, requested_revision)

    return ProposalDetail(
        proposal_id=proposal_id,
        status=proposal.status,
        current_revision=proposal.current_revision,
        requested_revision=requested_revision,
        is_current=requested_revision == proposal.current_revision,
        base_graph_revision=stored.base_graph_revision,
        digest=proposal_digest(stored),
        revision=stored,
        approval=get_existing_approval(project_store, proposal_id),
    )


def list_proposal_page(
    project_store: ProjectStore,
    status: ProposalStatus | None = None,
    *,
    limit: int = 20,
    offset: int = 0,
) -> ProposalListPage:
    if not 1 <= limit <= 100:
        raise QueryError("Limit must be between 1 and 100.")

    if offset < 0:
        raise QueryError("Offset must not be negative.")

    proposals = ProposalStore(project_store).list_proposals(status)

    page = proposals[offset : offset + limit]

    return ProposalListPage(
        proposals=[
            ProposalListEntry(
                proposal_id=proposal.id,
                status=proposal.status,
                current_revision=proposal.current_revision,
                created_at=proposal.created_at,
            )
            for proposal in page
        ],
        total=len(proposals),
        limit=limit,
        offset=offset,
        graph_revision=project_store.get_summary().graph_revision,
    )


def get_proposal_history_entries(
    project_store: ProjectStore,
    proposal_id: UUID,
) -> list[ProposalHistoryEntry]:
    proposals = ProposalStore(project_store)
    proposal = proposals.get_proposal(proposal_id)
    history = proposals.get_history(proposal_id)

    return [
        ProposalHistoryEntry(
            revision=revision.revision,
            is_current=revision.revision == proposal.current_revision,
            digest=proposal_digest(revision),
            created_at=revision.created_at,
            title=revision.title,
            summary=revision.summary,
        )
        for revision in history
    ]
