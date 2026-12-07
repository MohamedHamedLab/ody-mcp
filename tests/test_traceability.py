import json
import sqlite3
from uuid import UUID, uuid4

import pytest
from mcp import Client

from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.application.traceability import (
    FindingSeverity,
    TraceabilityCategory,
    get_traceability_report,
)
from ody_mcp.domain.evidence import ImplementationEvidence, VerificationEvidence
from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    Decision,
    DecisionOption,
    Requirement,
    RequirementKind,
    UserStory,
)
from ody_mcp.domain.proposals import CreateRecord, OpenQuestion
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.relationship_store import RelationshipStore
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore

COMMIT = "a" * 40


def add_record(store, record):
    KnowledgeStore(store).append_revision(record, expected_revision=0)
    return record


def link(store, source, target, kind, relationship_id=None):
    relationship = Relationship(
        id=relationship_id or uuid4(),
        source=RecordReference(id=source.id, kind=source.kind),
        target=RecordReference(id=target.id, kind=target.kind),
        kind=kind,
    )
    RelationshipStore(store).add_relationship(relationship)
    return relationship


def record_observation(store, behavior, criteria, evidence_id=None):
    return EvidenceStore(store).record(
        ImplementationEvidence(
            id=evidence_id or uuid4(),
            record_id=behavior.id,
            record_revision=behavior.revision,
            source_commit=COMMIT,
            implementation_paths=("src/feature.py",),
            verification=VerificationEvidence(
                method="acceptance tests",
                outcome="passed",
                summary="Fixture observation.",
                references=("ci://runs/42",),
                acceptance_criterion_ids=criteria,
            ),
        )
    )


def make_requirement(**overrides):
    values = {
        "id": uuid4(),
        "revision": 1,
        "title": "Information accuracy",
        "requirement_kind": RequirementKind.FUNCTIONAL,
        "statement": "Owners confirm discovered information.",
    }
    values.update(overrides)
    return Requirement(**values)


def make_story(**overrides):
    values = {
        "id": uuid4(),
        "revision": 1,
        "title": "Review business information",
        "actor": "Business owner",
        "need": "Review discovered information",
        "benefit": "Ensure information is accurate",
    }
    values.update(overrides)
    return UserStory(**values)


def make_behavior(criteria, **overrides):
    values = {
        "id": uuid4(),
        "revision": 1,
        "title": "Correct discovered information",
        "statement": "Owner corrects inaccurate information.",
        "acceptance_criteria": tuple(criteria),
    }
    values.update(overrides)
    return Behavior(**values)


def make_decision(**overrides):
    option = DecisionOption(id=uuid4(), description="Preserve original information.")
    values = {
        "id": uuid4(),
        "revision": 1,
        "title": "Information provenance",
        "question": "How should corrections be stored?",
        "options": (option,),
        "selected_option_id": option.id,
        "rationale": "Maintain traceability.",
    }
    values.update(overrides)
    return Decision(**values)


def criterion(statement):
    return AcceptanceCriterion(id=uuid4(), statement=statement)


def build_complete_graph(store, *, observe=True):
    requirement = add_record(store, make_requirement())
    story = add_record(store, make_story())
    first = criterion("Original provenance is preserved.")
    second = criterion("Correction is attributed to an owner.")
    behavior = add_record(store, make_behavior((first, second)))
    decision = add_record(store, make_decision())

    relationships = {
        "belongs_to": link(store, behavior, story, RelationshipKind.BELONGS_TO),
        "behavior_satisfies": link(store, behavior, requirement, RelationshipKind.SATISFIES),
        "story_satisfies": link(store, story, requirement, RelationshipKind.SATISFIES),
        "constrains": link(store, decision, behavior, RelationshipKind.CONSTRAINS),
    }

    if observe:
        record_observation(store, behavior, (first.id, second.id))

    return {
        "requirement": requirement,
        "story": story,
        "behavior": behavior,
        "decision": decision,
        "criteria": (first, second),
        "relationships": relationships,
    }


def categories(findings):
    return {finding.category for finding in findings}


def findings_for(findings, category):
    return [finding for finding in findings if finding.category == category]


