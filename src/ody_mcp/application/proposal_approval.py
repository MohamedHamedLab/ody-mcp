import json
import sqlite3
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..domain.knowledge import Behavior, KnowledgeRecord, RecordKind, classify_criterion_changes
from ..domain.proposals import (
    AddRelationship,
    Approval,
    CreateRecord,
    OpenQuestion,
    ProposalProvenance,
    ProposalReviewBrief,
    ProposalStatus,
    RetireRelationship,
    ReviseRecord,
)
from ..domain.relationships import RecordReference, RelationshipKind
from ..knowledge_store import RecordNotFoundError, load_record
from ..models import ProjectIdentity
from ..proposal_store import (
    get_approval,
    insert_approval,
    load_proposal,
    load_revision,
    proposal_digest,
)
from ..store import ProjectMismatchError, ProjectStore
from .proposal_workflow import (
    ProposalValidation,
    ProposalValidator,
    apply_change_operations,
    current_graph_revision,
    evaluate_staleness,
)


class ProposalApprovalError(Exception):
    pass


class ProposalNotDraftError(ProposalApprovalError):
    pass


class ProposalRevisionStaleError(ProposalApprovalError):
    pass


class ProposalNotCurrentError(ProposalRevisionStaleError):
    pass


class ProposalDigestMismatchError(ProposalApprovalError):
    pass


class ProposalGraphStaleError(ProposalApprovalError):
    pass


class ProposalBlockingQuestionsError(ProposalApprovalError):
    pass


class ProposalApprovalIntegrityError(ProposalApprovalError):
    pass


class ProposalApprovalMismatchError(ProposalApprovalError):
    pass


