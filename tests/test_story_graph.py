from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.application.story_graph import StoryGraph, get_story_graph
from ody_mcp.cli import main
from ody_mcp.domain.evidence import ImplementationEvidence, VerificationEvidence
from ody_mcp.domain.relationships import RecordReference, Relationship, RelationshipKind
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.relationship_store import RelationshipStore
from ody_mcp.server import build_server

COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40


def record_evidence(
    store, record, outcome=None, *, commit=COMMIT, method="acceptance tests"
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
                )
                if outcome is not None
                else None
            ),
        )
    )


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
    assert (
        result.context.behaviors[0].acceptance_criteria == behavior.acceptance_criteria
    )
    assert result.status == "incomplete_verification"
    assert result.record_counts == {"no_evidence": 2}
    assert result.mermaid.startswith("flowchart LR\n")
    assert f"n{behavior.id.hex} -->|belongs to| n{story.id.hex}" in result.mermaid
    assert f"n{story.id.hex} -->|satisfies| n{requirement.id.hex}" in result.mermaid
    assert f"n{decision.id.hex} -->|constrains| n{requirement.id.hex}" in result.mermaid
    assert external.id.hex not in result.mermaid
    assert "#34;quoted#34; #60;records#62; #91;draft#93; #35;42 #38;" in result.mermaid
    assert project_store.get_summary() == before


def test_story_graph_evidence_matches_revision_commit_and_method(project_store, graph):
    requirement, story, behavior, _ = graph
    record_evidence(project_store, requirement, "passed", commit=OTHER_COMMIT)
    record_evidence(project_store, behavior)
    partial = get_story_graph(project_store, story.id, COMMIT)
    assert partial.record_counts == {
        "evidence_out_of_scope": 1,
        "implementation_recorded": 1,
    }

    failed = record_evidence(project_store, requirement, "failed")
    blocked = record_evidence(project_store, behavior, "blocked")
    record_evidence(project_store, requirement, "passed", method="code review")
    mixed = get_story_graph(project_store, story.id, COMMIT)
    assert mixed.status == "failed"
    assert mixed.record_counts == {"failed": 1, "blocked": 1}
    assert failed in mixed.progress[0].latest_verifications_by_method
    assert blocked in mixed.progress[1].latest_verifications_by_method

    passed = record_evidence(project_store, requirement, "passed")
    assert get_story_graph(project_store, story.id, COMMIT).status == "blocked"
    record_evidence(project_store, behavior, "passed")
    ready = get_story_graph(project_store, story.id, COMMIT)
    assert ready.status == "passed"
    assert ready.record_counts == {"passed": 2}
    assert ready.progress[0].latest_evidence == passed
    assert failed not in ready.progress[0].latest_verifications_by_method
    assert "Recorded checks passed" in ready.mermaid
    assert get_story_graph(project_store, story.id).status == "commit_required"

    revised = requirement.model_copy(
        update={"revision": 2, "statement": "Revised requirement."}
    )
    KnowledgeStore(project_store).append_revision(revised, expected_revision=1)
    changed = get_story_graph(project_store, story.id, COMMIT)
    assert changed.status == "incomplete_verification"
    assert changed.progress[0].record_revision == 2
    assert changed.progress[0].latest_evidence == passed
    assert changed.progress[0].latest_verifications_by_method == []


def test_story_graph_handles_missing_specification_and_schema_v5(project_store, graph):
    _, story, _, _ = graph
    isolated = story.model_copy(update={"id": uuid4()})
    KnowledgeStore(project_store).append_revision(isolated, expected_revision=0)
    assert (
        get_story_graph(project_store, isolated.id, COMMIT).status
        == "incomplete_specification"
    )

    with project_store.connect() as connection:
        connection.execute("DROP TABLE implementation_evidence")
        connection.execute("DROP TABLE implementation_contracts")
        connection.execute("UPDATE metadata SET value = 5 WHERE key = 'schema_version'")

    report = get_story_graph(project_store, story.id, COMMIT)
    assert report.status == "evidence_unavailable"
    assert not report.evidence_available
    assert report.record_counts == {"evidence_unavailable": 2}
    assert len(report.context.relationships) == 4
    assert project_store.get_summary().schema_version == 5


@pytest.mark.anyio
async def test_story_graph_mcp_and_cli_share_the_diagram(project_store, graph, capsys):
    requirement, story, _, _ = graph
    async with Client(build_server(project_store)) as client:
        report = await client.call_tool(
            "get_story_graph", {"story_id": str(story.id), "source_commit": COMMIT}
        )
        wrong_kind = await client.call_tool(
            "get_story_graph", {"story_id": str(requirement.id)}
        )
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
