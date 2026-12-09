"""Migrate a genuine schema-17 database produced by the previous release.

The v17 to v18 upgrade rebuilds ``implementation_checkpoints`` to widen the
status CHECK and add the plan and owner-approval columns. Every pre-existing
row keeps its exact old values and gets the same honest placeholder plan: no
plan was captured before schema 18. Events, the graph revision and both
foreign keys are untouched.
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
V17_COMMIT = "ce850a1"

LEGACY_PLAN = (
    '{"approach":"No structured plan was captured: this checkpoint predates the '
    'schema-18 plan requirement.","checks":[],"decisions_needed":[],"exclusions":[],'
    '"files":[],"functions":[],"new_concepts":[],"responsibilities":[],"risks":[]}'
)

OLD_CHECKPOINT_COLUMNS = (
    "id",
    "contract_id",
    "contract_revision",
    "title",
    "objective",
    "status",
    "candidate_id",
    "created_at",
    "created_by",
    "updated_at",
)

EVENT_COLUMNS = (
    "id",
    "checkpoint_id",
    "sequence",
    "kind",
    "body",
    "created_at",
    "created_by",
)


BUILDER_SOURCE = '''
"""Build a disposable schema-17 database with two checkpoints and their events."""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import ody_mcp

SRC_ROOT = Path(sys.argv[1]).resolve()
WORKSPACE = Path(sys.argv[2]).resolve()

imported_from = Path(ody_mcp.__file__).resolve()
assert imported_from.is_relative_to(SRC_ROOT), (
    f"Imported ody_mcp from {imported_from}, expected inside {SRC_ROOT}"
)

from ody_mcp.application.implementation_checkpoints import (
    complete_implementation_checkpoint,
    record_implementation_checkpoint_update,
    start_implementation_checkpoint,
)
from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    Requirement,
    RequirementKind,
)
from ody_mcp.domain.proposals import CreateRecord
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.store import ProjectStore

repository = WORKSPACE / "repository"
repository.mkdir()


def git(*arguments):
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


git("init", "-q")
git("config", "user.email", "owner@example.com")
git("config", "user.name", "Fixture Owner")
(repository / "tracked.txt").write_text("original\\n", encoding="utf-8")
(repository / "src" / "api").mkdir(parents=True)
(repository / "src" / "api" / "x.py").write_text("X = 1\\n", encoding="utf-8")
git("add", ".")
git("commit", "-q", "-m", "initial")
baseline = git("rev-parse", "HEAD")

database = WORKSPACE / "engineering.sqlite3"
store = ProjectStore(database)
store.initialize(repository, "Schema Seventeen Fixture")

assert CURRENT_SCHEMA_VERSION == 17

requirement = Requirement(
    id=uuid4(),
    revision=1,
    title="Preserve corrections",
    requirement_kind=RequirementKind.FUNCTIONAL,
    statement="Owners must be able to correct discovered information.",
)
behavior = Behavior(
    id=uuid4(),
    revision=1,
    title="Correct discovered information",
    statement="Owner corrects inaccurate information.",
    acceptance_criteria=(
        AcceptanceCriterion(
            id=uuid4(),
            statement="Original provenance is preserved.",
        ),
    ),
)

draft = draft_proposal(
    store,
    title="Correct information",
    summary="Add the correction scope.",
    rationale="The unit needs an approved behaviour to execute.",
    expected_graph_revision=store.get_summary().graph_revision,
    operations=(CreateRecord(record=requirement), CreateRecord(record=behavior)),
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
    baseline_commit=baseline,
    allowed_paths=("src/api/",),
)
contract = authorize_implementation(store, scope, "Fixture Owner")

first = start_implementation_checkpoint(
    store, contract.id, 1, "First unit", "Keep working.", "Implementer"
)
record_implementation_checkpoint_update(
    store, first.id, "progress", "Started the first unit.", "Implementer"
)
record_implementation_checkpoint_update(
    store, first.id, "note", "Observed a detail.", "Implementer"
)

revised = revise_implementation_contract(
    store,
    contract.id,
    expected_revision=1,
    rationale="A second unit needs its own revision.",
    baseline_commit=baseline,
    allowed_paths=("src/api/",),
)
assert revised.revision == 2

preview = preview_contract_revision_authorization(store, contract.id, 2)
authorize_contract_revision(
    store,
    contract.id,
    2,
    "Fixture Owner",
    expected_digest=preview.digest,
)

second = start_implementation_checkpoint(
    store, contract.id, 2, "Second unit", "Finish cleanly.", "Implementer"
)
record_implementation_checkpoint_update(
    store, second.id, "progress", "Started the second unit.", "Implementer"
)
complete_implementation_checkpoint(
    store, second.id, "Implementer", "Second unit finished."
)

with sqlite3.connect(database) as connection:
    connection.row_factory = sqlite3.Row
    checkpoints = [
        dict(row)
        for row in connection.execute(
            """
            SELECT id, contract_id, contract_revision, title, objective, status,
                   candidate_id, created_at, created_by, updated_at
            FROM implementation_checkpoints
            ORDER BY id
            """
        )
    ]
    events = [
        dict(row)
        for row in connection.execute(
            """
            SELECT id, checkpoint_id, sequence, kind, body, created_at, created_by
            FROM implementation_checkpoint_events
            ORDER BY checkpoint_id, sequence
            """
        )
    ]
    graph_revision = connection.execute(
        "SELECT value FROM metadata WHERE key = 'graph_revision'"
    ).fetchone()[0]

assert [checkpoint["status"] for checkpoint in checkpoints].count("in_progress") == 1
assert [checkpoint["status"] for checkpoint in checkpoints].count("completed") == 1
assert len(events) == 4

manifest = {
    "schema_version": 17,
    "graph_revision": graph_revision,
    "contract_id": str(contract.id),
    "checkpoints": checkpoints,
    "events": events,
}
print(json.dumps(manifest, sort_keys=True))
'''


def _extract_v17_source(destination: Path) -> Path:
    """Extract the real schema-17 source from Git without touching the worktree."""

    def skip(reason: str):
        pytest.skip(f"Schema-17 fixture unavailable: {reason} (commit {V17_COMMIT})")

    try:
        available = subprocess.run(
            [
                "git",
                "-C",
                str(REPOSITORY_ROOT),
                "cat-file",
                "-e",
                f"{V17_COMMIT}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        skip("git is not installed")

    if available.returncode != 0:
        skip("the commit is not present in this checkout")

    archive_path = destination / f"{V17_COMMIT}.tar"
    archived = subprocess.run(
        [
            "git",
            "-C",
            str(REPOSITORY_ROOT),
            "archive",
            "--format=tar",
            "--output",
            str(archive_path),
            V17_COMMIT,
            "--",
            ".",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if archived.returncode != 0:
        skip(f"git archive failed: {archived.stderr.strip()}")

    extracted = destination / "v17-source"
    extracted.mkdir()

    with tarfile.open(archive_path) as archive:
        archive.extractall(extracted, filter="data")

    return extracted


def _build_fixture(extracted: Path, workspace: Path) -> dict:
    migrations = (extracted / "src" / "ody_mcp" / "migrations.py").read_text(encoding="utf-8")

    assert "CURRENT_SCHEMA_VERSION = 17" in migrations
    assert "def migrate_v17_to_v18" not in migrations

    builder = workspace / "build_v17_fixture.py"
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
        f"The schema-17 fixture builder failed.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )

    return json.loads(result.stdout)


def _snapshot(database: Path) -> dict:
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        checkpoints = [
            dict(row)
            for row in connection.execute(
                f"""
                SELECT {", ".join(OLD_CHECKPOINT_COLUMNS + ("plan", "approved_by", "approved_at"))}
                FROM implementation_checkpoints
                ORDER BY id
                """
            )
        ]
        events = [
            dict(row)
            for row in connection.execute(
                f"""
                SELECT {", ".join(EVENT_COLUMNS)}
                FROM implementation_checkpoint_events
                ORDER BY checkpoint_id, sequence
                """
            )
        ]
        graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]

    return {"checkpoints": checkpoints, "events": events, "graph_revision": graph_revision}


def test_genuine_v17_database_gets_an_honest_legacy_plan_and_keeps_every_row(tmp_path):
    extracted = _extract_v17_source(tmp_path)
    workspace = tmp_path / "fixture"
    workspace.mkdir()

    manifest = _build_fixture(extracted, workspace)
    database = workspace / "engineering.sqlite3"

    assert manifest["schema_version"] == 17

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 17
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(implementation_checkpoints)")
        }

    assert columns.isdisjoint({"plan", "approved_by", "approved_at"})

    store = ProjectStore(database)
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    after = _snapshot(database)

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 22
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(implementation_checkpoints)")
        }

    assert {"plan", "approved_by", "approved_at"}.issubset(columns)

    assert len(after["checkpoints"]) == 2
    before_by_id = {row["id"]: row for row in manifest["checkpoints"]}

    for row in after["checkpoints"]:
        before = before_by_id[row["id"]]
        for key in OLD_CHECKPOINT_COLUMNS:
            assert row[key] == before[key], (row["id"], key)
        assert row["plan"] == LEGACY_PLAN
        assert row["approved_by"] is None
        assert row["approved_at"] is None

    assert after["events"] == manifest["events"]
    assert after["graph_revision"] == manifest["graph_revision"]

    # A second migration is a no-op and every snapshot stays identical.
    assert store.migrate_schema() == 22
    assert _snapshot(database) == after
