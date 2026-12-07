"""Record reviews and findings and move findings through their lifecycle.

A review binds to one exact implementation candidate, not to a contract or a
branch, and never transfers to another candidate. Findings are append-only:
there is no delete or in-place edit operation, and a finding only moves between
the statuses of a small lifecycle. A blocking finding cannot be resolved by the
person who raised it or proposed its resolution; names are unauthenticated local
input, so that rule is cooperative, not a security boundary.

Recording a review is not acceptance and does not authorise implementation.
"""

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError

from ..domain.implementation import ImplementationScopeArgumentError
from ..domain.reviews import (
    OPEN_FINDING_STATUSES,
    TERMINAL_FINDING_STATUSES,
    FindingAction,
    FindingSeverity,
    FindingStatus,
    FindingSubjectKind,
    ImplementationFinding,
    ImplementationReview,
    ImplementationReviewDetail,
    ReviewType,
)
from ..domain.text import SingleLineTextError, ensure_single_line
from ..store import ProjectStore, require_schema_version

_FEATURE = "Implementation reviews"
_MINIMUM_SCHEMA = 19

_REVIEW_COLUMNS = (
    "id",
    "candidate_id",
    "contract_id",
    "contract_revision",
    "review_type",
    "reviewer",
    "notes",
    "reviewed_at",
)

_FINDING_COLUMNS = (
    "id",
    "review_id",
    "sequence",
    "severity",
    "blocking",
    "status",
    "subject_kind",
    "subject_ref",
    "description",
    "expected",
    "actual",
    "reproduction",
    "evidence_refs",
    "raised_by",
    "raised_at",
    "resolution_proposed_by",
    "resolution_proposed_at",
    "resolution_note",
    "closed_by",
    "closed_at",
    "closure_note",
    "accepted_risk_reason",
    "accepted_risk_scope",
    "accepted_risk_until",
)

_REVIEW_TYPES = (
    "correctness",
    "architecture",
    "tests",
    "security",
    "maintainability",
    "usability",
)
_SEVERITIES = ("critical", "high", "medium", "low", "advisory")
_STATUSES = ("open", "resolution_proposed", "resolved", "accepted_risk", "not_applicable")
_SUBJECT_KINDS = ("record", "criterion", "file", "symbol", "evidence", "other")
_ACTIONS = (
    "propose_resolution",
    "withdraw_resolution",
    "resolve",
    "accept_risk",
    "mark_not_applicable",
)

_ACTION_TARGET: dict[str, str] = {
    "propose_resolution": "resolution_proposed",
    "withdraw_resolution": "open",
    "resolve": "resolved",
    "accept_risk": "accepted_risk",
    "mark_not_applicable": "not_applicable",
}

_ALLOWED_BY_STATUS: dict[str, tuple[str, ...]] = {
    "open": ("propose_resolution", "accept_risk", "mark_not_applicable"),
    "resolution_proposed": ("withdraw_resolution", "resolve"),
    "resolved": (),
    "accepted_risk": (),
    "not_applicable": (),
}

_SELF_CLOSE_MESSAGE = (
    "The person who raised or proposed the resolution of a finding cannot close "
    "their own finding. Names are unauthenticated local input, so this is a "
    "cooperative rule, not a security boundary."
)


class ImplementationReviewArgumentError(ImplementationScopeArgumentError):
    """A review or finding argument is invalid or names an illegal transition."""


class ImplementationReviewNotFoundError(ImplementationReviewArgumentError):
    """No implementation review is stored under the requested id."""


class ImplementationFindingNotFoundError(ImplementationReviewArgumentError):
    """No implementation finding is stored under the requested id."""


def _require_schema(connection) -> int:
    return require_schema_version(connection, feature=_FEATURE, minimum=_MINIMUM_SCHEMA)


