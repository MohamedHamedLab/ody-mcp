import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from ody_mcp.contract_digest import contract_payload_digest
from ody_mcp.domain.implementation import (
    ImplementationContract,
    ImplementationScope,
)
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import Approval, CreateRecord, ProposalRevision
from ody_mcp.migrations import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    MINIMUM_SUPPORTED_SCHEMA_VERSION,
    MigrationError,
    get_schema_version,
    migrate_v1_to_v2,
    migrate_v2_to_v3,
    migrate_v3_to_v4,
    migrate_v4_to_v5,
    migrate_v5_to_v6,
    migrate_v6_to_v7,
    migrate_v7_to_v8,
    migrate_v8_to_v9,
    migrate_v9_to_v10,
    migrate_v10_to_v11,
    migrate_v11_to_v12,
    migrate_v12_to_v13,
    migrate_v13_to_v14,
)
from ody_mcp.proposal_store import canonical_payload, proposal_digest
from ody_mcp.store import (
    ProjectStore,
    SchemaMigrationMissingError,
    SchemaVersionUnsupportedError,
)

CREATED_AT = "2026-01-01T12:30:00+00:00"


def initialized_store(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()
    database = tmp_path / "engineering.sqlite3"
    store = ProjectStore(database)
    store.initialize(repository, "Existing Project")
    return store, database


def stamp_schema_version(database, version):
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE metadata SET value = ? WHERE key = 'schema_version'",
            (version,),
        )


def test_migration_preserves_existing_project(tmp_path):
    database = tmp_path / "engineering.sqlite3"
    project_id = str(uuid4())

    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TABLE project (
                singleton INTEGER PRIMARY KEY,
                id TEXT NOT NULL,
                name TEXT NOT NULL,
                repository_root TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        connection.execute("""
            CREATE TABLE metadata (
                key TEXT PRIMARY KEY,
                value INTEGER NOT NULL
            )
        """)

        connection.execute(
            """
            INSERT INTO project
            VALUES (1, ?, ?, ?, ?)
            """,
            (
                project_id,
                "Existing Project",
                str(tmp_path),
                "2026-12-01T00:00:00+00:00",
            ),
        )

        connection.executemany(
            "INSERT INTO metadata VALUES (?, ?)",
            [
                ("schema_version", 1),
                ("graph_revision", 0),
            ],
        )

    store = ProjectStore(database)

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION

    summary = store.get_summary()

    assert summary.project_id == project_id
    assert summary.project == "Existing Project"
    assert summary.graph_revision == 0
    assert summary.schema_version == CURRENT_SCHEMA_VERSION

    # Repeating the migration must not modify the project.
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION
    assert store.get_summary() == summary


def test_get_schema_version_rejects_a_missing_row(tmp_path):
    database = tmp_path / "engineering.sqlite3"

    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value)")
        connection.execute("INSERT INTO metadata VALUES ('graph_revision', 0)")

        with pytest.raises(MigrationError, match="is missing"):
            get_schema_version(connection)


def test_get_schema_version_rejects_a_non_integer_value(tmp_path):
    database = tmp_path / "engineering.sqlite3"

    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value)")
        connection.execute("INSERT INTO metadata VALUES ('schema_version', 'seven')")

        with pytest.raises(MigrationError, match="not an integer"):
            get_schema_version(connection)


def test_migrate_refuses_a_newer_database_without_writing(tmp_path):
    store, database = initialized_store(tmp_path)
    stamp_schema_version(database, 99)
    before = database.read_bytes()

    with pytest.raises(SchemaVersionUnsupportedError, match="Upgrade Ody") as error:
        store.migrate_schema()

    assert "do not migrate" in str(error.value)
    assert database.read_bytes() == before

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 99


def test_migrate_reports_a_missing_migration_step(tmp_path, monkeypatch):
    store, database = initialized_store(tmp_path)
    stamp_schema_version(database, 5)
    monkeypatch.delitem(MIGRATIONS, 5)

    with pytest.raises(SchemaMigrationMissingError, match="Repair the Ody installation"):
        store.migrate_schema()


