"""Durable implementation reviews and their findings.

A review binds to one exact implementation candidate, not to a contract or a
branch. A finding records one concrete observation about that candidate and
moves through a small lifecycle. Neither reviews nor findings are owner
acceptance.

The module is framework-free: it imports no SQLite, MCP, CLI or filesystem code.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .knowledge import NonEmptyText

ReviewType = Literal[
    "correctness",
    "architecture",
    "tests",
    "security",
    "maintainability",
    "usability",
]
FindingSeverity = Literal["critical", "high", "medium", "low", "advisory"]
FindingStatus = Literal[
    "open",
    "resolution_proposed",
    "resolved",
    "accepted_risk",
    "not_applicable",
]
FindingSubjectKind = Literal["record", "criterion", "file", "symbol", "evidence", "other"]
FindingAction = Literal[
    "propose_resolution",
    "withdraw_resolution",
    "resolve",
    "accept_risk",
    "mark_not_applicable",
]

OPEN_FINDING_STATUSES: tuple[FindingStatus, ...] = ("open", "resolution_proposed")
TERMINAL_FINDING_STATUSES: tuple[FindingStatus, ...] = (
    "resolved",
    "accepted_risk",
    "not_applicable",
)


class ImplementationReview(BaseModel):
    """One review of one exact implementation candidate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    candidate_id: UUID
    contract_id: UUID
    contract_revision: Annotated[int, Field(ge=1)]
    review_type: ReviewType
    reviewer: NonEmptyText
    notes: NonEmptyText
    reviewed_at: datetime


class ImplementationFinding(BaseModel):
    """One append-only finding raised by a review."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    review_id: UUID
    sequence: Annotated[int, Field(ge=1)]
    severity: FindingSeverity
    blocking: bool
    status: FindingStatus
    subject_kind: FindingSubjectKind
    subject_ref: NonEmptyText
    description: NonEmptyText
    expected: NonEmptyText
    actual: NonEmptyText
    reproduction: NonEmptyText | None = None
    evidence_refs: tuple[UUID, ...] = ()
    raised_by: NonEmptyText
    raised_at: datetime
    resolution_proposed_by: NonEmptyText | None = None
    resolution_proposed_at: datetime | None = None
    resolution_note: NonEmptyText | None = None
    closed_by: NonEmptyText | None = None
    closed_at: datetime | None = None
    closure_note: NonEmptyText | None = None
    accepted_risk_reason: NonEmptyText | None = None
    accepted_risk_scope: NonEmptyText | None = None
    accepted_risk_until: str | None = None


class ImplementationReviewDetail(BaseModel):
    """One review together with every finding recorded under it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    review: ImplementationReview
    findings: tuple[ImplementationFinding, ...] = ()
