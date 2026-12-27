import json
from uuid import UUID, uuid4

import pytest
from mcp import Client

from ody_mcp import board
from ody_mcp.application.proposal_approval import approve_proposal, preview_proposal
from ody_mcp.application.proposal_queries import (
    ProposalDetail,
    ProposalValidationResult,
    compare_proposal_revisions,
)
from ody_mcp.application.record_provenance import get_record_provenance
from ody_mcp.cli import _render_preview
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.proposal_store import ProposalStore, proposal_digest
from ody_mcp.server import build_server as runtime_server
from ody_mcp.store import ProjectStore

EXPECTED_TOOLS = {
    "get_markdown_delivery",
    "get_story_build_readiness",
    "get_project_summary",
    "get_engineering_handoff",
    "get_record",
    "list_records",
    "search_records",
    "get_record_history",
    "get_record_provenance",
    "get_relationships",
    "get_story",
    "get_story_graph",
    "analyze_impact",
    "get_traceability_report",
    "record_implementation_evidence",
    "list_implementation_evidence",
    "get_implementation_contract",
    "get_implementation_contract_history",
    "list_implementation_contracts",
    "validate_implementation_contract",
    "revise_implementation_contract",
    "check_implementation_scope",
    "register_implementation_candidate",
    "get_implementation_candidate",
    "get_acceptance_readiness",
    "record_implementation_review",
    "record_review_finding",
    "update_review_finding",
    "get_implementation_review",
    "list_review_findings",
    "start_implementation_checkpoint",
    "record_implementation_checkpoint_update",
    "attach_implementation_candidate",
    "complete_implementation_checkpoint",
    "verify_checkpoint",
    "record_checkpoint_review",
    "get_implementation_checkpoint",
    "list_implementation_checkpoints",
    "draft_change",
    "save_delivery_story",
    "get_delivery_story",
    "revise_proposal",
    "get_proposal",
    "list_proposals",
    "get_proposal_history",
    "compare_proposal_revisions",
    "validate_proposal",
    "withdraw_proposal",
}


@pytest.fixture
def project_root(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    return project_root


@pytest.fixture
def store(tmp_path, project_root):
    store = ProjectStore(tmp_path / "state" / "engineering.sqlite3")
    store.initialize(project_root, "ODyseAI")
    return store


def record_payload(
    record_id=None,
    revision: int = 1,
    title: str = "Proposed requirement",
) -> dict:
    return {
        "id": str(record_id or uuid4()),
        "revision": revision,
        "title": title,
        "kind": "requirement",
        "requirement_kind": "functional",
        "statement": f"System must support {title}.",
    }


def proposal_file(project_root, name, payload):
    path = project_root / ".ody" / "proposals" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path.relative_to(project_root))


def create_record_operation(record_id=None, title: str = "Proposed requirement"):
    return {
        "operation": "create_record",
        "record": record_payload(record_id=record_id, title=title),
    }


def revise_record_operation(record_id, *, expected_revision=1):
    return {
        "operation": "revise_record",
        "expected_revision": expected_revision,
        "record": record_payload(
            record_id=record_id,
            revision=expected_revision + 1,
            title="Revised requirement",
        ),
    }


def draft_arguments(operations, **overrides) -> dict:
    arguments = {
        "title": "Draft proposal",
        "summary": "Draft summary",
        "rationale": "Draft rationale",
        "operations": list(operations),
        "expected_graph_revision": 0,
    }
    arguments.update(overrides)
    return arguments


def revise_arguments(proposal_id, operations, **overrides) -> dict:
    arguments = {
        "proposal_id": str(proposal_id),
        "expected_proposal_revision": 1,
        "expected_graph_revision": 0,
        "title": "Revised proposal",
        "summary": "Revised summary",
        "rationale": "Revised rationale",
        "operations": list(operations),
    }
    arguments.update(overrides)
    return arguments


async def draft(client, operations, **overrides):
    return await client.call_tool(
        "draft_change",
        draft_arguments(operations, **overrides),
    )


async def revise(client, proposal_id, operations, **overrides):
    return await client.call_tool(
        "revise_proposal",
        revise_arguments(proposal_id, operations, **overrides),
    )