class PreviewFieldChange(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    field: str
    before: str | None = None
    after: str | None = None


class PreviewCriterionChange(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    criterion_id: UUID
    before: str | None = None
    after: str | None = None


class PreviewCriterionChanges(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    added: tuple[PreviewCriterionChange, ...] = ()
    removed: tuple[PreviewCriterionChange, ...] = ()
    changed: tuple[PreviewCriterionChange, ...] = ()


class PreviewRecordCreation(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    record: KnowledgeRecord

    @property
    def record_id(self) -> UUID:
        return self.record.id

    @property
    def kind(self) -> RecordKind:
        return self.record.kind

    @property
    def title(self) -> str:
        return self.record.title


class PreviewRecordRevision(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    record_id: UUID
    expected_revision: int
    proposed_revision: int
    current: KnowledgeRecord | None
    latest_revision: int | None = None
    proposed: KnowledgeRecord
    field_changes: tuple[PreviewFieldChange, ...] = ()
    criterion_changes: PreviewCriterionChanges = Field(default_factory=PreviewCriterionChanges)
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
    source_title: str | None = None
    target_title: str | None = None
    problem: str | None = None


class PreviewRelationshipRetirement(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    relationship_id: UUID
    source: RecordReference | None = None
    target: RecordReference | None = None
    kind: RelationshipKind | None = None
    source_title: str | None = None
    target_title: str | None = None
    problem: str | None = None


class ProposalPreview(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    project: ProjectIdentity
    proposal_id: UUID
    revision: int
    status: ProposalStatus
    approval: Approval | None = None
    title: str
    summary: str
    rationale: str
    provenance: ProposalProvenance | None = None
    review_brief: ProposalReviewBrief | None = None
    digest: str
    base_graph_revision: int
    current_graph_revision: int
    withdrawn_at: datetime | None = None
    withdrawn_by: str | None = None
    withdrawn_reason: str | None = None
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


_STRUCTURAL_FIELDS = frozenset(
    {
        "id",
        "kind",
        "revision",
        "acceptance_criteria",
    }
)


def _change_value(value) -> str | None:
    if value is None or isinstance(value, str):
        return value

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _field_changes(
    current: KnowledgeRecord,
    proposed: KnowledgeRecord,
) -> tuple[PreviewFieldChange, ...]:
    before = current.model_dump(mode="json")
    after = proposed.model_dump(mode="json")

    fields = [name for name in after if name not in _STRUCTURAL_FIELDS]
    fields.extend(name for name in before if name not in _STRUCTURAL_FIELDS and name not in after)

    changes = []

    for name in fields:
        previous = before.get(name)
        updated = after.get(name)

        if previous != updated:
            changes.append(
                PreviewFieldChange(
                    field=name,
                    before=_change_value(previous),
                    after=_change_value(updated),
                )
            )

    return tuple(changes)


def _criterion_changes(
    current: KnowledgeRecord | None,
    proposed: KnowledgeRecord,
) -> PreviewCriterionChanges:
    if not isinstance(proposed, Behavior):
        return PreviewCriterionChanges()

    classified = classify_criterion_changes(
        current if isinstance(current, Behavior) else None,
        proposed,
    )

    def preview(changes) -> tuple[PreviewCriterionChange, ...]:
        return tuple(
            PreviewCriterionChange(
                criterion_id=change.criterion_id,
                before=change.before,
                after=change.after,
            )
            for change in changes
        )

    return PreviewCriterionChanges(
        added=preview(classified.added),
        removed=preview(classified.removed),
        changed=preview(classified.meaning_changed),
    )


def _resolve_record(
    connection: sqlite3.Connection,
    record_id: UUID,
    local: dict[UUID, KnowledgeRecord],
) -> KnowledgeRecord | None:
    if record_id in local:
        return local[record_id]

    try:
        return load_record(connection, record_id)

    except RecordNotFoundError:
        return None


def _load_project(connection: sqlite3.Connection) -> ProjectIdentity:
    row = connection.execute(
        """
        SELECT id, name, repository_root, created_at
        FROM project
        WHERE singleton = 1
        """
    ).fetchone()

    if row is None:
        raise ProposalApprovalError("Project identity does not exist.")

    return ProjectIdentity(
        id=row["id"],
        name=row["name"],
        repository_root=row["repository_root"],
        created_at=row["created_at"],
    )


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
    """
    Build a complete, read-only authorization document for one revision.

    The preview, including the rollback-only validation simulation, is read
    inside one ``BEGIN IMMEDIATE`` snapshot that is always rolled back before
    returning. No transaction or write lock survives while the operator is
    prompted.
    """

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        try:
            return _build_preview(
                project_store,
                connection,
                proposal_id,
                revision,
            )

        finally:
            connection.rollback()


def _build_preview(
    project_store: ProjectStore,
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
) -> ProposalPreview:
    project = _load_project(connection)
    proposal = load_proposal(connection, proposal_id)
    approval = get_approval(connection, proposal_id)

    if (
        proposal.status is ProposalStatus.APPLIED
        and approval is not None
        and revision != approval.proposal_revision
    ):
        raise ProposalApprovalMismatchError(
            f"Proposal {proposal_id} is applied at revision "
            f"{approval.proposal_revision}, not the requested revision "
            f"{revision}."
        )

    stored = load_revision(connection, proposal_id, revision)
    current_revision = current_graph_revision(connection)

    local: dict[UUID, KnowledgeRecord] = {
        operation.record.id: operation.record
        for operation in stored.operations
        if isinstance(operation, (CreateRecord, ReviseRecord))
    }

    record_creations = tuple(
        PreviewRecordCreation(record=operation.record)
        for operation in stored.operations
        if isinstance(operation, CreateRecord)
    )

    record_revisions: list[PreviewRecordRevision] = []

    for operation in stored.operations:
        if not isinstance(operation, ReviseRecord):
            continue

        problem: str | None = None

        try:
            current = load_record(
                connection,
                operation.record.id,
                operation.expected_revision,
            )

        except RecordNotFoundError:
            current = None
            problem = (
                f"Record {operation.record.id} does not exist at revision "
                f"{operation.expected_revision}."
            )

        try:
            latest_revision = load_record(
                connection,
                operation.record.id,
            ).revision

        except RecordNotFoundError:
            latest_revision = None

        record_revisions.append(
            PreviewRecordRevision(
                record_id=operation.record.id,
                expected_revision=operation.expected_revision,
                proposed_revision=operation.record.revision,
                current=current,
                latest_revision=latest_revision,
                proposed=operation.record,
                field_changes=(
                    _field_changes(current, operation.record) if current is not None else ()
                ),
                criterion_changes=_criterion_changes(
                    current,
                    operation.record,
                ),
                problem=problem,
            )
        )

    relationship_additions: list[PreviewRelationshipAddition] = []

    for operation in stored.operations:
        if not isinstance(operation, AddRelationship):
            continue

        source = _resolve_record(
            connection,
            operation.relationship.source.id,
            local,
        )
        target = _resolve_record(
            connection,
            operation.relationship.target.id,
            local,
        )

        problems = []

        if source is None:
            problems.append(f"Source record {operation.relationship.source.id} does not exist.")
        if target is None:
            problems.append(f"Target record {operation.relationship.target.id} does not exist.")

        relationship_additions.append(
            PreviewRelationshipAddition(
                relationship_id=operation.relationship.id,
                source=operation.relationship.source,
                target=operation.relationship.target,
                kind=operation.relationship.kind,
                source_title=source.title if source is not None else None,
                target_title=target.title if target is not None else None,
                problem="; ".join(problems) or None,
            )
        )

    relationship_retirements: list[PreviewRelationshipRetirement] = []

    for operation in stored.operations:
        if not isinstance(operation, RetireRelationship):
            continue

        row = connection.execute(
            """
            SELECT kind, source_id, target_id
            FROM engineering_relationships
            WHERE id = ?
            """,
            (str(operation.relationship_id),),
        ).fetchone()

        if row is None:
            relationship_retirements.append(
                PreviewRelationshipRetirement(
                    relationship_id=operation.relationship_id,
                    problem=(f"Relationship {operation.relationship_id} does not exist."),
                )
            )

            continue

        source_id = UUID(row["source_id"])
        target_id = UUID(row["target_id"])
        source = _resolve_record(connection, source_id, local)
        target = _resolve_record(connection, target_id, local)

        problems = []

        if source is None:
            problems.append(f"Source record {source_id} does not exist.")
        if target is None:
            problems.append(f"Target record {target_id} does not exist.")

        relationship_retirements.append(
            PreviewRelationshipRetirement(
                relationship_id=operation.relationship_id,
                source=(
                    RecordReference(id=source.id, kind=source.kind) if source is not None else None
                ),
                target=(
                    RecordReference(id=target.id, kind=target.kind) if target is not None else None
                ),
                kind=RelationshipKind(row["kind"]),
                source_title=source.title if source is not None else None,
                target_title=target.title if target is not None else None,
                problem="; ".join(problems) or None,
            )
        )

    # All reads must complete before the validation simulation mutates the
    # transaction, so the preview reflects the same snapshot the validator saw.
    validation = ProposalValidator(project_store).validate_in_connection(
        connection,
        proposal_id,
        revision,
    )

    return ProposalPreview(
        project=project,
        proposal_id=proposal_id,
        revision=revision,
        status=proposal.status,
        approval=approval,
        title=stored.title,
        summary=stored.summary,
        rationale=stored.rationale,
        provenance=stored.provenance,
        review_brief=stored.review_brief,
        digest=proposal_digest(stored),
        base_graph_revision=stored.base_graph_revision,
        current_graph_revision=current_revision,
        withdrawn_at=proposal.withdrawn_at,
        withdrawn_by=proposal.withdrawn_by,
        withdrawn_reason=proposal.withdrawn_reason,
        record_creations=record_creations,
        record_revisions=tuple(record_revisions),
        relationship_additions=tuple(relationship_additions),
        relationship_retirements=tuple(relationship_retirements),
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
    expected_project: ProjectIdentity | None = None,
) -> ApprovalOutcome:
    """
    Apply one exact, explicitly approved proposal revision atomically.

    The caller supplies the project identity and digest it previewed.
    Everything is re-read, re-verified and re-executed inside one
    ``BEGIN IMMEDIATE`` transaction; a previously computed validation result
    is never used as proof of current applicability.
    """

    if not approver.strip():
        raise ProposalApprovalError("An approver is required.")

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")

        return approve_proposal_in_connection(
            connection,
            proposal_id,
            revision,
            approver=approver,
            expected_digest=expected_digest,
            expected_project=expected_project,
        )


def approve_proposal_in_connection(
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
    *,
    approver: str,
    expected_digest: str,
    expected_project: ProjectIdentity | None = None,
    for_delivery_story: bool = False,
) -> ApprovalOutcome:
    """Apply an exact revision in the caller's write transaction."""
    if not approver.strip():
        raise ProposalApprovalError("An approver is required.")

    project = _load_project(connection)

    if expected_project is not None and (
        project.id != expected_project.id
        or project.repository_root != expected_project.repository_root
    ):
        raise ProjectMismatchError("Database belongs to a different project.")

    proposal = load_proposal(connection, proposal_id)
    current = load_revision(connection, proposal_id, proposal.current_revision)
    if (current.delivery_story is not None) != for_delivery_story:
        raise ProposalApprovalError("Delivery stories must use the owner’s approve-story command.")

    if proposal.status is ProposalStatus.APPLIED:
        approval = get_approval(connection, proposal_id)

        if approval is None:
            raise ProposalApprovalIntegrityError(
                f"Proposal {proposal_id} is applied without an approval record."
            )

        if approval.proposal_revision != revision:
            raise ProposalApprovalMismatchError(
                f"Proposal {proposal_id} is applied at revision "
                f"{approval.proposal_revision}, not the requested revision "
                f"{revision}."
            )

        if approval.proposal_digest != expected_digest:
            raise ProposalDigestMismatchError("Proposal digest does not match the approved digest.")

        return ApprovalOutcome(
            approval=approval,
            newly_applied=False,
        )

    if proposal.status is not ProposalStatus.DRAFT:
        raise ProposalNotDraftError(
            f"Proposal {proposal_id} is {proposal.status.value}, not draft."
        )

    if revision != proposal.current_revision:
        raise ProposalNotCurrentError(
            f"Requested revision {revision}, but current revision is {proposal.current_revision}."
        )

    stored = current

    if proposal_digest(stored) != expected_digest:
        raise ProposalDigestMismatchError("Proposal digest does not match the previewed digest.")

    staleness = evaluate_staleness(connection, proposal_id, revision)

    if staleness:
        raise ProposalGraphStaleError(
            "Proposal is stale: " + "; ".join(issue.message for issue in staleness)
        )

    graph_revision = current_graph_revision(connection)

    blocking = tuple(question for question in stored.open_questions if question.blocking)

    if blocking:
        raise ProposalBlockingQuestionsError(f"{len(blocking)} blocking open question(s) remain.")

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
