"""One read-only call that recovers the engineering context a fresh session needs.

The handoff is an index, not a transcript and not a dump. Every list is bounded
and reports what it omitted. Freshness, validation and verification are derived
with the same helpers the individual read tools use; nothing is recomputed here
in a second, divergent way and nothing is written.

Review findings and their resolution lifecycle are recorded, and an owner
acceptance of one exact candidate is recorded separately through the owner CLI.
The handoff reports the acceptance when one exists and names the accurate
limitation or absence otherwise, rather than claiming acceptance is missing from
Ody.
"""

import sqlite3
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from ..domain.candidates import CandidateScopeSummary
from ..domain.checkpoints import (
    NON_TERMINAL_CHECKPOINT_STATUSES,
    CheckpointStatus,
)
from ..domain.implementation import ContractRevisionState, WorkType
from ..domain.knowledge import Behavior, RecordKind
from ..domain.reviews import OPEN_FINDING_STATUSES, ImplementationFinding
from ..implementation_store import (
    load_contract_document,
    load_contract_revision_status,
)
from ..store import (
    ProjectNotFoundError,
    ProjectStore,
    require_schema_version,
    schema_status_for,
)
from ..version import application_version
from .acceptance import AcceptanceReadiness, readiness_for_connection
from .implementation_acceptance import (
    acceptance_drift_for_connection,
    acceptance_for_candidate_connection,
)
from .implementation_checkpoints import WITHDRAWAL_SCHEMA
from .implementation_contract_freshness import (
    FreshnessSeverity,
    FreshnessState,
    evaluate_contract_freshness,
)
from .implementation_contract_validation import (
    ContractIssueSeverity,
    validate_implementation_contract_at_connection,
)
from .implementation_reviews import (
    is_blocking_finding,
    load_findings_for_candidate,
    load_reviews_for_candidate,
)
from .verification_status import (
    VerificationStatus,
    aggregate_status,
    record_progress,
)

MAX_HANDOFF_RECORDS = 25
MAX_HANDOFF_EVENTS = 10
MAX_HANDOFF_PATHS = 25
MAX_HANDOFF_ACTIONS = 9
MAX_HANDOFF_REVIEWS = 10
MAX_HANDOFF_OPEN_FINDINGS = 10

_FEATURE = "Engineering handoff"
_MINIMUM_SCHEMA = 17

_ACTIVE_CHECKPOINT_STATUSES = "', '".join(NON_TERMINAL_CHECKPOINT_STATUSES)
_ACTIVE_CHECKPOINT_SQL = f"'{_ACTIVE_CHECKPOINT_STATUSES}'"


class HandoffProject(BaseModel):
    project_id: str
    name: str
    repository_root: str
    schema_version: int
    schema_status: str
    graph_revision: int
    ody_version: str


class HandoffScopedRecord(BaseModel):
    kind: RecordKind
    record_id: UUID
    revision: int
    title: str
    acceptance_criterion_ids: tuple[UUID, ...] = ()


class HandoffApprovedContext(BaseModel):
    records: tuple[HandoffScopedRecord, ...] = ()
    total_count: int = 0
    omitted_count: int = 0
    statement: str | None = None


class HandoffFreshnessReason(BaseModel):
    code: str
    severity: str
    subject_id: UUID | None = None
    message: str


class HandoffContractIssue(BaseModel):
    category: str
    code: str
    severity: str
    message: str
    subject_id: UUID | None = None


class HandoffContract(BaseModel):
    exists: bool
    statement: str | None = None
    contract_id: UUID | None = None
    revision: int | None = None
    revision_state: ContractRevisionState | None = None
    authorized_by: str | None = None
    authorized_at: datetime | None = None
    baseline_commit: str | None = None
    allowed_paths: tuple[str, ...] = ()
    omitted_allowed_path_count: int = 0
    prohibited_paths: tuple[str, ...] = ()
    omitted_prohibited_path_count: int = 0
    exclusions: tuple[str, ...] = ()
    omitted_exclusion_count: int = 0
    work_type: WorkType | None = None
    freshness_state: FreshnessState | None = None
    freshness_reasons: tuple[HandoffFreshnessReason, ...] = ()
    validation_eligible: bool | None = None
    validation_errors: tuple[HandoffContractIssue, ...] = ()
    not_checked: tuple[HandoffContractIssue, ...] = ()
    pending_draft_revision: int | None = None


class HandoffCheckpointEvent(BaseModel):
    sequence: int
    kind: str
    body: str