def engineering_state(store) -> dict:
    with store.connect() as connection:
        return {
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "records": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_records ORDER BY id")
            ],
            "revisions": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM engineering_record_revisions ORDER BY record_id, revision"
                )
            ],
            "relationships": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_relationships ORDER BY id")
            ],
        }


def full_state(store) -> dict:
    with store.connect() as connection:
        return {
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "records": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_records ORDER BY id")
            ],
            "revisions": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM engineering_record_revisions ORDER BY record_id, revision"
                )
            ],
            "relationships": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_relationships ORDER BY id")
            ],
            "proposals": [
                tuple(row)
                for row in connection.execute("SELECT * FROM change_proposals ORDER BY id")
            ],
            "proposal_revisions": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM change_proposal_revisions ORDER BY proposal_id, revision"
                )
            ],
            "approvals": [
                tuple(row)
                for row in connection.execute("SELECT * FROM proposal_approvals ORDER BY id")
            ],
        }


def stored_digest(store, proposal_id, revision: int) -> str:
    return proposal_digest(ProposalStore(store).get_revision(proposal_id, revision))


@pytest.mark.anyio
async def test_all_tools_are_discovered(store):
    async with Client(build_server(store)) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}

        assert names == EXPECTED_TOOLS
        assert len(tools.tools) == 48

        summary = await client.call_tool("get_project_summary", {})
        records = await client.call_tool("list_records", {})

    assert not summary.is_error
    assert not records.is_error
    assert summary.structured_content["graph_revision"] == 0


@pytest.mark.anyio
async def test_compare_revisions_matches_by_identity_and_reports_reordering(store):
    kept, edited, removed, added = (create_record_operation() for _ in range(4))
    changed = create_record_operation(edited["record"]["id"], title="Refined requirement")
    question = {"id": str(uuid4()), "question": "Is approval needed?", "blocking": True}
    obsolete = {"id": str(uuid4()), "question": "Is this in scope?", "blocking": False}
    new_question = {"id": str(uuid4()), "question": "Who approves?", "blocking": False}
    provenance = {"owner_decisions": ["The owner approves changes."]}

    async with Client(build_server(store)) as client:
        first = await draft(client, [kept, edited, removed], open_questions=[question, obsolete])
        proposal_id = first.structured_content["proposal_id"]
        second = await revise(
            client,
            proposal_id,
            [changed, added, kept],
            open_questions=[{**question, "blocking": False}, new_question],
            provenance=provenance,
        )
        before = full_state(store)
        comparison = compare_proposal_revisions(store, UUID(proposal_id), 1, 2)
        result = await client.call_tool(
            "compare_proposal_revisions",
            {"proposal_id": proposal_id, "from_revision": 1, "to_revision": 2},
        )
        missing = await client.call_tool(
            "compare_proposal_revisions",
            {"proposal_id": proposal_id, "from_revision": 1, "to_revision": 3},
        )

    assert result.structured_content == comparison.model_dump(mode="json")
    assert "Proposal revision not found" in missing.content[0].text
    assert missing.is_error
    assert comparison.from_digest == first.structured_content["digest"]
    assert comparison.to_digest == second.structured_content["digest"]
    assert comparison.metadata["title"].after == "Revised proposal"
    assert comparison.metadata["provenance"].before is None
    assert comparison.metadata["provenance"].after.owner_decisions == tuple(
        provenance["owner_decisions"]
    )
    assert [str(op.record.id) for op in comparison.operations.added] == [added["record"]["id"]]
    assert [str(op.record.id) for op in comparison.operations.removed] == [removed["record"]["id"]]
    (change,) = comparison.operations.changed
    assert str(change.before.record.id) == edited["record"]["id"]
    assert change.after.record.title == "Refined requirement"
    assert comparison.operations.shared_items_reordered
    assert comparison.open_questions.added[0].model_dump(mode="json") == new_question
    assert comparison.open_questions.removed[0].model_dump(mode="json") == obsolete
    assert comparison.open_questions.changed[0].before.blocking
    assert not comparison.open_questions.changed[0].after.blocking
    assert not comparison.open_questions.shared_items_reordered
    assert compare_proposal_revisions(store, UUID(proposal_id), 2, 2).metadata == {}
    assert full_state(store) == before


