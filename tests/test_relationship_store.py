from uuid import uuid4

import pytest

from ody_mcp.domain.knowledge import (
    RecordKind,
    Requirement,
    RequirementKind,
    UserStory,
)
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.relationship_store import (
    DependencyCycleError,
    DuplicateRelationshipError,
    RelationshipStore,
    RelationshipStoreError,
)
from ody_mcp.store import ProjectStore


@pytest.fixture
def stores(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()

    project = ProjectStore(tmp_path / "engineering.sqlite3")

    project.initialize(repository, "Test Project")

    return (
        project,
        KnowledgeStore(project),
        RelationshipStore(project),
    )


def create_requirement(knowledge, title):
    record = Requirement(
        id=uuid4(),
        revision=1,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=f"System must support {title}.",
    )

    knowledge.append_revision(
        record,
        expected_revision=0,
    )

    return record


def create_story(knowledge):
    story = UserStory(
        id=uuid4(),
        revision=1,
        title="Review business information",
        actor="Business owner",
        need="Review discovered information",
        benefit="Ensure business information is accurate",
    )

    knowledge.append_revision(
        story,
        expected_revision=0,
    )

    return story


def make_relationship(source, target, kind):
    return Relationship(
        id=uuid4(),
        source=RecordReference(
            id=source.id,
            kind=source.kind,
        ),
        target=RecordReference(
            id=target.id,
            kind=target.kind,
        ),
        kind=kind,
    )


def test_persist_relationship(stores):
    project, knowledge, relationships = stores

    requirement = create_requirement(
        knowledge,
        "Owner confirmation",
    )

    story = create_story(knowledge)

    relationship = make_relationship(
        story,
        requirement,
        RelationshipKind.SATISFIES,
    )

    stored = relationships.add_relationship(relationship)

    assert stored.is_active
    assert stored.introduced_at_revision == 3
    assert project.get_summary().graph_revision == 3

    assert relationships.list_relationships(story.id) == [stored]

    assert relationships.list_relationships(requirement.id) == [stored]


def test_reject_duplicate_relationship(stores):
    project, knowledge, relationships = stores

    requirement = create_requirement(
        knowledge,
        "Owner confirmation",
    )

    story = create_story(knowledge)

    relationships.add_relationship(
        make_relationship(
            story,
            requirement,
            RelationshipKind.SATISFIES,
        )
    )

    with pytest.raises(DuplicateRelationshipError):
        relationships.add_relationship(
            make_relationship(
                story,
                requirement,
                RelationshipKind.SATISFIES,
            )
        )

    assert project.get_summary().graph_revision == 3


def test_reject_missing_reference(stores):
    project, knowledge, relationships = stores

    story = create_story(knowledge)

    relationship = Relationship(
        id=uuid4(),
        source=RecordReference(
            id=story.id,
            kind=RecordKind.STORY,
        ),
        target=RecordReference(
            id=uuid4(),
            kind=RecordKind.REQUIREMENT,
        ),
        kind=RelationshipKind.SATISFIES,
    )

    with pytest.raises(RelationshipStoreError):
        relationships.add_relationship(relationship)

    assert project.get_summary().graph_revision == 1


def test_reject_reference_type_mismatch(stores):
    project, knowledge, relationships = stores

    requirement = create_requirement(
        knowledge,
        "Owner confirmation",
    )

    story = create_story(knowledge)

    relationship = Relationship(
        id=uuid4(),
        source=RecordReference(
            id=requirement.id,
            kind=RecordKind.STORY,
        ),
        target=RecordReference(
            id=story.id,
            kind=RecordKind.REQUIREMENT,
        ),
        kind=RelationshipKind.SATISFIES,
    )

    with pytest.raises(RelationshipStoreError):
        relationships.add_relationship(relationship)

    assert project.get_summary().graph_revision == 2


def test_reject_dependency_cycle(stores):
    project, knowledge, relationships = stores

    first = create_requirement(knowledge, "A")
    second = create_requirement(knowledge, "B")
    third = create_requirement(knowledge, "C")

    relationships.add_relationship(
        make_relationship(
            first,
            second,
            RelationshipKind.DEPENDS_ON,
        )
    )

    relationships.add_relationship(
        make_relationship(
            second,
            third,
            RelationshipKind.DEPENDS_ON,
        )
    )

    with pytest.raises(DependencyCycleError):
        relationships.add_relationship(
            make_relationship(
                third,
                first,
                RelationshipKind.DEPENDS_ON,
            )
        )

    assert project.get_summary().graph_revision == 5


def test_retire_relationship_preserves_history(stores):
    project, knowledge, relationships = stores

    requirement = create_requirement(
        knowledge,
        "Owner confirmation",
    )

    story = create_story(knowledge)

    stored = relationships.add_relationship(
        make_relationship(
            story,
            requirement,
            RelationshipKind.SATISFIES,
        )
    )

    retired_revision = relationships.retire_relationship(stored.id)

    assert retired_revision == 4

    assert relationships.list_relationships(story.id) == []

    historical = relationships.list_relationships(
        story.id,
        at_revision=3,
    )

    assert len(historical) == 1
    assert historical[0].id == stored.id

    assert (
        relationships.list_relationships(
            story.id,
            at_revision=4,
        )
        == []
    )

    assert project.get_summary().graph_revision == 4


def test_retirement_is_idempotent(stores):
    project, knowledge, relationships = stores

    requirement = create_requirement(
        knowledge,
        "Owner confirmation",
    )

    story = create_story(knowledge)

    stored = relationships.add_relationship(
        make_relationship(
            story,
            requirement,
            RelationshipKind.SATISFIES,
        )
    )

    first = relationships.retire_relationship(stored.id)
    second = relationships.retire_relationship(stored.id)

    assert first == second
    assert project.get_summary().graph_revision == 4


def test_retired_relationship_can_be_reintroduced(stores):
    project, knowledge, relationships = stores

    requirement = create_requirement(
        knowledge,
        "Owner confirmation",
    )

    story = create_story(knowledge)

    first = relationships.add_relationship(
        make_relationship(
            story,
            requirement,
            RelationshipKind.SATISFIES,
        )
    )

    relationships.retire_relationship(first.id)

    second = relationships.add_relationship(
        make_relationship(
            story,
            requirement,
            RelationshipKind.SATISFIES,
        )
    )

    assert first.id != second.id
    assert second.introduced_at_revision == 5

    assert relationships.list_relationships(story.id) == [second]

    assert project.get_summary().graph_revision == 5
