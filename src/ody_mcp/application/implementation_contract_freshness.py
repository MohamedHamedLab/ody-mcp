"""Derived, read-only implementation-contract freshness.

Freshness answers "does the recorded contract still describe the engineering
knowledge it was authorized against?" It is derived on every read and is never
stored. Only changes that are actually connected to the contract's scoped
records, constraining decisions or incident relationships affect the result;
unrelated graph activity is ignored.

Only checks that are possible today are performed. Repository baseline
evaluation uses the Git adapter. Verification coverage still needs a
capability that does not exist yet and is reported as ``not_checked``; it never
changes the state.
"""

import sqlite3
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.implementation import ContractRevisionStatus, ImplementationContract
from ..domain.knowledge import Behavior, classify_criterion_changes
from ..integrations.git import (
    GitNotARepositoryError,
    commit_exists,
    resolve_repository_root,
)
from ..knowledge_store import KnowledgeStoreError, load_record
from .implementation_baseline import load_contract_baseline


class FreshnessState(StrEnum):
    FRESH = "fresh"
    REVIEW_REQUIRED = "review_required"
    STALE = "stale"


class FreshnessSeverity(StrEnum):
    STALE = "stale"
    REVIEW_REQUIRED = "review_required"
    NOT_CHECKED = "not_checked"


class FreshnessReasonCode(StrEnum):
    AUTHORIZATION_REVOKED = "AUTHORIZATION_REVOKED"
    AUTHORIZATION_SUPERSEDED = "AUTHORIZATION_SUPERSEDED"
    SCOPED_RECORD_SUPERSEDED = "SCOPED_RECORD_SUPERSEDED"
    SCOPED_RECORD_MISSING = "SCOPED_RECORD_MISSING"
    CONSTRAINING_DECISION_CHANGED = "CONSTRAINING_DECISION_CHANGED"
    INCIDENT_RELATIONSHIP_RETIRED = "INCIDENT_RELATIONSHIP_RETIRED"
    SCOPE_ACCEPTANCE_CRITERIA_CHANGED = "SCOPE_ACCEPTANCE_CRITERIA_CHANGED"
    LEGACY_GRAPH_ATTRIBUTION = "LEGACY_GRAPH_ATTRIBUTION"
    REPOSITORY_BASELINE_UNCHECKED = "REPOSITORY_BASELINE_UNCHECKED"
    BASELINE_COMMIT_EXISTENCE_UNCHECKED = "BASELINE_COMMIT_EXISTENCE_UNCHECKED"
    VERIFICATION_COVERAGE_UNCHECKED = "VERIFICATION_COVERAGE_UNCHECKED"


