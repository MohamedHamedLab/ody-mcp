"""Migrate a genuine schema-7 database produced by the historical v7 code.

The other migration tests simulate v5/v6/v7 by dropping tables from a v8
database. This module extracts the real schema-7 source from Git and builds a
disposable database with that code, so the v7 to v8 upgrade is exercised
against the tables, rows and digests the real release wrote.
"""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from ody_mcp.contract_digest import contract_payload_digest
from ody_mcp.domain.proposals import ProposalRevision
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.implementation_store import load_contract
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.request_receipt_store import RequestReceipt, get_receipt, insert_receipt
from ody_mcp.store import ProjectStore

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
V7_COMMIT = "b036d90"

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
}


BUILDER_SOURCE = '''
"""Build a disposable schema-7 database with representative governed state."""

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

from ody_mcp.application.proposal_drafting import draft_proposal, revise_proposal
from ody_mcp.application.proposal_workflow import (
    apply_change_operations,
    current_graph_revision,
)
from ody_mcp.domain.evidence import ImplementationEvidence
from ody_mcp.domain.implementation import ImplementationContract
from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    Decision,
    DecisionOption,
    Requirement,
    RequirementKind,
    UserStory,
)
from ody_mcp.domain.proposals import Approval, CreateRecord
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.implementation_store import preview_implementation_scope
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION, get_schema_version
from ody_mcp.proposal_store import insert_approval, load_revision, proposal_digest
from ody_mcp.relationship_store import RelationshipStore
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
store.initialize(repository, "Schema Seven Fixture")

assert CURRENT_SCHEMA_VERSION == 7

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

story = UserStory(
    id=uuid4(),
    revision=1,
    title="Retry a governed write",
    actor="Engineering owner",
    need="to retry a proposal write without duplicating it",
    benefit="a lost response does not create duplicate engineering intent",
)
knowledge.append_revision(story, expected_revision=0)

criterion = AcceptanceCriterion(
    id=uuid4(),
    statement="Replaying the same request returns the original result.",
)
behavior = Behavior(
    id=uuid4(),
    revision=1,
    title="Idempotent governed writes",
    statement="The system records a receipt in the same transaction as the result.",
    acceptance_criteria=(criterion,),
)
knowledge.append_revision(behavior, expected_revision=0)

option = DecisionOption(id=uuid4(), description="Store a request receipt per write.")
decision = Decision(
    id=uuid4(),
    revision=1,
    title="How to make writes replayable",
    question="How should a retried write be recognised?",
    options=(option,),
    selected_option_id=option.id,
    rationale="A receipt keeps replay semantics inside the same transaction.",
)
knowledge.append_revision(decision, expected_revision=0)

relationships = RelationshipStore(store)


def add_relationship(kind, source, target):
    relationship = Relationship(
        id=uuid4(),
        source=RecordReference(id=source.id, kind=source.kind),
        target=RecordReference(id=target.id, kind=target.kind),
        kind=kind,
    )
    relationships.add_relationship(relationship)
    return relationship


add_relationship(RelationshipKind.SATISFIES, story, base_requirement)
add_relationship(RelationshipKind.SATISFIES, behavior, base_requirement)
add_relationship(RelationshipKind.BELONGS_TO, behavior, story)
retired = add_relationship(RelationshipKind.CONSTRAINS, decision, behavior)
relationships.retire_relationship(retired.id)

graph_revision = store.get_summary().graph_revision

draft_v1 = draft_proposal(
    store,
    title="Capture request receipts",
    summary="Make proposal writes replayable.",
    rationale="Retries must not duplicate engineering knowledge.",
    expected_graph_revision=graph_revision,
    operations=(
        CreateRecord(
            record=Requirement(
                id=uuid4(),
                revision=1,
                title="Later requirement",
                requirement_kind=RequirementKind.QUALITY_ATTRIBUTE,
                statement="A replayed request must not create a second proposal.",
            )
        ),
    ),
)
draft_v2 = revise_proposal(
    store,
    draft_v1.proposal_id,
    expected_proposal_revision=1,
    expected_graph_revision=graph_revision,
    title="Capture request receipts (revised)",
    summary="Make proposal and evidence writes replayable.",
    rationale="Retries must not duplicate engineering knowledge or evidence.",
    operations=draft_v1.operations,
)

applied_record = requirement(
    "Evidence links to a contract",
    "Recorded evidence must reference the contract it verifies.",
)
applied_draft = draft_proposal(
    store,
    title="Link evidence to contracts",
    summary="Record evidence against an implementation contract.",
    rationale="Verification must be traceable to the authorized scope.",
    expected_graph_revision=graph_revision,
    operations=(CreateRecord(record=applied_record),),
)

with store.connect(require_schema=True) as connection:
    connection.execute("BEGIN IMMEDIATE")

    base_graph_revision = current_graph_revision(connection)
    assert base_graph_revision == applied_draft.base_graph_revision

    applied_graph_revision = apply_change_operations(
        connection,
        applied_draft.operations,
    )

    stored_revision = load_revision(
        connection,
        applied_draft.proposal_id,
        applied_draft.revision,
    )
    approval = Approval(
        id=uuid4(),
        proposal_id=applied_draft.proposal_id,
        proposal_revision=applied_draft.revision,
        proposal_digest=proposal_digest(stored_revision),
        approved_by="Fixture Owner",
        approved_at=datetime.now(UTC),
        base_graph_revision=base_graph_revision,
        applied_graph_revision=applied_graph_revision,
    )
    insert_approval(connection, approval)

    updated = connection.execute(
        """
        UPDATE change_proposals
        SET status = 'applied'
        WHERE id = ?
          AND status = 'draft'
          AND current_revision = ?
        """,
        (str(applied_draft.proposal_id), applied_draft.revision),
    )
    assert updated.rowcount == 1

scope = preview_implementation_scope(
    store,
    applied_draft.proposal_id,
    applied_draft.revision,
)
assert [record.id for record in scope.records] == [applied_record.id]

contract = ImplementationContract(
    id=uuid4(),
    scope=scope,
    authorized_by="Fixture Owner",
    authorized_at=datetime.now(UTC),
    authorized_graph_revision=store.get_summary().graph_revision,
)

with store.connect(require_schema=True) as connection:
    connection.execute("BEGIN IMMEDIATE")
    connection.execute(
        """
        INSERT INTO implementation_contracts (id, proposal_id, scope_digest, payload)
        VALUES (?, ?, ?, ?)
        """,
        (
            str(contract.id),
            str(scope.approval.proposal_id),
            scope.digest,
            contract.model_dump_json(),
        ),
    )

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

with sqlite3.connect(database) as connection:
    assert get_schema_version(connection) == 7

    counts = {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "engineering_records",
            "engineering_record_revisions",
            "engineering_relationships",
            "change_proposals",
            "change_proposal_revisions",
            "proposal_approvals",
            "implementation_evidence",
            "implementation_contracts",
        )
    }
    graph_revision = connection.execute(
        "SELECT value FROM metadata WHERE key = 'graph_revision'"
    ).fetchone()[0]

manifest = {
    "schema_version": 7,
    "graph_revision": graph_revision,
    "counts": counts,
    "draft_proposal_id": str(draft_v1.proposal_id),
    "draft_revision_count": draft_v2.revision,
    "applied_proposal_id": str(applied_draft.proposal_id),
    "applied_record_id": str(applied_record.id),
    "approval_id": str(approval.id),
    "contract_id": str(contract.id),
    "evidence_id": str(evidence.id),
}
print(json.dumps(manifest, sort_keys=True))
'''