def test_fresh_v8_database_requires_a_request_id(tmp_path):
    _store, database = initialized_store(tmp_path)

    with sqlite3.connect(database) as connection:
        columns = {row[1]: row for row in connection.execute("PRAGMA table_info(request_receipts)")}

        assert columns["request_id"][3] == 1

        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            connection.execute(
                """
                INSERT INTO request_receipts (
                    request_id,
                    operation,
                    request_digest,
                    result_payload,
                    created_at
                )
                VALUES (NULL, 'draft_change', ?, '{}', '2026-12-07T00:00:00+00:00')
                """,
                ("a" * 64,),
            )


def build_v8_database(database):
    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Attribution",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Record revisions must carry their graph revision.",
    )
    revised = requirement.model_copy(update={"revision": 2, "statement": "Updated statement."})
    proposal = ProposalRevision(
        proposal_id=uuid4(),
        revision=1,
        base_graph_revision=1,
        title="Change attribution",
        summary="Capture graph attribution.",
        rationale="Attribution must survive migration.",
        operations=(
            CreateRecord(
                record=Requirement(
                    id=uuid4(),
                    revision=1,
                    title="Created later",
                    requirement_kind=RequirementKind.FUNCTIONAL,
                    statement="A created record.",
                )
            ),
        ),
        created_at=datetime(2026, 1, 1, 12, 30, tzinfo=UTC),
    )
    payload = canonical_payload(proposal)
    digest = proposal_digest(proposal)

    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TABLE project (
                singleton INTEGER PRIMARY KEY,
                id TEXT NOT NULL,
                name TEXT NOT NULL,
                repository_root TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE metadata (
                key TEXT PRIMARY KEY,
                value INTEGER NOT NULL
            )
        """)
        connection.execute(
            "INSERT INTO project VALUES (1, ?, ?, ?, ?)",
            (str(uuid4()), "Existing Project", str(database.parent), CREATED_AT),
        )
        connection.executemany(
            "INSERT INTO metadata (key, value) VALUES (?, ?)",
            [("schema_version", 1), ("graph_revision", 0)],
        )

        for migration in (
            migrate_v1_to_v2,
            migrate_v2_to_v3,
            migrate_v3_to_v4,
            migrate_v4_to_v5,
            migrate_v5_to_v6,
            migrate_v6_to_v7,
            migrate_v7_to_v8,
        ):
            migration(connection)

        connection.execute("UPDATE metadata SET value = 8 WHERE key = 'schema_version'")
        connection.execute("UPDATE metadata SET value = 2 WHERE key = 'graph_revision'")

        connection.execute(
            "INSERT INTO engineering_records (id, kind, created_at) VALUES (?, ?, ?)",
            (str(requirement.id), requirement.kind.value, CREATED_AT),
        )
        connection.executemany(
            """
            INSERT INTO engineering_record_revisions (record_id, revision, payload, created_at)
            VALUES (?, ?, ?, ?)
            """,
            [
                (str(requirement.id), 1, requirement.model_dump_json(), CREATED_AT),
                (str(requirement.id), 2, revised.model_dump_json(), CREATED_AT),
            ],
        )

        connection.execute(
            """
            INSERT INTO change_proposals (id, status, current_revision, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (str(proposal.proposal_id), "draft", 1, CREATED_AT),
        )
        connection.execute(
            """
            INSERT INTO change_proposal_revisions (
                proposal_id, revision, base_graph_revision, payload, digest, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(proposal.proposal_id),
                proposal.revision,
                proposal.base_graph_revision,
                payload,
                digest,
                CREATED_AT,
            ),
        )
        connection.execute(
            """
            INSERT INTO proposal_approvals (
                id, proposal_id, proposal_revision, proposal_digest,
                approved_by, approved_at, base_graph_revision, applied_graph_revision
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                str(proposal.proposal_id),
                proposal.revision,
                digest,
                "Fixture Owner",
                CREATED_AT,
                1,
                2,
            ),
        )


def v8_snapshot(database):
    with sqlite3.connect(database) as connection:
        return {
            "schema_version": get_schema_version(connection),
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "revisions": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT record_id, revision, payload, created_at
                    FROM engineering_record_revisions
                    ORDER BY record_id, revision
                    """
                )
            ],
            "proposals": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT id, status, current_revision, created_at
                    FROM change_proposals
                    ORDER BY id
                    """
                )
            ],
            "proposal_revisions": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT proposal_id, revision, base_graph_revision, payload, digest, created_at
                    FROM change_proposal_revisions
                    ORDER BY proposal_id, revision
                    """
                )
            ],
            "approvals": [
                tuple(row)
                for row in connection.execute("SELECT * FROM proposal_approvals ORDER BY id")
            ],
        }


def test_migration_v8_to_v9_preserves_rows_and_leaves_attribution_unknown(tmp_path):
    database = tmp_path / "v8.sqlite3"
    build_v8_database(database)

    before = v8_snapshot(database)
    assert before["schema_version"] == 8
    assert before["graph_revision"] == 2
    assert len(before["revisions"]) == 2

    store = ProjectStore(database)
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    after = v8_snapshot(database)
    assert after["schema_version"] == 22

    for key in ("graph_revision", "revisions", "proposals", "proposal_revisions", "approvals"):
        assert after[key] == before[key], key

    with sqlite3.connect(database) as connection:
        columns = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(engineering_record_revisions)")
        }
        assert columns["graph_revision"][2] == "INTEGER"
        assert columns["graph_revision"][3] == 0

        assert (
            connection.execute(
                """
                SELECT COUNT(*)
                FROM engineering_record_revisions
                WHERE graph_revision IS NOT NULL
                """
            ).fetchone()[0]
            == 0
        )

        indexes = {
            row[1] for row in connection.execute("PRAGMA index_list(engineering_record_revisions)")
        }
        assert "idx_engineering_record_revisions_graph_revision" in indexes

        for payload, digest in connection.execute(
            """
            SELECT payload, digest
            FROM change_proposal_revisions
            """
        ):
            assert proposal_digest(ProposalRevision.model_validate_json(payload)) == digest

    # Running the migration again must not change the schema or data.
    assert store.migrate_schema() == 22
    assert v8_snapshot(database) == after


def test_minimum_supported_schema_version_stays_five():
    assert MINIMUM_SUPPORTED_SCHEMA_VERSION == 5


def build_v9_database(database):
    build_v8_database(database)

    with sqlite3.connect(database) as connection:
        migrate_v8_to_v9(connection)
        connection.execute("UPDATE metadata SET value = 9 WHERE key = 'schema_version'")


def v9_snapshot(database):
    with sqlite3.connect(database) as connection:
        return {
            "schema_version": get_schema_version(connection),
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "tables": sorted(
                row[0]
                for row in connection.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                    """
                )
            ),
            "engineering_records": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_records ORDER BY id")
            ],
            "record_revisions": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT *
                    FROM engineering_record_revisions
                    ORDER BY record_id, revision
                    """
                )
            ],
            "relationships": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_relationships ORDER BY id")
            ],
            "proposals": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT id, status, current_revision, created_at
                    FROM change_proposals
                    ORDER BY id
                    """
                )
            ],
            "proposal_revisions": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT proposal_id, revision, base_graph_revision, payload, digest, created_at
                    FROM change_proposal_revisions
                    ORDER BY proposal_id, revision
                    """
                )
            ],
            "approvals": [
                tuple(row)
                for row in connection.execute("SELECT * FROM proposal_approvals ORDER BY id")
            ],
            "request_receipts": [
                tuple(row)
                for row in connection.execute("SELECT * FROM request_receipts ORDER BY request_id")
            ],
        }


def test_migration_v9_to_v10_adds_nullable_withdrawal_columns(tmp_path):
    database = tmp_path / "v9.sqlite3"
    build_v9_database(database)

    before = v9_snapshot(database)
    assert before["schema_version"] == 9
    assert before["graph_revision"] == 2
    assert len(before["record_revisions"]) == 2
    assert len(before["proposals"]) == 1

    store = ProjectStore(database)
    assert MIGRATIONS[9] is migrate_v9_to_v10
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    after = v9_snapshot(database)
    assert after["schema_version"] == 22

    assert set(after["tables"]) - set(before["tables"]) == {
        "native_delivery_story_revisions",
        "native_delivery_story_approvals",
        "native_delivery_story_graph_records",
        "implementation_authorities",
        "implementation_contract_revisions",
        "implementation_candidates",
        "implementation_checkpoints",
        "implementation_checkpoint_events",
        "implementation_reviews",
        "implementation_findings",
        "implementation_acceptances",
    }

    for key in (
        "graph_revision",
        "engineering_records",
        "record_revisions",
        "relationships",
        "proposals",
        "proposal_revisions",
        "approvals",
        "request_receipts",
    ):
        assert after[key] == before[key], key

    with sqlite3.connect(database) as connection:
        columns = {row[1]: row for row in connection.execute("PRAGMA table_info(change_proposals)")}

        for name in ("withdrawn_at", "withdrawn_by", "withdrawn_reason"):
            assert columns[name][2] == "TEXT"
            assert columns[name][3] == 0

        assert (
            connection.execute(
                """
                SELECT COUNT(*)
                FROM change_proposals
                WHERE withdrawn_at IS NOT NULL
                   OR withdrawn_by IS NOT NULL
                   OR withdrawn_reason IS NOT NULL
                """
            ).fetchone()[0]
            == 0
        )

        for payload, digest in connection.execute(
            "SELECT payload, digest FROM change_proposal_revisions"
        ):
            assert proposal_digest(ProposalRevision.model_validate_json(payload)) == digest

    # A second migration is a no-op.
    assert store.migrate_schema() == 22
    assert v9_snapshot(database) == after


def build_v10_database(database):
    build_v9_database(database)

    with sqlite3.connect(database) as connection:
        proposal_id = connection.execute("SELECT id FROM change_proposals").fetchone()[0]
        proposal_digest_value = connection.execute(
            "SELECT digest FROM change_proposal_revisions"
        ).fetchone()[0]
        record = Requirement.model_validate_json(
            connection.execute(
                """
                SELECT payload FROM engineering_record_revisions
                WHERE revision = 2
                """
            ).fetchone()[0]
        )
        approval = Approval(
            id=uuid4(),
            proposal_id=proposal_id,
            proposal_revision=1,
            proposal_digest=proposal_digest_value,
            approved_by="Fixture Owner",
            approved_at=datetime(2026, 1, 1, 12, 30, tzinfo=UTC),
            base_graph_revision=1,
            applied_graph_revision=2,
        )
        scope = ImplementationScope(
            approval=approval,
            title="Change attribution",
            records=(record,),
            digest="c" * 64,
        )
        contract = ImplementationContract(
            id=uuid4(),
            scope=scope,
            authorized_by="Fixture Owner",
            authorized_at=datetime(2026, 1, 1, 12, 30, tzinfo=UTC),
            authorized_graph_revision=2,
        )

        connection.execute(
            """
            INSERT INTO implementation_contracts (id, proposal_id, scope_digest, payload)
            VALUES (?, ?, ?, ?)
            """,
            (
                str(contract.id),
                str(proposal_id),
                contract.scope.digest,
                contract.model_dump_json(),
            ),
        )
        connection.execute(
            """
            INSERT INTO implementation_evidence (
                id, record_id, record_revision, source_commit, payload, recorded_at, contract_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                str(record.id),
                record.revision,
                "a" * 40,
                "{}",
                CREATED_AT,
                str(contract.id),
            ),
        )

    with sqlite3.connect(database) as connection:
        migrate_v9_to_v10(connection)
        connection.execute("UPDATE metadata SET value = 10 WHERE key = 'schema_version'")


