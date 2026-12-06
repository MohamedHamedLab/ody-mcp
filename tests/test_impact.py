from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.application.impact import (
    ImpactAnalyzer,
    ImpactCategory,
    ImpactTruncationReason,
)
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
from ody_mcp.server import build_server


def add_requirement(knowledge, title) -> Requirement:
    record = Requirement(
        id=uuid4(),
        revision=1,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=f"System must support {title}.",
    )

    knowledge.append_revision(record, expected_revision=0)

    return record


def add_story(knowledge, title) -> UserStory:
    record = UserStory(
        id=uuid4(),
        revision=1,
        title=title,
        actor="Business owner",
        need=f"Use {title}.",
        benefit="Achieve the intended outcome.",
    )

    knowledge.append_revision(record, expected_revision=0)

    return record


def add_behavior(knowledge, title) -> Behavior:
    record = Behavior(
        id=uuid4(),
        revision=1,
        title=title,
        statement=f"System performs {title.lower()}.",
        acceptance_criteria=(
            AcceptanceCriterion(
                id=uuid4(),
                statement=f"{title} is observable.",
            ),
        ),
    )

    knowledge.append_revision(record, expected_revision=0)

    return record


def add_decision(knowledge, title) -> Decision:
    option = DecisionOption(
        id=uuid4(),
        description=f"Choose {title}.",
    )

    record = Decision(
        id=uuid4(),
        revision=1,
        title=title,
        question=f"How should {title} be applied?",
        options=(option,),
        selected_option_id=option.id,
        rationale="Exercise impact prioritisation.",
    )

    knowledge.append_revision(record, expected_revision=0)

    return record


def connect(relationships, source, target, kind) -> None:
    relationships.add_relationship(
        Relationship(
            id=uuid4(),
            source=RecordReference(id=source.id, kind=source.kind),
            target=RecordReference(id=target.id, kind=target.kind),
            kind=kind,
        )
    )


def build_story_graph(project_store):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    story = add_story(knowledge, "Review business information")
    first = add_behavior(knowledge, "Confirm information")
    second = add_behavior(knowledge, "Correct information")

    connect(relationships, first, story, RelationshipKind.BELONGS_TO)
    connect(relationships, second, story, RelationshipKind.BELONGS_TO)

    return story, first, second


def test_requirement_impact(project_store, graph):
    requirement, story, behavior, decision = graph

    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(requirement.id)

    impacted_ids = {record.record_id for record in result.potential_impact}

    context_ids = {record.record_id for record in result.related_context}

    assert story.id in impacted_ids
    assert behavior.id in impacted_ids
    assert decision.id in context_ids

    assert requirement.id not in impacted_ids


def test_decision_impact(project_store, graph):
    requirement, story, behavior, decision = graph

    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(decision.id)

    impacted_ids = {record.record_id for record in result.potential_impact}

    assert requirement.id in impacted_ids
    assert story.id in impacted_ids
    assert behavior.id in impacted_ids


def test_behavior_context_does_not_propagate(
    project_store,
    graph,
):
    requirement, story, behavior, decision = graph

    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(behavior.id)

    assert result.potential_impact == []

    context_ids = {record.record_id for record in result.related_context}

    assert story.id in context_ids
    assert requirement.id in context_ids

    assert decision.id not in context_ids


def test_impact_contains_explanation_path(
    project_store,
    graph,
):
    _, _, behavior, decision = graph

    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(decision.id)

    impacted_behavior = next(
        record for record in result.potential_impact if record.record_id == behavior.id
    )

    assert impacted_behavior.category == ImpactCategory.POTENTIAL_IMPACT

    assert len(impacted_behavior.path) == 2

    assert impacted_behavior.path[0].from_record_id == decision.id

    assert impacted_behavior.path[-1].to_record_id == behavior.id


def test_impact_analysis_is_read_only(
    project_store,
    graph,
):
    analyzer = ImpactAnalyzer(project_store)

    revision = project_store.get_summary().graph_revision

    analyzer.analyze(graph[0].id)

    assert project_store.get_summary().graph_revision == revision