def state_snapshot(store):
    with store.connect() as connection:
        return {
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "records": connection.execute("SELECT COUNT(*) FROM engineering_records").fetchone()[0],
            "revisions": connection.execute(
                "SELECT COUNT(*) FROM engineering_record_revisions"
            ).fetchone()[0],
            "relationships": connection.execute(
                "SELECT COUNT(*) FROM engineering_relationships"
            ).fetchone()[0],
            "evidence": connection.execute(
                "SELECT COUNT(*) FROM implementation_evidence"
            ).fetchone()[0],
            "proposals": connection.execute("SELECT COUNT(*) FROM change_proposals").fetchone()[0],
        }


def test_empty_project_reports_no_findings(project_store):
    report = get_traceability_report(project_store)

    assert report.errors == []
    assert report.advisories == []
    assert report.graph_revision == 0
    assert report.evidence_available
    assert "recorded relationships" in report.scope
    assert "does not prove" in report.scope
    assert "recorded verification observations" in report.scope


def test_requirement_without_satisfaction_is_an_advisory(project_store):
    requirement = add_record(project_store, make_requirement())

    report = get_traceability_report(project_store)
    (finding,) = findings_for(
        report.advisories, TraceabilityCategory.REQUIREMENT_WITHOUT_SATISFACTION
    )

    assert finding.severity is FindingSeverity.ADVISORY
    assert finding.subject_id == requirement.id
    assert finding.subject_type == "record"
    assert finding.kind == "requirement"
    assert finding.title == requirement.title
    assert str(requirement.id) in finding.explanation


def test_story_without_behavior_is_an_advisory(project_store):
    story = add_record(project_store, make_story())

    report = get_traceability_report(project_store)
    (finding,) = findings_for(report.advisories, TraceabilityCategory.STORY_WITHOUT_BEHAVIOR)

    assert finding.severity is FindingSeverity.ADVISORY
    assert finding.subject_id == story.id
    assert finding.subject_type == "record"
    assert finding.kind == "story"
    assert finding.title == story.title


def test_behavior_without_requirement_is_an_advisory(project_store):
    story = add_record(project_store, make_story())
    first = criterion("Original provenance is preserved.")
    behavior = add_record(project_store, make_behavior((first,)))
    link(project_store, behavior, story, RelationshipKind.BELONGS_TO)
    record_observation(project_store, behavior, (first.id,))

    report = get_traceability_report(project_store)
    (finding,) = findings_for(report.advisories, TraceabilityCategory.BEHAVIOR_WITHOUT_REQUIREMENT)

    assert finding.severity is FindingSeverity.ADVISORY
    assert finding.subject_id == behavior.id
    assert finding.kind == "behavior"
    assert finding.title == behavior.title
    assert TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION not in categories(report.advisories)


def test_unobserved_criterion_and_partial_observation_are_reported(project_store):
    requirement = add_record(project_store, make_requirement())
    story = add_record(project_store, make_story())
    first = criterion("Original provenance is preserved.")
    second = criterion("Correction is attributed to an owner.")
    behavior = add_record(project_store, make_behavior((first, second)))
    decision = add_record(project_store, make_decision())
    link(project_store, behavior, story, RelationshipKind.BELONGS_TO)
    link(project_store, behavior, requirement, RelationshipKind.SATISFIES)
    link(project_store, story, requirement, RelationshipKind.SATISFIES)
    link(project_store, decision, behavior, RelationshipKind.CONSTRAINS)
    record_observation(project_store, behavior, (first.id,))

    report = get_traceability_report(project_store)

    assert categories(report.advisories) == {
        TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION,
        TraceabilityCategory.BEHAVIOR_PARTIALLY_OBSERVED,
    }
    (criterion_finding,) = findings_for(
        report.advisories, TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION
    )
    assert criterion_finding.subject_id == behavior.id
    assert criterion_finding.kind == "behavior"
    assert str(second.id) in criterion_finding.explanation
    assert second.statement in criterion_finding.explanation
    assert str(first.id) not in criterion_finding.explanation

    (partial,) = findings_for(report.advisories, TraceabilityCategory.BEHAVIOR_PARTIALLY_OBSERVED)
    assert partial.subject_id == behavior.id
    assert "1 of 2" in partial.explanation
    assert "1 remain" in partial.explanation