def v10_snapshot(database):
    snapshot = v9_snapshot(database)

    with sqlite3.connect(database) as connection:
        snapshot["implementation_contracts"] = [
            tuple(row)
            for row in connection.execute(
                """
                SELECT id, proposal_id, scope_digest, payload
                FROM implementation_contracts
                ORDER BY id
                """
            )
        ]
        snapshot["implementation_evidence"] = [
            tuple(row)
            for row in connection.execute("SELECT * FROM implementation_evidence ORDER BY id")
        ]

    return snapshot


def test_migration_v10_to_v11_adds_execution_scope_columns(tmp_path):
    from ody_mcp.migrations import migrate_v10_to_v11

    database = tmp_path / "v10.sqlite3"
    build_v10_database(database)

    before = v10_snapshot(database)
    assert before["schema_version"] == 10
    assert before["graph_revision"] == 2
    assert len(before["implementation_contracts"]) == 1
    assert len(before["implementation_evidence"]) == 1

    store = ProjectStore(database)
    assert MIGRATIONS[10] is migrate_v10_to_v11
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    after = v10_snapshot(database)
    assert after["schema_version"] == 22

    assert set(after["tables"]) - set(before["tables"]) == {
        "native_delivery_story_revisions",
        "native_delivery_story_approvals",
        "native_delivery_story_graph_records",
        "implementation_authorities",
        "implementation_contract_revisions",
        "implementation_candidates",
        "implementation_checkpoints",
        "implementation_checkpoint_events",
        "implementation_reviews",
        "implementation_findings",
        "implementation_acceptances",
    }

    for key in (
        "graph_revision",
        "engineering_records",
        "record_revisions",
        "relationships",
        "proposals",
        "proposal_revisions",
        "approvals",
        "request_receipts",
        "implementation_contracts",
        "implementation_evidence",
    ):
        assert after[key] == before[key], key

    with sqlite3.connect(database) as connection:
        columns = {
            row[1]: row for row in connection.execute("PRAGMA table_info(implementation_contracts)")
        }

        assert columns["baseline_commit"][2] == "TEXT"
        assert columns["baseline_commit"][3] == 0
        assert columns["allowed_paths"][2] == "TEXT"
        assert columns["allowed_paths"][3] == 0

        assert (
            connection.execute(
                """
                SELECT COUNT(*)
                FROM implementation_contracts
                WHERE baseline_commit IS NOT NULL
                   OR allowed_paths IS NOT NULL
                """
            ).fetchone()[0]
            == 0
        )

        for payload, digest in connection.execute(
            "SELECT payload, digest FROM change_proposal_revisions"
        ):
            assert proposal_digest(ProposalRevision.model_validate_json(payload)) == digest

    # A second migration is a no-op.
    assert store.migrate_schema() == 22
    assert v10_snapshot(database) == after


