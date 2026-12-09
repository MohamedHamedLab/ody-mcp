"""Record the owner's acceptance of one exact implementation candidate.

Acceptance is recorded only by the interactive owner CLI. The owner command
recomputes readiness inside the same transaction that inserts the row, so a
decision previewed against one set of facts cannot be recorded against another.
The row pins the facts it was given — candidate commit, baseline, contract
revision digest, scoped record revisions, verification status per behaviour and
the blocking findings with their statuses — and binds to a digest. It is
append-only: one row per candidate, never updated or deleted, and it changes no
other table or the graph revision.

Acceptance is the owner's judgement about this exact candidate. It does not mean
the code is correct: Ody did not run the tests, scans or builds, evidence
provenance is caller-asserted and names are unauthenticated local input.
"""

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..domain.candidates import ImplementationCandidate
from ..domain.implementation import (
    BASELINE_COMMIT_PATTERN,
    ContractBaseline,
    ContractRevisionStatus,
    ImplementationContract,
    ImplementationScopeArgumentError,
)
from ..domain.knowledge import Behavior
from ..domain.reviews import OPEN_FINDING_STATUSES, ImplementationFinding
from ..implementation_store import load_contract_document, load_contract_revision_status
from ..integrations.git import (
    GitNotARepositoryError,
    commit_exists,
    resolve_repository_root,
)
from ..store import ProjectStore, require_schema_version
from .acceptance import (
    AcceptanceDrift,
    AcceptanceReadiness,
    DriftReason,
    DriftReasonCode,
    DriftSeverity,
    DriftState,
    ReadinessCode,
    _load_candidate,
    readiness_for_connection,
)
from .delivery_stories import is_delivery_contract
from .implementation_checkpoints import (
    ImplementationCheckpointArgumentError,
    _select_checkpoint,
    validate_candidate_for_checkpoint,
)
from .implementation_reviews import load_findings_for_candidate
from .verification_status import record_progress

_FEATURE = "Implementation acceptance"
_MINIMUM_SCHEMA = 20
_DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")
_DEFAULT_NOTE = "No note recorded."

_ACCEPTANCE_COLUMNS = (
    "id",
    "candidate_id",
    "contract_id",
    "contract_revision",
    "checkpoint_id",
    "accepted_by",
    "accepted_at",
    "note",
    "accepted_risk_finding_ids",
    "pinned",
    "readiness_digest",
    "digest",
)


class ImplementationAcceptanceArgumentError(ImplementationScopeArgumentError):
    """An acceptance argument is invalid or names an unusable reference."""


class ImplementationAcceptanceNotFoundError(ImplementationAcceptanceArgumentError):
    """No acceptance is stored under the requested id."""


class ImplementationAcceptanceConflictError(ImplementationAcceptanceArgumentError):
    """The facts being accepted differ from the stored or previewed facts."""


class ImplementationAcceptanceIntegrityError(ImplementationAcceptanceConflictError):
    """A stored acceptance row does not match its recomputed digest."""


class PinnedRecord(BaseModel):
    """One scoped record revision pinned at acceptance time."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    revision: int = Field(ge=1)
    kind: str


class PinnedVerification(BaseModel):
    """The derived verification status of one scoped behaviour at acceptance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    record_id: UUID
    status: str
    uncovered_criterion_ids: tuple[UUID, ...] = ()


class PinnedBlockingFinding(BaseModel):
    """One blocking finding and the exact status it held at acceptance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    status: str


class AcceptancePinned(BaseModel):
    """The exact facts an owner acceptance was given."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_commit: str = Field(pattern=BASELINE_COMMIT_PATTERN)
    baseline_commit: str = Field(pattern=BASELINE_COMMIT_PATTERN)
    contract_revision_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    scoped_records: tuple[PinnedRecord, ...] = ()
    verification: tuple[PinnedVerification, ...] = ()
    blocking_findings: tuple[PinnedBlockingFinding, ...] = ()