def test_decision_connected_only_to_requirement_is_an_advisory(project_store):
    requirement = add_record(project_store, make_requirement())
    decision = add_record(project_store, make_decision())
    link(project_store, decision, requirement, RelationshipKind.CONSTRAINS)

    report = get_traceability_report(project_store)
    (finding,) = findings_for(report.advisories, TraceabilityCategory.DECISION_WITHOUT_BEHAVIOR)

    assert finding.severity is FindingSeverity.ADVISORY
    assert finding.subject_id == decision.id
    assert finding.kind == "decision"
    assert finding.title == decision.title
    assert str(decision.id) in finding.explanation


def test_orphan_record_is_an_advisory(project_store):
    graph = build_complete_graph(project_store)
    orphan = add_record(project_store, make_requirement(title="Unlinked requirement"))

    report = get_traceability_report(project_store)
    (finding,) = findings_for(report.advisories, TraceabilityCategory.ORPHAN_RECORD)

    assert finding.subject_id == orphan.id
    assert finding.subject_type == "record"
    assert "no active incoming or outgoing" in finding.explanation
    assert finding.subject_id != graph["requirement"].id


def test_blocking_open_question_on_draft_proposal_is_an_advisory(project_store):
    question_id = uuid4()
    revision = draft_proposal(
        project_store,
        title="Draft with a question",
        summary="Draft summary",
        rationale="Draft rationale",
        operations=(
            CreateRecord(
                record=make_requirement(title="Proposed requirement"),
            ),
        ),
        open_questions=(
            OpenQuestion(
                id=question_id,
                question="Which owner approves this change?",
                blocking=True,
            ),
        ),
        expected_graph_revision=0,
    )

    report = get_traceability_report(project_store)
    (finding,) = findings_for(report.advisories, TraceabilityCategory.BLOCKING_OPEN_QUESTION)

    assert finding.severity is FindingSeverity.ADVISORY
    assert finding.subject_type == "proposal"
    assert finding.subject_id == revision.proposal_id
    assert finding.kind == "proposal"
    assert finding.title == revision.title
    assert str(question_id) in finding.explanation
    assert "Which owner approves this change?" in finding.explanation


def test_report_is_deterministic_and_independent_of_insertion_order(tmp_path):
    fixed = {
        "requirement": UUID(int=1),
        "story": UUID(int=2),
        "behavior": UUID(int=3),
        "first_criterion": UUID(int=4),
        "second_criterion": UUID(int=5),
        "decision": UUID(int=6),
        "option": UUID(int=7),
        "belongs_to": UUID(int=8),
        "behavior_satisfies": UUID(int=9),
        "story_satisfies": UUID(int=10),
        "constrains": UUID(int=11),
        "evidence": UUID(int=12),
    }

    def build(reverse: bool):
        project = tmp_path / ("reversed" if reverse else "forward")
        project.mkdir()
        store = ProjectStore(tmp_path / ("reversed.sqlite3" if reverse else "forward.sqlite3"))
        store.initialize(project, "Fixed Project")

        requirement = make_requirement(id=fixed["requirement"])
        story = make_story(id=fixed["story"])
        first = AcceptanceCriterion(
            id=fixed["first_criterion"], statement="Original provenance is preserved."
        )
        second = AcceptanceCriterion(
            id=fixed["second_criterion"], statement="Correction is attributed to an owner."
        )
        behavior = make_behavior((first, second), id=fixed["behavior"])
        decision = make_decision(
            id=fixed["decision"],
            options=(
                DecisionOption(id=fixed["option"], description="Preserve original information."),
            ),
            selected_option_id=fixed["option"],
        )

        records = [requirement, story, behavior, decision]
        if reverse:
            records = list(reversed(records))
        for record in records:
            add_record(store, record)

        edges = [
            (behavior, story, RelationshipKind.BELONGS_TO, fixed["belongs_to"]),
            (behavior, requirement, RelationshipKind.SATISFIES, fixed["behavior_satisfies"]),
            (story, requirement, RelationshipKind.SATISFIES, fixed["story_satisfies"]),
            (decision, behavior, RelationshipKind.CONSTRAINS, fixed["constrains"]),
        ]
        if reverse:
            edges = list(reversed(edges))
        for source, target, kind, relationship_id in edges:
            link(store, source, target, kind, relationship_id)

        record_observation(
            store,
            behavior,
            (first.id,),
            evidence_id=fixed["evidence"],
        )
        return store

    forward = build(False)
    reversed_store = build(True)

    first_report = get_traceability_report(forward)
    assert get_traceability_report(forward).model_dump_json() == first_report.model_dump_json()
    assert (
        get_traceability_report(reversed_store).model_dump_json() == first_report.model_dump_json()
    )
    assert categories(first_report.advisories) == {
        TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION,
        TraceabilityCategory.BEHAVIOR_PARTIALLY_OBSERVED,
    }


