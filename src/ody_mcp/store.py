import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .migrations import (
    CURRENT_SCHEMA_VERSION,
    MINIMUM_SUPPORTED_SCHEMA_VERSION,
    MigrationError,
    get_schema_version,
    migrate,
)
from .models import ProjectIdentity, ProjectSummary
from .version import application_version, build_identity


def schema_status_for(version: int) -> str:
    if version == CURRENT_SCHEMA_VERSION:
        return "current"
    if MINIMUM_SUPPORTED_SCHEMA_VERSION <= version < CURRENT_SCHEMA_VERSION:
        return "upgrade_available"
    if version < MINIMUM_SUPPORTED_SCHEMA_VERSION:
        return "unsupported_older"
    return "unsupported_newer"


def _capabilities_for(schema_version: int) -> dict[str, bool]:
    return {
        "approval_preview": True,
        "canonical_record_decoding": True,
        "impact_prioritisation": True,
        "public_error_vocabulary": True,
        "request_receipts": schema_version >= 8,
        "implementation_evidence": schema_version >= 6,
        "implementation_contracts": schema_version >= 7,
        "unicode_search": False,
    }


class ProjectStoreError(Exception):
    pass


class ProjectNotFoundError(ProjectStoreError):
    pass


class ProjectMismatchError(ProjectStoreError):
    pass


class SchemaUpgradeRequiredError(ProjectStoreError):
    pass


class SchemaVersionUnsupportedError(ProjectStoreError):
    pass


class SchemaMigrationMissingError(ProjectStoreError):
    pass


class SchemaMetadataInvalidError(ProjectStoreError):
    pass


class ProjectStore:
    def __init__(self, database_path: Path):
        self.database_path = database_path.expanduser().resolve()

    @contextmanager
    def connect(
        self,
        *,
        create: bool = False,
        require_schema: bool = False,
    ):
        if create:
            connection = sqlite3.connect(self.database_path)
        else:
            connection = sqlite3.connect(
                f"{self.database_path.as_uri()}?mode=rw",
                uri=True,
            )

        connection.row_factory = sqlite3.Row

        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")

            with connection:
                if require_schema:
                    self._validate_schema(connection)

                yield connection
        finally:
            connection.close()

    def initialize(
        self,
        repository_root: Path,
        name: str,
    ) -> ProjectIdentity:
        repository_root = repository_root.expanduser().resolve()

        if not repository_root.is_dir():
            raise ProjectStoreError(
                f"Project directory does not exist: {repository_root}"
            )

        if not name.strip():
            raise ProjectStoreError("Project name cannot be empty.")

        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with self.connect(create=True) as connection:
            connection.execute("BEGIN IMMEDIATE")

            connection.execute("""
                CREATE TABLE IF NOT EXISTS project (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    id TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    repository_root TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
                )
            """)

            existing = connection.execute(
                "SELECT * FROM project WHERE singleton = 1"
            ).fetchone()

            if existing is not None:
                if existing["repository_root"] != str(repository_root):
                    raise ProjectMismatchError(
                        "Database belongs to a different project."
                    )

                self._validate_schema(connection)

                return self._to_identity(existing)

            project = ProjectIdentity(
                id=str(uuid4()),
                name=name.strip(),
                repository_root=str(repository_root),
                created_at=datetime.now(UTC).isoformat(),
            )

            connection.execute(
                """
                INSERT INTO project (
                    singleton,
                    id,
                    name,
                    repository_root,
                    created_at
                )
                VALUES (1, ?, ?, ?, ?)
                """,
                (
                    project.id,
                    project.name,
                    project.repository_root,
                    project.created_at,
                ),
            )

            connection.executemany(
                "INSERT INTO metadata (key, value) VALUES (?, ?)",
                [
                    ("schema_version", 1),
                    ("graph_revision", 0),
                ],
            )

            migrate(connection)

            return project

    def _validate_schema(
        self,
        connection: sqlite3.Connection,
    ) -> None:
        version = get_schema_version(connection)

        message = (
            f"Database schema version {version} is incompatible "
            f"with this server. The current version is {CURRENT_SCHEMA_VERSION}. "
            "Run the Ody migration command."
        )

        if version > CURRENT_SCHEMA_VERSION:
            raise SchemaVersionUnsupportedError(message)

        if version < MINIMUM_SUPPORTED_SCHEMA_VERSION:
            raise SchemaUpgradeRequiredError(message)

    def migrate_schema(self) -> int:
        if not self.database_path.is_file():
            raise ProjectNotFoundError("Project database has not been initialized.")

        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            project = connection.execute(
                """
                SELECT id
                FROM project
                WHERE singleton = 1
                """
            ).fetchone()

            if project is None:
                raise ProjectNotFoundError("Project identity does not exist.")

            return migrate(connection)

    @staticmethod
    def _to_identity(row) -> ProjectIdentity:
        return ProjectIdentity(
            id=row["id"],
            name=row["name"],
            repository_root=row["repository_root"],
            created_at=row["created_at"],
        )

    def get_summary(self, tolerate_incompatible: bool = False) -> ProjectSummary:
        if not self.database_path.is_file():
            raise ProjectNotFoundError("Project database has not been initialized.")

        with self.connect() as connection:
            connection.execute("BEGIN")

            if tolerate_incompatible:
                version = self._read_tolerant_schema_version(connection)
            else:
                self._validate_schema(connection)
                version = get_schema_version(connection)

            try:
                project = connection.execute(
                    "SELECT * FROM project WHERE singleton = 1"
                ).fetchone()
            except sqlite3.Error as error:
                if not tolerate_incompatible:
                    raise
                raise SchemaMetadataInvalidError(
                    "Project identity is unreadable."
                ) from error

            if project is None:
                raise ProjectNotFoundError("Project identity does not exist.")

            if tolerate_incompatible:
                graph_revision = self._read_tolerant_graph_revision(connection)
            else:
                revision = connection.execute(
                    """
                    SELECT value FROM metadata
                    WHERE key = 'graph_revision'
                    """
                ).fetchone()

                if revision is None:
                    raise ProjectStoreError("Graph revision does not exist.")

                graph_revision = revision["value"]

            return ProjectSummary(
                project_id=project["id"],
                project=project["name"],
                status="initialized",
                repository_root=project["repository_root"],
                schema_version=version,
                graph_revision=graph_revision,
                schema_status=schema_status_for(version),
                supported_schema_versions={
                    "minimum": MINIMUM_SUPPORTED_SCHEMA_VERSION,
                    "current": CURRENT_SCHEMA_VERSION,
                },
                ody_version=application_version(),
                build_identity=build_identity(),
                capabilities=_capabilities_for(version),
            )

    @staticmethod
    def _read_tolerant_schema_version(connection: sqlite3.Connection) -> int:
        try:
            return get_schema_version(connection)
        except (MigrationError, ValueError, TypeError, sqlite3.Error) as error:
            raise SchemaMetadataInvalidError(
                "Database schema metadata is invalid."
            ) from error

    @staticmethod
    def _read_tolerant_graph_revision(connection: sqlite3.Connection) -> int:
        try:
            revision = connection.execute(
                """
                SELECT value FROM metadata
                WHERE key = 'graph_revision'
                """
            ).fetchone()

            if revision is None:
                raise SchemaMetadataInvalidError("Graph revision does not exist.")

            return int(revision["value"])
        except SchemaMetadataInvalidError:
            raise
        except (ValueError, TypeError, sqlite3.Error) as error:
            raise SchemaMetadataInvalidError("Graph revision is invalid.") from error