def _choice(value, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ImplementationReviewArgumentError(
            f"{field} must be one of {', '.join(allowed)}; received {value!r}."
        )
    return value


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ImplementationReviewArgumentError(f"A non-empty {field} is required.")
    return value.strip()


def _optional_text(value, field: str) -> str | None:
    if value is None:
        return None
    return _text(value, field)


def _single_line(value, field: str) -> str:
    text = _text(value, field)
    try:
        ensure_single_line(text, field)
    except SingleLineTextError as error:
        raise ImplementationReviewArgumentError(str(error)) from None
    return text


def _datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _review_from_row(row) -> ImplementationReview:
    try:
        return ImplementationReview(
            id=UUID(row["id"]),
            candidate_id=UUID(row["candidate_id"]),
            contract_id=UUID(row["contract_id"]),
            contract_revision=row["contract_revision"],
            review_type=row["review_type"],
            reviewer=row["reviewer"],
            notes=row["notes"],
            reviewed_at=_datetime(row["reviewed_at"]),
        )
    except (ValidationError, ValueError, TypeError):
        raise ImplementationReviewArgumentError(
            f"Implementation review {row['id']} does not store a valid review document."
        ) from None


def _finding_from_row(row) -> ImplementationFinding:
    try:
        evidence_refs = tuple(UUID(item) for item in json.loads(row["evidence_refs"]))
        return ImplementationFinding(
            id=UUID(row["id"]),
            review_id=UUID(row["review_id"]),
            sequence=row["sequence"],
            severity=row["severity"],
            blocking=bool(row["blocking"]),
            status=row["status"],
            subject_kind=row["subject_kind"],
            subject_ref=row["subject_ref"],
            description=row["description"],
            expected=row["expected"],
            actual=row["actual"],
            reproduction=row["reproduction"],
            evidence_refs=evidence_refs,
            raised_by=row["raised_by"],
            raised_at=_datetime(row["raised_at"]),
            resolution_proposed_by=row["resolution_proposed_by"],
            resolution_proposed_at=(
                _datetime(row["resolution_proposed_at"])
                if row["resolution_proposed_at"] is not None
                else None
            ),
            resolution_note=row["resolution_note"],
            closed_by=row["closed_by"],
            closed_at=(_datetime(row["closed_at"]) if row["closed_at"] is not None else None),
            closure_note=row["closure_note"],
            accepted_risk_reason=row["accepted_risk_reason"],
            accepted_risk_scope=row["accepted_risk_scope"],
            accepted_risk_until=row["accepted_risk_until"],
        )
    except (ValidationError, ValueError, TypeError):
        raise ImplementationReviewArgumentError(
            f"Implementation finding {row['id']} does not store a valid finding document."
        ) from None


def _select_review(connection, review_id: UUID):
    return connection.execute(
        f"""
        SELECT {", ".join(_REVIEW_COLUMNS)}
        FROM implementation_reviews
        WHERE id = ?
        """,
        (str(review_id),),
    ).fetchone()


def _select_finding(connection, finding_id: UUID):
    return connection.execute(
        f"""
        SELECT {", ".join(_FINDING_COLUMNS)}
        FROM implementation_findings
        WHERE id = ?
        """,
        (str(finding_id),),
    ).fetchone()


def record_implementation_review(
    store: ProjectStore,
    candidate_id: UUID,
    review_type: ReviewType,
    reviewer: str,
    notes: str,
    *,
    contract_revision: int | None = None,
) -> ImplementationReview:
    """Record one review bound to an exact implementation candidate."""
    review_type = _choice(review_type, _REVIEW_TYPES, "review_type")
    reviewer = _single_line(reviewer, "reviewer")
    notes = _text(notes, "notes")
    if contract_revision is not None and (
        isinstance(contract_revision, bool)
        or not isinstance(contract_revision, int)
        or contract_revision < 1
    ):
        raise ImplementationReviewArgumentError(
            "A contract revision guard must be an integer greater than or equal to 1."
        )

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)

        candidate = connection.execute(
            """
            SELECT contract_id, contract_revision
            FROM implementation_candidates
            WHERE id = ?
            """,
            (str(candidate_id),),
        ).fetchone()
        if candidate is None:
            raise ImplementationReviewArgumentError(
                f"Implementation candidate not found: {candidate_id}"
            )

        if contract_revision is not None and contract_revision != candidate["contract_revision"]:
            raise ImplementationReviewArgumentError(
                f"Implementation candidate {candidate_id} belongs to contract revision "
                f"{candidate['contract_revision']}, not the requested revision "
                f"{contract_revision}; a review cannot be recorded against another "
                "contract revision."
            )

        review = ImplementationReview(
            id=uuid4(),
            candidate_id=candidate_id,
            contract_id=UUID(candidate["contract_id"]),
            contract_revision=candidate["contract_revision"],
            review_type=review_type,
            reviewer=reviewer,
            notes=notes,
            reviewed_at=datetime.now(UTC),
        )

        connection.execute(
            f"""
            INSERT INTO implementation_reviews ({", ".join(_REVIEW_COLUMNS)})
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(review.id),
                str(review.candidate_id),
                str(review.contract_id),
                review.contract_revision,
                review.review_type,
                review.reviewer,
                review.notes,
                review.reviewed_at.isoformat(),
            ),
        )

    return review


def record_review_finding(
    store: ProjectStore,
    review_id: UUID,
    severity: FindingSeverity,
    blocking: bool,
    subject_kind: FindingSubjectKind,
    subject_ref: str,
    description: str,
    expected: str,
    actual: str,
    reproduction: str | None,
    evidence_refs: tuple[UUID, ...],
    raised_by: str,
) -> ImplementationFinding:
    """Append one finding under a review, assigning the next sequence number."""
    severity = _choice(severity, _SEVERITIES, "severity")
    subject_kind = _choice(subject_kind, _SUBJECT_KINDS, "subject_kind")
    subject_ref = _single_line(subject_ref, "subject_ref")
    description = _text(description, "description")
    expected = _text(expected, "expected")
    actual = _text(actual, "actual")
    reproduction = _optional_text(reproduction, "reproduction")
    raised_by = _single_line(raised_by, "raised_by")

    if not isinstance(blocking, bool):
        raise ImplementationReviewArgumentError("blocking must be a boolean.")

    evidence = tuple(evidence_refs or ())
    if not all(isinstance(item, UUID) for item in evidence):
        raise ImplementationReviewArgumentError("Every evidence reference must be a UUID.")
    evidence_json = json.dumps(
        [str(item) for item in evidence],
        separators=(",", ":"),
    )

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)

        if _select_review(connection, review_id) is None:
            raise ImplementationReviewNotFoundError(f"Implementation review not found: {review_id}")

        sequence = connection.execute(
            """
            SELECT COALESCE(MAX(sequence), 0) + 1
            FROM implementation_findings
            WHERE review_id = ?
            """,
            (str(review_id),),
        ).fetchone()[0]

        finding = ImplementationFinding(
            id=uuid4(),
            review_id=review_id,
            sequence=sequence,
            severity=severity,
            blocking=blocking,
            status="open",
            subject_kind=subject_kind,
            subject_ref=subject_ref,
            description=description,
            expected=expected,
            actual=actual,
            reproduction=reproduction,
            evidence_refs=evidence,
            raised_by=raised_by,
            raised_at=datetime.now(UTC),
        )

        connection.execute(
            f"""
            INSERT INTO implementation_findings ({", ".join(_FINDING_COLUMNS)})
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL,
                    NULL, NULL, NULL, NULL, NULL, NULL)
            """,
            (
                str(finding.id),
                str(finding.review_id),
                finding.sequence,
                finding.severity,
                1 if finding.blocking else 0,
                finding.status,
                finding.subject_kind,
                finding.subject_ref,
                finding.description,
                finding.expected,
                finding.actual,
                finding.reproduction,
                evidence_json,
                finding.raised_by,
                finding.raised_at.isoformat(),
            ),
        )

    return finding


def _illegal_transition(finding: ImplementationFinding, action: str) -> None:
    target = _ACTION_TARGET[action]
    allowed = _ALLOWED_BY_STATUS[finding.status]
    allowed_text = ", ".join(allowed) if allowed else "none"
    raise ImplementationReviewArgumentError(
        f"Cannot apply {action} to a finding in status {finding.status}: the attempted "
        f"target status is {target}. Allowed actions from {finding.status}: {allowed_text}."
    )


def update_review_finding(
    store: ProjectStore,
    finding_id: UUID,
    action: FindingAction,
    actor: str,
    note: str | None = None,
    reason: str | None = None,
    scope: str | None = None,
    until: str | None = None,
) -> ImplementationFinding:
    """Move one finding through its lifecycle, recording attribution."""
    if action not in _ACTIONS:
        raise ImplementationReviewArgumentError(
            f"Unsupported finding action {action!r}; allowed actions are {', '.join(_ACTIONS)}."
        )
    actor = _single_line(actor, "actor")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)

        row = _select_finding(connection, finding_id)
        if row is None:
            raise ImplementationFindingNotFoundError(
                f"Implementation finding not found: {finding_id}"
            )
        finding = _finding_from_row(row)

        if finding.status in TERMINAL_FINDING_STATUSES:
            _illegal_transition(finding, action)
        if action not in _ALLOWED_BY_STATUS[finding.status]:
            _illegal_transition(finding, action)

        now = datetime.now(UTC)
        note = _optional_text(note, "note")
        updates: dict[str, object] = {}

        if action == "propose_resolution":
            updates = {
                "status": "resolution_proposed",
                "resolution_proposed_by": actor,
                "resolution_proposed_at": now,
                "resolution_note": note,
            }
        elif action == "withdraw_resolution":
            updates = {
                "status": "open",
                "resolution_proposed_by": None,
                "resolution_proposed_at": None,
                "resolution_note": None,
            }
        elif action == "resolve":
            actor_key = actor.strip()
            if actor_key == finding.raised_by.strip() or (
                finding.resolution_proposed_by is not None
                and actor_key == finding.resolution_proposed_by.strip()
            ):
                raise ImplementationReviewArgumentError(_SELF_CLOSE_MESSAGE)
            updates = {
                "status": "resolved",
                "closed_by": actor,
                "closed_at": now,
                "closure_note": note,
            }
        elif action == "accept_risk":
            reason = _text(reason, "accepted-risk reason")
            scope = _text(scope, "accepted-risk scope")
            updates = {
                "status": "accepted_risk",
                "closed_by": actor,
                "closed_at": now,
                "closure_note": note,
                "accepted_risk_reason": reason,
                "accepted_risk_scope": scope,
                "accepted_risk_until": _optional_text(until, "accepted-risk until"),
            }
        else:  # mark_not_applicable
            updates = {
                "status": "not_applicable",
                "closed_by": actor,
                "closed_at": now,
                "closure_note": note,
            }

        updated = finding.model_copy(update=updates)

        connection.execute(
            """
            UPDATE implementation_findings
            SET status = ?,
                resolution_proposed_by = ?,
                resolution_proposed_at = ?,
                resolution_note = ?,
                closed_by = ?,
                closed_at = ?,
                closure_note = ?,
                accepted_risk_reason = ?,
                accepted_risk_scope = ?,
                accepted_risk_until = ?
            WHERE id = ?
            """,
            (
                updated.status,
                updated.resolution_proposed_by,
                (
                    updated.resolution_proposed_at.isoformat()
                    if updated.resolution_proposed_at is not None
                    else None
                ),
                updated.resolution_note,
                updated.closed_by,
                updated.closed_at.isoformat() if updated.closed_at is not None else None,
                updated.closure_note,
                updated.accepted_risk_reason,
                updated.accepted_risk_scope,
                updated.accepted_risk_until,
                str(updated.id),
            ),
        )

    return updated


def get_implementation_review(
    store: ProjectStore,
    review_id: UUID,
) -> ImplementationReviewDetail:
    """Read one review with every finding recorded under it."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)

        row = _select_review(connection, review_id)
        if row is None:
            raise ImplementationReviewNotFoundError(f"Implementation review not found: {review_id}")
        review = _review_from_row(row)
        findings = tuple(load_findings_for_review(connection, review_id))

    return ImplementationReviewDetail(review=review, findings=findings)


