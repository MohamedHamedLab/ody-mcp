from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.application.story_graph import StoryGraph, get_story_graph
from ody_mcp.cli import main
from ody_mcp.domain.evidence import ImplementationEvidence, VerificationEvidence
from ody_mcp.domain.knowledge import AcceptanceCriterion
from ody_mcp.domain.relationships import RecordReference, Relationship, RelationshipKind
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.relationship_store import RelationshipStore
from ody_mcp.server import build_server

COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40


def record_evidence(
    store,
    record,
    outcome=None,
    *,
    commit=COMMIT,
    method="acceptance tests",
    criteria=(),
):
    return EvidenceStore(store).record(
        ImplementationEvidence(
            id=uuid4(),
            record_id=record.id,
            record_revision=record.revision,
            source_commit=commit,
            implementation_paths=("src/feature.py",),
            verification=(
                VerificationEvidence(
                    method=method,
                    outcome=outcome,
                    summary=f"Fixture result: {outcome}",
                    references=("ci://runs/42",),
                    acceptance_criterion_ids=criteria,
                )
                if outcome is not None
                else None
            ),
        )
    )


def revise_behavior(store, behavior, criteria):
    return KnowledgeStore(store).append_revision(
        behavior.model_copy(
            update={"revision": behavior.revision + 1, "acceptance_criteria": criteria}
        ),
        expected_revision=behavior.revision,
    )


def progress_for(result, record):
    return next(item for item in result.progress if item.record_id == record.id)


def test_story_graph_shows_real_links_and_excludes_external_nodes(project_store, graph):
    requirement, story, behavior, decision = graph
    external = story.model_copy(update={"id": uuid4(), "title": "External story"})
    knowledge = KnowledgeStore(project_store)
    knowledge.append_revision(external, expected_revision=0)
    special_title = 'Review "quoted" <records> [draft] #42 & details'
    revised = story.model_copy(update={"title": special_title, "revision": 2})
    knowledge.append_revision(revised, expected_revision=1)

    RelationshipStore(project_store).add_relationship(
        Relationship(
            id=uuid4(),
            kind=RelationshipKind.DEPENDS_ON,
            source=RecordReference(id=story.id, kind=story.kind),
            target=RecordReference(id=external.id, kind=external.kind),
        )
    )
    before = project_store.get_summary()
    result = get_story_graph(project_store, story.id, COMMIT)

    assert result.context.story == revised
    assert result.context.graph_revision == before.graph_revision
    assert len(result.context.relationships) == 4
    assert result.context.behaviors[0].acceptance_criteria == behavior.acceptance_criteria
    assert result.status == "not_verified"
    assert result.record_counts == {"not_verified": 2}
    assert result.mermaid.startswith("flowchart LR\n")
    assert f"n{behavior.id.hex} -->|belongs to| n{story.id.hex}" in result.mermaid
    assert f"n{story.id.hex} -->|satisfies| n{requirement.id.hex}" in result.mermaid
    assert f"n{decision.id.hex} -->|constrains| n{requirement.id.hex}" in result.mermaid
    assert external.id.hex not in result.mermaid
    assert "#34;quoted#34; #60;records#62; #91;draft#93; #35;42 #38;" in result.mermaid
    assert project_store.get_summary() == before


def test_story_graph_evidence_must_match_revision_and_commit(project_store, graph):
    requirement, story, behavior, _ = graph
    record_evidence(project_store, requirement, "passed", commit=OTHER_COMMIT)
    record_evidence(project_store, behavior)
    partial = get_story_graph(project_store, story.id, COMMIT)
    assert partial.record_counts == {"stale": 1, "not_verified": 1}
    assert partial.status == "stale"

    failed = record_evidence(project_store, requirement, "failed")
    blocked = record_evidence(project_store, behavior, "blocked")
    record_evidence(project_store, requirement, "passed", method="code review")
    mixed = get_story_graph(project_store, story.id, COMMIT)
    assert mixed.status == "failed"
    assert mixed.record_counts == {"failed": 1, "blocked": 1}
    assert failed in progress_for(mixed, requirement).observations_by_method["acceptance tests"]
    assert blocked in progress_for(mixed, behavior).observations_by_method["acceptance tests"]

    assert get_story_graph(project_store, story.id).status == "not_verified"

    revised = requirement.model_copy(update={"revision": 2, "statement": "Revised requirement."})
    KnowledgeStore(project_store).append_revision(revised, expected_revision=1)
    changed = get_story_graph(project_store, story.id, COMMIT)
    requirement_progress = progress_for(changed, revised)
    assert requirement_progress.record_revision == 2
    assert requirement_progress.status == "stale"
    assert requirement_progress.observations == []
    assert failed in requirement_progress.stale_evidence