@pytest.mark.anyio
async def test_record_provenance_uses_applied_revision_and_preserves_owner_intent(
    store, project_root, capsys
):
    record_id = uuid4()
    legacy = Requirement.model_validate(record_payload(record_id, title="Legacy requirement"))
    KnowledgeStore(store).append_revision(legacy, expected_revision=0)
    provenance = {
        "original_owner_intent": "  Keep the owner in control.\nKeep this wording.  ",
        "owner_decisions": ["Ask the owner before changing priority."],
        "source_references": ["Discovery notes, section 2"],
    }
    path = proposal_file(
        project_root,
        "intent.json",
        {"operations": [revise_record_operation(record_id)], "provenance": provenance},
    )

    async with Client(build_server(store)) as client:
        first = await draft(client, [], expected_graph_revision=1, operations_file=path)
        proposal_id = UUID(first.structured_content["proposal_id"])
        revised = await revise(
            client,
            proposal_id,
            [revise_record_operation(record_id)],
            expected_graph_revision=1,
        )
        payload = revised.structured_content["payload"]
        assert payload["provenance"] == provenance
        assert get_record_provenance(store, record_id).origin is None

        preview = preview_proposal(store, proposal_id, 2)
        _render_preview(preview)
        output = capsys.readouterr().out
        for submitted in (
            provenance["original_owner_intent"],
            *provenance["owner_decisions"],
            *provenance["source_references"],
        ):
            assert submitted in output

        # Exercise the underlying application transaction on the disposable test store.
        outcome = approve_proposal(
            store,
            proposal_id,
            revision=2,
            expected_digest=revised.structured_content["digest"],
            approver="Fixture owner",
        )
        draft_only = await draft(
            client,
            [revise_record_operation(record_id, expected_revision=2)],
            expected_graph_revision=2,
        )
        assert not draft_only.is_error

        before = full_state(store)
        result = await client.call_tool("get_record_provenance", {"record_id": str(record_id)})
        historical = await client.call_tool(
            "get_record_provenance", {"record_id": str(record_id), "revision": 1}
        )
        missing = await client.call_tool(
            "get_record_provenance", {"record_id": str(record_id), "revision": 3}
        )

    assert result.structured_content == get_record_provenance(store, record_id, 2).model_dump(
        mode="json"
    )
    origin = result.structured_content["origin"]
    assert origin["provenance"] == provenance
    assert origin["approval"] == outcome.approval.model_dump(mode="json")
    assert origin["approval"]["proposal_revision"] == 2
    assert origin["approval"]["proposal_digest"] != first.structured_content["digest"]
    assert historical.structured_content == {
        "record": legacy.model_dump(mode="json"),
        "origin": None,
    }
    assert missing.is_error
    assert full_state(store) == before


@pytest.mark.anyio
async def test_generated_schema_represents_operations_and_questions(store):
    async with Client(build_server(store)) as client:
        tools = await client.list_tools()

    draft_tool = next(tool for tool in tools.tools if tool.name == "draft_change")
    schema = draft_tool.input_schema

    operations = schema["properties"]["operations"]

    assert operations["type"] == "array"

    discriminator = operations["items"]["discriminator"]

    assert discriminator["propertyName"] == "operation"
    assert set(discriminator["mapping"]) == {
        "create_record",
        "revise_record",
        "add_relationship",
        "retire_relationship",
    }
    assert len(operations["items"]["oneOf"]) == 4

    questions = schema["properties"]["open_questions"]

    assert questions["type"] == "array"
    assert questions["items"]["$ref"].endswith("OpenQuestion")
    assert set(schema["$defs"]["OpenQuestion"]["properties"]) >= {
        "id",
        "question",
        "blocking",
    }
    assert "operations_file" in schema["properties"]


