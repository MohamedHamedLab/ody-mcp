import sqlite3
from uuid import uuid4

import pytest
from mcp import Client
from test_proposal_mcp import EXPECTED_TOOLS

from ody_mcp import profiles
from ody_mcp.migrations import (
    CURRENT_SCHEMA_VERSION,
    MINIMUM_SUPPORTED_SCHEMA_VERSION,
)
from ody_mcp.server import build_server
from ody_mcp.store import (
    ProjectStore,
    SchemaVersionUnsupportedError,
    schema_status_for,
)
from ody_mcp.version import application_version

CAPABILITY_KEYS = {
    "approval_preview",
    "canonical_record_decoding",
    "impact_prioritisation",
    "public_error_vocabulary",
    "request_receipts",
    "implementation_evidence",
    "implementation_contracts",
    "contract_revisions",
    "contract_validation",
    "contract_scope_check",
    "implementation_candidates",
    "implementation_checkpoints",
    "checkpoint_withdrawal",
    "implementation_reviews",
    "acceptance_readiness",
    "implementation_acceptance",
    "engineering_handoff",
    "proposal_withdrawal",
    "unicode_search",
}

# Capabilities backed by code that exists today. Any capability reported
# as True must belong to this set; otherwise the summary is aspirational.
BACKED_CAPABILITIES = {
    "approval_preview",
    "canonical_record_decoding",
    "impact_prioritisation",
    "public_error_vocabulary",
    "request_receipts",
    "implementation_evidence",
    "implementation_contracts",
    "contract_revisions",
    "contract_validation",
    "contract_scope_check",
    "implementation_candidates",
    "implementation_checkpoints",
    "checkpoint_withdrawal",
    "implementation_reviews",
    "acceptance_readiness",
    "implementation_acceptance",
    "engineering_handoff",
    "proposal_withdrawal",
    "unicode_search",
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
def store(database_path, project_root):
    store = ProjectStore(database_path)
    store.initialize(project_root, "ODyseAI")
    return store


def stamp_schema_version(database_path, version: int) -> None:
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE metadata SET value = ? WHERE key = 'schema_version'",
            (version,),
        )


def proposal_rows(store):
    with store.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                """
                SELECT proposal_id, revision, payload, digest
                FROM change_proposal_revisions
                ORDER BY proposal_id, revision
                """
            )
        ]


def draft_arguments() -> dict:
    return {
        "title": "Draft proposal",
        "summary": "Draft summary",
        "rationale": "Draft rationale",
        "expected_graph_revision": 0,
        "operations": [
            {
                "operation": "create_record",
                "record": {
                    "id": str(uuid4()),
                    "revision": 1,
                    "title": "Proposed requirement",
                    "kind": "requirement",
                    "requirement_kind": "functional",
                    "statement": "System must support the proposal.",
                },
            }
        ],
    }


def test_store_summary_reports_version_schema_status_and_capabilities(store):
    summary = store.get_summary()

    assert summary.ody_version == application_version()
    assert summary.build_identity is None
    assert summary.schema_status == "current"
    assert summary.supported_schema_versions == {
        "minimum": MINIMUM_SUPPORTED_SCHEMA_VERSION,
        "current": CURRENT_SCHEMA_VERSION,
    }
    assert summary.mcp_protocol_version is None
    assert summary.tool_inventory == []
    assert set(summary.capabilities) == CAPABILITY_KEYS


def test_store_summary_reports_build_identity_from_environment(store, monkeypatch):
    monkeypatch.setenv("ODY_BUILD_ID", "build-123")
    monkeypatch.setenv("ODY_BUILD_COMMIT", "commit-456")

    summary = store.get_summary()

    assert summary.build_identity == "build-123"


@pytest.mark.parametrize(
    ("version", "status"),
    [
        (MINIMUM_SUPPORTED_SCHEMA_VERSION, "upgrade_available"),
        (MINIMUM_SUPPORTED_SCHEMA_VERSION + 1, "upgrade_available"),
        (CURRENT_SCHEMA_VERSION, "current"),
        (CURRENT_SCHEMA_VERSION + 1, "unsupported_newer"),
    ],
)
def test_schema_status_for_known_versions(version, status):
    assert schema_status_for(version) == status


@pytest.mark.parametrize(
    "version",
    [MINIMUM_SUPPORTED_SCHEMA_VERSION, CURRENT_SCHEMA_VERSION - 1],
)
def test_tolerant_summary_reports_upgrade_available(store, database_path, version):
    stamp_schema_version(database_path, version)

    summary = store.get_summary(tolerate_incompatible=True)

    assert summary.schema_version == version
    assert summary.schema_status == "upgrade_available"


def test_tolerant_summary_accepts_future_schema(store, database_path):
    stamp_schema_version(database_path, CURRENT_SCHEMA_VERSION + 1)

    summary = store.get_summary(tolerate_incompatible=True)

    assert summary.schema_version == CURRENT_SCHEMA_VERSION + 1
    assert summary.schema_status == "unsupported_newer"


def test_strict_summary_still_rejects_future_schema(store, database_path):
    stamp_schema_version(database_path, CURRENT_SCHEMA_VERSION + 1)

    with pytest.raises(SchemaVersionUnsupportedError, match="schema version"):
        store.get_summary()


