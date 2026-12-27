import sqlite3

import pytest

from ody_mcp.application.queries import EngineeringQueries
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION, MIGRATIONS
from ody_mcp.store import (
    ProjectMismatchError,
    ProjectStore,
    ProjectStoreError,
    SchemaMetadataInvalidError,
    SchemaMigrationMissingError,
    SchemaVersionUnsupportedError,
    require_schema_version,
)


@pytest.fixture
def project_root(tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    return project_root


@pytest.fixture
def database_path(tmp_path):
    return tmp_path / "state" / "engineering.sqlite3"


@pytest.fixture
def store(database_path):
    return ProjectStore(database_path)


def test_initialize_creates_identity_and_database(store, project_root, database_path):
    project = store.initialize(project_root, "ODyseAI")

    assert project.name == "ODyseAI"
    assert project.repository_root == str(project_root.resolve())
    assert database_path.is_file()


def test_initialize_is_idempotent(store, project_root):
    first = store.initialize(project_root, "ODyseAI")
    second = store.initialize(project_root, "ODyseAI")

    assert first.id == second.id
    assert first.created_at == second.created_at


def test_initialize_rejects_missing_project_directory(store, tmp_path):
    with pytest.raises(ProjectStoreError, match="does not exist"):
        store.initialize(tmp_path / "missing", "ODyseAI")


def test_initialize_rejects_blank_name(store, project_root):
    with pytest.raises(ProjectStoreError, match="name cannot be empty"):
        store.initialize(project_root, "   ")


def test_initialize_rejects_other_project(store, project_root, tmp_path):
    store.initialize(project_root, "ODyseAI")

    other_root = tmp_path / "other"
    other_root.mkdir()

    with pytest.raises(ProjectStoreError, match="different project"):
        store.initialize(other_root, "ODyseAI")


def test_initialize_raises_project_mismatch_for_other_root(store, project_root, tmp_path):
    store.initialize(project_root, "ODyseAI")

    other_root = tmp_path / "other"
    other_root.mkdir()

    with pytest.raises(ProjectMismatchError, match="different project"):
        store.initialize(other_root, "ODyseAI")


def test_get_summary_returns_initialized_project(store, project_root):
    project = store.initialize(project_root, "ODyseAI")

    summary = store.get_summary()

    assert summary.project_id == project.id
    assert summary.project == "ODyseAI"
    assert summary.status == "initialized"
    assert summary.repository_root == str(project_root.resolve())
    assert summary.schema_version == CURRENT_SCHEMA_VERSION
    assert summary.graph_revision == 0


def test_get_summary_requires_initialized_database(store):
    with pytest.raises(ProjectStoreError, match="has not been initialized"):
        store.get_summary()


def test_get_summary_rejects_unsupported_schema_version(store, project_root, database_path):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 999 WHERE key = 'schema_version'")

    with pytest.raises(ProjectStoreError, match="schema version"):
        store.get_summary()


def test_get_summary_raises_unsupported_for_future_schema(store, project_root, database_path):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 999 WHERE key = 'schema_version'")

    with pytest.raises(SchemaVersionUnsupportedError, match="schema version"):
        store.get_summary()


def test_get_summary_raises_unsupported_for_old_schema(store, project_root, database_path):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 4 WHERE key = 'schema_version'")

    tolerant = store.get_summary(tolerate_incompatible=True)
    assert tolerant.schema_status == "unsupported_older"

    with pytest.raises(SchemaVersionUnsupportedError) as error:
        store.get_summary()

    message = str(error.value)
    assert "older than the minimum supported" in message
    assert "Upgrade Ody or restore a supported database" in message
    assert "Run the Ody migration command" not in message


def test_future_schema_advises_upgrade_without_migrating(store, project_root, database_path):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 99 WHERE key = 'schema_version'")

    with pytest.raises(SchemaVersionUnsupportedError) as error:
        store.get_summary()

    message = str(error.value)
    assert "Upgrade Ody" in message
    assert "migrate" not in message.lower()

    failure = public_failure(error.value)
    assert failure is not None
    assert failure.code is ErrorCode.SCHEMA_VERSION_UNSUPPORTED

    tolerant = store.get_summary(tolerate_incompatible=True)
    assert tolerant.schema_status == "unsupported_newer"


def test_v5_summary_reports_upgrade_available_and_keeps_records_readable(
    store, project_root, database_path
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 5 WHERE key = 'schema_version'")

    strict = store.get_summary()
    assert strict.schema_version == 5
    assert strict.schema_status == "upgrade_available"
    assert strict.capabilities["implementation_evidence"] is False
    assert strict.capabilities["implementation_contracts"] is False
    assert strict.capabilities["request_receipts"] is False
    assert strict.capabilities["unicode_search"] is True

    tolerant = store.get_summary(tolerate_incompatible=True)
    assert tolerant.schema_version == 5
    assert tolerant.schema_status == "upgrade_available"

    page = EngineeringQueries(store).list_records()
    assert page.total == 0
    assert page.graph_revision == 0


@pytest.mark.parametrize("tolerate_incompatible", [True, False])
def test_missing_schema_version_is_reported_as_metadata_invalid(
    store, project_root, database_path, tolerate_incompatible
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("DELETE FROM metadata WHERE key = 'schema_version'")

    with pytest.raises(SchemaMetadataInvalidError) as error:
        store.get_summary(tolerate_incompatible=tolerate_incompatible)

    failure = public_failure(error.value)
    assert failure is not None
    assert failure.code is ErrorCode.SCHEMA_METADATA_INVALID


def test_non_integer_schema_version_is_reported_as_metadata_invalid(
    store, project_root, database_path
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 'seven' WHERE key = 'schema_version'")

    for tolerate_incompatible in (True, False):
        with pytest.raises(SchemaMetadataInvalidError):
            store.get_summary(tolerate_incompatible=tolerate_incompatible)


@pytest.mark.parametrize("tolerate_incompatible", [True, False])
def test_missing_graph_revision_is_reported_as_metadata_invalid(
    store, project_root, database_path, tolerate_incompatible
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("DELETE FROM metadata WHERE key = 'graph_revision'")

    with pytest.raises(SchemaMetadataInvalidError):
        store.get_summary(tolerate_incompatible=tolerate_incompatible)


def test_in_range_schema_without_a_migration_step_is_reported(
    store, project_root, database_path, monkeypatch
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 5 WHERE key = 'schema_version'")

    monkeypatch.delitem(MIGRATIONS, 5)

    with pytest.raises(SchemaMigrationMissingError) as error:
        store.get_summary()

    assert public_failure(error.value).code is ErrorCode.SCHEMA_MIGRATION_MISSING
    assert "Repair the Ody installation" in str(error.value)


def test_migrate_refuses_a_newer_database_without_writing(store, project_root, database_path):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 99 WHERE key = 'schema_version'")

    before = database_path.read_bytes()

    with pytest.raises(SchemaVersionUnsupportedError) as error:
        store.migrate_schema()

    message = str(error.value)
    assert "Upgrade Ody" in message
    assert "do not migrate" in message
    assert database_path.read_bytes() == before

    with sqlite3.connect(database_path) as connection:
        stored = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()[0]

    assert stored == 99


def test_migrate_reports_a_missing_migration_step(store, project_root, database_path, monkeypatch):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 5 WHERE key = 'schema_version'")

    monkeypatch.delitem(MIGRATIONS, 5)

    with pytest.raises(SchemaMigrationMissingError, match="Repair the Ody installation"):
        store.migrate_schema()


def test_require_schema_version_reports_missing_metadata_as_invalid(store, project_root):
    store.initialize(project_root, "ODyseAI")

    with store.connect() as connection:
        connection.execute("DELETE FROM metadata WHERE key = 'schema_version'")

        with pytest.raises(SchemaMetadataInvalidError) as error:
            require_schema_version(connection, feature="Probe feature", minimum=6)

    assert public_failure(error.value).code is ErrorCode.SCHEMA_METADATA_INVALID


def test_writable_store_enables_wal_mode_and_allows_concurrent_reader(store, project_root):
    store.initialize(project_root, "ODyseAI")
    with store.connect(require_schema=True) as connection:
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    reader = ProjectStore(store.database_path, read_only=True)
    with store.connect(require_schema=True) as writer_conn:
        writer_conn.execute("BEGIN IMMEDIATE")
        assert reader.get_summary().project == "ODyseAI"
