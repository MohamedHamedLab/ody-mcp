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
    classify_criterion_changes,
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


def behavior_with(
    criteria: tuple[AcceptanceCriterion, ...],
    *,
    record_id=None,
    revision: int = 1,
) -> Behavior:
    return Behavior(
        id=record_id or uuid4(),
        revision=revision,
        title="Correct information",
        statement="Owner corrects discovered information.",
        acceptance_criteria=criteria,
    )


def test_criterion_with_same_id_and_statement_is_unchanged():
    behavior_id = uuid4()
    criterion_id = uuid4()

    previous = behavior_with(
        (AcceptanceCriterion(id=criterion_id, statement="The value is recorded."),),
        record_id=behavior_id,
    )
    proposed = behavior_with(
        (AcceptanceCriterion(id=criterion_id, statement="The value is recorded."),),
        record_id=behavior_id,
        revision=2,
    )

    changes = classify_criterion_changes(previous, proposed)

    assert [change.criterion_id for change in changes.unchanged] == [criterion_id]
    assert changes.meaning_changed == ()
    assert changes.added == ()
    assert changes.removed == ()


def test_criterion_with_same_id_and_changed_statement_is_meaning_changed():
    behavior_id = uuid4()
    criterion_id = uuid4()

    previous = behavior_with(
        (AcceptanceCriterion(id=criterion_id, statement="The old meaning."),),
        record_id=behavior_id,
    )
    proposed = behavior_with(
        (AcceptanceCriterion(id=criterion_id, statement="The new meaning."),),
        record_id=behavior_id,
        revision=2,
    )

    changes = classify_criterion_changes(previous, proposed)

    assert [change.criterion_id for change in changes.meaning_changed] == [criterion_id]
    assert changes.meaning_changed[0].before == "The old meaning."
    assert changes.meaning_changed[0].after == "The new meaning."
    assert changes.unchanged == ()


def test_new_criterion_id_is_added_and_not_unchanged():
    behavior_id = uuid4()
    existing_id = uuid4()
    new_id = uuid4()

    previous = behavior_with(
        (AcceptanceCriterion(id=existing_id, statement="Existing."),),
        record_id=behavior_id,
    )
    proposed = behavior_with(
        (
            AcceptanceCriterion(id=existing_id, statement="Existing."),
            AcceptanceCriterion(id=new_id, statement="New criterion."),
        ),
        record_id=behavior_id,
        revision=2,
    )

    changes = classify_criterion_changes(previous, proposed)

    assert [change.criterion_id for change in changes.added] == [new_id]
    assert changes.added[0].after == "New criterion."
    assert [change.criterion_id for change in changes.unchanged] == [existing_id]
    assert new_id not in {change.criterion_id for change in changes.unchanged}


def test_removed_criterion_id_is_reported_as_removed():
    behavior_id = uuid4()
    kept_id = uuid4()
    removed_id = uuid4()

    previous = behavior_with(
        (
            AcceptanceCriterion(id=kept_id, statement="Kept."),
            AcceptanceCriterion(id=removed_id, statement="Removed."),
        ),
        record_id=behavior_id,
    )
    proposed = behavior_with(
        (AcceptanceCriterion(id=kept_id, statement="Kept."),),
        record_id=behavior_id,
        revision=2,
    )

    changes = classify_criterion_changes(previous, proposed)

    assert [change.criterion_id for change in changes.removed] == [removed_id]
    assert changes.removed[0].before == "Removed."
    assert changes.removed[0].after is None


def test_identical_statement_text_under_different_ids_is_not_unchanged():
    behavior_id = uuid4()
    previous_id = uuid4()
    proposed_id = uuid4()

    previous = behavior_with(
        (AcceptanceCriterion(id=previous_id, statement="Identical text."),),
        record_id=behavior_id,
    )
    proposed = behavior_with(
        (AcceptanceCriterion(id=proposed_id, statement="Identical text."),),
        record_id=behavior_id,
        revision=2,
    )

    changes = classify_criterion_changes(previous, proposed)

    assert [change.criterion_id for change in changes.added] == [proposed_id]
    assert [change.criterion_id for change in changes.removed] == [previous_id]
    assert changes.unchanged == ()
    assert changes.meaning_changed == ()


def test_reordering_criteria_without_changing_text_is_unchanged():
    behavior_id = uuid4()
    first = AcceptanceCriterion(id=uuid4(), statement="First.")
    second = AcceptanceCriterion(id=uuid4(), statement="Second.")

    previous = behavior_with((first, second), record_id=behavior_id)
    proposed = behavior_with((second, first), record_id=behavior_id, revision=2)

    changes = classify_criterion_changes(previous, proposed)

    assert [change.criterion_id for change in changes.unchanged] == [second.id, first.id]
    assert changes.meaning_changed == ()
    assert changes.added == ()
    assert changes.removed == ()


def test_duplicate_criterion_ids_in_one_revision_are_rejected():
    criterion_id = uuid4()

    with pytest.raises(
        ValidationError,
        match="Acceptance criterion IDs must be unique",
    ):
        behavior_with(
            (
                AcceptanceCriterion(id=criterion_id, statement="First."),
                AcceptanceCriterion(id=criterion_id, statement="Second."),
            ),
        )


def test_criteria_cannot_be_compared_across_behaviour_ids():
    previous = behavior_with((AcceptanceCriterion(id=uuid4(), statement="Old."),))
    proposed = behavior_with(
        (AcceptanceCriterion(id=uuid4(), statement="New."),),
        record_id=uuid4(),
        revision=2,
    )

    with pytest.raises(ValueError):
        classify_criterion_changes(previous, proposed)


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