def test_capabilities_are_conservative(store):
    capabilities = store.get_summary().capabilities

    assert capabilities["request_receipts"] is True
    assert capabilities["unicode_search"] is True
    assert capabilities["approval_preview"] is True
    assert capabilities["canonical_record_decoding"] is True
    assert capabilities["impact_prioritisation"] is True
    assert capabilities["public_error_vocabulary"] is True

    for key, supported in capabilities.items():
        if supported:
            assert key in BACKED_CAPABILITIES


def test_request_receipts_capability_is_false_before_v8(store, database_path):
    stamp_schema_version(database_path, 7)

    capabilities = store.get_summary().capabilities

    assert capabilities["request_receipts"] is False


def test_proposal_withdrawal_capability_is_false_before_v10(store, database_path):
    stamp_schema_version(database_path, 9)

    capabilities = store.get_summary().capabilities

    assert capabilities["proposal_withdrawal"] is False


def test_contract_validation_capability_requires_v12(store, database_path):
    stamp_schema_version(database_path, 11)
    assert store.get_summary().capabilities["contract_validation"] is False

    stamp_schema_version(database_path, 12)
    assert store.get_summary().capabilities["contract_validation"] is True


def test_contract_revisions_capability_requires_v12(store, database_path):
    stamp_schema_version(database_path, 11)
    assert store.get_summary().capabilities["contract_revisions"] is False

    stamp_schema_version(database_path, 12)
    assert store.get_summary().capabilities["contract_revisions"] is True


def test_contract_scope_check_capability_requires_v15(store, database_path):
    stamp_schema_version(database_path, 14)
    assert store.get_summary().capabilities["contract_scope_check"] is False

    stamp_schema_version(database_path, 15)
    assert store.get_summary().capabilities["contract_scope_check"] is True


def test_implementation_candidates_capability_requires_v16(store, database_path):
    stamp_schema_version(database_path, 15)
    assert store.get_summary().capabilities["implementation_candidates"] is False

    stamp_schema_version(database_path, 16)
    assert store.get_summary().capabilities["implementation_candidates"] is True


def test_implementation_checkpoints_capability_requires_v18(store, database_path):
    stamp_schema_version(database_path, 17)
    assert store.get_summary().capabilities["implementation_checkpoints"] is False

    stamp_schema_version(database_path, 18)
    assert store.get_summary().capabilities["implementation_checkpoints"] is True


def test_implementation_reviews_capability_requires_v19(store, database_path):
    stamp_schema_version(database_path, 18)
    assert store.get_summary().capabilities["implementation_reviews"] is False

    stamp_schema_version(database_path, 19)
    assert store.get_summary().capabilities["implementation_reviews"] is True


def test_acceptance_readiness_capability_requires_v19(store, database_path):
    stamp_schema_version(database_path, 18)
    assert store.get_summary().capabilities["acceptance_readiness"] is False

    stamp_schema_version(database_path, 19)
    assert store.get_summary().capabilities["acceptance_readiness"] is True


def test_implementation_acceptance_capability_requires_v20(store, database_path):
    stamp_schema_version(database_path, 19)
    assert store.get_summary().capabilities["implementation_acceptance"] is False

    stamp_schema_version(database_path, 20)
    assert store.get_summary().capabilities["implementation_acceptance"] is True


def test_checkpoint_withdrawal_capability_requires_v21(store, database_path):
    stamp_schema_version(database_path, 20)
    assert store.get_summary().capabilities["checkpoint_withdrawal"] is False

    stamp_schema_version(database_path, 21)
    assert store.get_summary().capabilities["checkpoint_withdrawal"] is True


def test_engineering_handoff_capability_requires_v17(store, database_path):
    stamp_schema_version(database_path, 16)
    assert store.get_summary().capabilities["engineering_handoff"] is False

    stamp_schema_version(database_path, 17)
    assert store.get_summary().capabilities["engineering_handoff"] is True


@pytest.mark.anyio
async def test_tool_inventory_matches_registered_surface(store):
    async with Client(build_server(store)) as client:
        result = await client.call_tool("get_project_summary", {})

    assert not result.is_error
    inventory = result.structured_content["tool_inventory"]

    assert inventory == sorted(EXPECTED_TOOLS - profiles.LEGACY_PROPOSAL_TOOLS)
    assert len(inventory) == 37


@pytest.mark.anyio
async def test_mcp_protocol_version_is_populated_over_mcp(store):
    async with Client(build_server(store)) as client:
        result = await client.call_tool("get_project_summary", {})
        negotiated = client.protocol_version

    assert not result.is_error
    assert result.structured_content["mcp_protocol_version"] == negotiated


def test_mcp_protocol_version_is_none_on_cli_path(store):
    assert store.get_summary().mcp_protocol_version is None


@pytest.mark.anyio
async def test_handshake_advertises_application_version(store):
    async with Client(build_server(store)) as client:
        server_info = client.server_info

    assert server_info is not None
    assert server_info.name == "ody"
    assert server_info.version == application_version()


@pytest.mark.anyio
async def test_summary_call_does_not_mutate_proposal_payloads_or_digests(store):
    async with Client(build_server(store, _legacy=True)) as client:
        drafted = await client.call_tool("draft_change", draft_arguments())
        assert not drafted.is_error

        before = proposal_rows(store)
        assert before

        summary = await client.call_tool("get_project_summary", {})
        assert not summary.is_error

        after = proposal_rows(store)

    assert after == before
    assert summary.structured_content["graph_revision"] == 0
    assert len(summary.structured_content["tool_inventory"]) == 45

    # A second read on the CLI/store path must also leave persisted bytes alone.
    assert store.get_summary().graph_revision == 0
    assert proposal_rows(store) == before
