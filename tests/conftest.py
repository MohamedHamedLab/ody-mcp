"""Shared pytest fixtures."""

from uuid import uuid4

import pytest

from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    Decision,
    DecisionOption,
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
from ody_mcp.relationship_store import RelationshipStore
from ody_mcp.store import ProjectStore


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def project_store(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()

    store = ProjectStore(tmp_path / "engineering.sqlite3")

    store.initialize(repository, "Test Project")

    return store


@pytest.fixture
def graph(project_store):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Business information accuracy",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Owners must confirm discovered information.",
    )

    story = UserStory(
        id=uuid4(),
        revision=1,
        title="Review business information",
        actor="Business owner",
        need="Review discovered information",
        benefit="Ensure information is accurate",
    )

    behavior = Behavior(
        id=uuid4(),
        revision=1,
        title="Correct discovered information",
        statement="Owner corrects inaccurate information.",
        acceptance_criteria=(
            AcceptanceCriterion(
                id=uuid4(),
                statement="Original provenance is preserved.",
            ),
        ),
    )

    option = DecisionOption(
        id=uuid4(),
        description="Preserve original information.",
    )

    decision = Decision(
        id=uuid4(),
        revision=1,
        title="Information provenance",
        question="How should corrections be stored?",
        options=(option,),
        selected_option_id=option.id,
        rationale="Maintain traceability.",
    )

    for record in (
        requirement,
        story,
        behavior,
        decision,
    ):
        knowledge.append_revision(
            record,
            expected_revision=0,
        )

    def connect(source, target, kind):
        relationships.add_relationship(
            Relationship(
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
        )

    connect(
        behavior,
        story,
        RelationshipKind.BELONGS_TO,
    )

    connect(
        behavior,
        requirement,
        RelationshipKind.SATISFIES,
    )

    connect(
        story,
        requirement,
        RelationshipKind.SATISFIES,
    )

    connect(
        decision,
        requirement,
        RelationshipKind.CONSTRAINS,
    )

    return requirement, story, behavior, decision