class HandoffCheckpoint(BaseModel):
    exists: bool
    statement: str | None = None
    checkpoint_id: UUID | None = None
    title: str | None = None
    objective: str | None = None
    status: CheckpointStatus | None = None
    created_at: datetime | None = None
    events: tuple[HandoffCheckpointEvent, ...] = ()
    earlier_event_count: int = 0


class HandoffCandidate(BaseModel):
    exists: bool
    statement: str | None = None
    candidate_id: UUID | None = None
    commit: str | None = None
    scope_verdict: str | None = None
    changed_path_count: int = 0
    authorized_path_count: int = 0
    unauthorized_path_count: int = 0
    unsupported_path_count: int = 0
    ignored_pre_existing_count: int = 0
    omitted_unauthorized_path_count: int = 0
    is_attached_to_checkpoint: bool = False


class HandoffRecordVerification(BaseModel):
    record_id: UUID
    record_revision: int
    title: str
    status: VerificationStatus
    uncovered_criterion_ids: tuple[UUID, ...] = ()


class HandoffVerification(BaseModel):
    source_commit: str | None = None
    status: VerificationStatus | None = None
    records: tuple[HandoffRecordVerification, ...] = ()
    statement: str | None = None


class HandoffAbsentSection(BaseModel):
    available: bool = False
    statement: str


class HandoffAcceptanceReason(BaseModel):
    code: str
    severity: str
    subject_id: UUID | None = None
    message: str


class HandoffAcceptance(BaseModel):
    present: bool = False
    available: bool = False
    statement: str
    acceptance_id: UUID | None = None
    accepted_by: str | None = None
    accepted_at: datetime | None = None
    candidate_commit: str | None = None
    drift_state: str | None = None
    drift_reasons: tuple[HandoffAcceptanceReason, ...] = ()


class HandoffReviewEntry(BaseModel):
    review_id: UUID
    review_type: str
    reviewer: str
    reviewed_at: datetime
    finding_count: int = 0
    blocking_finding_count: int = 0


class HandoffReviewFinding(BaseModel):
    finding_id: UUID
    review_id: UUID
    severity: str
    blocking: bool
    status: str
    subject_kind: str
    subject_ref: str
    description: str


class HandoffReview(BaseModel):
    required: bool = False
    available: bool = False
    statement: str | None = None
    candidate_id: UUID | None = None
    reviews: tuple[HandoffReviewEntry, ...] = ()
    omitted_review_count: int = 0
    finding_count: int = 0
    blocking_finding_count: int = 0
    open_findings: tuple[HandoffReviewFinding, ...] = ()
    omitted_open_finding_count: int = 0


class HandoffBlocker(BaseModel):
    source: str
    code: str
    message: str
    subject_id: UUID | None = None
    sequence: int | None = None


class HandoffBlockers(BaseModel):
    blockers: tuple[HandoffBlocker, ...] = ()
    statement: str | None = None


class HandoffNextAction(BaseModel):
    action: str
    reason: str
    available: bool


class EngineeringHandoff(BaseModel):
    project: HandoffProject
    approved_context: HandoffApprovedContext
    contract: HandoffContract
    checkpoint: HandoffCheckpoint
    candidate: HandoffCandidate
    verification: HandoffVerification
    review: HandoffReview
    acceptance: HandoffAcceptance
    blockers: HandoffBlockers
    next_actions: tuple[HandoffNextAction, ...] = ()
    no_contract_statement: str | None = None


REVIEW_NO_CANDIDATE = HandoffReview(
    required=False,
    available=False,
    statement="No candidate exists, so no review can be recorded.",
)
ACCEPTANCE_SCHEMA_STATEMENT = (
    "Acceptance records require schema 20; run ody-mcp migrate to record or read an acceptance."
)
ACCEPTANCE_NOTHING_TO_ACCEPT = "No candidate exists yet, so there is nothing to accept."


def _acceptance_section(
    connection: sqlite3.Connection,
    schema_version: int,
    candidate_row: sqlite3.Row | None,
) -> HandoffAcceptance:
    if schema_version < 20:
        return HandoffAcceptance(
            present=False,
            available=False,
            statement=ACCEPTANCE_SCHEMA_STATEMENT,
        )

    if candidate_row is None:
        return HandoffAcceptance(
            present=False,
            available=True,
            statement=ACCEPTANCE_NOTHING_TO_ACCEPT,
        )

    commit = candidate_row["candidate_commit"]
    acceptance = acceptance_for_candidate_connection(
        connection,
        UUID(candidate_row["id"]),
    )
    if acceptance is None:
        return HandoffAcceptance(
            present=False,
            available=True,
            statement=(
                f"Candidate {commit} has not been accepted by the owner. Acceptance is "
                "recorded separately through ody-mcp accept-implementation."
            ),
        )

    drift = acceptance_drift_for_connection(connection, acceptance)
    return HandoffAcceptance(
        present=True,
        available=True,
        statement=f"The owner accepted candidate {commit}.",
        acceptance_id=acceptance.id,
        accepted_by=acceptance.accepted_by,
        accepted_at=acceptance.accepted_at,
        candidate_commit=acceptance.pinned.candidate_commit,
        drift_state=drift.state.value,
        drift_reasons=tuple(
            HandoffAcceptanceReason(
                code=reason.code.value,
                severity=reason.severity.value,
                subject_id=reason.subject_id,
                message=reason.message,
            )
            for reason in drift.reasons
        ),
    )


