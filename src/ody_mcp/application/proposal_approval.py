from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from ..domain.knowledge import KnowledgeRecord, RecordKind
from ..domain.proposals import (
    AddRelationship,
    Approval,
    CreateRecord,
    OpenQuestion,
    ProposalProvenance,
    ProposalStatus,
    RetireRelationship,
    ReviseRecord,
)
from ..domain.relationships import RecordReference, RelationshipKind
from ..knowledge_store import KnowledgeStore, RecordNotFoundError
from ..proposal_store import (
    ProposalStore,
    get_approval,
    insert_approval,
    load_proposal,
    load_revision,
    proposal_digest,
)
from ..store import ProjectStore
from .proposal_workflow import (
    ProposalValidation,
    ProposalValidator,
    apply_change_operations,
    current_graph_revision,
)


class ProposalApprovalError(Exception):
    pass


class ProposalNotDraftError(ProposalApprovalError):
    pass


class ProposalRevisionStaleError(ProposalApprovalError):
    pass


class ProposalDigestMismatchError(ProposalApprovalError):
    pass


class ProposalGraphStaleError(ProposalApprovalError):
    pass


class ProposalBlockingQuestionsError(ProposalApprovalError):
    pass


class ProposalApprovalIntegrityError(ProposalApprovalError):
    pass