def _extract_v7_source(destination: Path) -> Path:
    """Extract the real schema-7 source from Git without touching the worktree."""

    def skip(reason: str):
        pytest.skip(f"Schema-7 fixture unavailable: {reason} (commit {V7_COMMIT})")

    try:
        available = subprocess.run(
            [
                "git",
                "-C",
                str(REPOSITORY_ROOT),
                "cat-file",
                "-e",
                f"{V7_COMMIT}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        skip("git is not installed")

    if available.returncode != 0:
        skip("the commit is not present in this checkout")

    archive_path = destination / f"{V7_COMMIT}.tar"
    archived = subprocess.run(
        [
            "git",
            "-C",
            str(REPOSITORY_ROOT),
            "archive",
            "--format=tar",
            "--output",
            str(archive_path),
            V7_COMMIT,
            "--",
            ".",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if archived.returncode != 0:
        skip(f"git archive failed: {archived.stderr.strip()}")

    extracted = destination / "v7-source"
    extracted.mkdir()

    with tarfile.open(archive_path) as archive:
        archive.extractall(extracted, filter="data")

    return extracted


def _build_fixture(extracted: Path, workspace: Path) -> dict:
    migrations = (extracted / "src" / "ody_mcp" / "migrations.py").read_text(encoding="utf-8")

    assert "CURRENT_SCHEMA_VERSION = 7" in migrations
    assert "request_receipts" not in migrations

    builder = workspace / "build_v7_fixture.py"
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
        f"The schema-7 fixture builder failed.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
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


def test_genuine_v7_database_migrates_to_v8_without_data_loss(tmp_path):
    extracted = _extract_v7_source(tmp_path)
    workspace = tmp_path / "fixture"
    workspace.mkdir()

    manifest = _build_fixture(extracted, workspace)
    database = workspace / "engineering.sqlite3"

    assert manifest["schema_version"] == 7

    with sqlite3.connect(database) as connection:
        assert (
            connection.execute(
                "SELECT value FROM metadata WHERE key = 'schema_version'"
            ).fetchone()[0]
            == 7
        )
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

    assert "request_receipts" not in tables
    assert manifest["counts"]["engineering_records"] >= 4
    assert manifest["counts"]["engineering_relationships"] >= 3
    assert manifest["draft_revision_count"] >= 2
    assert manifest["counts"]["proposal_approvals"] == 1
    assert manifest["counts"]["implementation_contracts"] == 1
    assert manifest["counts"]["implementation_evidence"] == 1

    before = _snapshot(database)

    store = ProjectStore(database)

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 21

    after = _snapshot(database)

    with sqlite3.connect(database) as connection:
        assert (
            connection.execute(
                "SELECT value FROM metadata WHERE key = 'schema_version'"
            ).fetchone()[0]
            == CURRENT_SCHEMA_VERSION
        )

        columns = {row[1]: row for row in connection.execute("PRAGMA table_info(request_receipts)")}

    assert columns["request_id"][3] == 1

    appended_columns = {
        "engineering_record_revisions": ("graph_revision",),
        "change_proposals": ("withdrawn_at", "withdrawn_by", "withdrawn_reason"),
        "implementation_contracts": ("baseline_commit", "allowed_paths", "current_revision"),
    }
    appended_values = {
        "engineering_record_revisions": (None,),
        "change_proposals": (None, None, None),
        "implementation_contracts": (None, None, 1),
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

    with sqlite3.connect(database) as connection:
        revisions = connection.execute(
            """
            SELECT proposal_id, revision, payload, digest
            FROM change_proposal_revisions
            ORDER BY proposal_id, revision
            """
        ).fetchall()

        assert revisions

        for proposal_id, revision, payload, digest in revisions:
            assert hashlib.sha256(payload.encode("utf-8")).hexdigest() == digest, (
                f"{proposal_id}@{revision}"
            )
            assert proposal_digest(ProposalRevision.model_validate_json(payload)) == digest, (
                f"{proposal_id}@{revision}"
            )

        approvals = connection.execute(
            """
            SELECT
                approval.proposal_id,
                approval.proposal_revision,
                approval.proposal_digest,
                revision.digest
            FROM proposal_approvals AS approval
            JOIN change_proposal_revisions AS revision
                ON revision.proposal_id = approval.proposal_id
               AND revision.revision = approval.proposal_revision
            """
        ).fetchall()

        assert len(approvals) == 1

        for proposal_id, revision, approval_digest, revision_digest in approvals:
            assert str(proposal_id) == manifest["applied_proposal_id"]
            assert revision == 1
            assert approval_digest == revision_digest

        draft_revisions = connection.execute(
            """
            SELECT COUNT(*)
            FROM change_proposal_revisions
            WHERE proposal_id = ?
            """,
            (manifest["draft_proposal_id"],),
        ).fetchone()[0]

        assert draft_revisions >= 2

        applied = connection.execute(
            """
            SELECT status, current_revision
            FROM change_proposals
            WHERE id = ?
            """,
            (manifest["applied_proposal_id"],),
        ).fetchone()

        assert applied == ("applied", 1)

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        contract = load_contract(connection, UUID(manifest["contract_id"]))

    assert str(contract.scope.approval.proposal_id) == manifest["applied_proposal_id"]

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        revisions = connection.execute(
            """
            SELECT revision.revision, revision.payload, revision.digest, revision.state,
                   revision.rationale,
                   contract.payload AS contract_payload
            FROM implementation_contract_revisions AS revision
            JOIN implementation_contracts AS contract ON contract.id = revision.contract_id
            WHERE revision.contract_id = ?
            """,
            (manifest["contract_id"],),
        ).fetchall()

    assert len(revisions) == 1
    assert revisions[0]["revision"] == 1
    assert revisions[0]["state"] == "authorized"
    assert revisions[0]["rationale"] is None
    assert revisions[0]["payload"] == revisions[0]["contract_payload"]
    assert revisions[0]["digest"] == contract_payload_digest(revisions[0]["payload"])

    page = EvidenceStore(store).list(
        UUID(manifest["applied_record_id"]),
        None,
        None,
        10,
        0,
    )

    assert page.total == 1
    assert str(page.evidence[0].contract_id) == manifest["contract_id"]

    receipt = RequestReceipt(
        request_id=uuid4(),
        operation="draft_change",
        request_digest="b" * 64,
        result_payload=json.dumps({"proposal_id": manifest["draft_proposal_id"], "revision": 2}),
        created_at=datetime.now(UTC),
    )

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        insert_receipt(connection, receipt)
        assert get_receipt(connection, receipt.request_id) == receipt

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        assert get_receipt(connection, receipt.request_id) == receipt