def build_v11_database(database):
    build_v10_database(database)

    with sqlite3.connect(database) as connection:
        migrate_v10_to_v11(connection)
        connection.execute("UPDATE metadata SET value = 11 WHERE key = 'schema_version'")


def v11_snapshot(database):
    with sqlite3.connect(database) as connection:
        return {
            "schema_version": get_schema_version(connection),
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "tables": sorted(
                row[0]
                for row in connection.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                    """
                )
            ),
            "engineering_records": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_records ORDER BY id")
            ],
            "record_revisions": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT *
                    FROM engineering_record_revisions
                    ORDER BY record_id, revision
                    """
                )
            ],
            "relationships": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_relationships ORDER BY id")
            ],
            "proposals": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT id, status, current_revision, created_at
                    FROM change_proposals
                    ORDER BY id
                    """
                )
            ],
            "proposal_revisions": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT proposal_id, revision, base_graph_revision, payload, digest, created_at
                    FROM change_proposal_revisions
                    ORDER BY proposal_id, revision
                    """
                )
            ],
            "approvals": [
                tuple(row)
                for row in connection.execute("SELECT * FROM proposal_approvals ORDER BY id")
            ],
            "request_receipts": [
                tuple(row)
                for row in connection.execute("SELECT * FROM request_receipts ORDER BY request_id")
            ],
            "implementation_contracts": [
                tuple(row)
                for row in connection.execute(
                    """
                    SELECT id, proposal_id, scope_digest, payload, baseline_commit, allowed_paths
                    FROM implementation_contracts
                    ORDER BY id
                    """
                )
            ],
            "implementation_evidence": [
                tuple(row)
                for row in connection.execute("SELECT * FROM implementation_evidence ORDER BY id")
            ],
        }