def _acceptance_action(
    acceptance: HandoffAcceptance,
    has_candidate: bool,
    readiness: AcceptanceReadiness | None,
    awaiting_attachment: bool,
) -> HandoffNextAction:
    if not acceptance.available:
        return HandoffNextAction(
            action="request_owner_acceptance",
            reason="Acceptance records require schema 20; run ody-mcp migrate.",
            available=False,
        )
    if not has_candidate:
        return HandoffNextAction(
            action="request_owner_acceptance",
            reason="No candidate exists, so there is nothing to accept yet.",
            available=False,
        )
    if acceptance.present:
        return HandoffNextAction(
            action="request_owner_acceptance",
            reason=(
                f"The candidate is already accepted by {acceptance.accepted_by}; "
                f"acceptance drift is {acceptance.drift_state}."
            ),
            available=False,
        )
    if awaiting_attachment:
        return HandoffNextAction(
            action="request_owner_acceptance",
            reason="Attach the candidate to the active checkpoint before requesting acceptance.",
            available=False,
        )
    if readiness is None or not readiness.eligible:
        reason = "Candidate readiness is unknown."
        if readiness is not None:
            blockers = readiness.blocking
            reason = " ".join(issue.message for issue in blockers[:3])
            if len(blockers) > 3:
                reason += f" See acceptance readiness for {len(blockers) - 3} more blockers."
        return HandoffNextAction(
            action="request_owner_acceptance",
            reason=reason,
            available=False,
        )
    return HandoffNextAction(
        action="request_owner_acceptance",
        reason="The owner has not accepted this candidate.",
        available=True,
    )


def _project_section(connection: sqlite3.Connection, schema_version: int) -> HandoffProject:
    project = connection.execute("SELECT * FROM project WHERE singleton = 1").fetchone()
    if project is None:
        raise ProjectNotFoundError("Project identity does not exist.")

    graph = connection.execute("SELECT value FROM metadata WHERE key = 'graph_revision'").fetchone()
    if graph is None:
        raise ProjectNotFoundError("Graph revision metadata does not exist.")

    return HandoffProject(
        project_id=project["id"],
        name=project["name"],
        repository_root=project["repository_root"],
        schema_version=schema_version,
        schema_status=schema_status_for(schema_version),
        graph_revision=graph["value"],
        ody_version=application_version(),
    )


def _has_active_checkpoint(connection: sqlite3.Connection, contract_id: UUID) -> bool:
    row = connection.execute(
        f"""
        SELECT 1
        FROM implementation_checkpoints
        WHERE contract_id = ? AND status IN ({_ACTIVE_CHECKPOINT_SQL})
        LIMIT 1
        """,
        (str(contract_id),),
    ).fetchone()
    return row is not None


def _select_contract(
    connection: sqlite3.Connection,
    contract_id: UUID | None,
) -> tuple[UUID, int] | None:
    """Choose the contract revision a handoff describes.

    An explicit id selects the highest authorized revision when one exists,
    otherwise the contract's current revision. Without an id, contracts with an
    authorized revision are ordered by authorization time (newest first, nulls
    last, then contract id ascending for determinism); the most recently
    authorized contract with a non-terminal checkpoint wins, otherwise the most
    recently authorized contract.
    """

    if contract_id is not None:
        row = connection.execute(
            "SELECT current_revision FROM implementation_contracts WHERE id = ?",
            (str(contract_id),),
        ).fetchone()
        if row is None:
            return None

        authorized = connection.execute(
            """
            SELECT MAX(revision)
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND state = 'authorized'
            """,
            (str(contract_id),),
        ).fetchone()[0]
        return contract_id, authorized if authorized is not None else row["current_revision"]

    rows = connection.execute(
        """
        SELECT revisions.contract_id, revisions.revision
        FROM implementation_contract_revisions AS revisions
        JOIN (
            SELECT contract_id, MAX(revision) AS revision
            FROM implementation_contract_revisions
            WHERE state = 'authorized'
            GROUP BY contract_id
        ) AS newest
          ON newest.contract_id = revisions.contract_id
         AND newest.revision = revisions.revision
        WHERE revisions.state = 'authorized'
        ORDER BY (revisions.authorized_at IS NULL),
                 revisions.authorized_at DESC,
                 revisions.contract_id ASC
        """
    ).fetchall()

    if not rows:
        return None

    for row in rows:
        candidate_id = UUID(row["contract_id"])
        if _has_active_checkpoint(connection, candidate_id):
            return candidate_id, row["revision"]

    first = rows[0]
    return UUID(first["contract_id"]), first["revision"]


