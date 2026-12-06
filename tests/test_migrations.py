import sqlite3
from uuid import uuid4

import pytest

from ody_mcp.migrations import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    MigrationError,
    get_schema_version,
)
from ody_mcp.store import (
    ProjectStore,
    SchemaMigrationMissingError,
    SchemaVersionUnsupportedError,
)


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

    with pytest.raises(
        SchemaMigrationMissingError, match="Repair the Ody installation"
    ):
        store.migrate_schema()


def test_fresh_v8_database_requires_a_request_id(tmp_path):
    _store, database = initialized_store(tmp_path)

    with sqlite3.connect(database) as connection:
        columns = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(request_receipts)")
        }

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
