import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain.evidence import ImplementationEvidence
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import CreateRecord, ProposalRevision, ReviseRecord
from ody_mcp.evidence_store import EvidenceStore, EvidenceStoreError
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    migrate_v7_to_v8,
)
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.request_receipt_store import RequestConflictError
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore

GOVERNED_TABLES = (
    "project",
    "engineering_records",
    "engineering_record_revisions",
    "engineering_relationships",
    "change_proposals",
    "change_proposal_revisions",
    "proposal_approvals",
    "implementation_evidence",
    "implementation_contracts",
)

COMMIT = "a" * 40


def draft_arguments(title="Receipt draft"):
    return {
        "title": title,
        "summary": "Record request receipts.",
        "rationale": "Make retries safe and idempotent.",
        "expected_graph_revision": 0,
        "operations": [
            {
                "operation": "create_record",
                "record": {
                    "id": str(uuid4()),
                    "revision": 1,
                    "title": "Receipt requirement",
                    "kind": "requirement",
                    "requirement_kind": "functional",
                    "statement": "System must record request receipts.",
                },
            }
        ],
    }


def create_record_operation(record_id, title):
    return {
        "operation": "create_record",
        "record": {
            "id": str(record_id),
            "revision": 1,
            "title": title,
            "kind": "requirement",
            "requirement_kind": "functional",
            "statement": "System must record request receipts.",
        },
    }


def revise_arguments(proposal_id, arguments):
    return {
        "proposal_id": proposal_id,
        "expected_proposal_revision": 1,
        "expected_graph_revision": 0,
        "title": arguments["title"],
        "summary": "Clarified receipt summary.",
        "rationale": arguments["rationale"],
        "operations": arguments["operations"],
    }


def table_counts(store):
    with store.connect() as connection:

        def count(table):
            return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

        return (
            count("change_proposals"),
            count("change_proposal_revisions"),
            count("request_receipts"),
        )


def requirement():
    return Requirement(
        id=uuid4(),
        revision=1,
        title="Receipt requirement",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="System must record request receipts.",
    )


def evidence_for(record, *, contract_id=None, commit=COMMIT):
    return ImplementationEvidence(
        id=uuid4(),
        record_id=record.id,
        record_revision=record.revision,
        source_commit=commit,
        implementation_paths=("src/receipts.py",),
        contract_id=contract_id,
    )


def governed_snapshot(database):
    with sqlite3.connect(database) as connection:
        snapshot = {
            table: [
                tuple(row)
                for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in GOVERNED_TABLES
        }
        snapshot["graph_revision"] = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]
        return snapshot


def seed_governed_state(store, graph):
    requirement_record, _, behavior, _ = graph
    operations = tuple(
        ReviseRecord(
            expected_revision=record.revision,
            record=record.model_copy(update={"revision": 2}),
        )
        for record in (requirement_record, behavior)
    )
    revision = draft_proposal(
        store,
        title="Improve receipt handling",
        summary="Refine the scoped requirement and behavior.",
        rationale="Keep retries reviewable.",
        expected_graph_revision=store.get_summary().graph_revision,
        operations=operations,
    )
    approve_proposal(
        store,
        revision.proposal_id,
        revision.revision,
        approver="Owner",
        expected_digest=proposal_digest(revision),
    )
    scope = preview_implementation_scope(store, revision.proposal_id, revision.revision)
    contract = authorize_implementation(store, scope, "Owner")
    EvidenceStore(store).record(evidence_for(scope.records[0], contract_id=contract.id))
    return revision


@pytest.mark.anyio
async def test_draft_replay_returns_identical_result(project_store):
    arguments = draft_arguments()
    request_id = str(uuid4())

    async with Client(build_server(project_store)) as client:
        first = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )
        second = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )

    assert not first.is_error, first.content
    assert not second.is_error, second.content
    assert first.structured_content == second.structured_content
    assert first.structured_content["revision"] == 1
    assert table_counts(project_store) == (1, 1, 1)


