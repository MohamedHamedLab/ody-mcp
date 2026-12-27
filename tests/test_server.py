from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.domain.knowledge import Requirement, RequirementKind, UserStory
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.relationship_store import RelationshipStore
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore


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


@pytest.mark.anyio
async def test_project_summary_tool_is_available(store):
    async with Client(build_server(store)) as client:
        tools = await client.list_tools()

        tool_names = {tool.name for tool in tools.tools}

        assert "get_project_summary" in tool_names


@pytest.mark.anyio
async def test_project_summary_returns_structured_data(store, project_root):
    async with Client(build_server(store)) as client:
        result = await client.call_tool(
            "get_project_summary",
            {},
        )

        assert not result.is_error

        summary = result.structured_content

        assert summary["project"] == "ODyseAI"
        assert summary["status"] == "initialized"
        assert summary["schema_version"] == CURRENT_SCHEMA_VERSION
        assert summary["graph_revision"] == 0
        assert summary["repository_root"] == str(project_root.resolve())


@pytest.mark.anyio
async def test_engineering_tools_are_available(store):
    async with Client(build_server(store)) as client:
        tools = await client.list_tools()

        names = {tool.name for tool in tools.tools}

        assert {
            "get_project_summary",
            "get_record",
            "list_records",
            "search_records",
            "get_record_history",
            "get_relationships",
            "get_story",
        }.issubset(names)


@pytest.mark.anyio
async def test_list_records_through_mcp(store):
    async with Client(build_server(store)) as client:
        result = await client.call_tool(
            "list_records",
            {},
        )

        assert not result.is_error

        assert result.structured_content == {
            "records": [],
            "total": 0,
            "limit": 20,
            "offset": 0,
            "graph_revision": 0,
        }


@pytest.mark.anyio
async def test_search_records_through_mcp(store):
    async with Client(build_server(store)) as client:
        result = await client.call_tool(
            "search_records",
            {"query": "onboarding"},
        )

        assert not result.is_error
        assert result.structured_content["records"] == []


@pytest.mark.anyio
async def test_get_record_rejects_both_revision_and_graph_revision(store):
    async with Client(build_server(store)) as client:
        result = await client.call_tool(
            "get_record",
            {"record_id": str(uuid4()), "revision": 1, "at_graph_revision": 1},
        )

    assert result.is_error
    assert "INVALID_ARGUMENT:" in result.content[0].text


@pytest.mark.anyio
async def test_unknown_record_returns_error(store):
    from uuid import uuid4

    async with Client(build_server(store)) as client:
        result = await client.call_tool(
            "get_record",
            {"record_id": str(uuid4())},
        )

        assert result.is_error

        text = result.content[0].text

        assert "RECORD_NOT_FOUND:" in text
        assert text.strip() != "Error executing tool get_record"


@pytest.mark.anyio
async def test_populated_graph_through_mcp(store):
    from uuid import uuid4

    knowledge = KnowledgeStore(store)
    relationships = RelationshipStore(store)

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

    knowledge.append_revision(requirement, expected_revision=0)
    knowledge.append_revision(story, expected_revision=0)

    relationships.add_relationship(
        Relationship(
            id=uuid4(),
            source=RecordReference(id=story.id, kind=story.kind),
            target=RecordReference(id=requirement.id, kind=requirement.kind),
            kind=RelationshipKind.SATISFIES,
        )
    )

    async with Client(build_server(store)) as client:
        listed = await client.call_tool("list_records", {})

        assert not listed.is_error
        assert listed.structured_content["total"] == 2
        assert {record["kind"] for record in listed.structured_content["records"]} == {
            "requirement",
            "story",
        }

        result = await client.call_tool(
            "get_story",
            {"story_id": str(story.id)},
        )

        assert not result.is_error

        context = result.structured_content

        assert context["story"]["id"] == str(story.id)
        assert context["story"]["kind"] == "story"
        assert context["requirements"][0]["id"] == str(requirement.id)
        assert context["requirements"][0]["kind"] == "requirement"
        assert len(context["relationships"]) == 1
        assert context["graph_revision"] == 3


@pytest.mark.anyio
async def test_mcp_resources_and_prompts_work_in_reader_and_workflow_profiles(store):
    import json

    read_only = ProjectStore(store.database_path, read_only=True)
    for prof, target_store in (("reader", read_only), ("workflow", store)):
        async with Client(build_server(target_store, profile=prof)) as client:
            res_list = await client.list_resources()
            uris = {str(r.uri) for r in res_list.resources}
            assert {
                "ody://project/summary",
                "ody://engineering/handoff",
                "ody://delivery/overview",
            }.issubset(uris)

            summary_res = await client.read_resource("ody://project/summary")
            summary_data = json.loads(summary_res.contents[0].text)
            assert summary_data["project"] == "ODyseAI"
            assert summary_data["profile"] == prof

            handoff_res = await client.read_resource("ody://engineering/handoff")
            assert json.loads(handoff_res.contents[0].text)["project"]["name"] == "ODyseAI"

            delivery_res = await client.read_resource("ody://delivery/overview")
            assert "stories" in json.loads(delivery_res.contents[0].text)

            prompts = await client.list_prompts()
            prompt_names = {p.name for p in prompts.prompts}
            assert {"ody_resume", "ody_plan", "ody_build", "ody_review"}.issubset(prompt_names)

            got = await client.get_prompt("ody_plan", {"feature": "billing"})
            assert "billing" in got.messages[0].content.text