def _approved_context(contract) -> HandoffApprovedContext:
    records = sorted(contract.scope.records, key=lambda item: (item.kind.value, str(item.id)))
    visible = records[:MAX_HANDOFF_RECORDS]
    items = tuple(
        HandoffScopedRecord(
            kind=record.kind,
            record_id=record.id,
            revision=record.revision,
            title=record.title,
            acceptance_criterion_ids=(
                tuple(criterion.id for criterion in record.acceptance_criteria)
                if isinstance(record, Behavior)
                else ()
            ),
        )
        for record in visible
    )
    return HandoffApprovedContext(
        records=items,
        total_count=len(records),
        omitted_count=len(records) - len(items),
        statement=None if items else "The selected contract scopes no records.",
    )


def _contract_section(
    connection: sqlite3.Connection,
    contract,
    status,
) -> HandoffContract:
    freshness = evaluate_contract_freshness(connection, contract, status=status)
    validation = validate_implementation_contract_at_connection(
        connection,
        contract.id,
        status.revision,
    )

    allowed = contract.scope.allowed_paths[:MAX_HANDOFF_PATHS]
    prohibited = contract.scope.prohibited_paths[:MAX_HANDOFF_PATHS]
    exclusions = contract.scope.exclusions[:MAX_HANDOFF_PATHS]

    draft = connection.execute(
        """
        SELECT MAX(revision)
        FROM implementation_contract_revisions
        WHERE contract_id = ? AND state = 'draft'
        """,
        (str(contract.id),),
    ).fetchone()[0]

    baseline = status.baseline.baseline_commit if status.baseline is not None else None

    return HandoffContract(
        exists=True,
        contract_id=contract.id,
        revision=status.revision,
        revision_state=status.state,
        authorized_by=contract.authorized_by,
        authorized_at=contract.authorized_at,
        baseline_commit=baseline if baseline is not None else contract.scope.baseline_commit,
        allowed_paths=tuple(allowed),
        omitted_allowed_path_count=len(contract.scope.allowed_paths) - len(allowed),
        prohibited_paths=tuple(prohibited),
        omitted_prohibited_path_count=len(contract.scope.prohibited_paths) - len(prohibited),
        exclusions=tuple(exclusions),
        omitted_exclusion_count=len(contract.scope.exclusions) - len(exclusions),
        work_type=contract.scope.work_type,
        freshness_state=freshness.state,
        freshness_reasons=tuple(
            HandoffFreshnessReason(
                code=reason.code.value,
                severity=reason.severity.value,
                subject_id=reason.subject_id,
                message=reason.message,
            )
            for reason in freshness.reasons
        ),
        validation_eligible=validation.eligible,
        validation_errors=tuple(
            HandoffContractIssue(
                category=issue.category.value,
                code=issue.code.value,
                severity=issue.severity.value,
                message=issue.message,
                subject_id=issue.subject_id,
            )
            for issue in validation.issues
            if issue.severity is ContractIssueSeverity.ERROR
        ),
        not_checked=tuple(
            HandoffContractIssue(
                category=issue.category.value,
                code=issue.code.value,
                severity=issue.severity.value,
                message=issue.message,
                subject_id=issue.subject_id,
            )
            for issue in validation.issues
            if issue.severity is ContractIssueSeverity.NOT_CHECKED
        ),
        pending_draft_revision=draft,
    )


