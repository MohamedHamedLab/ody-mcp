from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

NonEmptyText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
    ),
]


class RecordKind(StrEnum):
    REQUIREMENT = "requirement"
    STORY = "story"
    BEHAVIOR = "behavior"
    DECISION = "decision"


class RequirementKind(StrEnum):
    FUNCTIONAL = "functional"
    BUSINESS_RULE = "business_rule"
    QUALITY_ATTRIBUTE = "quality_attribute"
    CONSTRAINT = "constraint"


class EngineeringRecord(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    revision: int = Field(ge=1)
    title: NonEmptyText


class Requirement(EngineeringRecord):
    kind: Literal[RecordKind.REQUIREMENT] = RecordKind.REQUIREMENT

    requirement_kind: RequirementKind
    statement: NonEmptyText
    rationale: NonEmptyText | None = None


class UserStory(EngineeringRecord):
    kind: Literal[RecordKind.STORY] = RecordKind.STORY

    actor: NonEmptyText
    need: NonEmptyText
    benefit: NonEmptyText


class AcceptanceCriterion(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    statement: NonEmptyText


class Behavior(EngineeringRecord):
    kind: Literal[RecordKind.BEHAVIOR] = RecordKind.BEHAVIOR

    statement: NonEmptyText
    acceptance_criteria: tuple[AcceptanceCriterion, ...] = Field(
        min_length=1,
    )

    @model_validator(mode="after")
    def validate_criteria(self):
        ids = [criterion.id for criterion in self.acceptance_criteria]

        if len(ids) != len(set(ids)):
            raise ValueError("Acceptance criterion IDs must be unique.")

        return self


class DecisionOption(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    description: NonEmptyText


class Decision(EngineeringRecord):
    kind: Literal[RecordKind.DECISION] = RecordKind.DECISION

    question: NonEmptyText
    options: tuple[DecisionOption, ...] = Field(min_length=1)
    selected_option_id: UUID
    rationale: NonEmptyText

    @model_validator(mode="after")
    def validate_selection(self):
        option_ids = [option.id for option in self.options]

        if len(option_ids) != len(set(option_ids)):
            raise ValueError("Decision option IDs must be unique.")

        if self.selected_option_id not in option_ids:
            raise ValueError("Selected option must exist in options.")

        return self


KnowledgeRecord = Annotated[
    Requirement | UserStory | Behavior | Decision,
    Field(discriminator="kind"),
]