def test_impact_analysis_reports_truncation(
    project_store,
    graph,
):
    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(
        graph[3].id,
        max_depth=1,
    )

    assert result.truncated
    assert result.truncated_reason == ImpactTruncationReason.DEPTH_LIMIT
    assert result.traversal_complete is False


def test_transitive_dependency_impact(project_store):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    first = add_requirement(knowledge, "A")
    second = add_requirement(knowledge, "B")
    third = add_requirement(knowledge, "C")

    connect(relationships, first, second, RelationshipKind.DEPENDS_ON)
    connect(relationships, second, third, RelationshipKind.DEPENDS_ON)

    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(third.id)

    impacted_ids = {record.record_id for record in result.potential_impact}

    assert impacted_ids == {first.id, second.id}

    first_record = next(
        record for record in result.potential_impact if record.record_id == first.id
    )

    assert len(first_record.path) == 2
    assert first_record.path[0].from_record_id == third.id
    assert first_record.path[-1].to_record_id == first.id


def test_max_records_limit_is_reported(project_store):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    first = add_requirement(knowledge, "A")
    second = add_requirement(knowledge, "B")
    third = add_requirement(knowledge, "C")
    fourth = add_requirement(knowledge, "D")

    connect(relationships, first, second, RelationshipKind.DEPENDS_ON)
    connect(relationships, second, third, RelationshipKind.DEPENDS_ON)
    connect(relationships, third, fourth, RelationshipKind.DEPENDS_ON)

    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(fourth.id, max_records=1)

    assert result.truncated
    assert result.truncated_reason == ImpactTruncationReason.RESULT_LIMIT
    assert result.traversal_complete is True
    assert [record.record_id for record in result.potential_impact] == [third.id]


def test_affected_records_are_prioritised_over_earlier_context(project_store):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    requirement = add_requirement(knowledge, "Affected requirement")
    story = add_story(knowledge, "Affected story")
    behavior = add_behavior(knowledge, "Affected behavior")
    decision = add_decision(knowledge, "Constraining decision")

    # The context edge is introduced first, so it is the first relationship
    # inspected for the requirement. It must not consume the result budget.
    connect(relationships, decision, requirement, RelationshipKind.CONSTRAINS)
    connect(relationships, story, requirement, RelationshipKind.SATISFIES)
    connect(relationships, behavior, requirement, RelationshipKind.SATISFIES)

    result = ImpactAnalyzer(project_store).analyze(
        requirement.id,
        max_records=1,
    )

    assert [record.record_id for record in result.potential_impact] == [story.id]
    assert result.related_context == []
    assert result.truncated is True
    assert result.truncated_reason == ImpactTruncationReason.RESULT_LIMIT
    assert result.traversal_complete is True


def test_context_record_is_promoted_to_potential_impact(project_store):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    affected = add_requirement(knowledge, "Affected")
    first = add_requirement(knowledge, "First")
    second = add_requirement(knowledge, "Second")

    option = DecisionOption(
        id=uuid4(),
        description="Constrain the affected records.",
    )

    decision = Decision(
        id=uuid4(),
        revision=1,
        title="Impact policy",
        question="Which records are constrained?",
        options=(option,),
        selected_option_id=option.id,
        rationale="Exercise context promotion.",
    )

    knowledge.append_revision(decision, expected_revision=0)

    connect(relationships, decision, second, RelationshipKind.CONSTRAINS)
    connect(relationships, decision, first, RelationshipKind.CONSTRAINS)
    connect(relationships, second, affected, RelationshipKind.DEPENDS_ON)
    connect(relationships, affected, first, RelationshipKind.DEPENDS_ON)

    analyzer = ImpactAnalyzer(project_store)

    result = analyzer.analyze(decision.id)

    impacted_ids = {record.record_id for record in result.potential_impact}
    context_ids = {record.record_id for record in result.related_context}

    assert affected.id in impacted_ids
    assert affected.id not in context_ids

    promoted = next(
        record for record in result.potential_impact if record.record_id == affected.id
    )

    # The context path reached the record first through ``second``; promotion
    # replaced it with the impact path that arrived later through ``first``.
    assert promoted.path[0].from_record_id == decision.id
    assert promoted.path[0].to_record_id == first.id
    assert promoted.path[-1].from_record_id == first.id
    assert promoted.path[-1].to_record_id == affected.id
    assert promoted.path[-1].relationship_kind == RelationshipKind.DEPENDS_ON

    assert len({record.record_id for record in result.potential_impact}) == len(
        result.potential_impact
    )