def _select_active_checkpoint(
    connection: sqlite3.Connection,
    contract_id: UUID,
    revision: int,
):
    return connection.execute(
        f"""
        SELECT id, contract_id, contract_revision, title, objective, status,
               candidate_id, created_at, created_by, updated_at
        FROM implementation_checkpoints
        WHERE contract_id = ? AND contract_revision = ?
          AND status IN ({_ACTIVE_CHECKPOINT_SQL})
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (str(contract_id), revision),
    ).fetchone()


def _select_other_revision_checkpoints(
    connection: sqlite3.Connection,
    contract_id: UUID,
    revision: int,
):
    """Non-terminal checkpoints under revisions other than the authorised one."""
    return connection.execute(
        f"""
        SELECT id, contract_revision, title, status, created_at
        FROM implementation_checkpoints
        WHERE contract_id = ? AND contract_revision != ?
          AND status IN ({_ACTIVE_CHECKPOINT_SQL})
        ORDER BY contract_revision, created_at, id
        """,
        (str(contract_id), revision),
    ).fetchall()


def _checkpoint_events(connection: sqlite3.Connection, checkpoint_id: UUID):
    return connection.execute(
        """
        SELECT sequence, kind, body
        FROM implementation_checkpoint_events
        WHERE checkpoint_id = ?
        ORDER BY sequence
        """,
        (str(checkpoint_id),),
    ).fetchall()


def _checkpoint_section(
    connection: sqlite3.Connection,
    contract,
    revision: int,
) -> tuple[HandoffCheckpoint, sqlite3.Row | None]:
    row = _select_active_checkpoint(connection, contract.id, revision)
    if row is None:
        return (
            HandoffCheckpoint(
                exists=False,
                statement=(
                    f"No active checkpoint exists for contract {contract.id} revision {revision}."
                ),
            ),
            None,
        )

    events = _checkpoint_events(connection, UUID(row["id"]))
    published = events[-MAX_HANDOFF_EVENTS:]
    return (
        HandoffCheckpoint(
            exists=True,
            statement=(None if published else f"Checkpoint {row['id']} has no recorded events."),
            checkpoint_id=UUID(row["id"]),
            title=row["title"],
            objective=row["objective"],
            status=row["status"],
            created_at=datetime.fromisoformat(row["created_at"]),
            events=tuple(
                HandoffCheckpointEvent(
                    sequence=event["sequence"],
                    kind=event["kind"],
                    body=event["body"],
                )
                for event in published
            ),
            earlier_event_count=len(events) - len(published),
        ),
        row,
    )


def _select_candidate_row(
    connection: sqlite3.Connection,
    contract,
    revision: int,
    checkpoint_row: sqlite3.Row | None,
):
    if checkpoint_row is not None and checkpoint_row["candidate_id"] is not None:
        row = connection.execute(
            """
            SELECT id, contract_id, contract_revision, candidate_commit,
                   scope_verdict, scope_summary, created_at
            FROM implementation_candidates
            WHERE id = ?
            """,
            (checkpoint_row["candidate_id"],),
        ).fetchone()
        if row is not None:
            return row

    return connection.execute(
        """
        SELECT id, contract_id, contract_revision, candidate_commit,
               scope_verdict, scope_summary, created_at
        FROM implementation_candidates
        WHERE contract_id = ? AND contract_revision = ?
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (str(contract.id), revision),
    ).fetchone()


def _candidate_section(
    connection: sqlite3.Connection,
    contract,
    revision: int,
    checkpoint_row: sqlite3.Row | None,
) -> tuple[HandoffCandidate, sqlite3.Row | None]:
    row = _select_candidate_row(connection, contract, revision, checkpoint_row)
    if row is None:
        if checkpoint_row is not None:
            statement = (
                f"No implementation candidate is attached to checkpoint {checkpoint_row['id']}."
            )
        else:
            statement = (
                f"No implementation candidate exists for contract {contract.id} "
                f"revision {revision}."
            )
        return HandoffCandidate(exists=False, statement=statement), None

    summary = CandidateScopeSummary.model_validate_json(row["scope_summary"])
    attached = checkpoint_row is not None and checkpoint_row["candidate_id"] == row["id"]
    return (
        HandoffCandidate(
            exists=True,
            candidate_id=UUID(row["id"]),
            commit=row["candidate_commit"],
            scope_verdict=row["scope_verdict"],
            changed_path_count=summary.changed_path_count,
            authorized_path_count=summary.authorized_path_count,
            unauthorized_path_count=summary.unauthorized_path_count,
            unsupported_path_count=summary.unsupported_path_count,
            ignored_pre_existing_count=summary.ignored_pre_existing_count,
            omitted_unauthorized_path_count=summary.omitted_unauthorized_path_count,
            is_attached_to_checkpoint=attached,
        ),
        row,
    )