class FreshnessReason(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: FreshnessReasonCode
    severity: FreshnessSeverity
    subject_id: UUID | None = None
    message: str


class ContractFreshness(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    state: FreshnessState
    reasons: tuple[FreshnessReason, ...]


_SEVERITY_RANK = {
    FreshnessSeverity.STALE: 0,
    FreshnessSeverity.REVIEW_REQUIRED: 1,
    FreshnessSeverity.NOT_CHECKED: 2,
}

_NOT_CHECKED_REASONS = (
    FreshnessReason(
        code=FreshnessReasonCode.VERIFICATION_COVERAGE_UNCHECKED,
        severity=FreshnessSeverity.NOT_CHECKED,
        subject_id=None,
        message="Verification coverage was not checked (Phase 5).",
    ),
)


def _reason(
    code: FreshnessReasonCode,
    severity: FreshnessSeverity,
    subject_id: UUID | None,
    message: str,
) -> FreshnessReason:
    return FreshnessReason(
        code=code,
        severity=severity,
        subject_id=subject_id,
        message=message,
    )


def _sort_key(reason: FreshnessReason) -> tuple[int, str, str, str]:
    return (
        _SEVERITY_RANK[reason.severity],
        reason.code.value,
        str(reason.subject_id or ""),
        reason.message,
    )


def _record_graph_revision(
    connection: sqlite3.Connection,
    record_id: UUID,
    revision: int,
) -> int | None:
    row = connection.execute(
        """
        SELECT graph_revision
        FROM engineering_record_revisions
        WHERE record_id = ? AND revision = ?
        """,
        (str(record_id), revision),
    ).fetchone()

    return row["graph_revision"] if row is not None else None


def _has_graph_attribution(connection: sqlite3.Connection, record_id: UUID) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM engineering_record_revisions
        WHERE record_id = ?
          AND graph_revision IS NOT NULL
        LIMIT 1
        """,
        (str(record_id),),
    ).fetchone()

    return row is not None


def _check_scoped_records(
    connection: sqlite3.Connection,
    contract: ImplementationContract,
    reasons: list[FreshnessReason],
) -> None:
    for record in sorted(contract.scope.records, key=lambda item: str(item.id)):
        try:
            load_record(connection, record.id, record.revision)
        except KnowledgeStoreError:
            reasons.append(
                _reason(
                    FreshnessReasonCode.SCOPED_RECORD_MISSING,
                    FreshnessSeverity.STALE,
                    record.id,
                    (
                        f"Scoped revision {record.revision} of record {record.id} does "
                        "not exist or cannot be decoded."
                    ),
                )
            )
            continue

        try:
            latest = load_record(connection, record.id)
        except KnowledgeStoreError:
            reasons.append(
                _reason(
                    FreshnessReasonCode.SCOPED_RECORD_MISSING,
                    FreshnessSeverity.STALE,
                    record.id,
                    f"Scoped record {record.id} does not exist or cannot be decoded.",
                )
            )
            continue

        if latest.revision != record.revision:
            reasons.append(
                _reason(
                    FreshnessReasonCode.SCOPED_RECORD_SUPERSEDED,
                    FreshnessSeverity.STALE,
                    record.id,
                    (
                        f"Scoped record {record.id} has a newer revision "
                        f"({latest.revision}) than the contracted revision "
                        f"({record.revision})."
                    ),
                )
            )

        if _record_graph_revision(connection, record.id, record.revision) is None:
            reasons.append(
                _reason(
                    FreshnessReasonCode.LEGACY_GRAPH_ATTRIBUTION,
                    FreshnessSeverity.REVIEW_REQUIRED,
                    record.id,
                    (
                        f"Scoped revision {record.revision} of record {record.id} predates "
                        "schema-9 graph attribution and must be reviewed rather than "
                        "treated as unchanged."
                    ),
                )
            )

        if isinstance(record, Behavior) and isinstance(latest, Behavior):
            changes = classify_criterion_changes(record, latest)
            affected = changes.added + changes.removed + changes.meaning_changed

            if affected:
                criterion_ids = ", ".join(str(change.criterion_id) for change in affected)
                reasons.append(
                    _reason(
                        FreshnessReasonCode.SCOPE_ACCEPTANCE_CRITERIA_CHANGED,
                        FreshnessSeverity.REVIEW_REQUIRED,
                        record.id,
                        (
                            f"Acceptance criteria for behavior {record.id} changed since "
                            f"the contracted revision: {criterion_ids}."
                        ),
                    )
                )


def _check_constraining_decisions(
    connection: sqlite3.Connection,
    contract: ImplementationContract,
    reasons: list[FreshnessReason],
) -> None:
    scoped_ids = tuple(str(record.id) for record in contract.scope.records)
    if not scoped_ids:
        return

    placeholders = ", ".join("?" for _ in scoped_ids)
    rows = connection.execute(
        f"""
        SELECT source_id, target_id
        FROM engineering_relationships
        WHERE kind = 'constrains'
          AND retired_at_revision IS NULL
          AND target_id IN ({placeholders})
        ORDER BY source_id, target_id
        """,
        scoped_ids,
    ).fetchall()

    seen: set[UUID] = set()

    for row in rows:
        decision_id = UUID(row["source_id"])

        if decision_id in seen:
            continue

        seen.add(decision_id)

        try:
            baseline = load_record(
                connection,
                decision_id,
                at_graph_revision=contract.authorized_graph_revision,
            )
        except KnowledgeStoreError:
            if _has_graph_attribution(connection, decision_id):
                message = (
                    f"Constraining decision {decision_id} cannot be established at the "
                    f"contract's authorization graph revision "
                    f"({contract.authorized_graph_revision})."
                )
            else:
                message = (
                    f"Constraining decision {decision_id} predates schema-9 graph "
                    "attribution, so its state at the contract's authorization baseline "
                    "cannot be established; instead of treating it as unchanged, review "
                    "it against the contract."
                )

            reasons.append(
                _reason(
                    FreshnessReasonCode.CONSTRAINING_DECISION_CHANGED,
                    FreshnessSeverity.REVIEW_REQUIRED,
                    decision_id,
                    message,
                )
            )
            continue

        try:
            latest = load_record(connection, decision_id)
        except KnowledgeStoreError:
            reasons.append(
                _reason(
                    FreshnessReasonCode.CONSTRAINING_DECISION_CHANGED,
                    FreshnessSeverity.REVIEW_REQUIRED,
                    decision_id,
                    f"Constraining decision {decision_id} is no longer available.",
                )
            )
            continue

        if latest.revision != baseline.revision:
            reasons.append(
                _reason(
                    FreshnessReasonCode.CONSTRAINING_DECISION_CHANGED,
                    FreshnessSeverity.REVIEW_REQUIRED,
                    decision_id,
                    (
                        f"Constraining decision {decision_id} moved from revision "
                        f"{baseline.revision} to {latest.revision} after the contract was "
                        f"authorized at graph revision "
                        f"{contract.authorized_graph_revision}."
                    ),
                )
            )


def _check_incident_relationships(
    connection: sqlite3.Connection,
    contract: ImplementationContract,
    reasons: list[FreshnessReason],
) -> None:
    scoped_ids = tuple(str(record.id) for record in contract.scope.records)
    if not scoped_ids:
        return

    placeholders = ", ".join("?" for _ in scoped_ids)
    rows = connection.execute(
        f"""
        SELECT id
        FROM engineering_relationships
        WHERE (source_id IN ({placeholders}) OR target_id IN ({placeholders}))
          AND introduced_at_revision <= ?
          AND retired_at_revision IS NOT NULL
          AND retired_at_revision > ?
        ORDER BY id
        """,
        (
            *scoped_ids,
            *scoped_ids,
            contract.authorized_graph_revision,
            contract.authorized_graph_revision,
        ),
    ).fetchall()

    for row in rows:
        relationship_id = UUID(row["id"])
        reasons.append(
            _reason(
                FreshnessReasonCode.INCIDENT_RELATIONSHIP_RETIRED,
                FreshnessSeverity.REVIEW_REQUIRED,
                relationship_id,
                (
                    f"Relationship {relationship_id} incident to the contracted scope "
                    f"was retired after the contract was authorized at graph revision "
                    f"{contract.authorized_graph_revision}."
                ),
            )
        )


def _authorization_reasons(status: ContractRevisionStatus) -> list[FreshnessReason]:
    """Name a revision whose authorization no longer permits work."""

    if status.state == "revoked":
        details: list[str] = []
        if status.revoked_by is not None:
            details.append(f"by {status.revoked_by}")
        if status.revoked_at is not None:
            details.append(f"at {status.revoked_at.isoformat()}")
        if status.revocation_reason is not None:
            details.append(f"for reason: {status.revocation_reason}")
        suffix = f" ({', '.join(details)})" if details else ""
        return [
            _reason(
                FreshnessReasonCode.AUTHORIZATION_REVOKED,
                FreshnessSeverity.STALE,
                None,
                (
                    f"Contract revision {status.revision} does not authorize work "
                    f"because its authorization was revoked{suffix}."
                ),
            )
        ]

    if status.state == "superseded":
        if status.superseded_by_revision is not None:
            message = (
                f"Contract revision {status.revision} does not authorize work because "
                f"it was superseded by revision {status.superseded_by_revision}."
            )
        else:
            message = (
                f"Contract revision {status.revision} does not authorize work because "
                "it was superseded by a newer authorized revision."
            )
        return [
            _reason(
                FreshnessReasonCode.AUTHORIZATION_SUPERSEDED,
                FreshnessSeverity.STALE,
                None,
                message,
            )
        ]

    return []


def _repository_baseline_reasons(
    connection: sqlite3.Connection,
    contract: ImplementationContract,
    status: ContractRevisionStatus | None,
    reasons: list[FreshnessReason],
) -> None:
    """Evaluate the recorded repository baseline on every read.

    A contract whose baseline is unknown is never treated as clean. The
    baseline facts were captured when the revision was authorized; this check
    only observes whether they still describe a resolvable repository and
    commit. It writes nothing.
    """

    baseline = status.baseline if status is not None else None
    if status is not None and baseline is None:
        baseline = load_contract_baseline(connection, contract.id, status.revision)

    if (
        baseline is None
        or not baseline.captured
        or baseline.repository_root is None
        or baseline.dirty is None
    ):
        reasons.append(
            _reason(
                FreshnessReasonCode.REPOSITORY_BASELINE_UNCHECKED,
                FreshnessSeverity.REVIEW_REQUIRED,
                None,
                (
                    "The contract revision has no known repository baseline, so whether "
                    "the recorded scope still describes the repository cannot be "
                    "established. An unknown baseline is never clean."
                ),
            )
        )
        return

    try:
        repository_root = resolve_repository_root(baseline.repository_root)
    except GitNotARepositoryError:
        reasons.append(
            _reason(
                FreshnessReasonCode.REPOSITORY_BASELINE_UNCHECKED,
                FreshnessSeverity.REVIEW_REQUIRED,
                None,
                (
                    f"The recorded repository root {baseline.repository_root!r} no longer "
                    "resolves to a Git worktree, so the recorded scope cannot be checked "
                    "against it. An unresolvable repository is never clean."
                ),
            )
        )
        return

    if baseline.baseline_commit is None or not commit_exists(
        repository_root, baseline.baseline_commit
    ):
        reasons.append(
            _reason(
                FreshnessReasonCode.BASELINE_COMMIT_EXISTENCE_UNCHECKED,
                FreshnessSeverity.REVIEW_REQUIRED,
                None,
                (
                    "The recorded baseline commit "
                    f"{baseline.baseline_commit!r} no longer exists in "
                    f"{baseline.repository_root!r}, so the recorded scope cannot be "
                    "checked against it. A missing baseline is never clean."
                ),
            )
        )


def evaluate_contract_freshness(
    connection: sqlite3.Connection,
    contract: ImplementationContract,
    *,
    status: ContractRevisionStatus | None = None,
) -> ContractFreshness:
    """Derive the freshness of a contract from the current engineering graph.

    This function is read-only: it issues only SELECT statements and writes
    nothing. The result is computed on every call, never persisted, and does
    not advance the graph revision.

    ``status`` carries the stored lifecycle facts of the revision being
    reported. A revoked or superseded revision is stale, because it can no
    longer authorize work, even when its scope still matches the graph.
    """

    reasons: list[FreshnessReason] = []

    if status is not None:
        reasons.extend(_authorization_reasons(status))

    _repository_baseline_reasons(connection, contract, status, reasons)
    _check_scoped_records(connection, contract, reasons)
    _check_constraining_decisions(connection, contract, reasons)
    _check_incident_relationships(connection, contract, reasons)

    reasons.extend(_NOT_CHECKED_REASONS)
    reasons.sort(key=_sort_key)

    if any(reason.severity is FreshnessSeverity.STALE for reason in reasons):
        state = FreshnessState.STALE
    elif any(reason.severity is FreshnessSeverity.REVIEW_REQUIRED for reason in reasons):
        state = FreshnessState.REVIEW_REQUIRED
    else:
        state = FreshnessState.FRESH

    return ContractFreshness(state=state, reasons=tuple(reasons))