def test_story_graph_handles_missing_specification_and_schema_v5(project_store, graph):
    _, story, _, _ = graph
    isolated = story.model_copy(update={"id": uuid4()})
    KnowledgeStore(project_store).append_revision(isolated, expected_revision=0)
    assert get_story_graph(project_store, isolated.id, COMMIT).status == "not_verified"

    with project_store.connect() as connection:
        connection.execute("DROP TABLE implementation_evidence")
        connection.execute("DROP TABLE implementation_contracts")
        connection.execute("UPDATE metadata SET value = 5 WHERE key = 'schema_version'")

    report = get_story_graph(project_store, story.id, COMMIT)
    assert report.status == "not_verified"
    assert not report.evidence_available
    assert report.record_counts == {"not_verified": 2}
    assert len(report.context.relationships) == 4
    assert project_store.get_summary().schema_version == 5


def test_passing_observation_without_criteria_does_not_verify_behavior(project_store, graph):
    _, story, behavior, _ = graph
    record_evidence(project_store, behavior, "passed")

    result = get_story_graph(project_store, story.id, COMMIT)

    behavior_progress = progress_for(result, behavior)
    assert behavior_progress.status == "not_verified"
    assert behavior_progress.covered_criterion_ids == []
    assert behavior_progress.uncovered_criteria == list(behavior.acceptance_criteria)
    assert result.status == "not_verified"
    assert "Recorded checks passed" not in result.mermaid


def test_behavior_with_one_of_two_criteria_is_partially_verified(project_store, graph):
    _, story, behavior, _ = graph
    first = AcceptanceCriterion(id=uuid4(), statement="First criterion.")
    second = AcceptanceCriterion(id=uuid4(), statement="Second criterion.")
    revised = revise_behavior(project_store, behavior, (first, second))

    record_evidence(project_store, revised, "passed", criteria=(first.id,))
    result = get_story_graph(project_store, story.id, COMMIT)

    behavior_progress = progress_for(result, revised)
    assert behavior_progress.status == "partially_verified"
    assert behavior_progress.covered_criterion_ids == [first.id]
    assert behavior_progress.uncovered_criteria == [second]
    assert result.status == "partially_verified"


def test_same_method_failure_is_not_hidden_by_a_later_pass(project_store, graph):
    _, story, behavior, _ = graph
    first = AcceptanceCriterion(id=uuid4(), statement="First criterion.")
    second = AcceptanceCriterion(id=uuid4(), statement="Second criterion.")
    revised = revise_behavior(project_store, behavior, (first, second))

    failed = record_evidence(project_store, revised, "failed", criteria=(first.id,))
    passed = record_evidence(project_store, revised, "passed", criteria=(second.id,))
    result = get_story_graph(project_store, story.id, COMMIT)

    behavior_progress = progress_for(result, revised)
    observations = behavior_progress.observations_by_method["acceptance tests"]
    assert failed in observations
    assert passed in observations
    assert behavior_progress.status == "failed"
    assert result.status == "failed"
    assert result.status != "verified"


def test_evidence_for_another_commit_is_stale(project_store, graph):
    requirement, story, behavior, _ = graph
    record_evidence(project_store, requirement, "passed", commit=OTHER_COMMIT)
    record_evidence(
        project_store,
        behavior,
        "passed",
        commit=OTHER_COMMIT,
        criteria=(behavior.acceptance_criteria[0].id,),
    )

    result = get_story_graph(project_store, story.id, COMMIT)

    assert result.status == "stale"
    assert result.record_counts == {"stale": 2}
    for item in result.progress:
        assert item.status == "stale"
        assert item.observations == []
        assert item.stale_evidence


