"""Read-only acceptance readiness and candidate drift.

Readiness answers one bounded question: "is any known blocker recorded against
this candidate?" It derives every condition from facts that already exist — the
contract revision's lifecycle, derived contract freshness, the candidate's stored
scope verdict, derived verification coverage, reviews and findings. It never
executes the checks itself and never changes the graph.

Eligibility means no known blocker was found. It never means the work is
correct: evidence provenance is caller-asserted, identities are unauthenticated
and Ody did not run the tests, scans or builds.

Drift answers a second question: "do the facts pinned by the contract still
hold?" It reports whether unrelated activity left the contract current, whether
a connected change requires review, or whether a pinned fact is now stale. Drift
never changes eligibility.
"""

import sqlite3
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.implementation import ContractRevisionStatus, ImplementationContract
from ..domain.knowledge import Behavior
from ..domain.reviews import OPEN_FINDING_STATUSES
from ..implementation_store import load_contract_document, load_contract_revision_status
from ..integrations.git import (
    GitNotARepositoryError,
    commit_exists,
    resolve_repository_root,
)
from ..store import ProjectStore, require_schema_version
from .implementation_candidates import (
    _CANDIDATE_COLUMNS,
    ImplementationCandidateNotFoundError,
    _candidate_from_row,
)
from .implementation_contract_freshness import (
    ContractFreshness,
    FreshnessReasonCode,
    FreshnessState,
    evaluate_contract_freshness,
)
from .implementation_reviews import (
    load_findings_for_candidate,
    load_reviews_for_candidate,
)
from .verification_status import VerificationStatus, record_progress

_FEATURE = "Acceptance readiness"
_MINIMUM_SCHEMA = 19

MEANING = "Eligible means no known blocker was found. It does not mean the work is correct."


class ReadinessSeverity(StrEnum):
    BLOCKING = "blocking"
    ADVISORY = "advisory"
    NOT_CHECKED = "not_checked"


class ReadinessCode(StrEnum):
    CONTRACT_NOT_AUTHORIZED = "CONTRACT_NOT_AUTHORIZED"
    CONTRACT_REVOKED = "CONTRACT_REVOKED"
    CONTRACT_SUPERSEDED = "CONTRACT_SUPERSEDED"
    CONTRACT_FRESHNESS_STALE = "CONTRACT_FRESHNESS_STALE"
    CONTRACT_FRESHNESS_REVIEW_REQUIRED = "CONTRACT_FRESHNESS_REVIEW_REQUIRED"
    SCOPE_VIOLATIONS = "SCOPE_VIOLATIONS"
    SCOPE_UNCHECKED = "SCOPE_UNCHECKED"
    CRITERIA_UNCOVERED = "CRITERIA_UNCOVERED"
    CRITERIA_PARTIALLY_COVERED = "CRITERIA_PARTIALLY_COVERED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    VERIFICATION_BLOCKED = "VERIFICATION_BLOCKED"
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    BLOCKING_FINDINGS_OPEN = "BLOCKING_FINDINGS_OPEN"
    PRIOR_REVIEW_RISK_WAIVER = "PRIOR_REVIEW_RISK_WAIVER"
    NON_BLOCKING_FINDINGS_OPEN = "NON_BLOCKING_FINDINGS_OPEN"
    REVIEW_MISSING = "REVIEW_MISSING"
    BASELINE_UNKNOWN = "BASELINE_UNKNOWN"
    ODY_DID_NOT_EXECUTE_CHECKS = "ODY_DID_NOT_EXECUTE_CHECKS"
    EVIDENCE_PROVENANCE_CALLER_ASSERTED = "EVIDENCE_PROVENANCE_CALLER_ASSERTED"
    IDENTITIES_UNAUTHENTICATED = "IDENTITIES_UNAUTHENTICATED"


class DriftState(StrEnum):
    CURRENT = "current"
    REVIEW_REQUIRED = "review_required"
    STALE = "stale"


class DriftSeverity(StrEnum):
    STALE = "stale"
    REVIEW_REQUIRED = "review_required"


