"""Migrate a genuine schema-11 database produced by the historical v11 code.

The v11 to v12 upgrade is the first migration that backfills new rows from
existing data. This module extracts the real schema-11 source from Git and
builds a disposable database with that code, so the contract revision
backfill is exercised against the payloads the real release wrote.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from datetime import datetime
from pathlib import Path

import pytest

from ody_mcp.contract_digest import contract_payload_digest
from ody_mcp.domain.implementation import ImplementationContract
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION, get_schema_version
from ody_mcp.store import ProjectStore

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
V12_COMMIT = "22f64f6"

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
    "request_receipts",
)

DETERMINISTIC_ORDER = {
    "project": "singleton",
    "engineering_records": "id",
    "engineering_record_revisions": "record_id, revision",
    "engineering_relationships": "id",
    "change_proposals": "id",
    "change_proposal_revisions": "proposal_id, revision",
    "proposal_approvals": "id",
    "implementation_evidence": "id",
    "implementation_contracts": "id",
    "request_receipts": "request_id",
}


BUILDER_SOURCE = '''
"""Build a disposable schema-11 database with representative governed state."""

import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import ody_mcp

SRC_ROOT = Path(sys.argv[1]).resolve()
WORKSPACE = Path(sys.argv[2]).resolve()

imported_from = Path(ody_mcp.__file__).resolve()
assert imported_from.is_relative_to(SRC_ROOT), (
    f"Imported ody_mcp from {imported_from}, expected inside {SRC_ROOT}"
)

from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain.evidence import ImplementationEvidence
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import CreateRecord
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION, get_schema_version
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.request_receipt_store import RequestReceipt, insert_receipt
from ody_mcp.store import ProjectStore


def requirement(title, statement):
    return Requirement(
        id=uuid4(),
        revision=1,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=statement,
    )


repository = WORKSPACE / "repository"
repository.mkdir()
database = WORKSPACE / "engineering.sqlite3"
store = ProjectStore(database)
store.initialize(repository, "Schema Eleven Fixture")

assert CURRENT_SCHEMA_VERSION == 11

knowledge = KnowledgeStore(store)

base_requirement = requirement(
    "Durable receipts",
    "Governed writes must be replayable after a lost response.",
)
knowledge.append_revision(base_requirement, expected_revision=0)
revised_requirement = base_requirement.model_copy(
    update={
        "revision": 2,
        "statement": (
            "Governed writes must be replayable after a lost response, "
            "exactly once."
        ),
    }
)
knowledge.append_revision(revised_requirement, expected_revision=1)

applied_record = requirement(
    "Evidence links to a contract",
    "Recorded evidence must reference the contract it verifies.",
)
applied_draft = draft_proposal(
    store,
    title="Link evidence to contracts",
    summary="Record evidence against an implementation contract.",
    rationale="Verification must be traceable to the authorized scope.",
    expected_graph_revision=store.get_summary().graph_revision,
    operations=(CreateRecord(record=applied_record),),
)

approval = approve_proposal(
    store,
    applied_draft.proposal_id,
    applied_draft.revision,
    approver="Fixture Owner",
    expected_digest=proposal_digest(applied_draft),
).approval

scope = preview_implementation_scope(
    store,
    applied_draft.proposal_id,
    applied_draft.revision,
)
assert [record.id for record in scope.records] == [applied_record.id]

contract = authorize_implementation(store, scope, "Fixture Owner")

evidence = EvidenceStore(store).record(
    ImplementationEvidence(
        id=uuid4(),
        record_id=applied_record.id,
        record_revision=applied_record.revision,
        source_commit="c" * 40,
        implementation_paths=("src/receipt_store.py",),
        contract_id=contract.id,
    )
)

receipt = RequestReceipt(
    request_id=uuid4(),
    operation="draft_change",
    request_digest="b" * 64,
    result_payload=json.dumps(
        {"proposal_id": str(applied_draft.proposal_id), "revision": 1}
    ),
    created_at=datetime.now(UTC),
)

with store.connect(require_schema=True) as connection:
    connection.execute("BEGIN IMMEDIATE")
    insert_receipt(connection, receipt)

with sqlite3.connect(database) as connection:
    assert get_schema_version(connection) == 11

    counts = {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "engineering_records",
            "engineering_record_revisions",
            "change_proposals",
            "change_proposal_revisions",
            "proposal_approvals",
            "implementation_evidence",
            "implementation_contracts",
            "request_receipts",
        )
    }
    graph_revision = connection.execute(
        "SELECT value FROM metadata WHERE key = 'graph_revision'"
    ).fetchone()[0]

manifest = {
    "schema_version": 11,
    "graph_revision": graph_revision,
    "counts": counts,
    "applied_proposal_id": str(applied_draft.proposal_id),
    "applied_record_id": str(applied_record.id),
    "approval_id": str(approval.id),
    "contract_id": str(contract.id),
    "evidence_id": str(evidence.id),
    "receipt_id": str(receipt.request_id),
}
print(json.dumps(manifest, sort_keys=True))
'''


def _extract_v11_source(destination: Path) -> Path:
    """Extract the real schema-11 source from Git without touching the worktree."""

    def skip(reason: str):
        pytest.skip(f"Schema-11 fixture unavailable: {reason} (commit {V12_COMMIT})")

    try:
        available = subprocess.run(
            [
                "git",
                "-C",
                str(REPOSITORY_ROOT),
                "cat-file",
                "-e",
                f"{V12_COMMIT}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        skip("git is not installed")

    if available.returncode != 0:
        skip("the commit is not present in this checkout")

    archive_path = destination / f"{V12_COMMIT}.tar"
    archived = subprocess.run(
        [
            "git",
            "-C",
            str(REPOSITORY_ROOT),
            "archive",
            "--format=tar",
            "--output",
            str(archive_path),
            V12_COMMIT,
            "--",
            ".",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if archived.returncode != 0:
        skip(f"git archive failed: {archived.stderr.strip()}")

    extracted = destination / "v11-source"
    extracted.mkdir()

    with tarfile.open(archive_path) as archive:
        archive.extractall(extracted, filter="data")

    return extracted


def _build_fixture(extracted: Path, workspace: Path) -> dict:
    migrations = (extracted / "src" / "ody_mcp" / "migrations.py").read_text(encoding="utf-8")

    assert "CURRENT_SCHEMA_VERSION = 11" in migrations
    assert "def migrate_v11_to_v12" not in migrations

    builder = workspace / "build_v11_fixture.py"
    builder.write_text(BUILDER_SOURCE, encoding="utf-8")

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(extracted / "src")

    result = subprocess.run(
        [sys.executable, str(builder), str(extracted / "src"), str(workspace)],
        cwd=workspace,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )

    assert result.returncode == 0, (
        f"The schema-11 fixture builder failed.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )

    return json.loads(result.stdout)


def _snapshot(database: Path) -> dict:
    snapshot = {}

    with sqlite3.connect(database) as connection:
        for table in GOVERNED_TABLES:
            columns = tuple(tuple(row) for row in connection.execute(f"PRAGMA table_info({table})"))
            rows = tuple(
                tuple(row)
                for row in connection.execute(
                    f"SELECT * FROM {table} ORDER BY {DETERMINISTIC_ORDER[table]}"
                )
            )
            snapshot[table] = {"columns": columns, "rows": rows}

        snapshot["graph_revision"] = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]

    return snapshot


def test_genuine_v11_database_backfills_contract_revisions(tmp_path):
    extracted = _extract_v11_source(tmp_path)
    workspace = tmp_path / "fixture"
    workspace.mkdir()

    manifest = _build_fixture(extracted, workspace)
    database = workspace / "engineering.sqlite3"

    assert manifest["schema_version"] == 11

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 11
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

    assert "implementation_contract_revisions" not in tables
    assert manifest["counts"]["proposal_approvals"] == 1
    assert manifest["counts"]["implementation_contracts"] == 1
    assert manifest["counts"]["implementation_evidence"] == 1
    assert manifest["counts"]["request_receipts"] == 1

    before = _snapshot(database)

    store = ProjectStore(database)

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 18

    after = _snapshot(database)

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row

        assert get_schema_version(connection) == 18

        contract_columns = {
            row[1]: row for row in connection.execute("PRAGMA table_info(implementation_contracts)")
        }

        assert contract_columns["current_revision"][2] == "INTEGER"
        assert contract_columns["current_revision"][3] == 1
        assert contract_columns["current_revision"][4] == "1"

        contract = connection.execute(
            """
            SELECT id, payload, current_revision
            FROM implementation_contracts
            WHERE id = ?
            """,
            (manifest["contract_id"],),
        ).fetchone()

        assert contract["current_revision"] == 1
        original_payload = contract["payload"]

        revisions = connection.execute(
            """
            SELECT revision, payload, digest, state, rationale, created_at
            FROM implementation_contract_revisions
            WHERE contract_id = ?
            ORDER BY revision
            """,
            (manifest["contract_id"],),
        ).fetchall()

    assert len(revisions) == 1
    revision = revisions[0]
    assert revision["revision"] == 1
    assert revision["state"] == "authorized"
    assert revision["rationale"] is None
    assert revision["payload"] == original_payload
    assert revision["digest"] == contract_payload_digest(original_payload)
    assert (
        datetime.fromisoformat(revision["created_at"])
        == ImplementationContract.model_validate_json(original_payload).authorized_at
    )

    appended_columns = {
        "implementation_contracts": ("current_revision",),
    }
    appended_values = {
        "implementation_contracts": (1,),
    }

    for table in GOVERNED_TABLES:
        if table in appended_columns:
            names = appended_columns[table]
            before_columns = before[table]["columns"]
            after_columns = after[table]["columns"]

            assert after_columns[: len(before_columns)] == before_columns
            assert len(after_columns) == len(before_columns) + len(names)
            assert tuple(column[1] for column in after_columns[-len(names) :]) == names

            before_rows = before[table]["rows"]
            after_rows = after[table]["rows"]

            assert len(after_rows) == len(before_rows)

            for old_row, new_row in zip(before_rows, after_rows, strict=True):
                assert new_row[: len(old_row)] == old_row
                assert new_row[-len(names) :] == appended_values[table]
        else:
            assert after[table]["columns"] == before[table]["columns"], table
            assert after[table]["rows"] == before[table]["rows"], table

    assert after["graph_revision"] == before["graph_revision"]

    # Every pre-existing contract keeps its exact payload bytes.
    with sqlite3.connect(database) as connection:
        assert (
            connection.execute(
                """
                SELECT COUNT(*)
                FROM implementation_contract_revisions AS revision
                JOIN implementation_contracts AS contract ON contract.id = revision.contract_id
                WHERE revision.revision = 1
                  AND revision.payload = contract.payload
                  AND revision.state = 'authorized'
                """
            ).fetchone()[0]
            == manifest["counts"]["implementation_contracts"]
        )

    # A second migration is a no-op.
    assert store.migrate_schema() == 18
    assert _snapshot(database) == after