def test_migration_v11_to_v12_backfills_contract_revisions(tmp_path):
    database = tmp_path / "v11.sqlite3"
    build_v11_database(database)

    before = v11_snapshot(database)
    assert before["schema_version"] == 11
    assert before["graph_revision"] == 2
    assert len(before["implementation_contracts"]) == 1
    assert "implementation_contract_revisions" not in before["tables"]

    store = ProjectStore(database)
    assert MIGRATIONS[11] is migrate_v11_to_v12
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    after = v11_snapshot(database)
    assert after["schema_version"] == 22

    for key in (
        "graph_revision",
        "engineering_records",
        "record_revisions",
        "relationships",
        "proposals",
        "proposal_revisions",
        "approvals",
        "request_receipts",
        "implementation_contracts",
        "implementation_evidence",
    ):
        assert after[key] == before[key], key

    assert set(after["tables"]) - set(before["tables"]) == {
        "native_delivery_story_revisions",
        "native_delivery_story_approvals",
        "native_delivery_story_graph_records",
        "implementation_authorities",
        "implementation_contract_revisions",
        "implementation_candidates",
        "implementation_checkpoints",
        "implementation_checkpoint_events",
        "implementation_reviews",
        "implementation_findings",
        "implementation_acceptances",
    }

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        columns = {
            row[1]: row for row in connection.execute("PRAGMA table_info(implementation_contracts)")
        }

        assert columns["current_revision"][2] == "INTEGER"
        assert columns["current_revision"][3] == 1
        assert columns["current_revision"][4] == "1"

        contracts = {
            row["id"]: row["payload"]
            for row in connection.execute("SELECT id, payload FROM implementation_contracts")
        }
        assert connection.execute(
            "SELECT COUNT(*) FROM implementation_contracts WHERE current_revision = 1"
        ).fetchone()[0] == len(contracts)

        revisions = connection.execute(
            """
            SELECT contract_id, revision, payload, digest, state, rationale, created_at
            FROM implementation_contract_revisions
            ORDER BY contract_id, revision
            """
        ).fetchall()

        assert len(revisions) == len(contracts)

        for row in revisions:
            payload = contracts[row["contract_id"]]
            assert row["revision"] == 1
            assert row["state"] == "authorized"
            assert row["rationale"] is None
            assert row["payload"] == payload
            assert row["digest"] == contract_payload_digest(payload)
            assert (
                contract_payload_digest(payload)
                == hashlib.sha256(
                    json.dumps(
                        json.loads(payload),
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest()
            )
            assert (
                datetime.fromisoformat(row["created_at"])
                == ImplementationContract.model_validate_json(payload).authorized_at
            )

    # A second migration is a no-op.
    assert store.migrate_schema() == 22
    assert v11_snapshot(database) == after


def test_migration_v11_to_v12_fails_without_a_usable_payload(tmp_path):
    database = tmp_path / "v11-broken.sqlite3"
    build_v11_database(database)

    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE implementation_contracts SET payload = ?",
            ('{"id": "not-a-contract"}',),
        )

    store = ProjectStore(database)

    with pytest.raises(MigrationError, match="Cannot backfill implementation contract"):
        store.migrate_schema()

    with sqlite3.connect(database) as connection:
        assert get_schema_version(connection) == 11
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(implementation_contracts)")
        }

    assert "implementation_contract_revisions" not in tables
    assert "current_revision" not in columns