class PreviewRecordCreation(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    record_id: UUID
    kind: RecordKind
    title: str


class PreviewRecordRevision(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    record_id: UUID
    expected_revision: int
    proposed_revision: int
    current: KnowledgeRecord | None
    proposed: KnowledgeRecord
    problem: str | None = None


class PreviewRelationshipAddition(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    relationship_id: UUID
    source: RecordReference
    target: RecordReference
    kind: RelationshipKind


class PreviewRelationshipRetirement(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    relationship_id: UUID
    source: RecordReference | None = None
    target: RecordReference | None = None
    kind: RelationshipKind | None = None
    problem: str | None = None


class ProposalPreview(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    proposal_id: UUID
    revision: int
    status: ProposalStatus
    approval: Approval | None = None
    title: str
    summary: str
    rationale: str
    provenance: ProposalProvenance | None = None
    digest: str
    base_graph_revision: int
    current_graph_revision: int
    record_creations: tuple[PreviewRecordCreation, ...]
    record_revisions: tuple[PreviewRecordRevision, ...]
    relationship_additions: tuple[PreviewRelationshipAddition, ...]
    relationship_retirements: tuple[PreviewRelationshipRetirement, ...]
    blocking_questions: tuple[OpenQuestion, ...]
    non_blocking_questions: tuple[OpenQuestion, ...]
    validation: ProposalValidation

    @property
    def eligible_for_approval(self) -> bool:
        return self.validation.eligible_for_approval


class ApprovalOutcome(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    approval: Approval
    newly_applied: bool


def get_existing_approval(
    project_store: ProjectStore,
    proposal_id: UUID,
) -> Approval | None:
    with project_store.connect(require_schema=True) as connection:
        return get_approval(connection, proposal_id)


def preview_proposal(
    project_store: ProjectStore,
    proposal_id: UUID,
    revision: int,
) -> ProposalPreview:
    proposals = ProposalStore(project_store)

    proposal = proposals.get_proposal(proposal_id)
    stored = proposals.get_revision(proposal_id, revision)
    knowledge = KnowledgeStore(project_store)

    record_creations = tuple(
        PreviewRecordCreation(
            record_id=operation.record.id,
            kind=operation.record.kind,
            title=operation.record.title,
        )
        for operation in stored.operations
        if isinstance(operation, CreateRecord)
    )

    record_revisions: list[PreviewRecordRevision] = []

    for operation in stored.operations:
        if not isinstance(operation, ReviseRecord):
            continue

        try:
            current = knowledge.get_record(operation.record.id)

        except RecordNotFoundError:
            current = None
            problem = f"Record {operation.record.id} does not exist at any revision."

        else:
            problem = None

        record_revisions.append(
            PreviewRecordRevision(
                record_id=operation.record.id,
                expected_revision=operation.expected_revision,
                proposed_revision=operation.record.revision,
                current=current,
                proposed=operation.record,
                problem=problem,
            )
        )

    relationship_additions = tuple(
        PreviewRelationshipAddition(
            relationship_id=operation.relationship.id,
            source=operation.relationship.source,
            target=operation.relationship.target,
            kind=operation.relationship.kind,
        )
        for operation in stored.operations
        if isinstance(operation, AddRelationship)
    )

    relationship_retirements: list[PreviewRelationshipRetirement] = []

    with project_store.connect(require_schema=True) as connection:
        for operation in stored.operations:
            if not isinstance(operation, RetireRelationship):
                continue

            row = connection.execute(
                """
                SELECT
                    relationship.kind AS relationship_kind,
                    relationship.source_id AS source_id,
                    relationship.target_id AS target_id,
                    source.kind AS source_kind,
                    target.kind AS target_kind
                FROM engineering_relationships AS relationship
                JOIN engineering_records AS source
                    ON source.id = relationship.source_id
                JOIN engineering_records AS target
                    ON target.id = relationship.target_id
                WHERE relationship.id = ?
                """,
                (str(operation.relationship_id),),
            ).fetchone()

            if row is None:
                relationship_retirements.append(
                    PreviewRelationshipRetirement(
                        relationship_id=operation.relationship_id,
                        problem=(
                            f"Relationship {operation.relationship_id} does not exist."
                        ),
                    )
                )

                continue

            relationship_retirements.append(
                PreviewRelationshipRetirement(
                    relationship_id=operation.relationship_id,
                    source=RecordReference(
                        id=UUID(row["source_id"]),
                        kind=RecordKind(row["source_kind"]),
                    ),
                    target=RecordReference(
                        id=UUID(row["target_id"]),
                        kind=RecordKind(row["target_kind"]),
                    ),
                    kind=RelationshipKind(row["relationship_kind"]),
                )
            )

    validation = ProposalValidator(project_store).validate(
        proposal_id,
        revision,
    )

    return ProposalPreview(
        proposal_id=proposal_id,
        revision=revision,
        status=proposal.status,
        approval=get_existing_approval(project_store, proposal_id),
        title=stored.title,
        summary=stored.summary,
        rationale=stored.rationale,
        provenance=stored.provenance,
        digest=proposal_digest(stored),
        base_graph_revision=stored.base_graph_revision,
        current_graph_revision=project_store.get_summary().graph_revision,
        record_creations=record_creations,
        record_revisions=tuple(record_revisions),
        relationship_additions=relationship_additions,
        relationship_retirements=relationship_retirements,
        blocking_questions=tuple(
            question for question in stored.open_questions if question.blocking
        ),
        non_blocking_questions=tuple(
            question for question in stored.open_questions if not question.blocking
        ),
        validation=validation,
    )


def approve_proposal(
    project_store: ProjectStore,
    proposal_id: UUID,
    revision: int,
    *,
    approver: str,
    expected_digest: str,
) -> ApprovalOutcome:
    """
    Apply one exact, explicitly approved proposal revision atomically.

    The caller supplies the digest it previewed. Everything is re-read,
    re-verified and re-executed inside one ``BEGIN IMMEDIATE``
    transaction; a previously computed validation result is never used
    as proof of current applicability.
    """

    if not approver.strip():
        raise ProposalApprovalError("An approver is required.")

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        proposal = load_proposal(connection, proposal_id)

        if proposal.status is ProposalStatus.APPLIED:
            approval = get_approval(connection, proposal_id)

            if approval is None:
                raise ProposalApprovalIntegrityError(
                    f"Proposal {proposal_id} is applied without an approval record."
                )

            return ApprovalOutcome(
                approval=approval,
                newly_applied=False,
            )

        if proposal.status is not ProposalStatus.DRAFT:
            raise ProposalNotDraftError(
                f"Proposal {proposal_id} is {proposal.status.value}, not draft."
            )

        if revision != proposal.current_revision:
            raise ProposalRevisionStaleError(
                f"Requested revision {revision}, but current revision "
                f"is {proposal.current_revision}."
            )

        stored = load_revision(connection, proposal_id, revision)

        if proposal_digest(stored) != expected_digest:
            raise ProposalDigestMismatchError(
                "Proposal digest does not match the previewed digest."
            )

        graph_revision = current_graph_revision(connection)

        if stored.base_graph_revision != graph_revision:
            raise ProposalGraphStaleError(
                f"Proposal base graph revision "
                f"{stored.base_graph_revision}, but the graph is at "
                f"revision {graph_revision}."
            )

        blocking = tuple(
            question for question in stored.open_questions if question.blocking
        )

        if blocking:
            raise ProposalBlockingQuestionsError(
                f"{len(blocking)} blocking open question(s) remain."
            )

        applied_graph_revision = apply_change_operations(
            connection,
            stored.operations,
        )

        approval = Approval(
            id=uuid4(),
            proposal_id=proposal_id,
            proposal_revision=revision,
            proposal_digest=expected_digest,
            approved_by=approver,
            approved_at=datetime.now(UTC),
            base_graph_revision=graph_revision,
            applied_graph_revision=applied_graph_revision,
        )

        insert_approval(connection, approval)

        updated = connection.execute(
            """
            UPDATE change_proposals
            SET status = 'applied'
            WHERE id = ?
              AND status = 'draft'
              AND current_revision = ?
            """,
            (str(proposal_id), revision),
        )

        if updated.rowcount != 1:
            raise ProposalApprovalError("Proposal status changed concurrently.")

        return ApprovalOutcome(
            approval=approval,
            newly_applied=True,
        )
