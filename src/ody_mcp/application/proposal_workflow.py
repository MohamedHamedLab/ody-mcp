import sqlite3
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


class ProposalIssue(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    category: IssueCategory
    code: IssueCode
    message: str


class ProposalValidation(BaseModel):
    """
    Structured result of validating one exact proposal revision.

    ``eligible_for_approval`` reports only that the proposal looks ready
    for a human decision; it is not human authorization and does not
    approve, apply, or record anything.

    Validation executes the operations in a rolled-back simulation and
    reports the first operation-execution failure it encounters. It does
    not collect every independent failure in one pass.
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
            )

        elif isinstance(operation, ReviseRecord):
            insert_record_revision(
                connection,
                operation.record,
                expected_revision=operation.expected_revision,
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

        A historical (stale) revision is reported and returned
        immediately without loading or simulating it against the current
        graph. Operation failures are reported one at a time: the first
        failure encountered in the rollback-only simulation.
        """

        issues: list[ProposalIssue] = []
        stale = False
        integrity_ok = True
        structurally_applicable = True

        try:
            proposal = self.proposals.get_proposal(proposal_id)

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
                        f"Proposal {proposal_id} is {proposal.status.value}, "
                        "not draft.",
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
            stored = self.proposals.get_revision(proposal_id, revision)

        except ProposalNotFoundError:
            structurally_applicable = False

            if revision == proposal.current_revision:
                integrity_ok = False

                issues.append(
                    _issue(
                        IssueCategory.INTEGRITY,
                        IssueCode.PAYLOAD_INTEGRITY,
                        f"Stored proposal revision is missing: "
                        f"{proposal_id}@{revision}",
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

        simulation_issues = self._simulate(stored)

        issues.extend(simulation_issues)

        if any(
            issue.category is IssueCategory.STRUCTURAL for issue in simulation_issues
        ):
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

    def _simulate(
        self,
        revision: ProposalRevision,
    ) -> list[ProposalIssue]:
        issues: list[ProposalIssue] = []

        with self.project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN IMMEDIATE")

            try:
                graph_revision = current_graph_revision(connection)

                if revision.base_graph_revision != graph_revision:
                    issues.append(
                        _issue(
                            IssueCategory.STALE,
                            IssueCode.GRAPH_REVISION_STALE,
                            f"Proposal base graph revision "
                            f"{revision.base_graph_revision}, but the graph "
                            f"is at revision {graph_revision}.",
                        )
                    )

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

            finally:
                connection.rollback()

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