def build_v12_database(database):
    build_v11_database(database)

    with sqlite3.connect(database) as connection:
        migrate_v11_to_v12(connection)
        connection.execute("UPDATE metadata SET value = 12 WHERE key = 'schema_version'")


def contract_revision_snapshot(database):
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        rows = [
            dict(row)
            for row in connection.execute(
                """
            SELECT *
            FROM implementation_contract_revisions
            ORDER BY contract_id, revision
            """
            )
        ]
        graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]
    return rows, graph_revision


def test_migration_v12_to_v13_backfills_revision_one_attribution(tmp_path):
    database = tmp_path / "v12.sqlite3"
    build_v12_database(database)

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        assert get_schema_version(connection) == 12
        before_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }

    assert before_columns.isdisjoint(
        {"authorized_by", "authorized_at", "authorized_graph_revision"}
    )

    before_rows, before_graph = contract_revision_snapshot(database)
    assert len(before_rows) == 1
    assert before_rows[0]["revision"] == 1

    with sqlite3.connect(database) as connection:
        migrate_v12_to_v13(connection)

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        columns = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }
        rows = [
            dict(row)
            for row in connection.execute(
                """
            SELECT *
            FROM implementation_contract_revisions
            ORDER BY contract_id, revision
            """
            )
        ]
        graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]

    for name, kind in (
        ("authorized_by", "TEXT"),
        ("authorized_at", "TEXT"),
        ("authorized_graph_revision", "INTEGER"),
    ):
        assert columns[name][2] == kind
        assert columns[name][3] == 0

    assert len(rows) == len(before_rows)

    before_by_key = {(row["contract_id"], row["revision"]): row for row in before_rows}

    for row in rows:
        old = before_by_key[(row["contract_id"], row["revision"])]
        for key in ("payload", "digest", "state", "created_at"):
            assert row[key] == old[key], key

        payload = ImplementationContract.model_validate_json(row["payload"])
        assert row["authorized_by"] == payload.authorized_by
        assert datetime.fromisoformat(row["authorized_at"]) == payload.authorized_at
        assert row["authorized_graph_revision"] == payload.authorized_graph_revision

    assert graph_revision == before_graph
    assert MINIMUM_SUPPORTED_SCHEMA_VERSION == 5

    # Re-running the migration directly is a no-op.
    with sqlite3.connect(database) as connection:
        migrate_v12_to_v13(connection)
    assert contract_revision_snapshot(database) == (rows, graph_revision)