@pytest.mark.anyio
async def test_reused_request_id_with_changed_title_conflicts(project_store):
    arguments = draft_arguments()
    request_id = str(uuid4())

    async with Client(build_server(project_store)) as client:
        first = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )
        assert not first.is_error, first.content
        before = table_counts(project_store)

        conflict = await client.call_tool(
            "draft_change",
            {**arguments, "title": "Different title", "request_id": request_id},
        )

    assert conflict.is_error
    assert "REQUEST_CONFLICT" in conflict.content[0].text
    assert table_counts(project_store) == before


@pytest.mark.anyio
async def test_reused_request_id_across_operations_conflicts(project_store):
    arguments = draft_arguments()
    request_id = str(uuid4())

    async with Client(build_server(project_store)) as client:
        drafted = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )
        assert not drafted.is_error, drafted.content
        proposal_id = drafted.structured_content["proposal_id"]
        before = table_counts(project_store)

        conflict = await client.call_tool(
            "revise_proposal",
            {**revise_arguments(proposal_id, arguments), "request_id": request_id},
        )

    assert conflict.is_error
    assert "REQUEST_CONFLICT" in conflict.content[0].text
    assert table_counts(project_store) == before


@pytest.mark.anyio
async def test_distinct_request_ids_allow_identical_payloads(project_store):
    arguments = draft_arguments()

    async with Client(build_server(project_store)) as client:
        first = await client.call_tool(
            "draft_change", {**arguments, "request_id": str(uuid4())}
        )
        second = await client.call_tool(
            "draft_change", {**arguments, "request_id": str(uuid4())}
        )

    assert not first.is_error, first.content
    assert not second.is_error, second.content
    assert (
        first.structured_content["proposal_id"]
        != second.structured_content["proposal_id"]
    )
    assert table_counts(project_store) == (2, 2, 2)


@pytest.mark.anyio
async def test_replay_survives_reopening_the_store(project_store):
    arguments = draft_arguments()
    request_id = str(uuid4())

    async with Client(build_server(project_store)) as client:
        first = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )

    reopened = ProjectStore(project_store.database_path)

    async with Client(build_server(reopened)) as client:
        replay = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )

    assert not first.is_error, first.content
    assert not replay.is_error, replay.content
    assert replay.structured_content == first.structured_content
    assert table_counts(project_store) == (1, 1, 1)


@pytest.mark.anyio
async def test_revision_replay_returns_original_append(project_store):
    arguments = draft_arguments()
    request_id = str(uuid4())

    async with Client(build_server(project_store)) as client:
        drafted = await client.call_tool("draft_change", arguments)
        assert not drafted.is_error, drafted.content
        proposal_id = drafted.structured_content["proposal_id"]

        revise_request = {
            **revise_arguments(proposal_id, arguments),
            "request_id": request_id,
        }
        first = await client.call_tool("revise_proposal", revise_request)
        second = await client.call_tool("revise_proposal", revise_request)

        history = await client.call_tool(
            "get_proposal_history", {"proposal_id": proposal_id}
        )

    assert not first.is_error, first.content
    assert not second.is_error, second.content
    assert first.structured_content == second.structured_content
    assert first.structured_content["revision"] == 2
    assert [entry["revision"] for entry in history.structured_content["result"]] == [
        1,
        2,
    ]
    assert table_counts(project_store) == (1, 2, 1)


def test_evidence_replay_uses_evidence_identity(project_store, graph):
    candidate = evidence_for(graph[0])
    writer = EvidenceStore(project_store)
    saved = writer.record(candidate)
    reopened = EvidenceStore(ProjectStore(project_store.database_path))

    assert reopened.record(candidate) == saved
    with pytest.raises(RequestConflictError):
        reopened.record(candidate.model_copy(update={"source_commit": "b" * 40}))
    with pytest.raises(EvidenceStoreError):
        reopened.record(candidate.model_copy(update={"source_commit": "c" * 40}))


