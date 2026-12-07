import sqlite3

CURRENT_SCHEMA_VERSION = 11
MINIMUM_SUPPORTED_SCHEMA_VERSION = 5


class MigrationError(Exception):
    pass


class MigrationStepMissingError(MigrationError):
    pass


def migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE engineering_records (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (
                kind IN (
                    'requirement',
                    'story',
                    'behavior',
                    'decision'
                )
            ),
            created_at TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE engineering_record_revisions (
            record_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),
            payload TEXT NOT NULL CHECK (json_valid(payload)),
            created_at TEXT NOT NULL,

            PRIMARY KEY (record_id, revision),

            FOREIGN KEY (record_id)
                REFERENCES engineering_records(id)
                ON DELETE RESTRICT
        )
    """)

    connection.execute("""
        CREATE INDEX idx_engineering_records_kind
        ON engineering_records(kind)
    """)


def migrate_v2_to_v3(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("""
        CREATE TABLE engineering_relationships (
            id TEXT PRIMARY KEY,

            source_id TEXT NOT NULL,
            target_id TEXT NOT NULL,

            kind TEXT NOT NULL CHECK (
                kind IN (
                    'satisfies',
                    'belongs_to',
                    'constrains',
                    'depends_on'
                )
            ),

            created_at TEXT NOT NULL,

            introduced_at_revision INTEGER NOT NULL
                CHECK (introduced_at_revision >= 1),

            retired_at_revision INTEGER,

            FOREIGN KEY (source_id)
                REFERENCES engineering_records(id)
                ON DELETE RESTRICT,

            FOREIGN KEY (target_id)
                REFERENCES engineering_records(id)
                ON DELETE RESTRICT,

            CHECK (source_id <> target_id),

            CHECK (
                retired_at_revision IS NULL
                OR retired_at_revision > introduced_at_revision
            )
        )
    """)

    connection.execute("""
        CREATE UNIQUE INDEX idx_relationship_active_unique
        ON engineering_relationships (
            source_id,
            target_id,
            kind
        )
        WHERE retired_at_revision IS NULL
    """)

    connection.execute("""
        CREATE INDEX idx_relationship_source
        ON engineering_relationships(source_id)
    """)

    connection.execute("""
        CREATE INDEX idx_relationship_target
        ON engineering_relationships(target_id)
    """)


def migrate_v3_to_v4(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("""
        CREATE TABLE change_proposals (
            id TEXT PRIMARY KEY,

            status TEXT NOT NULL CHECK (
                status IN (
                    'draft',
                    'applied',
                    'withdrawn'
                )
            ),

            current_revision INTEGER NOT NULL
                CHECK (current_revision >= 1),

            created_at TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE change_proposal_revisions (
            proposal_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),

            base_graph_revision INTEGER NOT NULL
                CHECK (base_graph_revision >= 0),

            payload TEXT NOT NULL CHECK (json_valid(payload)),
            digest TEXT NOT NULL CHECK (length(digest) = 64),

            created_at TEXT NOT NULL,

            PRIMARY KEY (proposal_id, revision),

            FOREIGN KEY (proposal_id)
                REFERENCES change_proposals(id)
                ON DELETE RESTRICT
        )
    """)

    # Proposal listing filters by lifecycle state; the composite primary
    # key already serves revision lookups by proposal.
    connection.execute("""
        CREATE INDEX idx_change_proposals_status
        ON change_proposals(status)
    """)


def migrate_v4_to_v5(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("""
        CREATE TABLE proposal_approvals (
            id TEXT PRIMARY KEY,

            proposal_id TEXT NOT NULL,
            proposal_revision INTEGER NOT NULL
                CHECK (proposal_revision >= 1),

            proposal_digest TEXT NOT NULL
                CHECK (length(proposal_digest) = 64),

            approved_by TEXT NOT NULL,
            approved_at TEXT NOT NULL,

            base_graph_revision INTEGER NOT NULL
                CHECK (base_graph_revision >= 0),

            applied_graph_revision INTEGER NOT NULL
                CHECK (applied_graph_revision >= 1),

            CHECK (
                applied_graph_revision = base_graph_revision + 1
            ),

            UNIQUE (proposal_id),

            FOREIGN KEY (proposal_id)
                REFERENCES change_proposals(id)
                ON DELETE RESTRICT,

            FOREIGN KEY (proposal_id, proposal_revision)
                REFERENCES change_proposal_revisions(
                    proposal_id,
                    revision
                )
                ON DELETE RESTRICT
        )
    """)


def migrate_v5_to_v6(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE implementation_evidence (
            id TEXT PRIMARY KEY,
            record_id TEXT NOT NULL,
            record_revision INTEGER NOT NULL CHECK (record_revision >= 1),
            source_commit TEXT NOT NULL CHECK (length(source_commit) IN (40, 64)),
            payload TEXT NOT NULL CHECK (json_valid(payload)),
            recorded_at TEXT NOT NULL,

            FOREIGN KEY (record_id, record_revision)
                REFERENCES engineering_record_revisions(record_id, revision)
                ON DELETE RESTRICT
        )
    """)
    connection.execute("""
        CREATE INDEX idx_implementation_evidence_revision
        ON implementation_evidence(record_id, record_revision, recorded_at, id)
    """)