@pytest.mark.anyio
async def test_draft_and_revise_from_proposal_files(store, project_root):
    first = create_record_operation()
    second = create_record_operation(title="Additional requirement")
    question = {
        "id": str(uuid4()),
        "question": "Record a follow-up?",
        "blocking": False,
    }
    first_brief = {
        "goal_and_decision": ["Review the initial scope <owner>."],
        "business_rules_and_behavior": ["Proposed: Owners can resume a saved answer."],
        "specification_and_design": ["Open: Select where answers are stored."],
        "implementation_plan": ["First checkpoint: Save one answer."],
        "validation_and_owner_review": ["Verify the saved answer survives a reload."],
    }
    second_brief = first_brief | {"goal_and_decision": ["Review the revised scope."]}
    v1_file = proposal_file(
        project_root,
        "v1.json",
        {"operations": [first], "open_questions": [question], "review_brief": first_brief},
    )
    v2_file = proposal_file(
        project_root,
        "v2.json",
        {"operations": [first, second], "open_questions": [question], "review_brief": second_brief},
    )
    before = engineering_state(store)

    async with Client(build_server(store)) as client:
        created = await draft(client, [], operations_file=v1_file)
        assert not created.is_error
        proposal_id = created.structured_content["proposal_id"]
        revised = await revise(client, proposal_id, [], operations_file=v2_file)
        assert not revised.is_error
        historical = await client.call_tool(
            "get_proposal", {"proposal_id": proposal_id, "revision": 1}
        )
        validation = await client.call_tool(
            "validate_proposal", {"proposal_id": proposal_id, "revision": 2}
        )

    assert historical.structured_content["digest"] == created.structured_content["digest"]
    assert revised.structured_content["revision"] == 2
    payload = revised.structured_content["payload"]
    assert [op["record"]["id"] for op in payload["operations"]] == [
        first["record"]["id"],
        second["record"]["id"],
    ]
    assert payload["open_questions"] == [question]
    assert payload["review_brief"] == second_brief
    assert validation.structured_content["eligible_for_approval"]

    reader = ProjectStore(store.database_path, read_only=True)
    page = board.render(project_root, reader, {"view": "approvals"}, _legacy=True)
    assert "Review the initial scope" not in page
    assert page.index("Review the revised scope.") < page.index("Saved engineering records")
    assert "Open review brief as Markdown" in page
    for revision, result, brief in ((1, created, first_brief), (2, revised, second_brief)):
        document = board.read_brief(
            project_root,
            reader,
            {"kind": "proposal-review", "id": proposal_id, "revision": str(revision)},
        )
        assert result.structured_content["digest"] in document
        assert f"revision {revision}" in document
        assert document.count("## ") == 5
        for bullets in brief.values():
            assert bullets[0] in document
    comparison = compare_proposal_revisions(store, UUID(proposal_id), 1, 2)
    assert "review_brief" in comparison.metadata
    assert engineering_state(store) == before


@pytest.mark.anyio
async def test_proposal_files_reject_outside_paths_and_invalid_payloads(
    store, project_root, tmp_path
):
    operation = create_record_operation()
    staging = project_root / ".ody" / "proposals"
    good_file = proposal_file(project_root, "good.json", {"operations": [operation]})
    invalid_file = proposal_file(
        project_root, "invalid.json", {"operations": [{"operation": "bad"}]}
    )
    incomplete_brief = proposal_file(
        project_root,
        "missing-sections.json",
        {"operations": [operation], "review_brief": {"goal_and_decision": ["Review the scope."]}},
    )
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"operations": [operation]}), encoding="utf-8")
    (staging / "outside.json").symlink_to(outside)
    (staging / "malformed.json").write_text("{", encoding="utf-8")
    before = full_state(store)

    async with Client(build_server(store)) as client:
        for path in (
            str(outside),
            ".ody/proposals/../../outside.json",
            ".ody/proposals/outside.json",
            ".ody/proposals/malformed.json",
            invalid_file,
            incomplete_brief,
        ):
            result = await draft(client, [], operations_file=path)
            assert result.is_error, path
        mixed = await draft(client, [operation], operations_file=good_file)
        assert mixed.is_error

    assert full_state(store) == before


@pytest.mark.anyio
async def test_no_approval_or_apply_tools_are_exposed(store):
    async with Client(build_server(store)) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}

    for forbidden in (
        "approve_proposal",
        "apply_proposal",
        "approve_change",
        "apply_change",
    ):
        assert forbidden not in names