def _verification_section(
    connection: sqlite3.Connection,
    contract,
    candidate_row: sqlite3.Row | None,
) -> HandoffVerification:
    if candidate_row is None:
        return HandoffVerification(
            statement="No candidate commit is available, so verification cannot be derived."
        )

    commit = candidate_row["candidate_commit"]
    progress = [
        record_progress(
            connection,
            record,
            commit,
            True,
            contract_id=contract.id,
        )
        for record in contract.scope.records
    ]
    progress_by_id = {item.record_id: item for item in progress}

    records = tuple(
        HandoffRecordVerification(
            record_id=record.id,
            record_revision=record.revision,
            title=record.title,
            status=progress_by_id[record.id].status,
            uncovered_criterion_ids=tuple(
                criterion.id for criterion in progress_by_id[record.id].uncovered_criteria
            ),
        )
        for record in contract.scope.records
        if isinstance(record, Behavior)
    )

    return HandoffVerification(
        source_commit=commit,
        status=aggregate_status(progress),
        records=records,
    )


def _review_section(
    connection: sqlite3.Connection,
    schema_version: int,
    candidate_row: sqlite3.Row | None,
) -> HandoffReview:
    if candidate_row is None:
        return REVIEW_NO_CANDIDATE

    candidate_id = UUID(candidate_row["id"])
    if schema_version < 19:
        return HandoffReview(
            required=True,
            available=False,
            candidate_id=candidate_id,
            statement=(
                "Reviews require schema 19; run ody-mcp migrate to record or read "
                "reviews for this candidate."
            ),
        )

    reviews = load_reviews_for_candidate(connection, candidate_id)
    if not reviews:
        commit = candidate_row["candidate_commit"]
        return HandoffReview(
            required=True,
            available=False,
            candidate_id=candidate_id,
            statement=(
                f"A candidate exists for commit {commit}, but no review is recorded for its commit."
            ),
        )

    findings = load_findings_for_candidate(connection, candidate_id)
    by_review: dict[UUID, list[ImplementationFinding]] = {}
    for finding in findings:
        by_review.setdefault(finding.review_id, []).append(finding)

    visible = reviews[:MAX_HANDOFF_REVIEWS]
    entries = tuple(
        HandoffReviewEntry(
            review_id=review.id,
            review_type=review.review_type,
            reviewer=review.reviewer,
            reviewed_at=review.reviewed_at,
            finding_count=len(by_review.get(review.id, ())),
            blocking_finding_count=sum(
                1 for item in by_review.get(review.id, ()) if is_blocking_finding(item)
            ),
        )
        for review in visible
    )

    open_findings = [item for item in findings if item.status in OPEN_FINDING_STATUSES]
    visible_open = open_findings[:MAX_HANDOFF_OPEN_FINDINGS]

    return HandoffReview(
        required=True,
        available=True,
        candidate_id=candidate_id,
        reviews=entries,
        omitted_review_count=len(reviews) - len(entries),
        finding_count=len(findings),
        blocking_finding_count=sum(1 for item in findings if is_blocking_finding(item)),
        open_findings=tuple(
            HandoffReviewFinding(
                finding_id=item.id,
                review_id=item.review_id,
                severity=item.severity,
                blocking=item.blocking,
                status=item.status,
                subject_kind=item.subject_kind,
                subject_ref=item.subject_ref,
                description=item.description,
            )
            for item in visible_open
        ),
        omitted_open_finding_count=len(open_findings) - len(visible_open),
    )


def _unresolved_blocker_events(events) -> list[sqlite3.Row]:
    stack: list[sqlite3.Row] = []
    for event in events:
        if event["kind"] == "blocker":
            stack.append(event)
        elif event["kind"] == "blocker_resolved" and stack:
            stack.pop()
    return stack


def _blockers_section(
    connection: sqlite3.Connection,
    contract,
    contract_section: HandoffContract,
    status,
    checkpoint_row: sqlite3.Row | None,
    other_revision_checkpoints: tuple[sqlite3.Row, ...],
) -> HandoffBlockers:
    blockers: list[HandoffBlocker] = []

    if checkpoint_row is not None:
        events = _checkpoint_events(connection, UUID(checkpoint_row["id"]))
        for event in _unresolved_blocker_events(events):
            blockers.append(
                HandoffBlocker(
                    source="checkpoint",
                    code="blocker",
                    message=event["body"],
                    sequence=event["sequence"],
                )
            )

    for other in other_revision_checkpoints:
        blockers.append(
            HandoffBlocker(
                source="checkpoint_revision",
                code="CHECKPOINT_UNDER_OTHER_REVISION",
                subject_id=UUID(other["id"]),
                sequence=None,
                message=(
                    f"Checkpoint {other['id']} ('{other['title']}') is {other['status']} "
                    f"under contract revision {other['contract_revision']}, but revision "
                    f"{contract_section.revision} is the authorised revision. It cannot be "
                    "resumed without an owner decision."
                ),
            )
        )

    if status is not None:
        freshness = evaluate_contract_freshness(connection, contract, status=status)
        for reason in freshness.reasons:
            if reason.severity is not FreshnessSeverity.STALE:
                continue
            blockers.append(
                HandoffBlocker(
                    source="contract_freshness",
                    code=reason.code.value,
                    message=reason.message,
                    subject_id=reason.subject_id,
                )
            )

    for issue in contract_section.validation_errors:
        blockers.append(
            HandoffBlocker(
                source="contract_validation",
                code=issue.code,
                message=issue.message,
                subject_id=issue.subject_id,
            )
        )

    return HandoffBlockers(
        blockers=tuple(blockers),
        statement=(
            None
            if blockers
            else (
                "No checkpoint blocker, stale freshness reason or blocking validation issue exists."
            )
        ),
    )