def list_review_findings(
    store: ProjectStore,
    candidate_id: UUID,
    status: FindingStatus | None = None,
) -> list[ImplementationFinding]:
    """List one candidate's findings, optionally filtered by status."""
    if status is not None:
        status = _choice(status, _STATUSES, "status")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)

        candidate = connection.execute(
            "SELECT 1 FROM implementation_candidates WHERE id = ?",
            (str(candidate_id),),
        ).fetchone()
        if candidate is None:
            raise ImplementationReviewArgumentError(
                f"Implementation candidate not found: {candidate_id}"
            )

        if status is None:
            rows = connection.execute(
                f"""
                SELECT {", ".join(f"findings.{column}" for column in _FINDING_COLUMNS)}
                FROM implementation_findings AS findings
                JOIN implementation_reviews AS reviews ON reviews.id = findings.review_id
                WHERE reviews.candidate_id = ?
                ORDER BY reviews.reviewed_at, reviews.id, findings.sequence
                """,
                (str(candidate_id),),
            ).fetchall()
        else:
            rows = connection.execute(
                f"""
                SELECT {", ".join(f"findings.{column}" for column in _FINDING_COLUMNS)}
                FROM implementation_findings AS findings
                JOIN implementation_reviews AS reviews ON reviews.id = findings.review_id
                WHERE reviews.candidate_id = ? AND findings.status = ?
                ORDER BY reviews.reviewed_at, reviews.id, findings.sequence
                """,
                (str(candidate_id), status),
            ).fetchall()

    return [_finding_from_row(row) for row in rows]


