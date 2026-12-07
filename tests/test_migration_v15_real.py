"""Migrate a genuine schema-14 database produced by the previous release.

The v14 to v15 upgrade adds the captured baseline columns and backfills only
``baseline_commit`` from a payload that recorded one. Repository identity,
dirty state and capture time stay unknown for historical rows. The payload,
digest and authorization facts are byte-for-byte preserved.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from ody_mcp.migrations import CURRENT_SCHEMA_VERSION, get_schema_version
from ody_mcp.store import ProjectStore

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
V14_COMMIT = "ba32e48"

BASELINE_ONE = "b" * 40
BASELINE_TWO = "c" * 40


BUILDER_SOURCE = '''
"""Build a disposable schema-14 database with baseline-bearing revisions."""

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
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import CreateRecord
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.store import ProjectStore

BASELINE_ONE = "b" * 40
BASELINE_TWO = "c" * 40

repository = WORKSPACE / "repository"
repository.mkdir()
database = WORKSPACE / "engineering.sqlite3"
store = ProjectStore(database)
store.initialize(repository, "Schema Fourteen Fixture")

assert CURRENT_SCHEMA_VERSION == 14

record = Requirement(
    id=uuid4(),
    revision=1,
    title="Baseline capture",
    requirement_kind=RequirementKind.FUNCTIONAL,
    statement="An owner records the repository baseline at authorization.",
)

draft = draft_proposal(
    store,
    title="Capture a baseline",
    summary="Authorize work that starts from a known commit.",
    rationale="The baseline is needed to separate pre-existing edits from later work.",
    expected_graph_revision=store.get_summary().graph_revision,
    operations=(CreateRecord(record=record),),
)

approve_proposal(
    store,
    draft.proposal_id,
    draft.revision,
    approver="Fixture Owner",
    expected_digest=proposal_digest(draft),
)

scope = preview_implementation_scope(
    store,
    draft.proposal_id,
    draft.revision,
    baseline_commit=BASELINE_ONE,
    allowed_paths=("src/baseline.py",),
)
contract = authorize_implementation(store, scope, "Fixture Owner")

revised = revise_implementation_contract(
    store,
    contract.id,
    expected_revision=1,
    rationale="Widen scope to the correction module.",
    baseline_commit=BASELINE_TWO,
    allowed_paths=("src/corrections.py",),
)
assert revised.revision == 2
assert revised.state == "draft"

# A historical revision whose payload never recorded a baseline: every new
# column must stay NULL rather than inventing repository facts.
with sqlite3.connect(database) as connection:
    connection.execute(
        """
        INSERT INTO implementation_contract_revisions (
            contract_id, revision, payload, digest, state, rationale, created_at
        )
        VALUES (?, 3, ?, ?, 'draft', ?, ?)
        """,
        (
            str(contract.id),
            json.dumps({"scope": {}}),
            "0" * 64,
            "No baseline was recorded.",
            datetime.now(UTC).isoformat(),
        ),
    )

with sqlite3.connect(database) as connection:
    connection.row_factory = sqlite3.Row
    assert CURRENT_SCHEMA_VERSION == 14
    rows = connection.execute(
        """
        SELECT contract_id, revision, payload, digest, state, created_at,
               rationale, authorized_by, authorized_at, authorized_graph_revision
        FROM implementation_contract_revisions
        WHERE contract_id = ?
        ORDER BY revision
        """,
        (str(contract.id),),
    ).fetchall()
    graph_revision = connection.execute(
        "SELECT value FROM metadata WHERE key = 'graph_revision'"
    ).fetchone()[0]

assert [row["revision"] for row in rows] == [1, 2, 3]

manifest = {
    "schema_version": 14,
    "graph_revision": graph_revision,
    "contract_id": str(contract.id),
    "rows": [dict(row) for row in rows],
}
print(json.dumps(manifest, sort_keys=True))
'''


def _extract_v14_source(destination: Path) -> Path:
    """Extract the real schema-14 source from Git without touching the worktree."""

    def skip(reason: str):
        pytest.skip(f"Schema-14 fixture unavailable: {reason} (commit {V14_COMMIT})")

    try:
        available = subprocess.run(
            [
                "git",
                "-C",
                str(REPOSITORY_ROOT),
                "cat-file",
                "-e",
                f"{V14_COMMIT}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        skip("git is not installed")

    if available.returncode != 0:
        skip("the commit is not present in this checkout")

    archive_path = destination / f"{V14_COMMIT}.tar"
    archived = subprocess.run(
        [
            "git",
            "-C",
            str(REPOSITORY_ROOT),
            "archive",
            "--format=tar",
            "--output",
            str(archive_path),
            V14_COMMIT,
            "--",
            ".",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if archived.returncode != 0:
        skip(f"git archive failed: {archived.stderr.strip()}")

    extracted = destination / "v14-source"
    extracted.mkdir()

    with tarfile.open(archive_path) as archive:
        archive.extractall(extracted, filter="data")

    return extracted


def _build_fixture(extracted: Path, workspace: Path) -> dict:
    migrations = (extracted / "src" / "ody_mcp" / "migrations.py").read_text(encoding="utf-8")

    assert "CURRENT_SCHEMA_VERSION = 14" in migrations
    assert "def migrate_v14_to_v15" not in migrations

    builder = workspace / "build_v14_fixture.py"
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
        f"The schema-14 fixture builder failed.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )

    return json.loads(result.stdout)


def _snapshot(database: Path, contract_id: str) -> dict:
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        rows = [
            dict(row)
            for row in connection.execute(
                """
                SELECT *
                FROM implementation_contract_revisions
                WHERE contract_id = ?
                ORDER BY revision
                """,
                (contract_id,),
            )
        ]
        graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]

    return {"rows": rows, "graph_revision": graph_revision}


def test_genuine_v14_database_backfills_only_the_payload_baseline(tmp_path):
    extracted = _extract_v14_source(tmp_path)
    workspace = tmp_path / "fixture"
    workspace.mkdir()

    manifest = _build_fixture(extracted, workspace)
    database = workspace / "engineering.sqlite3"

    assert manifest["schema_version"] == 14

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 14
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }

    assert columns.isdisjoint(
        {
            "repository_root",
            "baseline_commit",
            "baseline_dirty",
            "baseline_dirty_paths",
            "baseline_captured_at",
        }
    )

    store = ProjectStore(database)
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 16

    after = _snapshot(database, manifest["contract_id"])

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 16
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }

    assert {
        "repository_root",
        "baseline_commit",
        "baseline_dirty",
        "baseline_dirty_paths",
        "baseline_captured_at",
    }.issubset(columns)

    assert len(after["rows"]) == 3
    before_by_revision = {row["revision"]: row for row in manifest["rows"]}

    for row in after["rows"]:
        before = before_by_revision[row["revision"]]
        for key in (
            "contract_id",
            "revision",
            "payload",
            "digest",
            "state",
            "created_at",
            "rationale",
            "authorized_by",
            "authorized_at",
            "authorized_graph_revision",
        ):
            assert row[key] == before[key], (row["revision"], key)

    first, second, third = after["rows"]
    assert first["baseline_commit"] == BASELINE_ONE
    assert second["baseline_commit"] == BASELINE_TWO
    for row in (first, second, third):
        assert row["repository_root"] is None
        assert row["baseline_dirty"] is None
        assert row["baseline_dirty_paths"] is None
        assert row["baseline_captured_at"] is None

    assert third["baseline_commit"] is None
    assert after["graph_revision"] == manifest["graph_revision"]

    # A second migration is a no-op.
    assert store.migrate_schema() == 16
    assert _snapshot(database, manifest["contract_id"]) == after


def test_fresh_schema_fifteen_database_has_the_baseline_columns(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    store = ProjectStore(tmp_path / "fresh.sqlite3")
    store.initialize(repository, "Fresh Project")

    with sqlite3.connect(store.database_path) as connection:
        assert get_schema_version(connection) == CURRENT_SCHEMA_VERSION == 16
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }

    assert {
        "repository_root",
        "baseline_commit",
        "baseline_dirty",
        "baseline_dirty_paths",
        "baseline_captured_at",
    }.issubset(columns)