@pytest.mark.anyio
async def test_draft_returns_system_generated_metadata_and_keeps_graph(store):
    before = engineering_state(store)

    async with Client(build_server(store)) as client:
        result = await draft(
            client,
            [create_record_operation(title="Drafted record")],
        )

    assert not result.is_error

    content = result.structured_content

    assert content["revision"] == 1
    assert content["status"] == "draft"
    assert content["base_graph_revision"] == 0
    assert len(content["digest"]) == 64
    assert content["proposal_id"] == content["payload"]["proposal_id"]
    assert content["payload"]["revision"] == 1
    assert content["created_at"]

    proposal_id = content["proposal_id"]
    revision = ProposalStore(store).get_revision(
        UUID(proposal_id),
        1,
    )

    assert content["digest"] == proposal_digest(revision)
    assert engineering_state(store) == before


@pytest.mark.anyio
async def test_revise_creates_revision_two_and_history_is_readable(store):
    async with Client(build_server(store)) as client:
        created = await draft(
            client,
            [create_record_operation(title="First")],
        )
        proposal_id = created.structured_content["proposal_id"]

        revised = await revise(
            client,
            proposal_id,
            [
                create_record_operation(title="First"),
                create_record_operation(title="Second"),
            ],
        )

        history = await client.call_tool(
            "get_proposal_history",
            {"proposal_id": proposal_id},
        )

        current = await client.call_tool(
            "get_proposal",
            {"proposal_id": proposal_id},
        )

        historical = await client.call_tool(
            "get_proposal",
            {"proposal_id": proposal_id, "revision": 1},
        )

    assert not revised.is_error
    assert revised.structured_content["revision"] == 2

    assert not history.is_error

    entries = history.structured_content["result"]

    assert [entry["revision"] for entry in entries] == [1, 2]
    assert [entry["is_current"] for entry in entries] == [False, True]

    assert current.structured_content["is_current"] is True
    assert current.structured_content["current_revision"] == 2
    assert current.structured_content["requested_revision"] == 2

    assert historical.structured_content["is_current"] is False
    assert historical.structured_content["requested_revision"] == 1
    assert historical.structured_content["current_revision"] == 2


@pytest.mark.anyio
async def test_draft_rejects_a_stale_expected_graph_revision(store):
    KnowledgeStore(store).append_revision(
        Requirement(
            id=uuid4(),
            revision=1,
            title="Existing",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement="Existing knowledge.",
        ),
        expected_revision=0,
    )

    async with Client(build_server(store)) as client:
        result = await draft(
            client,
            [create_record_operation()],
            expected_graph_revision=0,
        )

        proposals = await client.call_tool("list_proposals", {})

    assert result.is_error
    assert proposals.structured_content["total"] == 0


@pytest.mark.anyio
async def test_revise_rejects_a_stale_proposal_revision(store):
    async with Client(build_server(store)) as client:
        created = await draft(client, [create_record_operation()])
        proposal_id = created.structured_content["proposal_id"]

        result = await revise(
            client,
            proposal_id,
            [create_record_operation()],
            expected_proposal_revision=2,
        )

        history = await client.call_tool(
            "get_proposal_history",
            {"proposal_id": proposal_id},
        )

    assert result.is_error
    assert len(history.structured_content) == 1


@pytest.mark.anyio
async def test_revise_rejects_a_stale_expected_graph_revision(store):
    async with Client(build_server(store)) as client:
        created = await draft(client, [create_record_operation()])
        proposal_id = created.structured_content["proposal_id"]

    KnowledgeStore(store).append_revision(
        Requirement(
            id=uuid4(),
            revision=1,
            title="Concurrent",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement="Concurrent knowledge.",
        ),
        expected_revision=0,
    )

    async with Client(build_server(store)) as client:
        result = await revise(
            client,
            proposal_id,
            [create_record_operation()],
            expected_graph_revision=0,
        )

        history = await client.call_tool(
            "get_proposal_history",
            {"proposal_id": proposal_id},
        )

    assert result.is_error
    assert len(history.structured_content) == 1