@pytest.mark.anyio
async def test_evidence_conflict_is_reported_as_request_conflict(project_store, graph):
    candidate = evidence_for(graph[0])
    EvidenceStore(project_store).record(candidate)
    conflicting = candidate.model_copy(update={"source_commit": "b" * 40}).model_dump(
        mode="json"
    )

    async with Client(build_server(project_store)) as client:
        result = await client.call_tool(
            "record_implementation_evidence",
            {"evidence": conflicting, "confirmed": True},
        )

    assert result.is_error
    assert "REQUEST_CONFLICT" in result.content[0].text


@pytest.mark.anyio
async def test_v7_database_requires_upgrade_for_request_ids(project_store):
    with project_store.connect() as connection:
        connection.execute("DROP TABLE request_receipts")
        connection.execute("UPDATE metadata SET value = 7 WHERE key = 'schema_version'")

    summary = project_store.get_summary()
    assert summary.schema_version == 7
    assert summary.capabilities["request_receipts"] is False

    arguments = draft_arguments()
    async with Client(build_server(project_store)) as client:
        without_request_id = await client.call_tool("draft_change", arguments)
        with_request_id = await client.call_tool(
            "draft_change", {**arguments, "request_id": str(uuid4())}
        )

    assert not without_request_id.is_error, without_request_id.content
    assert with_request_id.is_error
    assert "SCHEMA_UPGRADE_REQUIRED" in with_request_id.content[0].text


def test_v7_to_v8_preserves_governed_state_and_digests(project_store, graph):
    seed_governed_state(project_store, graph)
    database = project_store.database_path

    with project_store.connect() as connection:
        connection.execute("DROP TABLE request_receipts")
        connection.execute("UPDATE metadata SET value = 7 WHERE key = 'schema_version'")

    before = governed_snapshot(database)
    with sqlite3.connect(database) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM proposal_approvals").fetchone()[0]
            == 1
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM implementation_contracts"
            ).fetchone()[0]
            == 1
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM implementation_evidence"
            ).fetchone()[0]
            == 1
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM change_proposal_revisions"
            ).fetchone()[0]
            == 1
        )

    assert project_store.migrate_schema() == CURRENT_SCHEMA_VERSION

    after = governed_snapshot(database)
    for table in GOVERNED_TABLES:
        assert after[table] == before[table]
    assert after["graph_revision"] == before["graph_revision"]

    with sqlite3.connect(database) as connection:
        assert (
            connection.execute(
                "SELECT value FROM metadata WHERE key = 'schema_version'"
            ).fetchone()[0]
            == CURRENT_SCHEMA_VERSION
        )
        assert (
            connection.execute("SELECT COUNT(*) FROM request_receipts").fetchone()[0]
            == 0
        )
        rows = connection.execute(
            "SELECT payload, digest FROM change_proposal_revisions"
        ).fetchall()

    assert rows
    for payload, digest in rows:
        assert hashlib.sha256(payload.encode("utf-8")).hexdigest() == digest
        assert proposal_digest(ProposalRevision.model_validate_json(payload)) == digest


@pytest.mark.parametrize("version", [5, 6])
def test_lower_version_migration_to_v8(project_store, version):
    KnowledgeStore(project_store).append_revision(requirement(), expected_revision=0)
    database = project_store.database_path

    with project_store.connect() as connection:
        if version == 5:
            connection.execute("DROP TABLE implementation_evidence")
        else:
            connection.execute("DROP INDEX idx_implementation_evidence_contract")
            connection.execute(
                "ALTER TABLE implementation_evidence DROP COLUMN contract_id"
            )
        connection.execute("DROP TABLE implementation_contracts")
        connection.execute("DROP TABLE request_receipts")
        connection.execute(
            "UPDATE metadata SET value = ? WHERE key = 'schema_version'",
            (version,),
        )

    assert project_store.migrate_schema() == CURRENT_SCHEMA_VERSION

    summary = project_store.get_summary()
    assert summary.schema_version == CURRENT_SCHEMA_VERSION
    assert summary.graph_revision == 1

    with sqlite3.connect(database) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert {
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "change_proposals",
        "change_proposal_revisions",
        "proposal_approvals",
        "implementation_evidence",
        "implementation_contracts",
        "request_receipts",
    } <= tables