class DriftReasonCode(StrEnum):
    AUTHORIZATION_REVOKED = "AUTHORIZATION_REVOKED"
    AUTHORIZATION_SUPERSEDED = "AUTHORIZATION_SUPERSEDED"
    SCOPED_RECORD_SUPERSEDED = "SCOPED_RECORD_SUPERSEDED"
    SCOPED_RECORD_MISSING = "SCOPED_RECORD_MISSING"
    CONSTRAINING_DECISION_CHANGED = "CONSTRAINING_DECISION_CHANGED"
    INCIDENT_RELATIONSHIP_RETIRED = "INCIDENT_RELATIONSHIP_RETIRED"
    CANDIDATE_COMMIT_MISSING = "CANDIDATE_COMMIT_MISSING"
    REPOSITORY_UNKNOWN = "REPOSITORY_UNKNOWN"


class ReadinessIssue(BaseModel):
    """One derived condition affecting a candidate's known readiness."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: str
    code: ReadinessCode
    severity: ReadinessSeverity
    message: str
    subject_id: UUID | None = None


class DriftReason(BaseModel):
    """One structured reason a candidate's pinned facts no longer hold."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: DriftReasonCode
    severity: DriftSeverity
    subject_id: UUID | None = None
    message: str


class CandidateDrift(BaseModel):
    """Whether the facts pinned by a candidate's contract still hold."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: DriftState
    reasons: tuple[DriftReason, ...] = ()


class AcceptanceDrift(BaseModel):
    """Whether the facts pinned by an owner acceptance still hold."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: DriftState
    reasons: tuple[DriftReason, ...] = ()