def _next_actions(
    *,
    has_contract: bool,
    contract_section: HandoffContract,
    checkpoint: HandoffCheckpoint,
    checkpoint_row: sqlite3.Row | None,
    has_candidate: bool,
    acceptance: HandoffAcceptance,
    readiness: AcceptanceReadiness | None = None,
    candidate_is_attached: bool = False,
    withdrawal_available: bool = False,
    stale_revision_checkpoints: tuple[sqlite3.Row, ...] = (),
) -> tuple[HandoffNextAction, ...]:
    checkpoint_status = checkpoint_row["status"] if checkpoint_row is not None else None
    authorized = contract_section.revision_state == "authorized"
    stale = contract_section.freshness_state is FreshnessState.STALE
    can_start = has_contract and authorized and not stale and not checkpoint.exists
    can_attach = authorized and not stale and checkpoint_status == "in_progress"
    attach_reason = "Attachment requires an in-progress checkpoint and a current contract."
    if can_attach:
        attach_reason = (
            "Attach the registered candidate to the in-progress checkpoint."
            if has_candidate
            else "Register and attach the candidate for the in-progress checkpoint."
        )

    actions = (
        HandoffNextAction(
            action="draft_proposal",
            reason=(
                "No implementation contract exists; draft a proposal to describe the "
                "intended engineering change."
                if not has_contract
                else "An implementation contract already exists; revise it instead."
            ),
            available=not has_contract,
        ),
        HandoffNextAction(
            action="start_checkpoint",
            reason=(
                "An authorized contract revision exists and no active checkpoint covers it."
                if can_start
                else (
                    "A checkpoint requires a current, authorized contract revision "
                    "and no active checkpoint."
                )
            ),
            available=can_start,
        ),
        HandoffNextAction(
            action="authorize_draft_contract",
            reason=(
                "A draft contract revision is waiting for owner authorization."
                if contract_section.pending_draft_revision is not None
                else "No draft contract revision is waiting for authorization."
            ),
            available=contract_section.pending_draft_revision is not None,
        ),
        HandoffNextAction(
            action="attach_candidate",
            reason=attach_reason,
            available=can_attach,
        ),
        HandoffNextAction(
            action="draft_contract_revision",
            reason=(
                "The active checkpoint is blocked and may need a revised contract."
                if checkpoint_status == "blocked"
                else "No blocked checkpoint currently requires a contract revision."
            ),
            available=checkpoint_status == "blocked",
        ),
        HandoffNextAction(
            action="revoke_contract",
            reason=(
                "The selected contract revision is stale and no longer describes the graph."
                if stale
                else "The selected contract revision is not stale."
            ),
            available=stale,
        ),
        _acceptance_action(
            acceptance, has_candidate, readiness, checkpoint.exists and not candidate_is_attached
        ),
    )
    if checkpoint_status == "proposed" and withdrawal_available:
        actions = (
            *actions,
            HandoffNextAction(
                action="withdraw_checkpoint",
                reason="The owner may withdraw this proposed plan before requesting a replacement.",
                available=True,
            ),
        )
    if stale_revision_checkpoints:
        stale = stale_revision_checkpoints[0]
        others = len(stale_revision_checkpoints) - 1
        suffix = f" and {others} other checkpoint(s)" if others else ""
        actions = (
            *actions,
            HandoffNextAction(
                action="resolve_stale_revision_checkpoint",
                reason=(
                    f"Checkpoint {stale['id']} ('{stale['title']}') is {stale['status']} "
                    f"under contract revision {stale['contract_revision']}, not the "
                    f"authorised revision {contract_section.revision}{suffix}; the owner "
                    "must decide whether to close it or re-authorise that revision."
                ),
                available=False,
            ),
        )
    return actions[:MAX_HANDOFF_ACTIONS]