def test_migration_v12_to_v13_fails_without_revision_one_attribution(tmp_path):
    database = tmp_path / "v12-broken.sqlite3"
    build_v12_database(database)

    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE implementation_contract_revisions SET payload = ? WHERE revision = 1",
            ('{"id": "not-a-contract"}',),
        )

    with pytest.raises(MigrationError, match="Cannot backfill implementation contract revision"):
        with sqlite3.connect(database) as connection:
            migrate_v12_to_v13(connection)


def build_v13_database(database):
    build_v12_database(database)

    with sqlite3.connect(database) as connection:
        migrate_v12_to_v13(connection)
        connection.execute("UPDATE metadata SET value = 13 WHERE key = 'schema_version'")

        connection.row_factory = sqlite3.Row
        first = connection.execute(
            """
            SELECT contract_id, payload, digest
            FROM implementation_contract_revisions
            WHERE revision = 1
            """
        ).fetchone()
        connection.execute(
            """
            INSERT INTO implementation_contract_revisions (
                contract_id, revision, payload, digest, state, rationale, created_at,
                authorized_by, authorized_at, authorized_graph_revision
            )
            VALUES (?, 2, ?, ?, 'draft', ?, ?, NULL, NULL, NULL)
            """,
            (
                first["contract_id"],
                first["payload"],
                first["digest"],
                "Stage the next revision.",
                "2026-02-01T00:00:00+00:00",
            ),
        )
        connection.execute(
            "UPDATE implementation_contracts SET current_revision = 2 WHERE id = ?",
            (first["contract_id"],),
        )


