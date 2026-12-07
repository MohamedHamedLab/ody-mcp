import sqlite3
from collections.abc import Sequence
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from ..domain.evidence import RecordedEvidence, SourceCommit, VerificationOutcome
from ..domain.implementation import ImplementationRecord
from ..domain.knowledge import AcceptanceCriterion, Behavior
from ..evidence_store import decode_evidence
from ..migrations import get_schema_version


class VerificationStatus(StrEnum):
    """Derived verification status for a record or an aggregate of records."""

    NOT_VERIFIED = "not_verified"
    PARTIALLY_VERIFIED = "partially_verified"
    FAILED = "failed"
    VERIFIED = "verified"
    BLOCKED = "blocked"
    STALE = "stale"


class RecordProgress(BaseModel):
    """Verification progress derived from recorded evidence for one exact revision.

    The status is derived, not recorded. Observations are the applicable evidence
    entries (matching the record revision and requested commit), newest first.
    Observations with the same method are grouped together rather than collapsed,
    so a later pass cannot hide an earlier failure or block. Stale evidence belongs
    to another revision or commit and is reported alongside, without overriding
    applicable verification.
    """

    record_id: UUID
    record_revision: int
    status: VerificationStatus
    latest_evidence: RecordedEvidence | None = None
    observations: list[RecordedEvidence] = Field(default_factory=list)
    observations_by_method: dict[str, list[RecordedEvidence]] = Field(
        default_factory=dict
    )
    stale_evidence: list[RecordedEvidence] = Field(default_factory=list)
    covered_criterion_ids: list[UUID] = Field(default_factory=list)
    uncovered_criteria: list[AcceptanceCriterion] = Field(default_factory=list)


def aggregate_status(progress: Sequence[RecordProgress]) -> VerificationStatus:
    """Derive an aggregate status using the same rules everywhere.

    Precedence: any failure first, then any block, then a fully verified scope,
    then partial verification, then stale evidence, otherwise not verified.
    An empty scope is not verified.
    """

    statuses = [item.status for item in progress]
    if not statuses:
        return VerificationStatus.NOT_VERIFIED
    if VerificationStatus.FAILED in statuses:
        return VerificationStatus.FAILED
    if VerificationStatus.BLOCKED in statuses:
        return VerificationStatus.BLOCKED
    if all(status is VerificationStatus.VERIFIED for status in statuses):
        return VerificationStatus.VERIFIED
    if any(
        status in (VerificationStatus.VERIFIED, VerificationStatus.PARTIALLY_VERIFIED)
        for status in statuses
    ):
        return VerificationStatus.PARTIALLY_VERIFIED
    if VerificationStatus.STALE in statuses:
        return VerificationStatus.STALE
    return VerificationStatus.NOT_VERIFIED


def _covered_and_uncovered(
    record: ImplementationRecord, observations: Sequence[RecordedEvidence]
) -> tuple[list[UUID], list[AcceptanceCriterion]]:
    if not isinstance(record, Behavior):
        return [], []

    own_criteria = {criterion.id for criterion in record.acceptance_criteria}
    covered: set[UUID] = set()
    for evidence in observations:
        if (
            evidence.verification is not None
            and evidence.verification.outcome is VerificationOutcome.PASSED
        ):
            covered |= (
                set(evidence.verification.acceptance_criterion_ids) & own_criteria
            )
    covered_ids = [
        criterion.id
        for criterion in record.acceptance_criteria
        if criterion.id in covered
    ]
    uncovered = [
        criterion
        for criterion in record.acceptance_criteria
        if criterion.id not in covered
    ]
    return covered_ids, uncovered


def record_progress(
    connection: sqlite3.Connection,
    record: ImplementationRecord,
    source_commit: SourceCommit | None,
    evidence_available: bool,
    *,
    contract_id: UUID | None = None,
) -> RecordProgress:
    """Derive verification progress for one record revision and commit.

    The status is derived from observations, never from a previously recorded
    rollup. A record is verified only when every acceptance criterion in scope has
    a passing observation at the exact record revision and commit. Evidence for
    another revision or commit is stale. When no commit is requested, or when
    evidence storage is unavailable, the status is not verified.
    """

    progress = RecordProgress(
        record_id=record.id,
        record_revision=record.revision,
        status=VerificationStatus.NOT_VERIFIED,
    )
    if not evidence_available:
        progress.uncovered_criteria = _covered_and_uncovered(record, ())[1]
        return progress

    contract_filter = " AND contract_id = ?" if contract_id is not None else ""
    contract_params = (str(contract_id),) if contract_id is not None else ()
    identity = (
        "payload, id, record_id, record_revision, source_commit, contract_id"
        if get_schema_version(connection) >= 7
        else "payload, id, record_id, record_revision, source_commit, "
        "NULL AS contract_id"
    )
    rows = connection.execute(
        f"""
        SELECT {identity}
        FROM implementation_evidence
        WHERE record_id = ?{contract_filter}
        ORDER BY recorded_at DESC, id DESC
        """,
        (str(record.id), *contract_params),
    ).fetchall()
    decoded = [decode_evidence(row["payload"], row=row) for row in rows]
    progress.latest_evidence = decoded[0] if decoded else None

    if source_commit is None:
        progress.uncovered_criteria = _covered_and_uncovered(record, ())[1]
        return progress

    applicable = [
        evidence
        for evidence in decoded
        if evidence.record_revision == record.revision
        and evidence.source_commit == source_commit
    ]
    applicable_ids = {evidence.id for evidence in applicable}
    stale = [evidence for evidence in decoded if evidence.id not in applicable_ids]

    if not applicable:
        if stale:
            progress.status = VerificationStatus.STALE
            progress.latest_evidence = stale[0]
        else:
            progress.status = VerificationStatus.NOT_VERIFIED
            progress.latest_evidence = None
        progress.stale_evidence = stale
        progress.uncovered_criteria = _covered_and_uncovered(record, ())[1]
        return progress

    progress.observations = applicable
    progress.stale_evidence = stale
    progress.latest_evidence = applicable[0]

    verification = [
        evidence for evidence in applicable if evidence.verification is not None
    ]
    by_method: dict[str, list[RecordedEvidence]] = {}
    for evidence in verification:
        by_method.setdefault(evidence.verification.method, []).append(evidence)
    progress.observations_by_method = by_method

    covered_ids, uncovered = _covered_and_uncovered(record, verification)
    progress.covered_criterion_ids = covered_ids
    progress.uncovered_criteria = uncovered

    outcomes = {evidence.verification.outcome for evidence in verification}
    if VerificationOutcome.FAILED in outcomes:
        progress.status = VerificationStatus.FAILED
    elif VerificationOutcome.BLOCKED in outcomes:
        progress.status = VerificationStatus.BLOCKED
    elif isinstance(record, Behavior):
        if not uncovered:
            progress.status = VerificationStatus.VERIFIED
        elif covered_ids:
            progress.status = VerificationStatus.PARTIALLY_VERIFIED
        else:
            progress.status = VerificationStatus.NOT_VERIFIED
    elif any(
        evidence.verification.outcome is VerificationOutcome.PASSED
        for evidence in verification
    ):
        progress.status = VerificationStatus.VERIFIED
    else:
        progress.status = VerificationStatus.NOT_VERIFIED

    return progress