def _no_contract_bundle(
    connection: sqlite3.Connection,
    project: HandoffProject,
    statement: str,
    schema_version: int,
) -> EngineeringHandoff:
    acceptance = _acceptance_section(connection, schema_version, None)
    actions = _next_actions(
        has_contract=False,
        contract_section=HandoffContract(exists=False, statement=statement),
        checkpoint=HandoffCheckpoint(exists=False, statement=statement),
        checkpoint_row=None,
        has_candidate=False,
        acceptance=acceptance,
    )
    return EngineeringHandoff(
        project=project,
        approved_context=HandoffApprovedContext(statement=statement),
        contract=HandoffContract(exists=False, statement=statement),
        checkpoint=HandoffCheckpoint(exists=False, statement=statement),
        candidate=HandoffCandidate(exists=False, statement=statement),
        verification=HandoffVerification(statement=statement),
        review=REVIEW_NO_CANDIDATE,
        acceptance=acceptance,
        blockers=HandoffBlockers(statement=statement),
        next_actions=actions,
        no_contract_statement=statement,
    )


def get_engineering_handoff(
    store: ProjectStore,
    contract_id: UUID | None = None,
) -> EngineeringHandoff:
    """Return the engineering context a fresh session needs, in one read.

    Everything is assembled inside one ``BEGIN`` snapshot and nothing is
    written. An explicit ``contract_id`` selects that contract's highest
    authorized revision, or its current revision when no authorized revision
    exists. Without an id, the most recently authorized contract that has a
    non-terminal checkpoint is selected; otherwise the most recently authorized
    contract. Ties break on contract id ascending, and authorization times sort
    newest first with nulls last.

    The result is an index: record bodies are never included, record and event
    lists are bounded with explicit omitted counts, and every empty section
    states why it is empty. Reviews are reported for the selected candidate with
    their active blocking findings. When the schema supports acceptance records,
    the report says whether the current candidate is accepted, with the accepting
    owner, time, pinned commit and acceptance drift; below schema 20 it names the
    schema limitation.
    """

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_version = require_schema_version(
            connection,
            feature=_FEATURE,
            minimum=_MINIMUM_SCHEMA,
        )
        project = _project_section(connection, schema_version)

        selected = _select_contract(connection, contract_id)
        if selected is None:
            if contract_id is not None:
                statement = f"No implementation contract exists with id {contract_id}."
            else:
                statement = (
                    "No implementation contract has an authorized revision; "
                    "draft a proposal to describe the intended change."
                )
            return _no_contract_bundle(connection, project, statement, schema_version)

        selected_contract_id, selected_revision = selected
        contract = load_contract_document(
            connection,
            selected_contract_id,
            selected_revision,
        )
        status = load_contract_revision_status(
            connection,
            selected_contract_id,
            selected_revision,
        )

        approved_context = _approved_context(contract)
        contract_section = _contract_section(connection, contract, status)
        checkpoint_section, checkpoint_row = _checkpoint_section(
            connection,
            contract,
            status.revision,
        )
        other_revision_checkpoints = _select_other_revision_checkpoints(
            connection,
            contract.id,
            status.revision,
        )
        candidate_section, candidate_row = _candidate_section(
            connection,
            contract,
            status.revision,
            checkpoint_row,
        )
        verification = _verification_section(connection, contract, candidate_row)
        review = _review_section(connection, schema_version, candidate_row)
        acceptance = _acceptance_section(connection, schema_version, candidate_row)
        readiness = (
            readiness_for_connection(connection, UUID(candidate_row["id"]))
            if candidate_row is not None and acceptance.available and not acceptance.present
            else None
        )
        blockers = _blockers_section(
            connection,
            contract,
            contract_section,
            status,
            checkpoint_row,
            other_revision_checkpoints,
        )
        next_actions = _next_actions(
            has_contract=True,
            contract_section=contract_section,
            checkpoint=checkpoint_section,
            checkpoint_row=checkpoint_row,
            has_candidate=candidate_row is not None,
            acceptance=acceptance,
            readiness=readiness,
            candidate_is_attached=candidate_section.is_attached_to_checkpoint,
            withdrawal_available=schema_version >= WITHDRAWAL_SCHEMA,
            stale_revision_checkpoints=other_revision_checkpoints,
        )

    return EngineeringHandoff(
        project=project,
        approved_context=approved_context,
        contract=contract_section,
        checkpoint=checkpoint_section,
        candidate=candidate_section,
        verification=verification,
        review=review,
        acceptance=acceptance,
        blockers=blockers,
        next_actions=next_actions,
        no_contract_statement=None,
    )
