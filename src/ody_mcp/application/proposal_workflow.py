import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.proposals import (
    AddRelationship,
    ChangeOperation,
    CreateRecord,
    OpenQuestion,
    ProposalRevision,
    ProposalStatus,
    RetireRelationship,
    ReviseRecord,
)
from ..domain.relationships import Relationship
from ..knowledge_store import (
    DuplicateRecordError,
    RecordKindChangeError,
    RevisionConflictError,
    insert_record_revision,
)
from ..proposal_store import (
    ProposalIntegrityError,
    ProposalNotFoundError,
    ProposalStore,
    load_proposal,
    load_revision,
)
from ..relationship_store import (
    DependencyCycleError,
    DuplicateRelationshipError,
    MissingReferenceError,
    ReferenceKindMismatchError,
    RelationshipNotActiveError,
    RelationshipNotFoundError,
    insert_relationship,
    retire_relationship,
)
from ..store import ProjectStore


class ProposalExecutionError(Exception):
    pass


class IssueCategory(StrEnum):
    STRUCTURAL = "structural"
    STALE = "stale"
    INTEGRITY = "engineering_integrity"


class IssueCode(StrEnum):
    PROPOSAL_MISSING = "proposal_missing"
    PROPOSAL_NOT_DRAFT = "proposal_not_draft"
    REVISION_NOT_CURRENT = "revision_not_current"
    # Retained for compatibility; scoped staleness no longer emits it.
    GRAPH_REVISION_STALE = "graph_revision_stale"
    PAYLOAD_INTEGRITY = "payload_integrity"
    DUPLICATE_RECORD_IDENTITY = "duplicate_record_identity"
    RECORD_REVISION_CONFLICT = "record_revision_conflict"
    RECORD_KIND_CHANGE = "record_kind_change"
    MISSING_RELATIONSHIP_ENDPOINT = "missing_relationship_endpoint"
    ENDPOINT_KIND_MISMATCH = "endpoint_kind_mismatch"
    DUPLICATE_ACTIVE_RELATIONSHIP = "duplicate_active_relationship"
    DEPENDENCY_CYCLE = "dependency_cycle"
    RETIREMENT_MISSING = "retirement_missing"
    RETIREMENT_INACTIVE = "retirement_inactive"
    CREATED_RECORD_EXISTS = "created_record_exists"
    TOUCHED_RECORD_MOVED = "touched_record_moved"
    RELATIONSHIP_STATE_CHANGED = "relationship_state_changed"
    CONSTRAINING_DECISION_CHANGED = "constraining_decision_changed"
    INCIDENT_RELATIONSHIP_RETIRED = "incident_relationship_retired"


