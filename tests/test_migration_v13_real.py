"""Migrate a genuine schema-12 database produced by the historical v12 code.

The v12 to v13 upgrade backfills revision-1 authorisation attribution from the
stored contract payload. This module extracts the real schema-12 source from
Git and builds a disposable database with that code, so the backfill is
exercised against the payloads the previous release actually wrote, including
a draft revision 2 that must keep NULL attribution.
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

from ody_mcp.domain.implementation import ImplementationContract
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION, get_schema_version
from ody_mcp.store import ProjectStore

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
V12_COMMIT = "68a5c71"


BUILDER_SOURCE = '''
"""Build a disposable schema-12 database with an authorized contract and a draft."""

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
from ody_mcp.domain.implementation import ImplementationContract
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import CreateRecord
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION, get_schema_version
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.store import ProjectStore

repository = WORKSPACE / "repository"
repository.mkdir()
database = WORKSPACE / "engineering.sqlite3"
store = ProjectStore(database)
store.initialize(repository, "Schema Twelve Fixture")

assert CURRENT_SCHEMA_VERSION == 12

record = Requirement(
    id=uuid4(),
    revision=1,
    title="Revision authorisation",
    requirement_kind=RequirementKind.FUNCTIONAL,
    statement="An owner authorises one contract revision.",
)

draft = draft_proposal(
    store,
    title="Authorise a contract revision",
    summary="Stage a draft revision for owner authorisation.",
    rationale="A revised scope needs the same owner authority as revision 1.",
    expected_graph_revision=store.get_summary().graph_revision,
    operations=(CreateRecord(record=record),),
)

approval = approve_proposal(
    store,
    draft.proposal_id,
    draft.revision,
    approver="Fixture Owner",
    expected_digest=proposal_digest(draft),
).approval

scope = preview_implementation_scope(store, draft.proposal_id, draft.revision)
contract = authorize_implementation(store, scope, "Fixture Owner")

revised = revise_implementation_contract(
    store,
    contract.id,
    expected_revision=1,
    rationale="Widen scope to the correction module.",
    baseline_commit="a" * 40,
    allowed_paths=("src/revisions.py",),
)
assert revised.revision == 2
assert revised.state == "draft"

with sqlite3.connect(database) as connection:
    connection.row_factory = sqlite3.Row
    assert get_schema_version(connection) == 12

    rows = connection.execute(
        """
        SELECT revision, payload, digest, state, created_at
        FROM implementation_contract_revisions
        WHERE contract_id = ?
        ORDER BY revision
        """,
        (str(contract.id),),
    ).fetchall()
    graph_revision = connection.execute(
        "SELECT value FROM metadata WHERE key = 'graph_revision'"
    ).fetchone()[0]

assert len(rows) == 2
assert rows[0]["revision"] == 1
assert rows[1]["revision"] == 2

revision_one_payload = ImplementationContract.model_validate_json(rows[0]["payload"])

manifest = {
    "schema_version": 12,
    "graph_revision": graph_revision,
    "contract_id": str(contract.id),
    "revision_one": {
        "payload": rows[0]["payload"],
        "digest": rows[0]["digest"],
        "state": rows[0]["state"],
        "created_at": rows[0]["created_at"],
        "authorized_by": revision_one_payload.authorized_by,
        "authorized_at": revision_one_payload.authorized_at.isoformat(),
        "authorized_graph_revision": revision_one_payload.authorized_graph_revision,
    },
    "revision_two": {
        "payload": rows[1]["payload"],
        "digest": rows[1]["digest"],
        "state": rows[1]["state"],
        "created_at": rows[1]["created_at"],
    },
}
print(json.dumps(manifest, sort_keys=True))
'''


def _extract_v12_source(destination: Path) -> Path:
    """Extract the real schema-12 source from Git without touching the worktree."""

    def skip(reason: str):
        pytest.skip(f"Schema-12 fixture unavailable: {reason} (commit {V12_COMMIT})")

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

    extracted = destination / "v12-source"
    extracted.mkdir()

    with tarfile.open(archive_path) as archive:
        archive.extractall(extracted, filter="data")

    return extracted


def _build_fixture(extracted: Path, workspace: Path) -> dict:
    migrations = (extracted / "src" / "ody_mcp" / "migrations.py").read_text(encoding="utf-8")

    assert "CURRENT_SCHEMA_VERSION = 12" in migrations
    assert "def migrate_v12_to_v13" not in migrations

    builder = workspace / "build_v12_fixture.py"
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
        f"The schema-12 fixture builder failed.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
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


def test_genuine_v12_database_backfills_revision_one_attribution(tmp_path):
    extracted = _extract_v12_source(tmp_path)
    workspace = tmp_path / "fixture"
    workspace.mkdir()

    manifest = _build_fixture(extracted, workspace)
    database = workspace / "engineering.sqlite3"

    assert manifest["schema_version"] == 12

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 12
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }

    assert columns.isdisjoint({"authorized_by", "authorized_at", "authorized_graph_revision"})

    store = ProjectStore(database)

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    after = _snapshot(database, manifest["contract_id"])

    assert get_schema_version(sqlite3.connect(database)) == 22
    assert len(after["rows"]) == 2

    first, second = after["rows"]

    assert first["revision"] == 1
    assert first["state"] == "authorized"
    for key in ("payload", "digest", "state", "created_at"):
        assert first[key] == manifest["revision_one"][key], key
    assert first["authorized_by"] == manifest["revision_one"]["authorized_by"]
    assert datetime.fromisoformat(first["authorized_at"]) == datetime.fromisoformat(
        manifest["revision_one"]["authorized_at"]
    )
    assert (
        first["authorized_graph_revision"] == manifest["revision_one"]["authorized_graph_revision"]
    )

    payload = ImplementationContract.model_validate_json(first["payload"])
    assert first["authorized_by"] == payload.authorized_by
    assert first["authorized_graph_revision"] == payload.authorized_graph_revision

    assert second["revision"] == 2
    assert second["state"] == "draft"
    for key in ("payload", "digest", "state", "created_at"):
        assert second[key] == manifest["revision_two"][key], key
    assert second["authorized_by"] is None
    assert second["authorized_at"] is None
    assert second["authorized_graph_revision"] is None

    assert after["graph_revision"] == manifest["graph_revision"]

    # A second migration is a no-op.
    assert store.migrate_schema() == 22
    assert _snapshot(database, manifest["contract_id"]) == after
