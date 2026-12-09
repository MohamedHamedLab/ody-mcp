from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .delivery import DeliveryStoryPlan
from .knowledge import KnowledgeRecord, NonEmptyText
from .relationships import Relationship
from .text import ensure_single_line


class ProposalStatus(StrEnum):
    DRAFT = "draft"
    APPLIED = "applied"
    WITHDRAWN = "withdrawn"


class OperationKind(StrEnum):
    CREATE_RECORD = "create_record"
    REVISE_RECORD = "revise_record"
    ADD_RELATIONSHIP = "add_relationship"
    RETIRE_RELATIONSHIP = "retire_relationship"


class CreateRecord(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    operation: Literal[OperationKind.CREATE_RECORD] = OperationKind.CREATE_RECORD
    record: KnowledgeRecord

    @model_validator(mode="after")
    def validate_revision(self):
        if self.record.revision != 1:
            raise ValueError("A created record must start at revision 1.")

        return self


class ReviseRecord(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    operation: Literal[OperationKind.REVISE_RECORD] = OperationKind.REVISE_RECORD
    expected_revision: int = Field(ge=1)
    record: KnowledgeRecord

    @model_validator(mode="after")
    def validate_revision(self):
        if self.record.revision != self.expected_revision + 1:
            raise ValueError("A revised record must increment the expected revision.")

        return self


class AddRelationship(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    operation: Literal[OperationKind.ADD_RELATIONSHIP] = OperationKind.ADD_RELATIONSHIP
    relationship: Relationship


class RetireRelationship(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    operation: Literal[OperationKind.RETIRE_RELATIONSHIP] = OperationKind.RETIRE_RELATIONSHIP
    relationship_id: UUID


ChangeOperation = Annotated[
    CreateRecord | ReviseRecord | AddRelationship | RetireRelationship,
    Field(discriminator="operation"),
]


class OpenQuestion(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    question: NonEmptyText
    blocking: bool = True


class ProposalProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    original_owner_intent: str | None = None
    owner_decisions: tuple[NonEmptyText, ...] = ()
    source_references: tuple[NonEmptyText, ...] = ()

    @field_validator("original_owner_intent")
    @classmethod
    def validate_original_owner_intent(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Original owner intent must contain text.")
        return value


PROPOSAL_REVIEW_SECTIONS = (
    ("goal_and_decision", "Goal and decision for you"),
    ("business_rules_and_behavior", "Business rules and expected behavior"),
    ("specification_and_design", "Specification and solution design"),
    ("implementation_plan", "Implementation plan"),
    ("validation_and_owner_review", "Validation and owner review"),
)

ReviewBullets = Annotated[
    tuple[Annotated[NonEmptyText, Field(max_length=280)], ...],
    Field(min_length=1, max_length=6),
]


class ProposalReviewBrief(BaseModel):
    """Plain-language bullets prepared for one exact proposal revision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    goal_and_decision: ReviewBullets
    business_rules_and_behavior: ReviewBullets
    specification_and_design: ReviewBullets
    implementation_plan: ReviewBullets
    validation_and_owner_review: ReviewBullets

    @field_validator(*(field for field, _ in PROPOSAL_REVIEW_SECTIONS))
    @classmethod
    def validate_bullets(cls, bullets: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(ensure_single_line(bullet, "review brief bullet") for bullet in bullets)

    def sections(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        return tuple((heading, getattr(self, field)) for field, heading in PROPOSAL_REVIEW_SECTIONS)


class ProposalRevision(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    proposal_id: UUID
    revision: int = Field(ge=1)
    base_graph_revision: int = Field(ge=0)
    title: NonEmptyText
    summary: NonEmptyText
    rationale: NonEmptyText
    operations: tuple[ChangeOperation, ...] = Field(min_length=1)
    open_questions: tuple[OpenQuestion, ...] = ()
    created_at: datetime
    # Omitting absent provenance preserves existing canonical payloads and digests.
    provenance: ProposalProvenance | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    review_brief: ProposalReviewBrief | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    delivery_story: DeliveryStoryPlan | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def has_blocking_questions(self) -> bool:
        return any(question.blocking for question in self.open_questions)

    @model_validator(mode="after")
    def validate_operations(self):
        record_ids = [
            operation.record.id
            for operation in self.operations
            if isinstance(operation, (CreateRecord, ReviseRecord))
        ]

        if len(record_ids) != len(set(record_ids)):
            raise ValueError("A record may only be changed once per revision.")

        relationship_ids: list[UUID] = []

        for operation in self.operations:
            if isinstance(operation, AddRelationship):
                relationship_ids.append(operation.relationship.id)
            elif isinstance(operation, RetireRelationship):
                relationship_ids.append(operation.relationship_id)

        if len(relationship_ids) != len(set(relationship_ids)):
            raise ValueError("A relationship may only change once per revision.")

        question_ids = [question.id for question in self.open_questions]

        if len(question_ids) != len(set(question_ids)):
            raise ValueError("Open question IDs must be unique.")

        return self


class ChangeProposal(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    status: ProposalStatus
    current_revision: int = Field(ge=1)
    created_at: datetime
    withdrawn_at: datetime | None = None
    withdrawn_by: NonEmptyText | None = None
    withdrawn_reason: NonEmptyText | None = None


class Approval(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    proposal_id: UUID
    proposal_revision: int = Field(ge=1)
    proposal_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved_by: NonEmptyText
    approved_at: datetime
    base_graph_revision: int = Field(ge=0)
    applied_graph_revision: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_graph_revision(self):
        if self.applied_graph_revision != self.base_graph_revision + 1:
            raise ValueError("Applying a proposal advances the graph by one revision.")

        return self