def test_migration_v13_to_v14_adds_revocation_and_supersession_columns(tmp_path):
    database = tmp_path / "v13.sqlite3"
    build_v13_database(database)

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        assert get_schema_version(connection) == 13
        before_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }

    assert before_columns.isdisjoint(
        {
            "revoked_by",
            "revoked_at",
            "revocation_reason",
            "superseded_by_revision",
        }
    )

    before_rows, before_graph = contract_revision_snapshot(database)
    assert len(before_rows) == 2
    assert [row["state"] for row in before_rows] == ["authorized", "draft"]

    store = ProjectStore(database)
    assert MIGRATIONS[13] is migrate_v13_to_v14
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        assert get_schema_version(connection) == 22
        columns = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }
        rows = [
            dict(row)
            for row in connection.execute(
                """
                SELECT *
                FROM implementation_contract_revisions
                ORDER BY contract_id, revision
                """
            )
        ]
        graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]
        primary_key = [
            row[1]
            for row in sorted(
                connection.execute("PRAGMA table_info(implementation_contract_revisions)"),
                key=lambda row: row[5],
            )
            if row[5] > 0
        ]
        foreign_keys = list(
            connection.execute("PRAGMA foreign_key_list(implementation_contract_revisions)")
        )
        index_sql = connection.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'index' AND tbl_name = 'implementation_contract_revisions'
              AND sql IS NOT NULL
            """
        ).fetchall()

    for name, kind in (
        ("revoked_by", "TEXT"),
        ("revoked_at", "TEXT"),
        ("revocation_reason", "TEXT"),
        ("superseded_by_revision", "INTEGER"),
    ):
        assert columns[name][2] == kind
        assert columns[name][3] == 0

    assert len(rows) == len(before_rows)

    before_by_key = {(row["contract_id"], row["revision"]): row for row in before_rows}

    for row in rows:
        old = before_by_key[(row["contract_id"], row["revision"])]
        for key in (
            "payload",
            "digest",
            "state",
            "created_at",
            "rationale",
            "authorized_by",
            "authorized_at",
            "authorized_graph_revision",
        ):
            assert row[key] == old[key], key

        assert row["revoked_by"] is None
        assert row["revoked_at"] is None
        assert row["revocation_reason"] is None
        assert row["superseded_by_revision"] is None

    assert primary_key == ["contract_id", "revision"]
    assert len(foreign_keys) == 1
    assert foreign_keys[0][2] == "implementation_contracts"
    assert foreign_keys[0][5] == "NO ACTION"
    assert foreign_keys[0][6] == "RESTRICT"
    assert index_sql == []
    assert graph_revision == before_graph
    assert MINIMUM_SUPPORTED_SCHEMA_VERSION == 5

    # The widened state CHECK accepts revoked and superseded, and still rejects
    # unknown states.
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN")
        connection.execute(
            """
            UPDATE implementation_contract_revisions
            SET state = 'revoked'
            WHERE contract_id = ? AND revision = 2
            """,
            (rows[0]["contract_id"],),
        )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(
                """
                UPDATE implementation_contract_revisions
                SET state = 'abandoned'
                WHERE contract_id = ? AND revision = 2
                """,
                (rows[0]["contract_id"],),
            )
        connection.rollback()

    after = contract_revision_snapshot(database)

    # Re-running the migration directly and through the CLI is a no-op.
    with sqlite3.connect(database) as connection:
        migrate_v13_to_v14(connection)
    assert contract_revision_snapshot(database) == after
    assert store.migrate_schema() == 22
    assert contract_revision_snapshot(database) == after


def test_migration_v13_to_v14_is_safe_without_contract_revisions(tmp_path):
    database = tmp_path / "v13-empty.sqlite3"
    build_v13_database(database)

    with sqlite3.connect(database) as connection:
        connection.execute("DELETE FROM implementation_contract_revisions")
        assert (
            connection.execute("SELECT COUNT(*) FROM implementation_contract_revisions").fetchone()[
                0
            ]
            == 0
        )

    store = ProjectStore(database)
    assert store.migrate_schema() == 22

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
        }
        assert (
            connection.execute("SELECT COUNT(*) FROM implementation_contract_revisions").fetchone()[
                0
            ]
            == 0
        )

    assert {
        "revoked_by",
        "revoked_at",
        "revocation_reason",
        "superseded_by_revision",
    } <= columns
