import sqlite3
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from ..domain.evidence import RecordedEvidence, SourceCommit, VerificationOutcome
from ..domain.implementation import ImplementationRecord
from ..evidence_store import decode_evidence
from ..migrations import get_schema_version


class ProgressStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    IMPLEMENTATION_RECORDED = "implementation_recorded"
    NO_EVIDENCE = "no_evidence"
    EVIDENCE_OUT_OF_SCOPE = "evidence_out_of_scope"
    EVIDENCE_UNAVAILABLE = "evidence_unavailable"
    COMMIT_REQUIRED = "commit_required"
    INCOMPLETE_SPECIFICATION = "incomplete_specification"
    INCOMPLETE_VERIFICATION = "incomplete_verification"


class RecordProgress(BaseModel):
    record_id: UUID
    record_revision: int
    status: ProgressStatus
    latest_evidence: RecordedEvidence | None = None
    latest_verifications_by_method: list[RecordedEvidence] = Field(default_factory=list)


def record_progress(
    connection: sqlite3.Connection,
    record: ImplementationRecord,
    source_commit: SourceCommit | None,
    evidence_available: bool,
    *,
    contract_id: UUID | None = None,
) -> RecordProgress:
    progress = RecordProgress(
        record_id=record.id,
        record_revision=record.revision,
        status=ProgressStatus.EVIDENCE_UNAVAILABLE,
    )
    if not evidence_available:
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
        WHERE record_id = ? AND record_revision = ?
          AND (? IS NULL OR source_commit = ?)
          {contract_filter}
        ORDER BY recorded_at DESC, id DESC
        """,
        (
            str(record.id),
            record.revision,
            source_commit,
            source_commit,
            *contract_params,
        ),
    )
    first = rows.fetchone()
    if first is None:
        other = connection.execute(
            f"""
            SELECT {identity}
            FROM implementation_evidence
            WHERE record_id = ?{contract_filter}
            ORDER BY record_revision DESC, recorded_at DESC, id DESC
            LIMIT 1
            """,
            (str(record.id), *contract_params),
        ).fetchone()
        progress.status = ProgressStatus.NO_EVIDENCE
        if other is not None:
            progress.status = ProgressStatus.EVIDENCE_OUT_OF_SCOPE
            progress.latest_evidence = decode_evidence(other["payload"], row=other)
        return progress

    latest = decode_evidence(first["payload"], row=first)
    progress.latest_evidence = latest
    if source_commit is None:
        progress.status = ProgressStatus.COMMIT_REQUIRED
        return progress

    by_method: dict[str, RecordedEvidence] = {}
    if latest.verification is not None:
        by_method[latest.verification.method] = latest
    for row in rows:
        evidence = decode_evidence(row["payload"], row=row)
        if evidence.verification is not None:
            by_method.setdefault(evidence.verification.method, evidence)
    progress.latest_verifications_by_method = list(by_method.values())
    outcomes = {
        entry.verification.outcome
        for entry in by_method.values()
        if entry.verification is not None
    }
    if VerificationOutcome.FAILED in outcomes:
        progress.status = ProgressStatus.FAILED
    elif VerificationOutcome.BLOCKED in outcomes:
        progress.status = ProgressStatus.BLOCKED
    elif VerificationOutcome.PASSED in outcomes:
        progress.status = ProgressStatus.PASSED
    else:
        progress.status = ProgressStatus.IMPLEMENTATION_RECORDED
    return progress