@pytest.mark.anyio
async def test_retrieval_across_two_mcp_clients(store):
    async with Client(build_server(store)) as client:
        created = await draft(client, [create_record_operation()])

    proposal_id = created.structured_content["proposal_id"]

    async with Client(build_server(ProjectStore(store.database_path))) as client:
        retrieved = await client.call_tool(
            "get_proposal",
            {"proposal_id": proposal_id},
        )

    assert not retrieved.is_error
    assert retrieved.structured_content["proposal_id"] == proposal_id
    assert retrieved.structured_content["status"] == "draft"


@pytest.mark.anyio
async def test_list_proposals_paginates_and_filters_by_status(store):
    async with Client(build_server(store)) as client:
        first = await draft(client, [create_record_operation(title="One")])
        second = await draft(client, [create_record_operation(title="Two")])
        third = await draft(client, [create_record_operation(title="Three")])

        page_one = await client.call_tool(
            "list_proposals",
            {"limit": 2, "offset": 0},
        )
        page_two = await client.call_tool(
            "list_proposals",
            {"limit": 2, "offset": 2},
        )
        drafts = await client.call_tool(
            "list_proposals",
            {"status": "draft"},
        )

    assert not page_one.is_error
    assert page_one.structured_content["total"] == 3
    assert page_one.structured_content["limit"] == 2
    assert page_one.structured_content["offset"] == 0
    assert page_one.structured_content["graph_revision"] == 0
    assert len(page_one.structured_content["proposals"]) == 2

    assert len(page_two.structured_content["proposals"]) == 1
    assert drafts.structured_content["total"] == 3

    ids = {
        first.structured_content["proposal_id"],
        second.structured_content["proposal_id"],
        third.structured_content["proposal_id"],
    }

    assert page_one.structured_content["proposals"][0]["proposal_id"] in ids

    with store.connect() as connection:
        connection.execute(
            "UPDATE change_proposals SET status = 'applied' WHERE id = ?",
            (first.structured_content["proposal_id"],),
        )

    async with Client(build_server(store)) as client:
        applied_page = await client.call_tool(
            "list_proposals",
            {"status": "applied"},
        )
        draft_page = await client.call_tool(
            "list_proposals",
            {"status": "draft"},
        )

    assert applied_page.structured_content["total"] == 1
    assert (
        applied_page.structured_content["proposals"][0]["proposal_id"]
        == first.structured_content["proposal_id"]
    )
    assert draft_page.structured_content["total"] == 2


@pytest.mark.anyio
async def test_draft_stores_blocking_and_non_blocking_questions(store):
    blocking = {
        "id": str(uuid4()),
        "question": "Which owner approves this?",
    }
    non_blocking = {
        "id": str(uuid4()),
        "question": "Should we revisit later?",
        "blocking": False,
    }

    async with Client(build_server(store)) as client:
        created = await draft(
            client,
            [create_record_operation()],
            open_questions=[blocking, non_blocking],
        )
        proposal_id = created.structured_content["proposal_id"]

        retrieved = await client.call_tool(
            "get_proposal",
            {"proposal_id": proposal_id},
        )

    questions = retrieved.structured_content["revision"]["open_questions"]

    assert questions == [{**blocking, "blocking": True}, non_blocking]
    assert questions[0]["blocking"] is True
    assert questions[1]["blocking"] is False


@pytest.mark.anyio
async def test_validation_reports_applicable_inapplicable_and_stale(store):
    missing_id = uuid4()

    async with Client(build_server(store)) as client:
        applicable = await draft(client, [create_record_operation()])
        inapplicable = await draft(
            client,
            [revise_record_operation(missing_id)],
        )

        stale_draft = await draft(client, [create_record_operation()])
        await revise(
            client,
            stale_draft.structured_content["proposal_id"],
            [create_record_operation()],
        )

    before = full_state(store)

    async with Client(build_server(store)) as client:
        applicable_result = await client.call_tool(
            "validate_proposal",
            {
                "proposal_id": applicable.structured_content["proposal_id"],
                "revision": 1,
            },
        )
        inapplicable_result = await client.call_tool(
            "validate_proposal",
            {
                "proposal_id": inapplicable.structured_content["proposal_id"],
                "revision": 1,
            },
        )
        stale_result = await client.call_tool(
            "validate_proposal",
            {
                "proposal_id": stale_draft.structured_content["proposal_id"],
                "revision": 1,
            },
        )

    assert applicable_result.structured_content["structurally_applicable"]
    assert applicable_result.structured_content["eligible_for_approval"]
    assert applicable_result.structured_content["issues"] == []

    assert not inapplicable_result.structured_content["structurally_applicable"]
    assert not inapplicable_result.structured_content["eligible_for_approval"]
    assert [issue["code"] for issue in inapplicable_result.structured_content["issues"]] == [
        "record_revision_conflict"
    ]

    assert stale_result.structured_content["stale"]
    assert not stale_result.structured_content["structurally_applicable"]
    assert not stale_result.structured_content["eligible_for_approval"]
    assert [issue["code"] for issue in stale_result.structured_content["issues"]] == [
        "revision_not_current"
    ]

    assert full_state(store) == before


