import sqlite3
from uuid import uuid4

from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.store import ProjectStore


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
