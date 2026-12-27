"""Composite workflow operations that reduce multi-step MCP tool chatter."""

from collections.abc import Sequence
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.reviews import (
    FindingSeverity,
    FindingSubjectKind,
    ImplementationReviewDetail,
    ReviewType,
)
from ..store import ProjectStore
from .acceptance import AcceptanceReadiness, acceptance_readiness
from .implementation_reviews import (
    get_implementation_review,
    record_implementation_review,
    record_review_finding,
)


class ReviewFindingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    severity: FindingSeverity
    blocking: bool
    description: str
    subject_kind: FindingSubjectKind = "other"
    subject_ref: str = "checkpoint"
    expected: str = "Meets approved acceptance criteria."
    actual: str = "See description."
    reproduction: str | None = None
    evidence_refs: tuple[UUID, ...] = ()


class CheckpointReviewOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    review: ImplementationReviewDetail
    acceptance_readiness: AcceptanceReadiness


def record_checkpoint_review(
    store: ProjectStore,
    *,
    candidate_id: UUID,
    review_type: ReviewType,
    reviewer: str,
    summary: str,
    findings: Sequence[ReviewFindingInput] = (),
) -> CheckpointReviewOutcome:
    """Record a review, append all findings, and return updated acceptance readiness."""
    review = record_implementation_review(
        store,
        candidate_id=candidate_id,
        review_type=review_type,
        reviewer=reviewer,
        notes=summary,
    )
    for finding in findings:
        record_review_finding(
            store,
            review_id=review.id,
            severity=finding.severity,
            blocking=finding.blocking,
            subject_kind=finding.subject_kind,
            subject_ref=finding.subject_ref,
            description=finding.description,
            expected=finding.expected,
            actual=finding.actual,
            reproduction=finding.reproduction,
            evidence_refs=finding.evidence_refs,
            raised_by=reviewer,
        )
    detail = get_implementation_review(store, review.id)
    readiness = acceptance_readiness(store, candidate_id)
    return CheckpointReviewOutcome(review=detail, acceptance_readiness=readiness)
