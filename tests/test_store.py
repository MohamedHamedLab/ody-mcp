import sqlite3

import pytest

from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.store import (
    ProjectMismatchError,
    ProjectStore,
    ProjectStoreError,
    SchemaUpgradeRequiredError,
    SchemaVersionUnsupportedError,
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


def test_initialize_raises_project_mismatch_for_other_root(
    store, project_root, tmp_path
):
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


def test_get_summary_rejects_unsupported_schema_version(
    store, project_root, database_path
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE metadata SET value = 999 WHERE key = 'schema_version'"
        )

    with pytest.raises(ProjectStoreError, match="schema version"):
        store.get_summary()


def test_get_summary_raises_unsupported_for_future_schema(
    store, project_root, database_path
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE metadata SET value = 999 WHERE key = 'schema_version'"
        )

    with pytest.raises(SchemaVersionUnsupportedError, match="schema version"):
        store.get_summary()


def test_get_summary_raises_upgrade_required_for_old_schema(
    store, project_root, database_path
):
    store.initialize(project_root, "ODyseAI")

    with sqlite3.connect(database_path) as connection:
        connection.execute("UPDATE metadata SET value = 4 WHERE key = 'schema_version'")

    with pytest.raises(SchemaUpgradeRequiredError, match="schema version"):
        store.get_summary()