class AcceptanceReadiness(BaseModel):
    """Derived readiness for one candidate, with its own drift observation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: UUID
    contract_id: UUID
    contract_revision: int
    eligible: bool
    blocking: tuple[ReadinessIssue, ...] = ()
    advisory: tuple[ReadinessIssue, ...] = ()
    not_checked: tuple[ReadinessIssue, ...] = ()
    checked_at_graph_revision: int
    drift: CandidateDrift
    acceptance_drift: AcceptanceDrift | None = None
    meaning: str = MEANING


_SEVERITY_RANK = {
    ReadinessSeverity.BLOCKING: 0,
    ReadinessSeverity.ADVISORY: 1,
    ReadinessSeverity.NOT_CHECKED: 2,
}

_DRIFT_SEVERITY_RANK = {
    DriftSeverity.STALE: 0,
    DriftSeverity.REVIEW_REQUIRED: 1,
}

# Freshness reasons that also describe the candidate's pinned facts. Reasons that
# only report an unchecked boundary or a legacy-attribution limitation are not
# drift: they never say a pinned fact changed.
_DRIFT_TRANSLATION = {
    FreshnessReasonCode.AUTHORIZATION_REVOKED: DriftSeverity.STALE,
    FreshnessReasonCode.AUTHORIZATION_SUPERSEDED: DriftSeverity.STALE,
    FreshnessReasonCode.SCOPED_RECORD_SUPERSEDED: DriftSeverity.STALE,
    FreshnessReasonCode.SCOPED_RECORD_MISSING: DriftSeverity.STALE,
    FreshnessReasonCode.CONSTRAINING_DECISION_CHANGED: DriftSeverity.REVIEW_REQUIRED,
    FreshnessReasonCode.INCIDENT_RELATIONSHIP_RETIRED: DriftSeverity.REVIEW_REQUIRED,
}

_NOT_CHECKED_ISSUES = (
    ReadinessIssue(
        category="boundary",
        code=ReadinessCode.ODY_DID_NOT_EXECUTE_CHECKS,
        severity=ReadinessSeverity.NOT_CHECKED,
        message=(
            "Ody derived this result from recorded facts. It did not run tests, scans or builds."
        ),
        subject_id=None,
    ),
    ReadinessIssue(
        category="boundary",
        code=ReadinessCode.EVIDENCE_PROVENANCE_CALLER_ASSERTED,
        severity=ReadinessSeverity.NOT_CHECKED,
        message=(
            "Evidence provenance is asserted by the caller; Ody did not observe the "
            "reported run independently."
        ),
        subject_id=None,
    ),
    ReadinessIssue(
        category="boundary",
        code=ReadinessCode.IDENTITIES_UNAUTHENTICATED,
        severity=ReadinessSeverity.NOT_CHECKED,
        message=(
            "Approver and reviewer names are unverified local input, not an authenticated identity."
        ),
        subject_id=None,
    ),
)


def _issue(
    category: str,
    code: ReadinessCode,
    severity: ReadinessSeverity,
    message: str,
    subject_id: UUID | None = None,
) -> ReadinessIssue:
    return ReadinessIssue(
        category=category,
        code=code,
        severity=severity,
        message=message,
        subject_id=subject_id,
    )


def _issue_sort_key(issue: ReadinessIssue) -> tuple[int, str, str, str, str]:
    return (
        _SEVERITY_RANK[issue.severity],
        issue.category,
        issue.code.value,
        str(issue.subject_id or ""),
        issue.message,
    )


def _load_candidate(connection: sqlite3.Connection, candidate_id: UUID):
    row = connection.execute(
        f"SELECT {', '.join(_CANDIDATE_COLUMNS)} FROM implementation_candidates WHERE id = ?",
        (str(candidate_id),),
    ).fetchone()
    if row is None:
        raise ImplementationCandidateNotFoundError(
            f"Implementation candidate not found: {candidate_id}"
        )
    return _candidate_from_row(row)


def _contract_issues(
    status: ContractRevisionStatus,
    contract: ImplementationContract,
) -> list[ReadinessIssue]:
    if status.state == "draft":
        return [
            _issue(
                "contract",
                ReadinessCode.CONTRACT_NOT_AUTHORIZED,
                ReadinessSeverity.BLOCKING,
                (
                    f"Contract revision {status.revision} is still a draft; it has never "
                    "been authorized for work."
                ),
                contract.id,
            )
        ]
    if status.state == "revoked":
        return [
            _issue(
                "contract",
                ReadinessCode.CONTRACT_REVOKED,
                ReadinessSeverity.BLOCKING,
                (f"Contract revision {status.revision} was revoked and no longer authorizes work."),
                contract.id,
            )
        ]
    if status.state == "superseded":
        return [
            _issue(
                "contract",
                ReadinessCode.CONTRACT_SUPERSEDED,
                ReadinessSeverity.BLOCKING,
                (
                    f"Contract revision {status.revision} was superseded by a newer "
                    "authorized revision and no longer authorizes work."
                ),
                contract.id,
            )
        ]
    return []


def _freshness_issues(
    freshness: ContractFreshness,
    status: ContractRevisionStatus,
    contract: ImplementationContract,
) -> list[ReadinessIssue]:
    if status.state != "authorized":
        # A revoked or superseded revision already reports its own blocking code.
        # Adding a freshness code would report the same fact twice.
        return []

    if freshness.state is FreshnessState.STALE:
        return [
            _issue(
                "contract",
                ReadinessCode.CONTRACT_FRESHNESS_STALE,
                ReadinessSeverity.BLOCKING,
                (
                    "The authorized contract no longer matches the engineering knowledge "
                    "it was authorized against."
                ),
                contract.id,
            )
        ]
    if freshness.state is FreshnessState.REVIEW_REQUIRED:
        return [
            _issue(
                "contract",
                ReadinessCode.CONTRACT_FRESHNESS_REVIEW_REQUIRED,
                ReadinessSeverity.ADVISORY,
                (
                    "The authorized contract requires review because connected content "
                    "changed, but no pinned fact is reported stale."
                ),
                contract.id,
            )
        ]
    return []


def _scope_issues(candidate) -> list[ReadinessIssue]:
    if candidate.scope_verdict == "violations":
        return [
            _issue(
                "scope",
                ReadinessCode.SCOPE_VIOLATIONS,
                ReadinessSeverity.BLOCKING,
                "The candidate's recorded scope verdict reports out-of-scope paths.",
                candidate.id,
            )
        ]
    if candidate.scope_verdict == "unchecked":
        return [
            _issue(
                "scope",
                ReadinessCode.SCOPE_UNCHECKED,
                ReadinessSeverity.BLOCKING,
                (
                    "The candidate's recorded scope verdict is unchecked, so scope "
                    "compliance is unknown rather than clean."
                ),
                candidate.id,
            )
        ]
    return []


def _baseline_issues(
    status: ContractRevisionStatus,
    contract: ImplementationContract,
) -> list[ReadinessIssue]:
    if status.baseline is None or not status.baseline.captured:
        return [
            _issue(
                "baseline",
                ReadinessCode.BASELINE_UNKNOWN,
                ReadinessSeverity.BLOCKING,
                (
                    f"Contract revision {status.revision} has no captured repository "
                    "baseline, so the candidate cannot be tied to a known starting point."
                ),
                contract.id,
            )
        ]
    return []


def _verification_issues(
    connection: sqlite3.Connection,
    contract: ImplementationContract,
    candidate,
) -> list[ReadinessIssue]:
    issues: list[ReadinessIssue] = []

    for record in contract.scope.records:
        if not isinstance(record, Behavior):
            continue

        progress = record_progress(
            connection,
            record,
            candidate.candidate_commit,
            True,
            contract_id=contract.id,
        )

        if not progress.observations:
            # No observation at all: report the absence once, not once per
            # criterion. Coverage issues would restate the same absence.
            issues.append(
                _issue(
                    "verification",
                    ReadinessCode.EVIDENCE_MISSING,
                    ReadinessSeverity.BLOCKING,
                    (
                        f"Behavior {record.id} has no recorded observation at candidate "
                        f"commit {candidate.candidate_commit}."
                    ),
                    record.id,
                )
            )
            continue

        if progress.status is VerificationStatus.FAILED:
            issues.append(
                _issue(
                    "verification",
                    ReadinessCode.VERIFICATION_FAILED,
                    ReadinessSeverity.BLOCKING,
                    (
                        f"A recorded observation for behavior {record.id} failed at the "
                        "candidate commit."
                    ),
                    record.id,
                )
            )
        elif progress.status is VerificationStatus.BLOCKED:
            issues.append(
                _issue(
                    "verification",
                    ReadinessCode.VERIFICATION_BLOCKED,
                    ReadinessSeverity.BLOCKING,
                    (
                        f"A recorded observation for behavior {record.id} was blocked at "
                        "the candidate commit."
                    ),
                    record.id,
                )
            )

        if progress.uncovered_criteria:
            for criterion in progress.uncovered_criteria:
                issues.append(
                    _issue(
                        "verification",
                        ReadinessCode.CRITERIA_UNCOVERED,
                        ReadinessSeverity.BLOCKING,
                        (
                            f"Acceptance criterion {criterion.id} has no passing "
                            "observation at the candidate commit."
                        ),
                        criterion.id,
                    )
                )
            if progress.covered_criterion_ids:
                issues.append(
                    _issue(
                        "verification",
                        ReadinessCode.CRITERIA_PARTIALLY_COVERED,
                        ReadinessSeverity.ADVISORY,
                        (
                            f"Behavior {record.id} is partly covered: some acceptance "
                            "criteria have a passing observation and some do not."
                        ),
                        record.id,
                    )
                )

    return issues


def _review_issues(connection: sqlite3.Connection, candidate) -> list[ReadinessIssue]:
    issues: list[ReadinessIssue] = []

    if not load_reviews_for_candidate(connection, candidate.id):
        issues.append(
            _issue(
                "review",
                ReadinessCode.REVIEW_MISSING,
                ReadinessSeverity.BLOCKING,
                "No review is recorded for the candidate.",
                candidate.id,
            )
        )

    for finding in load_findings_for_candidate(connection, candidate.id):
        if finding.blocking and finding.status == "accepted_risk":
            issues.append(
                _issue(
                    "review",
                    ReadinessCode.PRIOR_REVIEW_RISK_WAIVER,
                    ReadinessSeverity.ADVISORY,
                    f"Finding {finding.id} was previously waived during review by "
                    f"{finding.closed_by}. Reason: {finding.accepted_risk_reason}. "
                    f"Scope: {finding.accepted_risk_scope}. "
                    f"Review by: {finding.accepted_risk_until or 'unspecified'}.",
                    finding.id,
                )
            )
        if finding.status not in OPEN_FINDING_STATUSES:
            continue
        if finding.blocking:
            issues.append(
                _issue(
                    "review",
                    ReadinessCode.BLOCKING_FINDINGS_OPEN,
                    ReadinessSeverity.BLOCKING,
                    (f"Blocking finding {finding.id} is still {finding.status}."),
                    finding.id,
                )
            )
        else:
            issues.append(
                _issue(
                    "review",
                    ReadinessCode.NON_BLOCKING_FINDINGS_OPEN,
                    ReadinessSeverity.ADVISORY,
                    (f"Non-blocking finding {finding.id} is still {finding.status}."),
                    finding.id,
                )
            )

    return issues


def _repository_drift_reasons(
    status: ContractRevisionStatus,
    candidate,
) -> list[DriftReason]:
    baseline = status.baseline

    if baseline is None or not baseline.captured or baseline.repository_root is None:
        return [
            DriftReason(
                code=DriftReasonCode.REPOSITORY_UNKNOWN,
                severity=DriftSeverity.REVIEW_REQUIRED,
                subject_id=None,
                message=(
                    "The contract revision records no captured repository baseline, so "
                    "whether the candidate commit still exists cannot be established."
                ),
            )
        ]

    try:
        repository_root = resolve_repository_root(baseline.repository_root)
    except GitNotARepositoryError:
        return [
            DriftReason(
                code=DriftReasonCode.REPOSITORY_UNKNOWN,
                severity=DriftSeverity.REVIEW_REQUIRED,
                subject_id=None,
                message=(
                    f"The recorded repository root {baseline.repository_root!r} no "
                    "longer resolves to a Git worktree."
                ),
            )
        ]

    if not commit_exists(repository_root, candidate.candidate_commit):
        return [
            DriftReason(
                code=DriftReasonCode.CANDIDATE_COMMIT_MISSING,
                severity=DriftSeverity.STALE,
                subject_id=candidate.id,
                message=(
                    f"The candidate commit {candidate.candidate_commit} no longer exists "
                    f"in {baseline.repository_root!r}."
                ),
            )
        ]

    return []


def _drift_reasons(
    freshness: ContractFreshness,
    status: ContractRevisionStatus,
    candidate,
) -> list[DriftReason]:
    reasons: list[DriftReason] = []

    for reason in freshness.reasons:
        severity = _DRIFT_TRANSLATION.get(reason.code)
        if severity is None:
            continue
        reasons.append(
            DriftReason(
                code=DriftReasonCode(reason.code.value),
                severity=severity,
                subject_id=reason.subject_id,
                message=reason.message,
            )
        )

    reasons.extend(_repository_drift_reasons(status, candidate))
    reasons.sort(
        key=lambda item: (
            _DRIFT_SEVERITY_RANK[item.severity],
            item.code.value,
            str(item.subject_id or ""),
            item.message,
        )
    )
    return reasons


def _drift_from(
    reasons: list[DriftReason],
) -> CandidateDrift:
    if any(reason.severity is DriftSeverity.STALE for reason in reasons):
        state = DriftState.STALE
    elif any(reason.severity is DriftSeverity.REVIEW_REQUIRED for reason in reasons):
        state = DriftState.REVIEW_REQUIRED
    else:
        state = DriftState.CURRENT
    return CandidateDrift(state=state, reasons=tuple(reasons))


def _evaluate(
    connection: sqlite3.Connection,
    candidate,
) -> tuple[
    ImplementationContract,
    ContractRevisionStatus,
    ContractFreshness,
    list[ReadinessIssue],
    list[ReadinessIssue],
    CandidateDrift,
]:
    contract = load_contract_document(
        connection,
        candidate.contract_id,
        candidate.contract_revision,
    )
    status = load_contract_revision_status(
        connection,
        candidate.contract_id,
        candidate.contract_revision,
    )
    freshness = evaluate_contract_freshness(connection, contract, status=status)

    issues: list[ReadinessIssue] = []
    issues.extend(_contract_issues(status, contract))
    issues.extend(_freshness_issues(freshness, status, contract))
    issues.extend(_scope_issues(candidate))
    issues.extend(_baseline_issues(status, contract))
    issues.extend(_verification_issues(connection, contract, candidate))
    issues.extend(_review_issues(connection, candidate))

    blocking = sorted(
        (issue for issue in issues if issue.severity is ReadinessSeverity.BLOCKING),
        key=_issue_sort_key,
    )
    advisory = sorted(
        (issue for issue in issues if issue.severity is ReadinessSeverity.ADVISORY),
        key=_issue_sort_key,
    )

    drift = _drift_from(_drift_reasons(freshness, status, candidate))
    return contract, status, freshness, blocking, advisory, drift


def _graph_revision(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT value FROM metadata WHERE key = 'graph_revision'").fetchone()
    if row is None:
        raise sqlite3.OperationalError("The graph revision metadata is missing.")
    return row[0]


def _acceptance_drift_for(
    connection: sqlite3.Connection,
    candidate_id: UUID,
) -> AcceptanceDrift | None:
    # Imported lazily so acceptance readiness does not depend on the acceptance
    # module at import time; the acceptance module imports the drift types here.
    from .implementation_acceptance import (
        acceptance_drift_for_candidate_connection,
    )

    return acceptance_drift_for_candidate_connection(connection, candidate_id)


def readiness_for_connection(
    connection: sqlite3.Connection,
    candidate_id: UUID,
) -> AcceptanceReadiness:
    """Build one readiness result inside an existing transaction."""
    candidate = _load_candidate(connection, candidate_id)
    contract, _, _, blocking, advisory, drift = _evaluate(connection, candidate)
    schema_version = require_schema_version(connection, feature=_FEATURE, minimum=5)
    acceptance_drift = (
        _acceptance_drift_for(connection, candidate_id) if schema_version >= 20 else None
    )

    return AcceptanceReadiness(
        candidate_id=candidate.id,
        contract_id=contract.id,
        contract_revision=candidate.contract_revision,
        eligible=not blocking,
        blocking=tuple(blocking),
        advisory=tuple(advisory),
        not_checked=_NOT_CHECKED_ISSUES,
        checked_at_graph_revision=_graph_revision(connection),
        drift=drift,
        acceptance_drift=acceptance_drift,
    )


def acceptance_readiness(
    store: ProjectStore,
    candidate_id: UUID,
) -> AcceptanceReadiness:
    """Derive acceptance readiness for one candidate without writing anything.

    ``eligible`` is true only when no blocking issue was found. It means no known
    blocker, never that the work is correct. The three ``not_checked`` entries
    are always present and never change eligibility. When an owner acceptance
    exists, ``acceptance_drift`` reports whether its pinned facts still hold.
    """
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        require_schema_version(connection, feature=_FEATURE, minimum=_MINIMUM_SCHEMA)
        return readiness_for_connection(connection, candidate_id)


def candidate_drift(
    store: ProjectStore,
    candidate_id: UUID,
) -> CandidateDrift:
    """Derive whether the facts pinned by a candidate's contract still hold.

    This is read-only and does not change eligibility. Unrelated graph activity
    stays ``current``; a connected change requires ``review_required``; a pinned
    fact that no longer holds is ``stale``.
    """
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        require_schema_version(connection, feature=_FEATURE, minimum=_MINIMUM_SCHEMA)
        candidate = _load_candidate(connection, candidate_id)
        _, _, _, _, _, drift = _evaluate(connection, candidate)

    return drift