def test_evidence_for_another_revision_is_stale(project_store, graph):
    _, story, behavior, _ = graph
    criterion = behavior.acceptance_criteria[0]
    recorded = record_evidence(project_store, behavior, "passed", criteria=(criterion.id,))
    revised = revise_behavior(project_store, behavior, (criterion,))

    result = get_story_graph(project_store, story.id, COMMIT)

    behavior_progress = progress_for(result, revised)
    assert behavior_progress.status == "stale"
    assert behavior_progress.observations == []
    assert recorded in behavior_progress.stale_evidence
    assert result.status == "stale"


def test_changed_criterion_statement_does_not_inherit_prior_evidence(project_store, graph):
    _, story, behavior, _ = graph
    existing = behavior.acceptance_criteria[0]
    recorded = record_evidence(project_store, behavior, "passed", criteria=(existing.id,))

    changed_existing = AcceptanceCriterion(
        id=existing.id,
        statement="A changed meaning for the same criterion id.",
    )
    added = AcceptanceCriterion(id=uuid4(), statement="New criterion.")
    revised = revise_behavior(project_store, behavior, (changed_existing, added))

    result = get_story_graph(project_store, story.id, COMMIT)
    progress = progress_for(result, revised)

    assert progress.status == "stale"
    assert progress.status != "verified"
    assert progress.covered_criterion_ids == []
    assert existing.id not in progress.covered_criterion_ids
    assert recorded in progress.stale_evidence
    assert [criterion.id for criterion in progress.uncovered_criteria] == [
        existing.id,
        added.id,
    ]

    record_evidence(project_store, revised, "passed", criteria=(added.id,))
    result = get_story_graph(project_store, story.id, COMMIT)
    progress = progress_for(result, revised)

    assert progress.status == "partially_verified"
    assert progress.status != "verified"
    assert progress.covered_criterion_ids == [added.id]
    assert existing.id not in progress.covered_criterion_ids
    assert [criterion.id for criterion in progress.uncovered_criteria] == [existing.id]


def test_all_criteria_covered_on_exact_commit_is_verified(project_store, graph):
    requirement, story, behavior, _ = graph
    first = AcceptanceCriterion(id=uuid4(), statement="First criterion.")
    second = AcceptanceCriterion(id=uuid4(), statement="Second criterion.")
    revised = revise_behavior(project_store, behavior, (first, second))

    record_evidence(project_store, requirement, "passed")
    record_evidence(project_store, revised, "passed", criteria=(first.id, second.id))
    result = get_story_graph(project_store, story.id, COMMIT)

    behavior_progress = progress_for(result, revised)
    assert behavior_progress.status == "verified"
    assert behavior_progress.covered_criterion_ids == [first.id, second.id]
    assert behavior_progress.uncovered_criteria == []
    assert progress_for(result, requirement).status == "verified"
    assert result.status == "verified"
    assert result.record_counts == {"verified": 2}
    assert "Verified" in result.mermaid


@pytest.mark.anyio
async def test_story_graph_mcp_and_cli_share_the_diagram(project_store, graph, capsys):
    requirement, story, _, _ = graph
    async with Client(build_server(project_store)) as client:
        report = await client.call_tool(
            "get_story_graph", {"story_id": str(story.id), "source_commit": COMMIT}
        )
        wrong_kind = await client.call_tool("get_story_graph", {"story_id": str(requirement.id)})
        wrong_commit = await client.call_tool(
            "get_story_graph", {"story_id": str(story.id), "source_commit": "abc"}
        )

    assert not report.is_error
    assert StoryGraph.model_validate(report.structured_content) == get_story_graph(
        project_store, story.id, COMMIT
    )
    assert wrong_kind.is_error and "is not a user story" in wrong_kind.content[0].text
    assert wrong_commit.is_error

    args = [
        "story-graph",
        "--state",
        str(project_store.database_path),
        "--story",
        str(story.id),
    ]
    main([*args, "--source-commit", COMMIT])
    assert capsys.readouterr().out == report.structured_content["mermaid"] + "\n"
    with pytest.raises(SystemExit, match="2"):
        main([*args, "--source-commit", "abc"])
    assert "full lowercase Git commit hash" in capsys.readouterr().err