def migrate_v6_to_v7(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE implementation_contracts (
            id TEXT PRIMARY KEY,
            proposal_id TEXT NOT NULL,
            scope_digest TEXT NOT NULL CHECK (length(scope_digest) = 64),
            payload TEXT NOT NULL CHECK (json_valid(payload)),
            UNIQUE (proposal_id, scope_digest),
            FOREIGN KEY (proposal_id) REFERENCES proposal_approvals(proposal_id)
        )
    """)
    connection.execute("""
        ALTER TABLE implementation_evidence
        ADD COLUMN contract_id TEXT REFERENCES implementation_contracts(id)
    """)
    connection.execute("""
        CREATE INDEX idx_implementation_evidence_contract
        ON implementation_evidence(contract_id, source_commit, record_id)
    """)


def migrate_v7_to_v8(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE request_receipts (
            request_id TEXT PRIMARY KEY NOT NULL,
            operation TEXT NOT NULL,
            request_digest TEXT NOT NULL CHECK (length(request_digest) = 64),
            result_payload TEXT NOT NULL CHECK (json_valid(result_payload)),
            created_at TEXT NOT NULL
        )
    """)


def migrate_v8_to_v9(connection: sqlite3.Connection) -> None:
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(engineering_record_revisions)")
    }

    if "graph_revision" not in columns:
        connection.execute("""
            ALTER TABLE engineering_record_revisions
            ADD COLUMN graph_revision INTEGER
        """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_engineering_record_revisions_graph_revision
        ON engineering_record_revisions(record_id, graph_revision)
    """)


def migrate_v9_to_v10(connection: sqlite3.Connection) -> None:
    # Older simulations may already carry the columns; adding a column is
    # the only effect, so skip those already present.
    columns = {row[1] for row in connection.execute("PRAGMA table_info(change_proposals)")}

    for name in ("withdrawn_at", "withdrawn_by", "withdrawn_reason"):
        if name not in columns:
            connection.execute(f"ALTER TABLE change_proposals ADD COLUMN {name} TEXT")


def migrate_v10_to_v11(connection: sqlite3.Connection) -> None:
    # Execution scope is additive and queryable. The contract payload remains
    # the source of truth; NULL means the scope was not recorded, not empty.
    columns = {row[1] for row in connection.execute("PRAGMA table_info(implementation_contracts)")}

    if "baseline_commit" not in columns:
        connection.execute("ALTER TABLE implementation_contracts ADD COLUMN baseline_commit TEXT")

    if "allowed_paths" not in columns:
        connection.execute("ALTER TABLE implementation_contracts ADD COLUMN allowed_paths TEXT")


MIGRATIONS = {
    1: migrate_v1_to_v2,
    2: migrate_v2_to_v3,
    3: migrate_v3_to_v4,
    4: migrate_v4_to_v5,
    5: migrate_v5_to_v6,
    6: migrate_v6_to_v7,
    7: migrate_v7_to_v8,
    8: migrate_v8_to_v9,
    9: migrate_v9_to_v10,
    10: migrate_v10_to_v11,
}


def get_schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        """
        SELECT value
        FROM metadata
        WHERE key = 'schema_version'
        """
    ).fetchone()

    if row is None:
        raise MigrationError("Database schema version is missing.")

    value = row[0]

    if not isinstance(value, int):
        raise MigrationError("Database schema version is not an integer.")

    return value


def migrate(connection: sqlite3.Connection) -> int:
    version = get_schema_version(connection)

    if version > CURRENT_SCHEMA_VERSION:
        raise MigrationError(
            f"Database schema version {version} is newer than this Ody release "
            f"supports (current version {CURRENT_SCHEMA_VERSION}). "
            "Upgrade Ody; do not migrate this database."
        )

    if version < 1:
        raise MigrationError(f"Unsupported database schema version: {version}")

    while version < CURRENT_SCHEMA_VERSION:
        migration = MIGRATIONS.get(version)

        if migration is None:
            raise MigrationStepMissingError(
                f"No migration is available from schema version {version}. "
                "Repair the Ody installation."
            )

        migration(connection)

        version += 1

        connection.execute(
            """
            UPDATE metadata
            SET value = ?
            WHERE key = 'schema_version'
            """,
            (version,),
        )

    return version
