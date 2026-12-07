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
    """One testable condition belonging to a behavior.

    Identity is the ``id`` within the behavior's lineage, never the statement
    text. Stable criterion ids are a human responsibility preserved by the
    drafting tools: reusing an id means "the same criterion", while changing
    its statement changes the criterion's meaning and invalidates prior
    evidence. A new id always denotes a new criterion.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    id: UUID
    statement: NonEmptyText


class CriterionChange(BaseModel):
    """One criterion classified between two revisions of the same behavior."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    criterion_id: UUID
    before: str | None = None
    after: str | None = None


class CriterionChanges(BaseModel):
    """Criterion-level classification of a proposed behavior revision.

    ``added``, ``unchanged`` and ``meaning_changed`` follow the proposed order;
    ``removed`` follows the previous order. A meaning-changed criterion keeps
    its id but not its evidence: evidence is bound to the behavior revision,
    and any revision increments the record revision.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    added: tuple[CriterionChange, ...] = ()
    removed: tuple[CriterionChange, ...] = ()
    unchanged: tuple[CriterionChange, ...] = ()
    meaning_changed: tuple[CriterionChange, ...] = ()


class Behavior(EngineeringRecord):
    """A testable behavior with stable, id-identified acceptance criteria.

    Criteria are the same criterion across revisions iff they share an id
    within this behavior's lineage. A changed statement under the same id is a
    meaning change: prior evidence must not count for the new meaning. A new
    id never inherits evidence. Duplicate ids within one revision are rejected.
    Stable ids are a human responsibility preserved by the drafting tools.
    """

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


def classify_criterion_changes(
    previous: Behavior | None,
    proposed: Behavior,
) -> CriterionChanges:
    """Classify a proposed behavior revision against its predecessor.

    Identity is the criterion id within the behavior lineage. Passing ``None``
    for ``previous`` means there is no predecessor, so every proposed criterion
    is added. Otherwise ``previous`` and ``proposed`` must share a behavior id;
    comparing different lineages raises ``ValueError``.
    """

    if previous is None:
        return CriterionChanges(
            added=tuple(
                CriterionChange(
                    criterion_id=criterion.id,
                    after=criterion.statement,
                )
                for criterion in proposed.acceptance_criteria
            ),
        )

    if previous.id != proposed.id:
        raise ValueError("Acceptance criteria can only be compared within one behavior lineage.")

    before = {criterion.id: criterion.statement for criterion in previous.acceptance_criteria}
    after = {criterion.id: criterion.statement for criterion in proposed.acceptance_criteria}

    added = tuple(
        CriterionChange(criterion_id=criterion.id, after=criterion.statement)
        for criterion in proposed.acceptance_criteria
        if criterion.id not in before
    )
    unchanged = tuple(
        CriterionChange(
            criterion_id=criterion.id,
            before=before[criterion.id],
            after=criterion.statement,
        )
        for criterion in proposed.acceptance_criteria
        if criterion.id in before and before[criterion.id] == criterion.statement
    )
    meaning_changed = tuple(
        CriterionChange(
            criterion_id=criterion.id,
            before=before[criterion.id],
            after=criterion.statement,
        )
        for criterion in proposed.acceptance_criteria
        if criterion.id in before and before[criterion.id] != criterion.statement
    )
    removed = tuple(
        CriterionChange(criterion_id=criterion.id, before=criterion.statement)
        for criterion in previous.acceptance_criteria
        if criterion.id not in after
    )

    return CriterionChanges(
        added=added,
        removed=removed,
        unchanged=unchanged,
        meaning_changed=meaning_changed,
    )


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
