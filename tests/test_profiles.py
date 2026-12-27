"""Operating profiles, the tool manifest and the read-only store boundary."""

import asyncio

import pytest
from mcp.server import MCPServer
from test_proposal_mcp import EXPECTED_TOOLS

from ody_mcp import profiles
from ody_mcp.cli import main
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore, ReadOnlyStoreError

PROFILE_COUNTS = {
    "reader": 27,
    "drafter": 28,
    "implementer": 35,
    "reviewer": 31,
    "workflow": 16,
    "full": 40,
}


@pytest.fixture
def project_root(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    return project_root


@pytest.fixture
def database_path(tmp_path):
    return tmp_path / "state" / "engineering.sqlite3"


@pytest.fixture
def writable_store(database_path, project_root):
    store = ProjectStore(database_path)
    store.initialize(project_root, "ODyseAI")
    return store


@pytest.fixture
def read_only_store(writable_store, database_path):
    return ProjectStore(database_path, read_only=True)


@pytest.mark.parametrize("profile", profiles.PROFILE_NAMES)
def test_profile_exposes_exactly_its_manifest_set(profile):
    exposed = profiles.tools_for_profile(profile)

    assert len(exposed) == PROFILE_COUNTS[profile]

    for tool in exposed:
        assert profile in profiles.TOOL_PROFILES[tool]

    for tool in set(profiles.TOOL_PROFILES) - profiles.LEGACY_PROPOSAL_TOOLS - exposed:
        assert profile not in profiles.TOOL_PROFILES[tool]


def test_validate_proposal_is_not_a_reader_tool():
    assert "validate_proposal" not in profiles.tools_for_profile("reader")
    assert "validate_proposal" not in profiles.tools_for_profile("drafter")


def test_full_profile_exposes_every_registered_tool():
    full = profiles.tools_for_profile("full")

    assert len(full) == 40
    assert full == EXPECTED_TOOLS - profiles.LEGACY_PROPOSAL_TOOLS


def test_workflow_profile_exposes_lean_16_tool_surface(writable_store, read_only_store):
    workflow = profiles.tools_for_profile("workflow")
    assert len(workflow) == 16
    assert workflow == set(profiles.WORKFLOW_TOOLS)
    assert "verify_checkpoint" in workflow
    assert "record_checkpoint_review" in workflow
    assert "get_story_build_readiness" in workflow
    assert "get_implementation_contract" in workflow
    assert "get_implementation_checkpoint" in workflow
    assert "complete_implementation_checkpoint" in workflow
    assert "get_delivery_story" in workflow

    server = build_server(writable_store, profile="workflow")
    registered = {tool.name for tool in asyncio.run(server.list_tools())}
    assert registered == workflow

    with pytest.raises(profiles.StoreProfileMismatchError):
        build_server(read_only_store, profile="workflow")


def test_every_registered_tool_has_accurate_mcp_annotations(writable_store):
    server = build_server(writable_store, profile="full")
    tools = asyncio.run(server.list_tools())
    assert len(tools) == 40
    for tool in tools:
        assert tool.annotations is not None, f"{tool.name} missing ToolAnnotations"
        if tool.name in profiles.READER_TOOLS:
            assert tool.annotations.read_only_hint is True, f"{tool.name} should be read-only"
            assert tool.annotations.destructive_hint is False
            assert tool.annotations.idempotent_hint is True
            assert tool.annotations.open_world_hint is False
        elif tool.name == "verify_checkpoint":
            assert tool.annotations.read_only_hint is False
            assert tool.annotations.open_world_hint is True
        else:
            assert tool.annotations.read_only_hint is False


def test_tool_schema_footprint_stays_within_budget(writable_store):
    import json

    workflow_tools = asyncio.run(build_server(writable_store, profile="workflow").list_tools())
    full_tools = asyncio.run(build_server(writable_store, profile="full").list_tools())
    workflow_bytes = len(json.dumps([t.model_dump(mode="json") for t in workflow_tools]))
    full_bytes = len(json.dumps([t.model_dump(mode="json") for t in full_tools]))
    assert workflow_bytes < 25_000, f"workflow schema too large: {workflow_bytes} bytes"
    assert full_bytes < 75_000, f"full schema too large: {full_bytes} bytes"


def test_registered_tool_missing_from_manifest_fails_startup(monkeypatch, writable_store):
    tampered = dict(profiles.TOOL_PROFILES)
    tampered.pop("list_records")
    monkeypatch.setattr(profiles, "TOOL_PROFILES", tampered)

    with pytest.raises(profiles.ToolManifestDriftError, match="list_records"):
        build_server(writable_store)


def test_manifest_entry_without_registered_tool_fails_startup(monkeypatch, writable_store):
    tampered = dict(profiles.TOOL_PROFILES)
    tampered["not_a_tool"] = ("full",)
    monkeypatch.setattr(profiles, "TOOL_PROFILES", tampered)

    with pytest.raises(profiles.ToolManifestDriftError, match="not_a_tool"):
        build_server(writable_store)


def test_reader_profile_requires_a_read_only_store(writable_store):
    with pytest.raises(profiles.StoreProfileMismatchError) as error:
        build_server(writable_store, profile="reader")

    message = str(error.value)
    assert "reader" in message
    assert "read-write" in message


def test_writable_profile_requires_a_read_write_store(read_only_store):
    with pytest.raises(profiles.StoreProfileMismatchError) as error:
        build_server(read_only_store, profile="drafter")

    message = str(error.value)
    assert "drafter" in message
    assert "read-only" in message


def test_read_only_store_rejects_writes_and_allows_reads(read_only_store):
    assert read_only_store.get_summary().project == "ODyseAI"

    with pytest.raises(ReadOnlyStoreError):
        with read_only_store.connect() as connection:
            connection.execute("INSERT INTO metadata (key, value) VALUES ('probe', 1)")


def test_serve_reader_profile_limits_the_tool_inventory(monkeypatch, writable_store, project_root):
    captured = {}

    def fake_run(self, *args, **kwargs):
        captured["server"] = self

    monkeypatch.setattr(MCPServer, "run", fake_run)

    main(
        [
            "serve",
            "--project",
            str(project_root),
            "--state",
            str(writable_store.database_path),
            "--profile",
            "reader",
        ]
    )

    tools = asyncio.run(captured["server"].list_tools())

    assert {tool.name for tool in tools} == set(profiles.tools_for_profile("reader"))


def test_serve_defaults_to_the_full_tool_inventory(monkeypatch, writable_store, project_root):
    captured = {}

    def fake_run(self, *args, **kwargs):
        captured["server"] = self

    monkeypatch.setattr(MCPServer, "run", fake_run)

    main(
        [
            "serve",
            "--project",
            str(project_root),
            "--state",
            str(writable_store.database_path),
        ]
    )

    tools = asyncio.run(captured["server"].list_tools())

    assert {tool.name for tool in tools} == EXPECTED_TOOLS - profiles.LEGACY_PROPOSAL_TOOLS


@pytest.mark.anyio
async def test_summary_reports_the_active_profile(writable_store, read_only_store):
    from mcp import Client

    async with Client(build_server(writable_store)) as client:
        result = await client.call_tool("get_project_summary", {})

    assert result.structured_content["profile"] == "full"

    async with Client(build_server(read_only_store, profile="reader")) as client:
        result = await client.call_tool("get_project_summary", {})

    assert result.structured_content["profile"] == "reader"
