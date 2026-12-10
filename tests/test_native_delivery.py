"""The native delivery path creates graph records without proposal side effects."""

# ruff: noqa: F811 - imported pytest fixtures appear as parameters below.

import json
import sqlite3
from pathlib import Path

import pytest
from test_delivery_stories import PLAN
from test_implementation_checkpoints import project_store, repository  # noqa: F401
from test_scope_check import _head

from ody_mcp.application.delivery_stories import approve_delivery_story, save_delivery_story
from ody_mcp.application.feature_map import read_delivery_with_feature_maps
from ody_mcp.application.native_delivery import (
    NativeDeliveryError,
    approve_native_story,
    get_native_story,
    save_native_story,
)
from ody_mcp.application.record_provenance import NativeStoryOrigin, get_record_provenance
from ody_mcp.application.story_graph import get_story_graph
from ody_mcp.implementation_store import list_implementation_contracts


def test_approve_directly_without_creating_a_proposal(project_store, repository):
    original = save_native_story(project_store, PLAN, expected_graph_revision=0)
    edited = PLAN.model_copy(update={"benefit": "See the two facts in one place."})
    draft = save_native_story(
        project_store,
        edited,
        expected_graph_revision=0,
        story_id=original.id,
        expected_revision=original.revision,
    )
    assert draft.revision == 2
    assert project_store.get_summary().graph_revision == 0
    with pytest.raises(NativeDeliveryError, match="story changed"):
        approve_native_story(
            project_store,
            original.id,
            original.revision,
            expected_digest=original.digest,
            approver="Owner",
        )
    approved = approve_native_story(
        project_store,
        draft.id,
        draft.revision,
        expected_digest=draft.digest,
        approver="Owner",
    )
    assert approved.status == "approved"
    assert approved.approved_graph_revision == 1
    assert get_native_story(project_store, draft.id) == approved
    assert (
        approve_native_story(
            project_store,
            draft.id,
            draft.revision,
            expected_digest=draft.digest,
            approver="Owner",
        )
        == approved
    )
    with project_store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM change_proposals").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM proposal_approvals").fetchone()[0] == 0
    origin = get_record_provenance(project_store, draft.id).origin
    assert isinstance(origin, NativeStoryOrigin)
    assert origin.source == PLAN.source and origin.story_digest == draft.digest
    graph = get_story_graph(project_store, draft.id)
    assert "Save answer" in graph.mermaid and "Show draft facts" in graph.mermaid


def test_upgrade_keeps_prior_database_rows(project_store, repository):
    legacy_story = save_delivery_story(project_store, PLAN, 0)
    old_contracts = approve_delivery_story(
        project_store,
        legacy_story.id,
        legacy_story.revision,
        approver="Owner",
        expected_digest=legacy_story.digest,
        baseline_commit=_head(repository),
    )
    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute("DROP TRIGGER implementation_legacy_authority")
        connection.execute("DROP TRIGGER implementation_native_authority")
        connection.execute("DROP TABLE native_delivery_story_graph_records")
        connection.execute("DROP TABLE native_delivery_story_approvals")
        connection.execute("DROP TABLE native_delivery_story_revisions")
        connection.execute("UPDATE metadata SET value = 21 WHERE key = 'schema_version'")
        previous_project = connection.execute("SELECT * FROM project").fetchone()
    assert project_store.migrate_schema() == 22
    with project_store.connect() as connection:
        assert tuple(connection.execute("SELECT * FROM project").fetchone()) == previous_project
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
        assert connection.execute(
            "SELECT 1 FROM change_proposals WHERE id = ?", (str(legacy_story.id),)
        ).fetchone()
    restored = list_implementation_contracts(project_store, legacy_story.id, 12, 0)
    assert {contract.id for contract in restored} == {contract.id for contract in old_contracts}
    assert save_native_story(project_store, PLAN, expected_graph_revision=1).status == "draft"


def test_approval_links_existing_requirements(project_store, repository):
    from uuid import uuid4

    from ody_mcp.application.native_delivery import NativeStoryPlan
    from ody_mcp.domain.knowledge import Requirement, RequirementKind
    from ody_mcp.knowledge_store import insert_record_revision

    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Retain source attribution",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Each draft business fact links to its source.",
    )
    with project_store.connect() as connection:
        insert_record_revision(connection, requirement, expected_revision=0, graph_revision=1)
        connection.execute("UPDATE metadata SET value = 1 WHERE key = 'graph_revision'")
    plan = NativeStoryPlan(**PLAN.model_dump(), requirement_ids=(requirement.id,))
    draft = save_native_story(project_store, plan, expected_graph_revision=1)
    approve_native_story(
        project_store, draft.id, draft.revision, expected_digest=draft.digest, approver="Owner"
    )
    assert "Retain source attribution" in get_story_graph(project_store, draft.id).mermaid