def test_impact_order_is_deterministic(project_store, graph):
    analyzer = ImpactAnalyzer(project_store)

    first = analyzer.analyze(graph[3].id, max_records=2)
    second = analyzer.analyze(graph[3].id, max_records=2)

    assert [record.record_id for record in first.potential_impact] == [
        record.record_id for record in second.potential_impact
    ]
    assert [record.record_id for record in first.related_context] == [
        record.record_id for record in second.related_context
    ]


def test_traversal_work_limit_stops_exploration(project_store, monkeypatch):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    first = add_requirement(knowledge, "A")
    second = add_requirement(knowledge, "B")
    third = add_requirement(knowledge, "C")
    fourth = add_requirement(knowledge, "D")

    connect(relationships, first, second, RelationshipKind.DEPENDS_ON)
    connect(relationships, second, third, RelationshipKind.DEPENDS_ON)
    connect(relationships, third, fourth, RelationshipKind.DEPENDS_ON)

    monkeypatch.setattr(
        "ody_mcp.application.impact._TRAVERSAL_WORK_LIMIT",
        1,
    )

    result = ImpactAnalyzer(project_store).analyze(fourth.id)

    assert result.truncated is True
    assert result.truncated_reason == ImpactTruncationReason.WORK_LIMIT
    assert result.traversal_complete is False
    assert [record.record_id for record in result.potential_impact] == [third.id]


def test_story_impact_includes_its_behaviors(project_store):
    story, first, second = build_story_graph(project_store)

    result = ImpactAnalyzer(project_store).analyze(story.id)

    impacted = {record.record_id: record for record in result.potential_impact}

    assert set(impacted) == {first.id, second.id}
    assert result.related_context == []
    assert result.truncated is False

    for record in impacted.values():
        assert record.category == ImpactCategory.POTENTIAL_IMPACT
        assert len(record.path) == 1

        step = record.path[0]

        assert step.from_record_id == story.id
        assert step.to_record_id == record.record_id
        assert step.relationship_kind == RelationshipKind.BELONGS_TO


def test_behavior_impact_treats_parent_story_as_context_only(project_store):
    story, behavior, sibling = build_story_graph(project_store)

    result = ImpactAnalyzer(project_store).analyze(behavior.id)

    assert result.potential_impact == []

    context_ids = {record.record_id for record in result.related_context}

    assert context_ids == {story.id}

    assert sibling.id not in context_ids
    assert result.truncated is False


@pytest.mark.anyio
async def test_impact_analysis_through_mcp(project_store, graph):
    requirement, story, behavior, decision = graph

    async with Client(build_server(project_store)) as client:
        result = await client.call_tool(
            "analyze_impact",
            {"record_id": str(decision.id)},
        )

        assert not result.is_error

        analysis = result.structured_content

        assert analysis["root_record_id"] == str(decision.id)
        assert analysis["root_record_revision"] == 1
        assert analysis["graph_revision"] == 8
        assert analysis["truncated"] is False

        impacted = {
            record["record_id"]: record for record in analysis["potential_impact"]
        }

        assert str(requirement.id) in impacted
        assert str(story.id) in impacted
        assert str(behavior.id) in impacted

        behavior_impact = impacted[str(behavior.id)]

        assert behavior_impact["category"] == "potential_impact"
        assert len(behavior_impact["path"]) == 2
        assert behavior_impact["path"][0]["from_record_id"] == str(decision.id)
        assert behavior_impact["path"][-1]["to_record_id"] == str(behavior.id)
