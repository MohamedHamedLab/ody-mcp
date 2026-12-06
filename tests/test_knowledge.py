from uuid import uuid4

import pytest
from pydantic import ValidationError

from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    Decision,
    DecisionOption,
    RecordKind,
    Requirement,
    RequirementKind,
)
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)


def test_requirement_has_stable_identity():
    identity = uuid4()

    requirement = Requirement(
        id=identity,
        revision=1,
        title="Business information accuracy",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Owners must be able to correct business information.",
    )

    assert requirement.id == identity
    assert requirement.revision == 1
    assert requirement.kind == RecordKind.REQUIREMENT


def test_requirement_rejects_empty_statement():
    with pytest.raises(ValidationError):
        Requirement(
            id=uuid4(),
            revision=1,
            title="Business information accuracy",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement=" ",
        )


def test_behavior_requires_acceptance_criteria():
    with pytest.raises(ValidationError):
        Behavior(
            id=uuid4(),
            revision=1,
            title="Correct information",
            statement="Owner corrects discovered information.",
            acceptance_criteria=(),
        )


def test_behavior_accepts_valid_criteria():
    behavior = Behavior(
        id=uuid4(),
        revision=1,
        title="Correct information",
        statement="Owner corrects discovered information.",
        acceptance_criteria=(
            AcceptanceCriterion(
                id=uuid4(),
                statement="The corrected value is recorded.",
            ),
        ),
    )

    assert len(behavior.acceptance_criteria) == 1


def test_decision_requires_valid_selected_option():
    option = DecisionOption(
        id=uuid4(),
        description="Require owner confirmation.",
    )

    with pytest.raises(ValidationError):
        Decision(
            id=uuid4(),
            revision=1,
            title="Information confirmation",
            question="How should information be confirmed?",
            options=(option,),
            selected_option_id=uuid4(),
            rationale="Owners retain authority.",
        )


def test_behavior_can_belong_to_story():
    relationship = Relationship(
        id=uuid4(),
        source=RecordReference(
            id=uuid4(),
            kind=RecordKind.BEHAVIOR,
        ),
        target=RecordReference(
            id=uuid4(),
            kind=RecordKind.STORY,
        ),
        kind=RelationshipKind.BELONGS_TO,
    )

    assert relationship.kind == RelationshipKind.BELONGS_TO


def test_invalid_relationship_is_rejected():
    with pytest.raises(ValidationError):
        Relationship(
            id=uuid4(),
            source=RecordReference(
                id=uuid4(),
                kind=RecordKind.DECISION,
            ),
            target=RecordReference(
                id=uuid4(),
                kind=RecordKind.BEHAVIOR,
            ),
            kind=RelationshipKind.BELONGS_TO,
        )


def test_self_referencing_relationship_is_rejected():
    identity = uuid4()

    reference = RecordReference(
        id=identity,
        kind=RecordKind.BEHAVIOR,
    )

    with pytest.raises(ValidationError):
        Relationship(
            id=uuid4(),
            source=reference,
            target=reference,
            kind=RelationshipKind.DEPENDS_ON,
        )
