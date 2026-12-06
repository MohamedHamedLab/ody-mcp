import sqlite3

CURRENT_SCHEMA_VERSION = 5


class MigrationError(Exception):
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


MIGRATIONS = {
    1: migrate_v1_to_v2,
    2: migrate_v2_to_v3,
    3: migrate_v3_to_v4,
    4: migrate_v4_to_v5,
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

    return int(row[0])


def migrate(connection: sqlite3.Connection) -> int:
    version = get_schema_version(connection)

    if version < 1 or version > CURRENT_SCHEMA_VERSION:
        raise MigrationError(f"Unsupported database schema version: {version}")

    while version < CURRENT_SCHEMA_VERSION:
        migration = MIGRATIONS.get(version)

        if migration is None:
            raise MigrationError(f"No migration available from version {version}.")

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
