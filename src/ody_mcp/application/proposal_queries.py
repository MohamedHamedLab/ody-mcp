from collections.abc import Callable
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from ..domain.proposals import (
    AddRelationship,
    Approval,
    ChangeOperation,
    CreateRecord,
    OpenQuestion,
    ProposalProvenance,
    ProposalReviewBrief,
    ProposalRevision,
    ProposalStatus,
    ReviseRecord,
)
from ..proposal_store import (
    get_approval,
    load_history,
    load_proposal,
    load_revision,
    optional_column,
    proposal_digest,
)
from ..store import ProjectStore
from .proposal_workflow import (
    ProposalIssue,
    ProposalValidation,
    current_graph_revision,
)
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
    withdrawn_at: datetime | None = None
    withdrawn_by: str | None = None
    withdrawn_reason: str | None = None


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
    graph_revision: int
    digest: str
    revision: ProposalRevision
    approval: Approval | None = None
    withdrawn_at: datetime | None = None
    withdrawn_by: str | None = None
    withdrawn_reason: str | None = None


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
    status: ProposalStatus
    withdrawn_at: datetime | None = None
    withdrawn_by: str | None = None
    withdrawn_reason: str | None = None


class RevisionChange[T](BaseModel):
    before: T
    after: T


class RevisionItems[T](BaseModel):
    added: list[T]
    removed: list[T]
    changed: list[RevisionChange[T]]
    shared_items_reordered: bool


ProposalMetadataChange = RevisionChange[str | int | ProposalProvenance | ProposalReviewBrief | None]


class ProposalComparison(BaseModel):
    proposal_id: UUID
    from_revision: int
    to_revision: int
    from_digest: str
    to_digest: str
    metadata: dict[
        Literal[
            "title", "summary", "rationale", "base_graph_revision", "provenance", "review_brief"
        ],
        ProposalMetadataChange,
    ]
    operations: RevisionItems[ChangeOperation]
    open_questions: RevisionItems[OpenQuestion]


def _compare_items[T, K](
    before: tuple[T, ...], after: tuple[T, ...], key: Callable[[T], K]
) -> RevisionItems[T]:
    previous = {key(item): item for item in before}
    current = {key(item): item for item in after}
    return RevisionItems[T](
        added=[item for identifier, item in current.items() if identifier not in previous],
        removed=[item for identifier, item in previous.items() if identifier not in current],
        changed=[
            RevisionChange[T](before=previous[identifier], after=item)
            for identifier, item in current.items()
            if identifier in previous and previous[identifier] != item
        ],
        shared_items_reordered=(
            [identifier for identifier in previous if identifier in current]
            != [identifier for identifier in current if identifier in previous]
        ),
    )


def _operation_target(operation: ChangeOperation) -> tuple[str, UUID]:
    if isinstance(operation, (CreateRecord, ReviseRecord)):
        return "record", operation.record.id
    if isinstance(operation, AddRelationship):
        return "relationship", operation.relationship.id
    return "relationship", operation.relationship_id


def compare_proposal_revisions(
    project_store: ProjectStore,
    proposal_id: UUID,
    from_revision: int,
    to_revision: int,
) -> ProposalComparison:
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        before = load_revision(connection, proposal_id, from_revision)
        after = load_revision(connection, proposal_id, to_revision)

    metadata = {}
    for field in (
        "title",
        "summary",
        "rationale",
        "base_graph_revision",
        "provenance",
        "review_brief",
    ):
        old_value = getattr(before, field)
        new_value = getattr(after, field)
        if old_value != new_value:
            metadata[field] = ProposalMetadataChange(before=old_value, after=new_value)

    return ProposalComparison(
        proposal_id=proposal_id,
        from_revision=from_revision,
        to_revision=to_revision,
        from_digest=proposal_digest(before),
        to_digest=proposal_digest(after),
        metadata=metadata,
        operations=_compare_items(before.operations, after.operations, _operation_target),
        open_questions=_compare_items(before.open_questions, after.open_questions, lambda q: q.id),
    )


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
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")

        proposal = load_proposal(connection, proposal_id)

        requested_revision = proposal.current_revision if revision is None else revision
        stored = load_revision(connection, proposal_id, requested_revision)
        approval = get_approval(connection, proposal_id)
        graph_revision = current_graph_revision(connection)

    return ProposalDetail(
        proposal_id=proposal_id,
        status=proposal.status,
        current_revision=proposal.current_revision,
        requested_revision=requested_revision,
        is_current=requested_revision == proposal.current_revision,
        base_graph_revision=stored.base_graph_revision,
        graph_revision=graph_revision,
        digest=proposal_digest(stored),
        revision=stored,
        approval=approval,
        withdrawn_at=proposal.withdrawn_at,
        withdrawn_by=proposal.withdrawn_by,
        withdrawn_reason=proposal.withdrawn_reason,
    )


def list_proposal_page(
    project_store: ProjectStore,
    status: ProposalStatus | None = None,
    *,
    limit: int = 20,
    offset: int = 0,
    exclude_withdrawn: bool = False,
    delivery_stories: bool = False,
) -> ProposalListPage:
    if not 1 <= limit <= 100:
        raise QueryError("Limit must be between 1 and 100.")

    if offset < 0:
        raise QueryError("Offset must not be negative.")

    story_marker = "IS NOT NULL" if delivery_stories else "IS NULL"
    filters = [
        "(SELECT json_type(payload, '$.delivery_story') FROM change_proposal_revisions "
        "WHERE proposal_id = change_proposals.id "
        f"AND revision = change_proposals.current_revision) {story_marker}"
    ]
    parameters: list[str] = []

    if status is not None:
        filters.append("status = ?")
        parameters.append(status.value)
    elif exclude_withdrawn:
        filters.append("status != ?")
        parameters.append(ProposalStatus.WITHDRAWN.value)
    condition = " WHERE " + " AND ".join(filters)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")

        total = connection.execute(
            f"SELECT COUNT(*) FROM change_proposals{condition}",
            parameters,
        ).fetchone()[0]

        rows = connection.execute(
            f"""
            SELECT *
            FROM change_proposals{condition}
            ORDER BY created_at, id
            LIMIT ? OFFSET ?
            """,
            [*parameters, limit, offset],
        ).fetchall()

        graph_revision = current_graph_revision(connection)

    return ProposalListPage(
        proposals=[
            ProposalListEntry(
                proposal_id=UUID(row["id"]),
                status=ProposalStatus(row["status"]),
                current_revision=row["current_revision"],
                created_at=row["created_at"],
                withdrawn_at=optional_column(row, "withdrawn_at"),
                withdrawn_by=optional_column(row, "withdrawn_by"),
                withdrawn_reason=optional_column(row, "withdrawn_reason"),
            )
            for row in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
        graph_revision=graph_revision,
    )


def get_proposal_history_entries(
    project_store: ProjectStore,
    proposal_id: UUID,
) -> list[ProposalHistoryEntry]:
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")

        proposal = load_proposal(connection, proposal_id)
        history = load_history(connection, proposal_id)

    return [
        ProposalHistoryEntry(
            revision=revision.revision,
            is_current=revision.revision == proposal.current_revision,
            digest=proposal_digest(revision),
            created_at=revision.created_at,
            title=revision.title,
            summary=revision.summary,
            status=proposal.status,
            withdrawn_at=proposal.withdrawn_at,
            withdrawn_by=proposal.withdrawn_by,
            withdrawn_reason=proposal.withdrawn_reason,
        )
        for revision in history
    ]