@pytest.mark.anyio
async def test_mcp_draft_and_interactive_approval_need_no_proposal(
    project_store, repository, monkeypatch
):
    from mcp import Client

    from ody_mcp import cli
    from ody_mcp.profiles import LEGACY_PROPOSAL_TOOLS
    from ody_mcp.server import build_server

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        assert not LEGACY_PROPOSAL_TOOLS.intersection(tool.name for tool in tools.tools)
        result = await client.call_tool(
            "save_delivery_story",
            {
                "plan": PLAN.model_dump(mode="json")
                | {
                    "new_requirements": [
                        {
                            "title": "Retain owner wording",
                            "kind": "functional",
                            "statement": "Facts link back to the owner's answer.",
                        }
                    ],
                },
                "expected_graph_revision": 0,
                "native": True,
            },
        )
        assert not result.is_error, result.content
        draft = result.structured_content

    monkeypatch.setattr(cli, "_require_interactive_terminal", lambda: None)
    args = [
        "approve-story",
        "--state",
        str(project_store.database_path),
        "--story",
        draft["id"],
        "--revision",
        "1",
        "--approver",
        "Owner",
    ]
    monkeypatch.setattr(cli, "_confirm", lambda _: False)
    cli.main(args)
    assert project_store.get_summary().graph_revision == 0
    monkeypatch.setattr(cli, "_confirm", lambda _: True)
    cli.main(args)
    async with Client(build_server(project_store)) as client:
        result = await client.call_tool(
            "get_delivery_story", {"story_id": draft["id"], "native": True}
        )
    assert not result.is_error, result.content
    assert result.structured_content["status"] == "approved"
    assert result.structured_content["checkpoints"][0]["status"] == "ready_to_plan"
    from uuid import UUID

    assert "Retain owner wording" in get_story_graph(project_store, UUID(draft["id"])).mermaid
    with project_store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM change_proposals").fetchone()[0] == 0


def test_native_approval_rolls_back_when_requirement_is_missing(project_store, repository):
    from uuid import uuid4

    from ody_mcp.application.native_delivery import NativeStoryPlan
    from ody_mcp.relationship_store import MissingReferenceError

    plan = NativeStoryPlan(**PLAN.model_dump(), requirement_ids=(uuid4(),))
    draft = save_native_story(project_store, plan, expected_graph_revision=0)
    with pytest.raises(MissingReferenceError):
        approve_native_story(
            project_store,
            draft.id,
            draft.revision,
            expected_digest=draft.digest,
            approver="Owner",
        )
    assert get_native_story(project_store, draft.id).status == "draft"
    assert project_store.get_summary().graph_revision == 0
    with project_store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM engineering_records").fetchone()[0] == 0


def test_native_story_reaches_checkpoint_acceptance(project_store, repository):
    from test_acceptance_readiness import _candidate, _record_evidence, _review
    from test_implementation_acceptance import _record
    from test_implementation_checkpoints import _approve, plan

    from ody_mcp.application.delivery_stories import native_delivery_steps
    from ody_mcp.application.implementation_acceptance import preview_implementation_acceptance
    from ody_mcp.application.implementation_checkpoints import (
        attach_implementation_candidate,
        record_implementation_checkpoint_update,
        start_implementation_checkpoint,
    )
    from ody_mcp.application.implementation_contract_validation import (
        validate_implementation_contract,
    )

    draft = save_native_story(project_store, PLAN, expected_graph_revision=0)
    approve_native_story(
        project_store,
        draft.id,
        draft.revision,
        expected_digest=draft.digest,
        approver="Owner",
        baseline_commit=_head(repository),
    )
    contracts = {
        contract.id: contract
        for contract in list_implementation_contracts(project_store, draft.id, 12, 0)
    }
    with project_store.connect() as connection:
        steps = native_delivery_steps(connection, draft.id)
    assert [step.status for step in steps] == ["ready_to_plan", "planned"]
    for index, step in enumerate(steps):
        contract = contracts[step.contract_id]
        assert validate_implementation_contract(project_store, contract.id, 1).eligible
        base_plan = plan(contract)
        checks = tuple(
            base_plan.checks[0].model_copy(update={"criterion_id": str(criterion.id)})
            for criterion in step.criteria
        )
        checkpoint = start_implementation_checkpoint(
            project_store,
            contract.id,
            1,
            step.title,
            step.outcome,
            "Implementer",
            base_plan.model_copy(update={"checks": checks}),
        )
        _approve(project_store, checkpoint)
        record_implementation_checkpoint_update(
            project_store, checkpoint.id, "progress", "Started.", "Implementer"
        )
        candidate = _candidate(project_store, contract, repository, content=f"X = {index + 2}\n")
        attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
        _review(project_store, candidate)
        behavior = contract.scope.records[0]
        _record_evidence(
            project_store,
            behavior,
            contract,
            candidate.candidate_commit,
            criteria=tuple(criterion.id for criterion in step.criteria),
        )
        preview = preview_implementation_acceptance(project_store, candidate.id)
        assert preview.eligible, preview.readiness
        _record(project_store, preview)
    with project_store.connect() as connection:
        assert [step.status for step in native_delivery_steps(connection, draft.id)] == [
            "accepted",
            "accepted",
        ]
        assert connection.execute("SELECT COUNT(*) FROM change_proposals").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM proposal_approvals").fetchone()[0] == 0


def test_feature_map_reads_native_draft_step_and_reports_missing_link(project_store):
    draft = save_native_story(project_store, PLAN, expected_graph_revision=0)
    root = Path(project_store.get_summary().repository_root)
    folder = root / "delivery" / "demo"
    folder.mkdir(parents=True)
    (folder / "FEATURE-MAP.json").write_text(
        json.dumps(
            {
                "title": "Review business information",
                "outcome": "Make the facts reviewable",
                "steps": [
                    {
                        "id": "review",
                        "action": "Open a business",
                        "expected": "See the saved facts",
                        "proof": "Load the selected workspace",
                        "work": [
                            {
                                "kind": "native",
                                "story": str(draft.id),
                                "checkpoint": PLAN.checkpoints[0].title,
                            },
                            {
                                "kind": "native",
                                "story": str(draft.id),
                                "checkpoint": "Missing step",
                            },
                        ],
                    }
                ],
            }
        )
    )
    result = read_delivery_with_feature_maps(root, project_store, "demo")
    first, missing = result.feature_maps[0].steps[0].linked_work
    assert first.title == PLAN.checkpoints[0].title
    assert first.status == "planned"
    assert first.story_id == draft.id
    assert missing.status == "Linked checkpoint unavailable"