class ImplementationAcceptance(BaseModel):
    """One append-only owner acceptance of one exact candidate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    candidate_id: UUID
    contract_id: UUID
    contract_revision: int = Field(ge=1)
    checkpoint_id: UUID | None = None
    accepted_by: str
    accepted_at: datetime
    note: str
    accepted_risk_finding_ids: tuple[UUID, ...] = ()
    pinned: AcceptancePinned
    readiness_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class AcceptancePreview(BaseModel):
    """Everything the owner needs to render before accepting one candidate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate: ImplementationCandidate
    contract: ImplementationContract
    checkpoint_id: UUID | None = None
    baseline: ContractBaseline | None = None
    readiness: AcceptanceReadiness
    findings: tuple[ImplementationFinding, ...] = ()
    accepted_risks: tuple[ImplementationFinding, ...] = ()
    verification: tuple[PinnedVerification, ...] = ()
    pinned: AcceptancePinned
    readiness_digest: str
    eligible: bool
    blocking_codes: tuple[ReadinessCode, ...] = ()
    existing: ImplementationAcceptance | None = None
    noop: bool = False


class AcceptanceRecordOutcome(BaseModel):
    """The stored acceptance and whether this call inserted it."""

    acceptance: ImplementationAcceptance
    newly_recorded: bool


