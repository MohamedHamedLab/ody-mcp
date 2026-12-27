import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .migrations import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    MINIMUM_SUPPORTED_SCHEMA_VERSION,
    MigrationError,
    MigrationStepMissingError,
    get_schema_version,
    migrate,
)
from .models import ProjectIdentity, ProjectSummary
from .version import application_version, build_identity


def _ody_casefold(value: str | None) -> str | None:
    if value is None:
        return None
    return unicodedata.normalize("NFC", value).casefold()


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
        "contract_revisions": schema_version >= 12,
        "contract_validation": schema_version >= 12,
        "contract_scope_check": schema_version >= 15,
        "implementation_candidates": schema_version >= 16,
        "implementation_checkpoints": schema_version >= 18,
        "checkpoint_withdrawal": schema_version >= 21,
        "implementation_reviews": schema_version >= 19,
        "acceptance_readiness": schema_version >= 19,
        "implementation_acceptance": schema_version >= 20,
        "engineering_handoff": schema_version >= 17,
        "proposal_withdrawal": schema_version >= 10,
        "unicode_search": True,
    }


class ProjectStoreError(Exception):
    pass


class ReadOnlyStoreError(ProjectStoreError):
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
    def __init__(self, database_path: Path, read_only: bool = False):
        self.database_path = database_path.expanduser().resolve()
        self.read_only = read_only

    @contextmanager
    def connect(
        self,
        *,
        create: bool = False,
        require_schema: bool = False,
    ):
        if create and self.read_only:
            raise ReadOnlyStoreError(
                "This store is read-only and cannot create or write to the database."
            )

        if create:
            connection = sqlite3.connect(self.database_path)
        elif self.read_only:
            connection = sqlite3.connect(
                f"{self.database_path.as_uri()}?mode=ro",
                uri=True,
            )
        else:
            connection = sqlite3.connect(
                f"{self.database_path.as_uri()}?mode=rw",
                uri=True,
            )

        connection.row_factory = sqlite3.Row
        connection.create_function("ody_casefold", 1, _ody_casefold, deterministic=True)

        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")

            if self.read_only:
                connection.execute("PRAGMA query_only = ON")
            else:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = NORMAL")

            with connection:
                if require_schema:
                    self._validate_schema(connection)

                yield connection
        except sqlite3.OperationalError as error:
            message = str(error).lower()
            if "readonly" in message or "read-only" in message:
                raise ReadOnlyStoreError(
                    "This store is read-only and cannot write to the database."
                ) from error
            raise
        finally:
            connection.close()

    def initialize(
        self,
        repository_root: Path,
        name: str,
    ) -> ProjectIdentity:
        repository_root = repository_root.expanduser().resolve()

        if not repository_root.is_dir():
            raise ProjectStoreError(f"Project directory does not exist: {repository_root}")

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

            existing = connection.execute("SELECT * FROM project WHERE singleton = 1").fetchone()

            if existing is not None:
                if existing["repository_root"] != str(repository_root):
                    raise ProjectMismatchError("Database belongs to a different project.")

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
        version = _read_schema_version(connection)

        if version > CURRENT_SCHEMA_VERSION:
            raise SchemaVersionUnsupportedError(
                f"Database schema version {version} is newer than this Ody "
                f"release supports (current version {CURRENT_SCHEMA_VERSION}). "
                "Upgrade Ody to use this database."
            )

        if version < MINIMUM_SUPPORTED_SCHEMA_VERSION:
            raise SchemaVersionUnsupportedError(
                f"Database schema version {version} is older than the minimum "
                f"supported version {MINIMUM_SUPPORTED_SCHEMA_VERSION}. "
                "Upgrade Ody or restore a supported database."
            )

        if version < CURRENT_SCHEMA_VERSION and MIGRATIONS.get(version) is None:
            raise SchemaMigrationMissingError(
                f"No migration is available from schema version {version}. "
                "Repair the Ody installation."
            )

    def migrate_schema(self) -> int:
        if not self.database_path.is_file():
            raise ProjectNotFoundError("Project database has not been initialized.")

        with self.connect() as connection:
            # Replacing the contract parent table requires SQLite's table rebuild
            # procedure. Validate every key before the transaction can commit.
            if not self.read_only:
                connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute("BEGIN IMMEDIATE")

            version = _read_schema_version(connection)

            if version > CURRENT_SCHEMA_VERSION:
                raise SchemaVersionUnsupportedError(
                    f"Database schema version {version} is newer than this Ody "
                    f"release supports (current version {CURRENT_SCHEMA_VERSION}). "
                    "Upgrade Ody; do not migrate this database."
                )

            project = connection.execute(
                """
                SELECT id
                FROM project
                WHERE singleton = 1
                """
            ).fetchone()

            if project is None:
                raise ProjectNotFoundError("Project identity does not exist.")

            try:
                version = migrate(connection)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ProjectStoreError(
                        "Database upgrade failed its foreign-key integrity check."
                    )
                return version
            except MigrationStepMissingError as error:
                raise SchemaMigrationMissingError(str(error)) from error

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
                version = _read_schema_version(connection)
            else:
                self._validate_schema(connection)
                version = _read_schema_version(connection)

            try:
                project = connection.execute("SELECT * FROM project WHERE singleton = 1").fetchone()
            except sqlite3.Error as error:
                if not tolerate_incompatible:
                    raise
                raise SchemaMetadataInvalidError("Project identity is unreadable.") from error

            if project is None:
                raise ProjectNotFoundError("Project identity does not exist.")

            graph_revision = _read_graph_revision(connection)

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


def _read_schema_version(connection: sqlite3.Connection) -> int:
    try:
        return get_schema_version(connection)
    except (MigrationError, ValueError, TypeError, sqlite3.Error) as error:
        raise SchemaMetadataInvalidError(
            "Database schema metadata is missing or unreadable."
        ) from error


def _read_graph_revision(connection: sqlite3.Connection) -> int:
    try:
        row = connection.execute(
            """
            SELECT value FROM metadata
            WHERE key = 'graph_revision'
            """
        ).fetchone()
    except sqlite3.Error as error:
        raise SchemaMetadataInvalidError(
            "Graph revision metadata is missing or unreadable."
        ) from error

    if row is None:
        raise SchemaMetadataInvalidError("Graph revision metadata is missing or unreadable.")

    value = row["value"]

    if not isinstance(value, int):
        raise SchemaMetadataInvalidError("Graph revision metadata is missing or unreadable.")

    return value


def require_schema_version(
    connection: sqlite3.Connection,
    *,
    feature: str,
    minimum: int,
) -> int:
    version = _read_schema_version(connection)

    if version < minimum:
        raise SchemaUpgradeRequiredError(
            f"{feature} requires schema version {minimum}; run ody-mcp migrate to enable it."
        )

    return version