def test_dangling_relationship_is_a_structural_error(project_store):
    graph = build_complete_graph(project_store)
    missing_id = uuid4()
    relationship_id = uuid4()

    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            """
            INSERT INTO engineering_relationships (
                id, source_id, target_id, kind, created_at,
                introduced_at_revision, retired_at_revision
            )
            VALUES (?, ?, ?, 'satisfies', ?, 1, NULL)
            """,
            (
                str(relationship_id),
                str(graph["story"].id),
                str(missing_id),
                "2026-01-01T00:00:00+00:00",
            ),
        )

    report = get_traceability_report(project_store)
    (finding,) = findings_for(report.errors, TraceabilityCategory.DANGLING_RELATIONSHIP)

    assert finding.severity is FindingSeverity.ERROR
    assert finding.subject_type == "relationship"
    assert finding.subject_id == relationship_id
    assert finding.kind == "satisfies"
    assert str(missing_id) in finding.explanation
    assert TraceabilityCategory.DANGLING_RELATIONSHIP not in categories(report.advisories)


def test_invalid_relationship_endpoint_kind_is_a_structural_error(project_store):
    graph = build_complete_graph(project_store)
    relationship_id = uuid4()

    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute(
            """
            INSERT INTO engineering_relationships (
                id, source_id, target_id, kind, created_at,
                introduced_at_revision, retired_at_revision
            )
            VALUES (?, ?, ?, 'belongs_to', ?, 1, NULL)
            """,
            (
                str(relationship_id),
                str(graph["requirement"].id),
                str(graph["story"].id),
                "2026-01-01T00:00:00+00:00",
            ),
        )

    report = get_traceability_report(project_store)
    (finding,) = findings_for(
        report.errors, TraceabilityCategory.INVALID_RELATIONSHIP_ENDPOINT_KIND
    )

    assert finding.severity is FindingSeverity.ERROR
    assert finding.subject_id == relationship_id
    assert "requirement" in finding.explanation
    assert "story" in finding.explanation
    assert "belongs_to" in finding.explanation


def test_payload_identity_mismatch_is_a_structural_error(project_store):
    graph = build_complete_graph(project_store)
    requirement = graph["requirement"]

    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute(
            """
            UPDATE engineering_record_revisions
            SET payload = json_set(payload, '$.id', ?)
            WHERE record_id = ? AND revision = 1
            """,
            (str(uuid4()), str(requirement.id)),
        )

    report = get_traceability_report(project_store)
    (finding,) = findings_for(report.errors, TraceabilityCategory.RECORD_PAYLOAD_IDENTITY_MISMATCH)

    assert finding.severity is FindingSeverity.ERROR
    assert finding.subject_type == "record"
    assert finding.subject_id == requirement.id


def test_report_is_read_only(project_store):
    build_complete_graph(project_store)
    draft_proposal(
        project_store,
        title="Read-only draft",
        summary="Summary",
        rationale="Rationale",
        operations=(CreateRecord(record=make_requirement(title="Proposed")),),
        open_questions=(OpenQuestion(id=uuid4(), question="Is this blocking?", blocking=True),),
        expected_graph_revision=project_store.get_summary().graph_revision,
    )
    before = state_snapshot(project_store)

    first = get_traceability_report(project_store)
    second = get_traceability_report(project_store)

    assert first.model_dump_json() == second.model_dump_json()
    assert state_snapshot(project_store) == before


@pytest.mark.anyio
async def test_traceability_tool_is_registered_and_read_only(project_store):
    build_complete_graph(project_store)
    before = state_snapshot(project_store)

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}
        result = await client.call_tool("get_traceability_report", {})

    assert len(tools.tools) == 23
    assert "get_traceability_report" in names
    assert not result.is_error
    assert json.loads(json.dumps(result.structured_content)) == get_traceability_report(
        project_store
    ).model_dump(mode="json")
    assert state_snapshot(project_store) == before