@dataclass(frozen=True)
class _Facts:
    candidate: ImplementationCandidate
    contract: ImplementationContract
    status: ContractRevisionStatus
    readiness: AcceptanceReadiness
    findings: tuple[ImplementationFinding, ...]
    accepted_risks: tuple[ImplementationFinding, ...]
    pinned: AcceptancePinned
    readiness_digest: str
    eligible: bool
    blocking_codes: tuple[ReadinessCode, ...]
    existing: ImplementationAcceptance | None
    noop: bool


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def readiness_digest(readiness: AcceptanceReadiness) -> str:
    """Compute the canonical digest of a readiness result.

    ``checked_at_graph_revision`` and any acceptance drift are excluded, so the
    digest can be recomputed after an acceptance exists and still describes the
    same readiness result.
    """
    payload = {
        "candidate_id": str(readiness.candidate_id),
        "contract_id": str(readiness.contract_id),
        "contract_revision": readiness.contract_revision,
        "eligible": readiness.eligible,
        "blocking": [issue.model_dump(mode="json") for issue in readiness.blocking],
        "advisory": [issue.model_dump(mode="json") for issue in readiness.advisory],
        "not_checked": [issue.model_dump(mode="json") for issue in readiness.not_checked],
        "drift": readiness.drift.model_dump(mode="json"),
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def acceptance_digest(
    *,
    acceptance_id: UUID,
    candidate_id: UUID,
    contract_id: UUID,
    contract_revision: int,
    checkpoint_id: UUID | None,
    accepted_by: str,
    accepted_at: str,
    note: str,
    accepted_risk_finding_ids: tuple[UUID, ...],
    pinned: AcceptancePinned,
    readiness_digest_value: str,
) -> str:
    """Compute the digest of every stored acceptance field except the digest."""
    payload = {
        "id": str(acceptance_id),
        "candidate_id": str(candidate_id),
        "contract_id": str(contract_id),
        "contract_revision": contract_revision,
        "checkpoint_id": None if checkpoint_id is None else str(checkpoint_id),
        "accepted_by": accepted_by,
        "accepted_at": accepted_at,
        "note": note,
        "accepted_risk_finding_ids": sorted(str(item) for item in accepted_risk_finding_ids),
        "pinned": pinned.model_dump(mode="json"),
        "readiness_digest": readiness_digest_value,
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _describe_blocking(codes: tuple[ReadinessCode, ...]) -> str:
    return ", ".join(code.value for code in codes) or "unknown"


def _acceptance_from_row(row) -> ImplementationAcceptance:
    try:
        pinned = AcceptancePinned.model_validate_json(row["pinned"])
        risk_ids = tuple(UUID(item) for item in json.loads(row["accepted_risk_finding_ids"]))
        delegated_at = row["accepted_at"]
        acceptance = ImplementationAcceptance(
            id=UUID(row["id"]),
            candidate_id=UUID(row["candidate_id"]),
            contract_id=UUID(row["contract_id"]),
            contract_revision=row["contract_revision"],
            checkpoint_id=UUID(row["checkpoint_id"]) if row["checkpoint_id"] else None,
            accepted_by=row["accepted_by"],
            accepted_at=datetime.fromisoformat(delegated_at),
            note=row["note"],
            accepted_risk_finding_ids=risk_ids,
            pinned=pinned,
            readiness_digest=row["readiness_digest"],
            digest=row["digest"],
        )
    except (ValidationError, ValueError, TypeError):
        raise ImplementationAcceptanceConflictError(
            f"Implementation acceptance {row['id']} does not store a valid acceptance document."
        ) from None

    recomputed = acceptance_digest(
        acceptance_id=acceptance.id,
        candidate_id=acceptance.candidate_id,
        contract_id=acceptance.contract_id,
        contract_revision=acceptance.contract_revision,
        checkpoint_id=acceptance.checkpoint_id,
        accepted_by=acceptance.accepted_by,
        accepted_at=delegated_at,
        note=acceptance.note,
        accepted_risk_finding_ids=acceptance.accepted_risk_finding_ids,
        pinned=acceptance.pinned,
        readiness_digest_value=acceptance.readiness_digest,
    )
    if recomputed != acceptance.digest:
        raise ImplementationAcceptanceIntegrityError(
            f"Implementation acceptance {acceptance.id} does not match its recorded digest."
        )
    return acceptance


def _select_acceptance(connection: sqlite3.Connection, candidate_id: UUID):
    return connection.execute(
        f"""
        SELECT {", ".join(_ACCEPTANCE_COLUMNS)}
        FROM implementation_acceptances
        WHERE candidate_id = ?
        """,
        (str(candidate_id),),
    ).fetchone()


def _select_acceptance_by_id(connection: sqlite3.Connection, acceptance_id: UUID):
    return connection.execute(
        f"""
        SELECT {", ".join(_ACCEPTANCE_COLUMNS)}
        FROM implementation_acceptances
        WHERE id = ?
        """,
        (str(acceptance_id),),
    ).fetchone()


def acceptance_for_candidate_connection(
    connection: sqlite3.Connection,
    candidate_id: UUID,
) -> ImplementationAcceptance | None:
    """Load and verify one candidate's acceptance inside an existing transaction."""
    row = _select_acceptance(connection, candidate_id)
    return None if row is None else _acceptance_from_row(row)


def _require_schema(connection: sqlite3.Connection) -> int:
    return require_schema_version(connection, feature=_FEATURE, minimum=_MINIMUM_SCHEMA)


def _resolved_risks(
    findings: list[ImplementationFinding],
    requested: tuple[UUID, ...],
) -> tuple[ImplementationFinding, ...]:
    by_id = {finding.id: finding for finding in findings}
    resolved: list[ImplementationFinding] = []
    seen: set[UUID] = set()

    for finding_id in requested:
        if finding_id in seen:
            continue
        seen.add(finding_id)
        finding = by_id.get(finding_id)
        if finding is None:
            raise ImplementationAcceptanceArgumentError(
                f"Finding {finding_id} does not belong to this candidate."
            )
        if not finding.blocking:
            raise ImplementationAcceptanceArgumentError(
                f"Finding {finding_id} is not blocking; only a blocking finding can be "
                "named as an accepted risk."
            )
        if finding.status not in OPEN_FINDING_STATUSES:
            raise ImplementationAcceptanceArgumentError(
                f"Finding {finding_id} is {finding.status}; only an open or "
                "resolution_proposed finding can be named as an accepted risk."
            )
        resolved.append(finding)
    return tuple(resolved)


def _compute_facts(
    connection: sqlite3.Connection,
    candidate_id: UUID,
    requested_risks: tuple[UUID, ...],
) -> _Facts:
    candidate = _load_candidate(connection, candidate_id)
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
    readiness = readiness_for_connection(connection, candidate_id)
    findings = tuple(load_findings_for_candidate(connection, candidate_id))
    accepted_risks = _resolved_risks(list(findings), requested_risks)
    accepted_ids = {finding.id for finding in accepted_risks}

    scoped_records = tuple(
        PinnedRecord(id=record.id, revision=record.revision, kind=record.kind.value)
        for record in sorted(contract.scope.records, key=lambda item: str(item.id))
    )

    verification: list[PinnedVerification] = []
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
        verification.append(
            PinnedVerification(
                record_id=record.id,
                status=progress.status.value,
                uncovered_criterion_ids=tuple(
                    sorted(
                        (criterion.id for criterion in progress.uncovered_criteria),
                        key=str,
                    )
                ),
            )
        )
    verification.sort(key=lambda item: str(item.record_id))

    blocking_findings = tuple(
        PinnedBlockingFinding(id=finding.id, status=finding.status)
        for finding in sorted(
            (finding for finding in findings if finding.blocking),
            key=lambda item: str(item.id),
        )
    )

    pinned = AcceptancePinned(
        candidate_commit=candidate.candidate_commit,
        baseline_commit=candidate.baseline_commit,
        contract_revision_digest=contract.scope.digest,
        scoped_records=scoped_records,
        verification=tuple(verification),
        blocking_findings=blocking_findings,
    )

    remaining = tuple(
        issue
        for issue in readiness.blocking
        if not (
            issue.code is ReadinessCode.BLOCKING_FINDINGS_OPEN and issue.subject_id in accepted_ids
        )
    )
    blocking_codes = tuple(sorted({issue.code for issue in remaining}, key=lambda code: code.value))
    digest = readiness_digest(readiness)
    existing = acceptance_for_candidate_connection(connection, candidate_id)
    wanted_risks = tuple(sorted(accepted_ids, key=str))
    noop = bool(
        existing is not None
        and existing.pinned == pinned
        and existing.readiness_digest == digest
        and tuple(sorted(existing.accepted_risk_finding_ids, key=str)) == wanted_risks
    )

    return _Facts(
        candidate=candidate,
        contract=contract,
        status=status,
        readiness=readiness,
        findings=findings,
        accepted_risks=accepted_risks,
        pinned=pinned,
        readiness_digest=digest,
        eligible=not remaining,
        blocking_codes=blocking_codes,
        existing=existing,
        noop=noop,
    )


def _validated_checkpoint(
    connection: sqlite3.Connection,
    candidate: ImplementationCandidate,
    checkpoint_id: UUID | None,
) -> UUID | None:
    if checkpoint_id is None:
        if not is_delivery_contract(connection, candidate.contract_id):
            return None
        attached = connection.execute(
            """
            SELECT id FROM implementation_checkpoints
            WHERE candidate_id = ? AND status IN ('candidate_ready', 'completed')
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (str(candidate.id),),
        ).fetchone()
        if attached is None:
            raise ImplementationAcceptanceArgumentError(
                "Attach this story candidate to its approved checkpoint before acceptance."
            )
        checkpoint_id = UUID(attached["id"])
    try:
        row = _select_checkpoint(connection, checkpoint_id)
    except ImplementationCheckpointArgumentError as error:
        raise ImplementationAcceptanceArgumentError(str(error)) from error
    if (
        row["contract_id"] != str(candidate.contract_id)
        or row["contract_revision"] != candidate.contract_revision
    ):
        raise ImplementationAcceptanceArgumentError(
            f"Implementation checkpoint {checkpoint_id} belongs to another contract "
            "revision and cannot be accepted with this candidate."
        )
    if row["approved_by"] is None or row["approved_at"] is None:
        raise ImplementationAcceptanceArgumentError(
            f"Checkpoint {checkpoint_id} has no recorded owner approval."
        )
    if row["status"] not in ("candidate_ready", "completed") or row["candidate_id"] != str(
        candidate.id
    ):
        raise ImplementationAcceptanceArgumentError(
            f"Checkpoint {checkpoint_id} does not have candidate {candidate.id} "
            "attached for review."
        )
    try:
        validate_candidate_for_checkpoint(connection, row, candidate.candidate_commit)
    except ImplementationScopeArgumentError as error:
        raise ImplementationAcceptanceArgumentError(str(error)) from error
    return checkpoint_id


def preview_implementation_acceptance(
    store: ProjectStore,
    candidate_id: UUID,
    accepted_risk_finding_ids: tuple[UUID, ...] = (),
    *,
    checkpoint_id: UUID | None = None,
) -> AcceptancePreview:
    """Build a read-only acceptance preview for one candidate."""
    requested = tuple(accepted_risk_finding_ids or ())

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        candidate = _load_candidate(connection, candidate_id)
        checkpoint_id = _validated_checkpoint(connection, candidate, checkpoint_id)
        facts = _compute_facts(connection, candidate_id, requested)

    return AcceptancePreview(
        candidate=facts.candidate,
        contract=facts.contract,
        checkpoint_id=checkpoint_id,
        baseline=facts.status.baseline,
        readiness=facts.readiness,
        findings=facts.findings,
        accepted_risks=facts.accepted_risks,
        verification=facts.pinned.verification,
        pinned=facts.pinned,
        readiness_digest=facts.readiness_digest,
        eligible=facts.eligible,
        blocking_codes=facts.blocking_codes,
        existing=facts.existing,
        noop=facts.noop
        and (
            checkpoint_id is None
            or (facts.existing is not None and checkpoint_id == facts.existing.checkpoint_id)
        ),
    )


def _verify_commit_resolves(
    status: ContractRevisionStatus,
    candidate_commit: str,
) -> None:
    baseline = status.baseline
    if baseline is None or not baseline.captured or baseline.repository_root is None:
        raise ImplementationAcceptanceConflictError(
            "The candidate commit cannot be rechecked: the contract revision has no "
            "captured repository baseline."
        )
    try:
        repository_root = resolve_repository_root(baseline.repository_root)
    except GitNotARepositoryError:
        raise ImplementationAcceptanceConflictError(
            f"The recorded repository root {baseline.repository_root!r} no longer "
            "resolves to a Git worktree, so the candidate commit cannot be rechecked."
        ) from None
    if not commit_exists(repository_root, candidate_commit):
        raise ImplementationAcceptanceConflictError(
            f"The candidate commit {candidate_commit} no longer exists in "
            f"{baseline.repository_root!r}."
        )


def record_implementation_acceptance(
    store: ProjectStore,
    candidate_id: UUID,
    accepted_by: str,
    note: str | None,
    accepted_risk_finding_ids: tuple[UUID, ...] = (),
    checkpoint_id: UUID | None = None,
    *,
    expected_readiness_digest: str,
    expected_candidate_commit: str,
    expected_contract_digest: str,
) -> AcceptanceRecordOutcome:
    """Record one owner acceptance after rechecking every previewed fact."""
    owner = accepted_by.strip() if isinstance(accepted_by, str) else ""
    if not owner:
        raise ImplementationAcceptanceArgumentError("An accepting owner is required.")

    if not isinstance(expected_readiness_digest, str) or not _DIGEST_PATTERN.fullmatch(
        expected_readiness_digest
    ):
        raise ImplementationAcceptanceArgumentError(
            "An expected readiness digest of 64 lowercase hexadecimal characters is required."
        )
    if not isinstance(expected_contract_digest, str) or not _DIGEST_PATTERN.fullmatch(
        expected_contract_digest
    ):
        raise ImplementationAcceptanceArgumentError(
            "An expected contract digest of 64 lowercase hexadecimal characters is required."
        )
    if not isinstance(expected_candidate_commit, str) or not expected_candidate_commit:
        raise ImplementationAcceptanceArgumentError("An expected candidate commit is required.")

    cleaned_note = note.strip() if isinstance(note, str) else ""
    if not cleaned_note:
        cleaned_note = _DEFAULT_NOTE
    requested = tuple(accepted_risk_finding_ids or ())
    if not all(isinstance(item, UUID) for item in requested):
        raise ImplementationAcceptanceArgumentError(
            "Every accepted-risk finding id must be a UUID."
        )

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)
        candidate = _load_candidate(connection, candidate_id)
        checkpoint = _validated_checkpoint(connection, candidate, checkpoint_id)
        facts = _compute_facts(connection, candidate_id, requested)

        if facts.pinned.candidate_commit != expected_candidate_commit:
            raise ImplementationAcceptanceConflictError(
                "The candidate commit changed after the preview; nothing was recorded."
            )
        if facts.pinned.contract_revision_digest != expected_contract_digest:
            raise ImplementationAcceptanceConflictError(
                "The contract revision changed after the preview; nothing was recorded."
            )
        if facts.readiness_digest != expected_readiness_digest:
            raise ImplementationAcceptanceConflictError(
                "Acceptance readiness changed after the preview; nothing was recorded."
            )
        if not facts.eligible:
            codes = _describe_blocking(facts.blocking_codes)
            raise ImplementationAcceptanceConflictError(
                "The candidate is no longer eligible for acceptance after waiving the "
                f"named findings. Remaining blocking codes: {codes}. "
                "Nothing was recorded."
            )
        _verify_commit_resolves(facts.status, facts.pinned.candidate_commit)

        accepted_ids = tuple(sorted({finding.id for finding in facts.accepted_risks}, key=str))
        wanted = tuple(sorted(accepted_ids, key=str))
        if facts.existing is not None:
            existing = facts.existing
            if (
                existing.pinned == facts.pinned
                and existing.readiness_digest == facts.readiness_digest
                and tuple(sorted(existing.accepted_risk_finding_ids, key=str)) == wanted
                and (checkpoint is None or checkpoint == existing.checkpoint_id)
            ):
                return AcceptanceRecordOutcome(acceptance=existing, newly_recorded=False)
            raise ImplementationAcceptanceConflictError(
                "An acceptance already exists for this candidate with different pinned "
                "facts; nothing was recorded."
            )

        acceptance_id = uuid4()
        accepted_at = datetime.now(UTC)
        accepted_at_text = accepted_at.isoformat()
        pinned_json = _canonical(facts.pinned.model_dump(mode="json"))
        risks_json = json.dumps([str(item) for item in accepted_ids], separators=(",", ":"))
        digest = acceptance_digest(
            acceptance_id=acceptance_id,
            candidate_id=candidate_id,
            contract_id=candidate.contract_id,
            contract_revision=candidate.contract_revision,
            checkpoint_id=checkpoint,
            accepted_by=owner,
            accepted_at=accepted_at_text,
            note=cleaned_note,
            accepted_risk_finding_ids=accepted_ids,
            pinned=facts.pinned,
            readiness_digest_value=facts.readiness_digest,
        )

        connection.execute(
            f"""
            INSERT INTO implementation_acceptances ({", ".join(_ACCEPTANCE_COLUMNS)})
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(acceptance_id),
                str(candidate_id),
                str(candidate.contract_id),
                candidate.contract_revision,
                None if checkpoint is None else str(checkpoint),
                owner,
                accepted_at_text,
                cleaned_note,
                risks_json,
                pinned_json,
                facts.readiness_digest,
                digest,
            ),
        )

        acceptance = ImplementationAcceptance(
            id=acceptance_id,
            candidate_id=candidate_id,
            contract_id=candidate.contract_id,
            contract_revision=candidate.contract_revision,
            checkpoint_id=checkpoint,
            accepted_by=owner,
            accepted_at=accepted_at,
            note=cleaned_note,
            accepted_risk_finding_ids=accepted_ids,
            pinned=facts.pinned,
            readiness_digest=facts.readiness_digest,
            digest=digest,
        )

    return AcceptanceRecordOutcome(acceptance=acceptance, newly_recorded=True)


def get_implementation_acceptance(
    store: ProjectStore,
    candidate_id: UUID,
) -> ImplementationAcceptance | None:
    """Read and verify one candidate's acceptance, or None when none exists."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        return acceptance_for_candidate_connection(connection, candidate_id)


def _drift_reasons(
    connection: sqlite3.Connection,
    acceptance: ImplementationAcceptance,
) -> list[DriftReason]:
    reasons: list[DriftReason] = []

    for pinned_record in acceptance.pinned.scoped_records:
        current = connection.execute(
            "SELECT MAX(revision) FROM engineering_record_revisions WHERE record_id = ?",
            (str(pinned_record.id),),
        ).fetchone()[0]
        if current is None or current < pinned_record.revision:
            reasons.append(
                DriftReason(
                    code=DriftReasonCode.SCOPED_RECORD_MISSING,
                    severity=DriftSeverity.STALE,
                    subject_id=pinned_record.id,
                    message=(
                        f"Scoped record {pinned_record.id} revision "
                        f"{pinned_record.revision} no longer exists."
                    ),
                )
            )
        elif current > pinned_record.revision:
            reasons.append(
                DriftReason(
                    code=DriftReasonCode.SCOPED_RECORD_SUPERSEDED,
                    severity=DriftSeverity.STALE,
                    subject_id=pinned_record.id,
                    message=(
                        f"Scoped record {pinned_record.id} has moved from revision "
                        f"{pinned_record.revision} to revision {current}."
                    ),
                )
            )

    status = load_contract_revision_status(
        connection,
        acceptance.contract_id,
        acceptance.contract_revision,
    )
    if status.state == "revoked":
        reasons.append(
            DriftReason(
                code=DriftReasonCode.AUTHORIZATION_REVOKED,
                severity=DriftSeverity.STALE,
                subject_id=acceptance.contract_id,
                message=(
                    f"Contract revision {acceptance.contract_revision} was revoked after "
                    "the acceptance."
                ),
            )
        )
    elif status.state == "superseded":
        reasons.append(
            DriftReason(
                code=DriftReasonCode.AUTHORIZATION_SUPERSEDED,
                severity=DriftSeverity.STALE,
                subject_id=acceptance.contract_id,
                message=(
                    f"Contract revision {acceptance.contract_revision} was superseded after "
                    "the acceptance."
                ),
            )
        )

    baseline = status.baseline
    if baseline is None or not baseline.captured or baseline.repository_root is None:
        reasons.append(
            DriftReason(
                code=DriftReasonCode.REPOSITORY_UNKNOWN,
                severity=DriftSeverity.REVIEW_REQUIRED,
                subject_id=None,
                message=(
                    "The contract revision records no captured repository baseline, so "
                    "whether the accepted candidate commit still exists cannot be established."
                ),
            )
        )
    else:
        try:
            repository_root = resolve_repository_root(baseline.repository_root)
        except GitNotARepositoryError:
            reasons.append(
                DriftReason(
                    code=DriftReasonCode.REPOSITORY_UNKNOWN,
                    severity=DriftSeverity.REVIEW_REQUIRED,
                    subject_id=None,
                    message=(
                        f"The recorded repository root {baseline.repository_root!r} no "
                        "longer resolves to a Git worktree."
                    ),
                )
            )
        else:
            if not commit_exists(repository_root, acceptance.pinned.candidate_commit):
                reasons.append(
                    DriftReason(
                        code=DriftReasonCode.CANDIDATE_COMMIT_MISSING,
                        severity=DriftSeverity.STALE,
                        subject_id=acceptance.candidate_id,
                        message=(
                            f"The accepted candidate commit "
                            f"{acceptance.pinned.candidate_commit} no longer exists in "
                            f"{baseline.repository_root!r}."
                        ),
                    )
                )

    return reasons


def _drift_from_reasons(reasons: list[DriftReason]) -> AcceptanceDrift:
    reasons.sort(
        key=lambda item: (
            0 if item.severity is DriftSeverity.STALE else 1,
            item.code.value,
            str(item.subject_id or ""),
            item.message,
        )
    )
    if any(reason.severity is DriftSeverity.STALE for reason in reasons):
        state = DriftState.STALE
    elif any(reason.severity is DriftSeverity.REVIEW_REQUIRED for reason in reasons):
        state = DriftState.REVIEW_REQUIRED
    else:
        state = DriftState.CURRENT
    return AcceptanceDrift(state=state, reasons=tuple(reasons))


def acceptance_drift_for_connection(
    connection: sqlite3.Connection,
    acceptance: ImplementationAcceptance,
) -> AcceptanceDrift:
    """Compute drift over exactly the facts an acceptance pinned."""
    return _drift_from_reasons(_drift_reasons(connection, acceptance))


def acceptance_drift_for_candidate_connection(
    connection: sqlite3.Connection,
    candidate_id: UUID,
) -> AcceptanceDrift | None:
    """Compute drift for one candidate's acceptance inside an existing transaction."""
    acceptance = acceptance_for_candidate_connection(connection, candidate_id)
    if acceptance is None:
        return None
    return acceptance_drift_for_connection(connection, acceptance)


def acceptance_drift(store: ProjectStore, acceptance_id: UUID) -> AcceptanceDrift:
    """Read one acceptance and report whether its pinned facts still hold."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        row = _select_acceptance_by_id(connection, acceptance_id)
        if row is None:
            raise ImplementationAcceptanceNotFoundError(
                f"Implementation acceptance not found: {acceptance_id}"
            )
        return acceptance_drift_for_connection(connection, _acceptance_from_row(row))