def load_reviews_for_candidate(connection, candidate_id: UUID) -> list[ImplementationReview]:
    """Load a candidate's reviews inside an existing transaction."""
    rows = connection.execute(
        f"""
        SELECT {", ".join(_REVIEW_COLUMNS)}
        FROM implementation_reviews
        WHERE candidate_id = ?
        ORDER BY reviewed_at, id
        """,
        (str(candidate_id),),
    ).fetchall()
    return [_review_from_row(row) for row in rows]


def load_findings_for_review(connection, review_id: UUID) -> list[ImplementationFinding]:
    """Load one review's findings in sequence order inside an existing transaction."""
    rows = connection.execute(
        f"""
        SELECT {", ".join(_FINDING_COLUMNS)}
        FROM implementation_findings
        WHERE review_id = ?
        ORDER BY sequence
        """,
        (str(review_id),),
    ).fetchall()
    return [_finding_from_row(row) for row in rows]


def load_findings_for_candidate(connection, candidate_id: UUID) -> list[ImplementationFinding]:
    """Load a candidate's findings in review time and sequence order."""
    rows = connection.execute(
        f"""
        SELECT {", ".join(f"findings.{column}" for column in _FINDING_COLUMNS)}
        FROM implementation_findings AS findings
        JOIN implementation_reviews AS reviews ON reviews.id = findings.review_id
        WHERE reviews.candidate_id = ?
        ORDER BY reviews.reviewed_at, reviews.id, findings.sequence
        """,
        (str(candidate_id),),
    ).fetchall()
    return [_finding_from_row(row) for row in rows]


def is_blocking_finding(finding: ImplementationFinding) -> bool:
    """Return True only for a blocking finding that is still active."""
    return finding.blocking and finding.status in OPEN_FINDING_STATUSES