class ProposalIssue(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    category: IssueCategory
    code: IssueCode
    message: str
    record_id: UUID | None = None
    relationship_id: UUID | None = None
    decision_id: UUID | None = None


class StalenessIssue(ProposalIssue):
    """A stale issue that names the affected record, relationship or decision."""


class ProposalValidation(BaseModel):
    """
    Structured result of validating one exact proposal revision.

    ``eligible_for_approval`` reports only that the proposal looks ready
    for a human decision; it is not human authorization and does not
    approve, apply, or record anything.

    The whole decision (proposal, requested revision, current graph
    revision and operation simulation) is read and evaluated in one
    ``BEGIN IMMEDIATE`` transaction that is always rolled back, so the
    reported result reflects a single consistent database state.

    Validation executes the operations in that rolled-back simulation and
    reports the *first* operation-execution failure it encounters. It does
    not collect every independent failure in one pass; exhaustive
    validation is a separate decision that has not been taken.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    proposal_id: UUID
    revision: int
    structurally_applicable: bool
    stale: bool
    engineering_integrity_ok: bool
    blocking_questions: tuple[OpenQuestion, ...] = ()
    issues: tuple[ProposalIssue, ...] = ()

    @property
    def eligible_for_approval(self) -> bool:
        """
        True only when no structural, stale, integrity, or blocking
        question problem was reported. This is a readiness signal, not
        human approval or authorization.
        """

        return (
            self.structurally_applicable
            and not self.stale
            and self.engineering_integrity_ok
            and not self.blocking_questions
        )


_OPERATION_ORDER = {
    CreateRecord: 0,
    ReviseRecord: 1,
    RetireRelationship: 2,
    AddRelationship: 3,
}

_ERROR_CODES = {
    DuplicateRecordError: IssueCode.DUPLICATE_RECORD_IDENTITY,
    RecordKindChangeError: IssueCode.RECORD_KIND_CHANGE,
    RevisionConflictError: IssueCode.RECORD_REVISION_CONFLICT,
    MissingReferenceError: IssueCode.MISSING_RELATIONSHIP_ENDPOINT,
    ReferenceKindMismatchError: IssueCode.ENDPOINT_KIND_MISMATCH,
    DuplicateRelationshipError: IssueCode.DUPLICATE_ACTIVE_RELATIONSHIP,
    DependencyCycleError: IssueCode.DEPENDENCY_CYCLE,
    RelationshipNotFoundError: IssueCode.RETIREMENT_MISSING,
    RelationshipNotActiveError: IssueCode.RETIREMENT_INACTIVE,
}


def current_graph_revision(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        """
        SELECT value
        FROM metadata
        WHERE key = 'graph_revision'
        """
    ).fetchone()

    if row is None:
        raise ProposalExecutionError("Graph revision metadata is missing.")

    return int(row["value"])


def apply_change_operations(
    connection: sqlite3.Connection,
    operations: tuple[ChangeOperation, ...],
) -> int:
    if not operations:
        raise ProposalExecutionError("A proposal must contain at least one operation.")

    graph_revision = current_graph_revision(connection) + 1

    ordered = sorted(
        operations,
        key=lambda operation: _OPERATION_ORDER[type(operation)],
    )

    for operation in ordered:
        if isinstance(operation, CreateRecord):
            insert_record_revision(
                connection,
                operation.record,
                expected_revision=0,
                graph_revision=graph_revision,
            )

        elif isinstance(operation, ReviseRecord):
            insert_record_revision(
                connection,
                operation.record,
                expected_revision=operation.expected_revision,
                graph_revision=graph_revision,
            )

        elif isinstance(operation, RetireRelationship):
            retire_relationship(
                connection,
                operation.relationship_id,
                graph_revision=graph_revision,
            )

        else:
            insert_relationship(
                connection,
                operation.relationship,
                graph_revision=graph_revision,
            )

    result = connection.execute(
        """
        UPDATE metadata
        SET value = ?
        WHERE key = 'graph_revision'
        """,
        (graph_revision,),
    )

    if result.rowcount != 1:
        raise ProposalExecutionError("Graph revision metadata is missing.")

    return graph_revision


def _issue(
    category: IssueCategory,
    code: IssueCode,
    message: str,
) -> ProposalIssue:
    return ProposalIssue(
        category=category,
        code=code,
        message=message,
    )


def _stale_issue(
    code: IssueCode,
    message: str,
    *,
    record_id: UUID | None = None,
    relationship_id: UUID | None = None,
    decision_id: UUID | None = None,
) -> StalenessIssue:
    return StalenessIssue(
        category=IssueCategory.STALE,
        code=code,
        message=message,
        record_id=record_id,
        relationship_id=relationship_id,
        decision_id=decision_id,
    )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)

    return value.astimezone(UTC)


def _decision_revision_at_draft(
    connection: sqlite3.Connection,
    decision_id: UUID,
    drafted_at: datetime,
) -> int | None:
    """
    Return the decision revision that existed when the proposal was drafted.

    This staleness check deliberately uses timestamps: the proposal
    revision's ``created_at`` selects the latest decision revision recorded at
    or before it. When no revision predates the proposal (synthetic or
    clock-skewed timestamps), the earliest recorded revision is used.
    """

    rows = connection.execute(
        """
        SELECT revision, created_at
        FROM engineering_record_revisions
        WHERE record_id = ?
        ORDER BY revision ASC
        """,
        (str(decision_id),),
    ).fetchall()

    if not rows:
        return None

    drafted = _as_utc(drafted_at)

    eligible = [
        row for row in rows if _as_utc(datetime.fromisoformat(row["created_at"])) <= drafted
    ]

    if eligible:
        latest = max(
            eligible,
            key=lambda row: _as_utc(datetime.fromisoformat(row["created_at"])),
        )
        return latest["revision"]

    return rows[0]["revision"]


def evaluate_staleness(
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
) -> tuple[StalenessIssue, ...]:
    """
    Report why one proposal revision is stale under scoped staleness.

    A revision is stale only when it creates a record that now exists,
    revises a record that has moved, argues about a relationship whose
    existence or active state changed, is constrained by a decision that
    changed, or has an incident relationship that was retired elsewhere.
    Unrelated graph activity is deliberately ignored.
    """

    stored = load_revision(connection, proposal_id, revision)

    issues: list[StalenessIssue] = []

    created_ids: set[UUID] = set()
    revised_expected: dict[UUID, int] = {}
    added_relationships: list[Relationship] = []
    retired_ids: set[UUID] = set()
    touched: set[UUID] = set()

    for operation in stored.operations:
        if isinstance(operation, CreateRecord):
            created_ids.add(operation.record.id)
            touched.add(operation.record.id)

        elif isinstance(operation, ReviseRecord):
            revised_expected[operation.record.id] = operation.expected_revision
            touched.add(operation.record.id)

        elif isinstance(operation, AddRelationship):
            relationship = operation.relationship
            added_relationships.append(relationship)
            touched.add(relationship.source.id)
            touched.add(relationship.target.id)

        elif isinstance(operation, RetireRelationship):
            retired_ids.add(operation.relationship_id)

            row = connection.execute(
                """
                SELECT source_id, target_id
                FROM engineering_relationships
                WHERE id = ?
                """,
                (str(operation.relationship_id),),
            ).fetchone()

            if row is not None:
                touched.add(UUID(row["source_id"]))
                touched.add(UUID(row["target_id"]))

    # 1. A record the proposal creates already exists.
    for record_id in sorted(created_ids):
        exists = connection.execute(
            """
            SELECT 1
            FROM engineering_records
            WHERE id = ?
            """,
            (str(record_id),),
        ).fetchone()

        if exists is not None:
            issues.append(
                _stale_issue(
                    IssueCode.CREATED_RECORD_EXISTS,
                    f"Record {record_id} already exists.",
                    record_id=record_id,
                )
            )

    # 2. A record the proposal revises has moved.
    for record_id, expected_revision in sorted(revised_expected.items()):
        row = connection.execute(
            """
            SELECT MAX(revision) AS revision
            FROM engineering_record_revisions
            WHERE record_id = ?
            """,
            (str(record_id),),
        ).fetchone()

        current_revision = row["revision"] if row is not None else None

        if current_revision is None:
            # A missing record is a structural problem, not a moved record.
            continue

        if current_revision != expected_revision:
            issues.append(
                _stale_issue(
                    IssueCode.TOUCHED_RECORD_MOVED,
                    f"Record {record_id} is at revision {current_revision}, "
                    f"but the proposal expected revision {expected_revision}.",
                    record_id=record_id,
                )
            )

    # 3. A relationship the proposal argues about has changed.
    for relationship in added_relationships:
        rows = connection.execute(
            """
            SELECT id
            FROM engineering_relationships
            WHERE source_id = ?
              AND target_id = ?
              AND kind = ?
              AND retired_at_revision IS NULL
            """,
            (
                str(relationship.source.id),
                str(relationship.target.id),
                relationship.kind.value,
            ),
        ).fetchall()

        equivalent = [UUID(row["id"]) for row in rows if UUID(row["id"]) not in retired_ids]

        if equivalent:
            issues.append(
                _stale_issue(
                    IssueCode.RELATIONSHIP_STATE_CHANGED,
                    f"An equivalent active relationship already exists: {equivalent[0]}.",
                    relationship_id=relationship.id,
                )
            )

    for relationship_id in sorted(retired_ids):
        row = connection.execute(
            """
            SELECT retired_at_revision
            FROM engineering_relationships
            WHERE id = ?
            """,
            (str(relationship_id),),
        ).fetchone()

        if row is None:
            state = "missing"
        elif row["retired_at_revision"] is not None:
            state = "already retired"
        else:
            continue

        issues.append(
            _stale_issue(
                IssueCode.RELATIONSHIP_STATE_CHANGED,
                f"Relationship {relationship_id} is {state}.",
                relationship_id=relationship_id,
            )
        )

    # 4. A constraining decision changed.
    seen_decisions: set[tuple[UUID, UUID]] = set()

    for record_id in sorted(touched):
        rows = connection.execute(
            """
            SELECT source_id
            FROM engineering_relationships
            WHERE target_id = ?
              AND kind = 'constrains'
              AND retired_at_revision IS NULL
            """,
            (str(record_id),),
        ).fetchall()

        for row in rows:
            decision_id = UUID(row["source_id"])

            if decision_id in revised_expected or decision_id in created_ids:
                # The proposal revises this decision; rule 2 already covers
                # a moved decision.
                continue

            key = (decision_id, record_id)

            if key in seen_decisions:
                continue

            seen_decisions.add(key)

            baseline = _decision_revision_at_draft(
                connection,
                decision_id,
                stored.created_at,
            )

            if baseline is None:
                continue

            current_row = connection.execute(
                """
                SELECT MAX(revision) AS revision
                FROM engineering_record_revisions
                WHERE record_id = ?
                """,
                (str(decision_id),),
            ).fetchone()

            current_revision = current_row["revision"] if current_row is not None else None

            if current_revision != baseline:
                issues.append(
                    _stale_issue(
                        IssueCode.CONSTRAINING_DECISION_CHANGED,
                        f"Decision {decision_id} constraining record {record_id} "
                        f"moved from revision {baseline} to {current_revision}.",
                        decision_id=decision_id,
                        record_id=record_id,
                    )
                )

    # 5. A relevant relationship was retired elsewhere.
    proposal_relationship_ids = retired_ids | {
        relationship.id for relationship in added_relationships
    }
    seen_relationships: set[UUID] = set()

    for record_id in sorted(touched):
        rows = connection.execute(
            """
            SELECT id
            FROM engineering_relationships
            WHERE (source_id = ? OR target_id = ?)
              AND introduced_at_revision <= ?
              AND retired_at_revision IS NOT NULL
              AND retired_at_revision > ?
            """,
            (
                str(record_id),
                str(record_id),
                stored.base_graph_revision,
                stored.base_graph_revision,
            ),
        ).fetchall()

        for row in rows:
            relationship_id = UUID(row["id"])

            if relationship_id in proposal_relationship_ids:
                continue

            if relationship_id in seen_relationships:
                continue

            seen_relationships.add(relationship_id)

            issues.append(
                _stale_issue(
                    IssueCode.INCIDENT_RELATIONSHIP_RETIRED,
                    f"Relationship {relationship_id} incident to record "
                    f"{record_id} was retired after drafting.",
                    relationship_id=relationship_id,
                    record_id=record_id,
                )
            )

    return tuple(issues)


class ProposalValidator:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store
        self.proposals = ProposalStore(project_store)

    def validate(
        self,
        proposal_id: UUID,
        revision: int,
    ) -> ProposalValidation:
        """
        Validate one exact proposal revision without modifying anything.

        The proposal, its requested revision, the current graph revision and
        the operation simulation are all read inside one
        ``BEGIN IMMEDIATE`` transaction, which is always rolled back. A
        historical (stale) revision is reported and returned immediately
        without loading or simulating it against the current graph.
        Operation failures are reported one at a time: the first failure
        encountered in the rollback-only simulation.
        """

        with self.project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN IMMEDIATE")

            try:
                return self.validate_in_connection(
                    connection,
                    proposal_id,
                    revision,
                )

            finally:
                connection.rollback()

    def validate_in_connection(
        self,
        connection: sqlite3.Connection,
        proposal_id: UUID,
        revision: int,
    ) -> ProposalValidation:
        """
        Evaluate one exact proposal revision inside the caller's transaction.

        The caller owns the transaction and its rollback; this method never
        begins, commits or rolls back on its own.
        """

        issues: list[ProposalIssue] = []
        stale = False
        integrity_ok = True
        structurally_applicable = True

        try:
            proposal = load_proposal(connection, proposal_id)

        except ProposalNotFoundError:
            return ProposalValidation(
                proposal_id=proposal_id,
                revision=revision,
                structurally_applicable=False,
                stale=False,
                engineering_integrity_ok=True,
                issues=(
                    _issue(
                        IssueCategory.STRUCTURAL,
                        IssueCode.PROPOSAL_MISSING,
                        f"Change proposal does not exist: {proposal_id}",
                    ),
                ),
            )

        if proposal.status != ProposalStatus.DRAFT:
            return self._result(
                proposal_id,
                revision,
                structurally_applicable=False,
                stale=False,
                integrity_ok=integrity_ok,
                blocking_questions=(),
                issues=[
                    _issue(
                        IssueCategory.STRUCTURAL,
                        IssueCode.PROPOSAL_NOT_DRAFT,
                        f"Proposal {proposal_id} is {proposal.status.value}, not draft.",
                    )
                ],
            )

        if revision != proposal.current_revision:
            return self._result(
                proposal_id,
                revision,
                structurally_applicable=False,
                stale=True,
                integrity_ok=integrity_ok,
                blocking_questions=(),
                issues=[
                    _issue(
                        IssueCategory.STALE,
                        IssueCode.REVISION_NOT_CURRENT,
                        f"Requested revision {revision}, but current revision "
                        f"is {proposal.current_revision}.",
                    )
                ],
            )

        try:
            stored = load_revision(connection, proposal_id, revision)

        except ProposalNotFoundError:
            structurally_applicable = False

            if revision == proposal.current_revision:
                integrity_ok = False

                issues.append(
                    _issue(
                        IssueCategory.INTEGRITY,
                        IssueCode.PAYLOAD_INTEGRITY,
                        f"Stored proposal revision is missing: {proposal_id}@{revision}",
                    )
                )

            return self._result(
                proposal_id,
                revision,
                structurally_applicable=structurally_applicable,
                stale=stale,
                integrity_ok=integrity_ok,
                blocking_questions=(),
                issues=issues,
            )

        except ProposalIntegrityError as error:
            return self._result(
                proposal_id,
                revision,
                structurally_applicable=False,
                stale=stale,
                integrity_ok=False,
                blocking_questions=(),
                issues=[
                    *issues,
                    _issue(
                        IssueCategory.INTEGRITY,
                        IssueCode.PAYLOAD_INTEGRITY,
                        str(error),
                    ),
                ],
            )

        blocking_questions = tuple(
            question for question in stored.open_questions if question.blocking
        )

        # Staleness must be evaluated against the untouched graph, before the
        # rollback-only operation simulation writes anything.
        stale_issues = evaluate_staleness(connection, proposal_id, revision)

        if stale_issues:
            stale = True

        issues.extend(stale_issues)

        simulation_issues = self._simulate_in_connection(connection, stored)

        issues.extend(simulation_issues)

        if any(issue.category is IssueCategory.STRUCTURAL for issue in simulation_issues):
            structurally_applicable = False

        if any(issue.category is IssueCategory.STALE for issue in simulation_issues):
            stale = True

        return self._result(
            proposal_id,
            revision,
            structurally_applicable=structurally_applicable,
            stale=stale,
            integrity_ok=integrity_ok,
            blocking_questions=blocking_questions,
            issues=issues,
        )

    def _simulate_in_connection(
        self,
        connection: sqlite3.Connection,
        revision: ProposalRevision,
    ) -> list[ProposalIssue]:
        """
        Simulate operations inside the caller's transaction.

        This never opens a connection, begins a transaction or rolls back;
        the caller owns all three.
        """

        issues: list[ProposalIssue] = []

        try:
            apply_change_operations(
                connection,
                revision.operations,
            )

        except tuple(_ERROR_CODES) as error:
            issues.append(
                _issue(
                    IssueCategory.STRUCTURAL,
                    _ERROR_CODES[type(error)],
                    str(error),
                )
            )

        return issues

    @staticmethod
    def _result(
        proposal_id: UUID,
        revision: int,
        *,
        structurally_applicable: bool,
        stale: bool,
        integrity_ok: bool,
        blocking_questions: tuple[OpenQuestion, ...],
        issues: list[ProposalIssue],
    ) -> ProposalValidation:
        return ProposalValidation(
            proposal_id=proposal_id,
            revision=revision,
            structurally_applicable=structurally_applicable,
            stale=stale,
            engineering_integrity_ok=integrity_ok,
            blocking_questions=blocking_questions,
            issues=tuple(issues),
        )