@pytest.mark.anyio
async def test_tool_outputs_round_trip_through_json(store):
    async with Client(build_server(store)) as client:
        created = await draft(client, [create_record_operation()])
        proposal_id = created.structured_content["proposal_id"]

        detail = await client.call_tool(
            "get_proposal",
            {"proposal_id": proposal_id},
        )
        validation = await client.call_tool(
            "validate_proposal",
            {"proposal_id": proposal_id, "revision": 1},
        )

    detail_model = ProposalDetail.model_validate(json.loads(json.dumps(detail.structured_content)))
    validation_model = ProposalValidationResult.model_validate(
        json.loads(json.dumps(validation.structured_content))
    )

    assert str(detail_model.proposal_id) == proposal_id
    assert detail_model.revision.revision == 1
    assert validation_model.eligible_for_approval


@pytest.mark.anyio
async def test_applied_proposal_retrieval_includes_approval(store):
    async with Client(build_server(store)) as client:
        created = await draft(client, [create_record_operation()])

    proposal_id = created.structured_content["proposal_id"]

    approve_proposal(
        store,
        UUID(proposal_id),
        1,
        approver="Review Lead",
        expected_digest=stored_digest(
            store,
            UUID(proposal_id),
            1,
        ),
    )

    async with Client(build_server(store)) as client:
        retrieved = await client.call_tool(
            "get_proposal",
            {"proposal_id": proposal_id},
        )

    content = retrieved.structured_content

    assert content["status"] == "applied"
    assert content["is_current"]
    assert content["approval"]["approved_by"] == "Review Lead"
    assert content["approval"]["proposal_revision"] == 1


@pytest.mark.anyio
async def test_draft_and_revise_leave_engineering_knowledge_untouched(store):
    before = engineering_state(store)

    async with Client(build_server(store)) as client:
        created = await draft(client, [create_record_operation()])
        await revise(
            client,
            created.structured_content["proposal_id"],
            [create_record_operation()],
        )

    assert engineering_state(store) == before


@pytest.mark.anyio
async def test_mcp_draft_revise_validate_approve_integration(store):
    record_id = uuid4()

    async with Client(build_server(store)) as client:
        created = await draft(
            client,
            [create_record_operation(record_id, title="Integrated")],
        )
        proposal_id = created.structured_content["proposal_id"]

        revised = await revise(
            client,
            proposal_id,
            [create_record_operation(record_id, title="Integrated")],
        )

        validation = await client.call_tool(
            "validate_proposal",
            {"proposal_id": proposal_id, "revision": 2},
        )

    assert not revised.is_error
    assert validation.structured_content["eligible_for_approval"]

    proposal_uuid = UUID(proposal_id)

    approve_proposal(
        store,
        proposal_uuid,
        2,
        approver="Review Lead",
        expected_digest=stored_digest(store, proposal_uuid, 2),
    )

    async with Client(build_server(ProjectStore(store.database_path))) as client:
        retrieved = await client.call_tool(
            "get_proposal",
            {"proposal_id": proposal_id},
        )
        record = await client.call_tool(
            "get_record",
            {"record_id": str(record_id)},
        )

    assert retrieved.structured_content["status"] == "applied"
    assert retrieved.structured_content["approval"]["approved_by"] == ("Review Lead")
    assert record.structured_content["result"]["id"] == str(record_id)
    assert store.get_summary().graph_revision == 1


def build_server(*args, **kwargs):
    return runtime_server(*args, _legacy=True, **kwargs)
