from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.domain.evidence import ImplementationEvidence, VerificationEvidence
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.evidence_store import EvidenceStore, EvidenceStoreError
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore


@pytest.fixture
def store(tmp_path):
    store = ProjectStore(tmp_path / "engineering.sqlite3")
    store.initialize(tmp_path, "Traceability fixture")
    return store


def add_requirement(store):
    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Existing requirement",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Expose the observed result.",
    )
    KnowledgeStore(store).append_revision(requirement, expected_revision=0)
    return requirement


def evidence_for(requirement, source_commit="a" * 40):
    return ImplementationEvidence(
        id=uuid4(),
        record_id=requirement.id,
        record_revision=requirement.revision,
        source_commit=source_commit,
        implementation_paths=("src/feature.py",),
        verification=VerificationEvidence(
            method="pytest tests/test_feature.py",
            outcome="passed",
            summary="One acceptance check passed.",
            references=("ci://runs/42",),
            test_paths=("tests/test_feature.py",),
        ),
    )


def test_evidence_round_trip_and_retry_preserve_graph(store):
    requirement = add_requirement(store)
    before = store.get_summary()
    writer = EvidenceStore(store)
    candidate = evidence_for(requirement)
    saved = writer.record(candidate)
    reopened = EvidenceStore(ProjectStore(store.database_path))

    assert reopened.record(candidate) == saved
    with pytest.raises(EvidenceStoreError, match="different content"):
        reopened.record(candidate.model_copy(update={"source_commit": "b" * 40}))

    assert reopened.list(
        requirement.id, None, candidate.source_commit, 20, 0
    ).evidence == [saved]
    assert reopened.list(requirement.id, None, "b" * 40, 20, 0).total == 0
    assert store.get_summary() == before


def test_evidence_defaults_to_current_revision_and_preserves_history(store):
    original = add_requirement(store)
    evidence = EvidenceStore(store)
    recorded = evidence.record(evidence_for(original))
    updated = original.model_copy(
        update={"revision": 2, "statement": "Revised behavior."}
    )
    KnowledgeStore(store).append_revision(updated, expected_revision=1)

    latest = evidence.list(original.id, None, None, 20, 0)
    historical = evidence.list(original.id, 1, None, 20, 0)

    assert latest.record_revision == 2 and latest.evidence == []
    assert historical.record_revision == 1 and historical.current_record_revision == 2
    assert historical.evidence == [recorded]
    with pytest.raises(EvidenceStoreError, match="does not exist"):
        evidence.record(
            evidence_for(original).model_copy(update={"record_revision": 7})
        )


@pytest.mark.anyio
async def test_evidence_tools_require_confirmation_and_filter_source_commit(store):
    requirement = add_requirement(store)
    payload = evidence_for(requirement).model_dump(mode="json")
    async with Client(build_server(store)) as client:
        before = await client.call_tool(
            "record_implementation_evidence", {"evidence": payload}
        )
        assert before.is_error
        written = await client.call_tool(
            "record_implementation_evidence", {"evidence": payload, "confirmed": True}
        )
        assert not written.is_error, written.content
        page = await client.call_tool(
            "list_implementation_evidence",
            {
                "record_id": str(requirement.id),
                "source_commit": payload["source_commit"],
            },
        )
        assert not page.is_error, page.content

    assert page.structured_content["evidence"] == [written.structured_content]
    assert page.structured_content["total"] == 1
    assert store.get_summary().graph_revision == 1


@pytest.mark.anyio
async def test_v5_keeps_existing_tools_working_until_evidence_migration(store):
    requirement = add_requirement(store)
    with store.connect() as connection:
        connection.execute("DROP TABLE implementation_evidence")
        connection.execute("DROP TABLE implementation_contracts")
        connection.execute("DROP TABLE request_receipts")
        connection.execute("UPDATE metadata SET value = 5 WHERE key = 'schema_version'")

    async with Client(build_server(store)) as client:
        existing = await client.call_tool("list_records")
        evidence = await client.call_tool(
            "list_implementation_evidence", {"record_id": str(requirement.id)}
        )
    assert not existing.is_error
    assert existing.structured_content["total"] == 1
    assert evidence.is_error
    assert "SCHEMA_UPGRADE_REQUIRED" in evidence.content[0].text
    assert "migrate" in evidence.content[0].text

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION
    assert store.get_summary().graph_revision == 1
    assert EvidenceStore(store).list(requirement.id, None, None, 20, 0).total == 0