def test_receipt_failure_rolls_back_proposal_and_revision(project_store, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("receipt write failed")

    monkeypatch.setattr(
        "ody_mcp.application.proposal_drafting.insert_receipt",
        fail,
    )

    with pytest.raises(RuntimeError, match="receipt write failed"):
        draft_proposal(
            project_store,
            title="Failing receipt",
            summary="Receipt failure rolls back.",
            rationale="Prove atomicity.",
            expected_graph_revision=0,
            operations=(CreateRecord(record=requirement()),),
            request_id=uuid4(),
        )

    assert table_counts(project_store) == (0, 0, 0)


def test_concurrent_identical_requests_write_once(project_store):
    request_id = uuid4()
    operation = CreateRecord(record=requirement())

    def attempt(_):
        return draft_proposal(
            project_store,
            title="Concurrent receipt",
            summary="Concurrent identical requests.",
            rationale="Prove single-write replays.",
            expected_graph_revision=0,
            operations=(operation,),
            request_id=request_id,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(attempt, range(2)))

    assert outcomes[0].proposal_id == outcomes[1].proposal_id
    assert outcomes[0].revision == outcomes[1].revision
    assert outcomes[0].created_at == outcomes[1].created_at
    assert table_counts(project_store) == (1, 1, 1)


@pytest.mark.anyio
async def test_reused_request_id_with_changed_operations_conflicts(project_store):
    arguments = draft_arguments()
    changed_arguments = draft_arguments()
    request_id = str(uuid4())

    async with Client(build_server(project_store)) as client:
        first = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )
        assert not first.is_error, first.content
        before = table_counts(project_store)
        assert before == (1, 1, 1)

        conflict = await client.call_tool(
            "draft_change", {**changed_arguments, "request_id": request_id}
        )

    assert conflict.is_error
    assert "REQUEST_CONFLICT" in conflict.content[0].text
    assert table_counts(project_store) == before == (1, 1, 1)


@pytest.mark.anyio
async def test_operation_order_is_part_of_the_request_identity(project_store):
    first_operation = create_record_operation(uuid4(), "First operation")
    second_operation = create_record_operation(uuid4(), "Second operation")
    arguments = {
        **draft_arguments(),
        "operations": [first_operation, second_operation],
    }
    reordered = {
        **arguments,
        "operations": [second_operation, first_operation],
    }
    request_id = str(uuid4())

    async with Client(build_server(project_store)) as client:
        first = await client.call_tool(
            "draft_change", {**arguments, "request_id": request_id}
        )
        assert not first.is_error, first.content
        before = table_counts(project_store)
        assert before == (1, 1, 1)

        conflict = await client.call_tool(
            "draft_change", {**reordered, "request_id": request_id}
        )

    assert conflict.is_error
    assert "REQUEST_CONFLICT" in conflict.content[0].text
    assert table_counts(project_store) == before == (1, 1, 1)


def test_failed_v8_migration_rolls_back_ddl_and_version(project_store, monkeypatch):
    KnowledgeStore(project_store).append_revision(requirement(), expected_revision=0)
    database = project_store.database_path

    with project_store.connect() as connection:
        connection.execute("DROP TABLE request_receipts")
        connection.execute("UPDATE metadata SET value = 7 WHERE key = 'schema_version'")

    with sqlite3.connect(database) as connection:
        graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]
    assert graph_revision == 1

    def failing_migration(connection):
        migrate_v7_to_v8(connection)
        raise RuntimeError("migration failed")

    monkeypatch.setitem(MIGRATIONS, 7, failing_migration)

    with pytest.raises(RuntimeError, match="migration failed"):
        project_store.migrate_schema()

    with sqlite3.connect(database) as connection:
        schema_version = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()[0]
        current_graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert schema_version == 7
    assert current_graph_revision == 1
    assert "request_receipts" not in tables
