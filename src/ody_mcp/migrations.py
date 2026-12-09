import json
import sqlite3

from .contract_digest import contract_payload_digest

CURRENT_SCHEMA_VERSION = 22
MINIMUM_SUPPORTED_SCHEMA_VERSION = 5

# Before schema 18 a checkpoint had no plan and no owner approval. The upgrade
# records that fact honestly: every pre-existing row gets this exact minimal
# valid plan instead of fabricated responsibilities, files or checks. The
# canonical form (sorted keys, compact separators) is also the document a
# legacy row keeps forever; no agent can approve it as a behaviour plan.
LEGACY_CHECKPOINT_PLAN_JSON = (
    '{"approach":"No structured plan was captured: this checkpoint predates the '
    'schema-18 plan requirement.","checks":[],"decisions_needed":[],"exclusions":[],'
    '"files":[],"functions":[],"new_concepts":[],"responsibilities":[],"risks":[]}'
)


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


def migrate_v11_to_v12(connection: sqlite3.Connection) -> None:
    # Contracts gain a revision sequence. Every existing contract becomes
    # revision 1 of its own history. The digest is derived from the stored
    # payload with the same canonical function used when loading contracts, so
    # a pre-existing payload keeps its exact bytes and a stable digest. If any
    # row cannot be digested, the whole migration fails rather than writing a
    # placeholder.
    columns = {row[1] for row in connection.execute("PRAGMA table_info(implementation_contracts)")}

    if "current_revision" not in columns:
        connection.execute(
            "ALTER TABLE implementation_contracts "
            "ADD COLUMN current_revision INTEGER NOT NULL DEFAULT 1"
        )

    connection.execute("""
        CREATE TABLE IF NOT EXISTS implementation_contract_revisions (
            contract_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),
            payload TEXT NOT NULL CHECK (json_valid(payload)),
            digest TEXT NOT NULL CHECK (length(digest) = 64),
            state TEXT NOT NULL CHECK (state IN ('draft', 'authorized')),
            rationale TEXT,
            created_at TEXT NOT NULL,

            PRIMARY KEY (contract_id, revision),

            FOREIGN KEY (contract_id)
                REFERENCES implementation_contracts(id)
                ON DELETE RESTRICT
        )
    """)

    rows = connection.execute(
        "SELECT id, payload FROM implementation_contracts ORDER BY id"
    ).fetchall()

    for contract_id, payload in rows:
        already = connection.execute(
            """
            SELECT 1
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = 1
            """,
            (contract_id,),
        ).fetchone()
        if already is not None:
            continue

        try:
            authorized_at = json.loads(payload)["authorized_at"]
            if not isinstance(authorized_at, str):
                raise ValueError("authorized_at is not a timestamp string")
            digest = contract_payload_digest(payload)
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationError(
                f"Cannot backfill implementation contract {contract_id}: {error}"
            ) from error

        connection.execute(
            """
            INSERT INTO implementation_contract_revisions (
                contract_id, revision, payload, digest, state, rationale, created_at
            )
            VALUES (?, 1, ?, ?, 'authorized', NULL, ?)
            """,
            (contract_id, payload, digest, authorized_at),
        )


def migrate_v12_to_v13(connection: sqlite3.Connection) -> None:
    # Revision-table columns become authoritative for authorisation
    # attribution. Revision 1 is backfilled from the attribution already
    # recorded in its implementation-contract payload; the payload itself and
    # its digest are never rewritten. Draft revisions keep NULL attribution.
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
    }

    for name, declaration in (
        ("authorized_by", "TEXT"),
        ("authorized_at", "TEXT"),
        ("authorized_graph_revision", "INTEGER"),
    ):
        if name not in columns:
            connection.execute(
                f"ALTER TABLE implementation_contract_revisions ADD COLUMN {name} {declaration}"
            )

    rows = connection.execute(
        """
        SELECT contract_id, payload
        FROM implementation_contract_revisions
        WHERE revision = 1 AND authorized_by IS NULL
        ORDER BY contract_id
        """
    ).fetchall()

    for contract_id, payload in rows:
        try:
            document = json.loads(payload)
            authorized_by = document["authorized_by"]
            authorized_at = document["authorized_at"]
            authorized_graph_revision = document["authorized_graph_revision"]

            if not isinstance(authorized_by, str) or not authorized_by.strip():
                raise ValueError("authorized_by is not a non-empty string")
            if not isinstance(authorized_at, str):
                raise ValueError("authorized_at is not a timestamp string")
            if not isinstance(authorized_graph_revision, int) or isinstance(
                authorized_graph_revision, bool
            ):
                raise ValueError("authorized_graph_revision is not an integer")
        except (KeyError, TypeError, ValueError) as error:
            raise MigrationError(
                f"Cannot backfill implementation contract revision {contract_id}@1: {error}"
            ) from error

        connection.execute(
            """
            UPDATE implementation_contract_revisions
            SET authorized_by = ?,
                authorized_at = ?,
                authorized_graph_revision = ?
            WHERE contract_id = ? AND revision = 1 AND authorized_by IS NULL
            """,
            (
                authorized_by,
                authorized_at,
                authorized_graph_revision,
                contract_id,
            ),
        )


def migrate_v13_to_v14(connection: sqlite3.Connection) -> None:
    # Revocation is a state transition, not a deletion. The revision state CHECK
    # must widen from ('draft', 'authorized') to four states; SQLite cannot
    # alter a CHECK constraint in place, so this migration rebuilds the table.
    # Every row keeps its exact contract_id, revision, payload, digest, state,
    # rationale, created_at and authorisation attribution. The new revocation
    # and supersession columns are NULL: nothing is backfilled, because no
    # revision was revoked or superseded before this schema existed.
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
    }

    if "revoked_by" in columns:
        return

    # Auto-created indexes have no SQL and are rebuilt with the table. Any
    # explicit index on the revision table is recreated after the rename.
    indexes = connection.execute(
        """
        SELECT name, sql
        FROM sqlite_master
        WHERE type = 'index'
          AND tbl_name = 'implementation_contract_revisions'
          AND sql IS NOT NULL
        ORDER BY name
        """
    ).fetchall()

    connection.execute("""
        CREATE TABLE implementation_contract_revisions_v14 (
            contract_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),
            payload TEXT NOT NULL CHECK (json_valid(payload)),
            digest TEXT NOT NULL CHECK (length(digest) = 64),
            state TEXT NOT NULL CHECK (
                state IN ('draft', 'authorized', 'revoked', 'superseded')
            ),
            rationale TEXT,
            created_at TEXT NOT NULL,
            authorized_by TEXT,
            authorized_at TEXT,
            authorized_graph_revision INTEGER,
            revoked_by TEXT,
            revoked_at TEXT,
            revocation_reason TEXT,
            superseded_by_revision INTEGER,

            PRIMARY KEY (contract_id, revision),

            FOREIGN KEY (contract_id)
                REFERENCES implementation_contracts(id)
                ON DELETE RESTRICT
        )
    """)

    connection.execute("""
        INSERT INTO implementation_contract_revisions_v14 (
            contract_id, revision, payload, digest, state, rationale, created_at,
            authorized_by, authorized_at, authorized_graph_revision,
            revoked_by, revoked_at, revocation_reason, superseded_by_revision
        )
        SELECT
            contract_id, revision, payload, digest, state, rationale, created_at,
            authorized_by, authorized_at, authorized_graph_revision,
            NULL, NULL, NULL, NULL
        FROM implementation_contract_revisions
    """)

    connection.execute("DROP TABLE implementation_contract_revisions")
    connection.execute(
        "ALTER TABLE implementation_contract_revisions_v14 "
        "RENAME TO implementation_contract_revisions"
    )

    for _name, sql in indexes:
        connection.execute(sql)


def migrate_v14_to_v15(connection: sqlite3.Connection) -> None:
    # Baseline facts describe an authorization, not a draft. They live on the
    # revision row so a later scope check can distinguish the owner's
    # pre-existing edits from the implementer's. Existing rows keep whatever
    # the payload already says about its baseline; repository identity, dirty
    # state and capture time stay unknown rather than being fabricated.
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
    }

    if "baseline_captured_at" in columns:
        return

    for name, declaration in (
        ("repository_root", "TEXT"),
        ("baseline_commit", "TEXT"),
        (
            "baseline_dirty",
            "INTEGER CHECK (baseline_dirty IN (0, 1))",
        ),
        (
            "baseline_dirty_paths",
            "TEXT CHECK (baseline_dirty_paths IS NULL OR json_valid(baseline_dirty_paths))",
        ),
        ("baseline_captured_at", "TEXT"),
    ):
        if name not in columns:
            connection.execute(
                f"ALTER TABLE implementation_contract_revisions ADD COLUMN {name} {declaration}"
            )

    connection.execute("""
        UPDATE implementation_contract_revisions
        SET baseline_commit = json_extract(payload, '$.scope.baseline_commit')
        WHERE baseline_commit IS NULL
          AND json_extract(payload, '$.scope.baseline_commit') IS NOT NULL
    """)


def migrate_v15_to_v16(connection: sqlite3.Connection) -> None:
    # An implementation candidate names one immutable commit under one exact
    # contract revision. Registration is append-only: the row stores the scope
    # verdict computed at that commit and is never updated or deleted. Nothing
    # is backfilled, because no candidate existed before this schema existed.
    connection.execute("""
        CREATE TABLE implementation_candidates (
            id TEXT PRIMARY KEY NOT NULL,
            contract_id TEXT NOT NULL,
            contract_revision INTEGER NOT NULL CHECK (contract_revision >= 1),
            baseline_commit TEXT NOT NULL,
            candidate_commit TEXT NOT NULL,
            scope_verdict TEXT NOT NULL CHECK (scope_verdict IN ('clean','violations','unchecked')),
            scope_summary TEXT NOT NULL CHECK (json_valid(scope_summary)),
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            digest TEXT NOT NULL CHECK (length(digest) = 64),
            UNIQUE (contract_id, contract_revision, candidate_commit),
            FOREIGN KEY (contract_id) REFERENCES implementation_contracts(id) ON DELETE RESTRICT
        )
    """)


def migrate_v16_to_v17(connection: sqlite3.Connection) -> None:
    # A checkpoint is one coherent unit of authorised work under one exact
    # contract revision, not a log of every code edit. Completion is not
    # acceptance: it records only that the implementer finished the unit.
    # Before schema 20 no owner acceptance was recorded; completion is not
    # acceptance. Events are append-only and have no
    # public edit or delete path. Nothing is backfilled, because no checkpoint
    # existed before this schema existed.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS implementation_checkpoints (
            -- Completion is not acceptance and never implies owner approval.
            id TEXT PRIMARY KEY NOT NULL,
            contract_id TEXT NOT NULL,
            contract_revision INTEGER NOT NULL CHECK (contract_revision >= 1),
            title TEXT NOT NULL,
            objective TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('open','in_progress','blocked','candidate_ready','completed')
            ),
            candidate_id TEXT,
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,

            FOREIGN KEY (contract_id)
                REFERENCES implementation_contracts(id)
                ON DELETE RESTRICT,

            FOREIGN KEY (candidate_id)
                REFERENCES implementation_candidates(id)
                ON DELETE RESTRICT
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS implementation_checkpoint_events (
            id TEXT PRIMARY KEY NOT NULL,
            checkpoint_id TEXT NOT NULL,
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            kind TEXT NOT NULL CHECK (
                kind IN (
                    'progress',
                    'blocker',
                    'blocker_resolved',
                    'candidate_attached',
                    'verification_recorded',
                    'note'
                )
            ),
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL,

            UNIQUE (checkpoint_id, sequence),

            FOREIGN KEY (checkpoint_id)
                REFERENCES implementation_checkpoints(id)
                ON DELETE RESTRICT
        )
    """)


def migrate_v17_to_v18(connection: sqlite3.Connection) -> None:
    # A checkpoint now starts proposed with a structured plan and owner
    # approval attribution. SQLite cannot widen the status CHECK in place, so
    # this migration rebuilds the table exactly as v13 -> v14 rebuilt the
    # contract revisions. Every old column keeps its exact value and both
    # foreign keys stay in place.
    #
    # Pre-existing rows get the same honest placeholder plan: no plan existed
    # before schema 18, so the row says so rather than inventing
    # responsibilities, files or checks. ``approved_by`` and ``approved_at``
    # stay NULL and statuses are unchanged. Legacy rows are deliberately not
    # validated against the behaviour-contract non-empty files/checks rule;
    # they were created under schema 17, before that rule existed.
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(implementation_checkpoints)")
    }

    if "plan" in columns:
        return

    # Event rows reference checkpoints, so the parent cannot be dropped while
    # the old event table exists. Both tables are rebuilt together and every
    # explicit index is recreated afterwards. Data is copied with explicit
    # column lists; no row is edited.
    indexes = connection.execute(
        """
        SELECT name, sql
        FROM sqlite_master
        WHERE type = 'index'
          AND tbl_name IN ('implementation_checkpoints', 'implementation_checkpoint_events')
          AND sql IS NOT NULL
        ORDER BY name
        """
    ).fetchall()

    connection.execute("""
        CREATE TABLE implementation_checkpoints_v18 (
            -- Completion is not acceptance and never implies owner approval.
            id TEXT PRIMARY KEY NOT NULL,
            contract_id TEXT NOT NULL,
            contract_revision INTEGER NOT NULL CHECK (contract_revision >= 1),
            title TEXT NOT NULL,
            objective TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN (
                    'proposed',
                    'open',
                    'in_progress',
                    'blocked',
                    'candidate_ready',
                    'completed'
                )
            ),
            plan TEXT NOT NULL CHECK (json_valid(plan)),
            approved_by TEXT,
            approved_at TEXT,
            candidate_id TEXT,
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,

            FOREIGN KEY (contract_id)
                REFERENCES implementation_contracts(id)
                ON DELETE RESTRICT,

            FOREIGN KEY (candidate_id)
                REFERENCES implementation_candidates(id)
                ON DELETE RESTRICT
        )
    """)

    connection.execute("""
        CREATE TABLE implementation_checkpoint_events_v18 (
            id TEXT PRIMARY KEY NOT NULL,
            checkpoint_id TEXT NOT NULL,
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            kind TEXT NOT NULL CHECK (
                kind IN (
                    'progress',
                    'blocker',
                    'blocker_resolved',
                    'candidate_attached',
                    'verification_recorded',
                    'note'
                )
            ),
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL,

            UNIQUE (checkpoint_id, sequence),

            FOREIGN KEY (checkpoint_id)
                REFERENCES implementation_checkpoints_v18(id)
                ON DELETE RESTRICT
        )
    """)

    connection.execute(
        """
        INSERT INTO implementation_checkpoints_v18 (
            id, contract_id, contract_revision, title, objective, status,
            plan, approved_by, approved_at, candidate_id, created_at,
            created_by, updated_at
        )
        SELECT
            id, contract_id, contract_revision, title, objective, status,
            ?, NULL, NULL, candidate_id, created_at, created_by, updated_at
        FROM implementation_checkpoints
        """,
        (LEGACY_CHECKPOINT_PLAN_JSON,),
    )

    connection.execute("""
        INSERT INTO implementation_checkpoint_events_v18 (
            id, checkpoint_id, sequence, kind, body, created_at, created_by
        )
        SELECT
            id, checkpoint_id, sequence, kind, body, created_at, created_by
        FROM implementation_checkpoint_events
    """)

    connection.execute("DROP TABLE implementation_checkpoint_events")
    connection.execute("DROP TABLE implementation_checkpoints")
    connection.execute(
        "ALTER TABLE implementation_checkpoints_v18 RENAME TO implementation_checkpoints"
    )
    connection.execute(
        "ALTER TABLE implementation_checkpoint_events_v18 "
        "RENAME TO implementation_checkpoint_events"
    )

    for _name, sql in indexes:
        connection.execute(sql)


def migrate_v18_to_v19(connection: sqlite3.Connection) -> None:
    # A review binds to one exact implementation candidate; a finding belongs to
    # one review and moves through a small lifecycle. Neither table is
    # backfilled: no review or finding existed before schema 19, so existing
    # databases gain two empty tables. The graph revision is not touched.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS implementation_reviews (
            id TEXT PRIMARY KEY NOT NULL,
            candidate_id TEXT NOT NULL,
            contract_id TEXT NOT NULL,
            contract_revision INTEGER NOT NULL CHECK (contract_revision >= 1),
            review_type TEXT NOT NULL CHECK (
                review_type IN (
                    'correctness','architecture','tests','security',
                    'maintainability','usability'
                )
            ),
            reviewer TEXT NOT NULL,
            notes TEXT NOT NULL,
            reviewed_at TEXT NOT NULL,
            FOREIGN KEY (candidate_id)
                REFERENCES implementation_candidates(id)
                ON DELETE RESTRICT
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS implementation_findings (
            id TEXT PRIMARY KEY NOT NULL,
            review_id TEXT NOT NULL,
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            severity TEXT NOT NULL CHECK (
                severity IN ('critical','high','medium','low','advisory')
            ),
            blocking INTEGER NOT NULL CHECK (blocking IN (0, 1)),
            status TEXT NOT NULL CHECK (
                status IN (
                    'open','resolution_proposed','resolved',
                    'accepted_risk','not_applicable'
                )
            ),
            subject_kind TEXT NOT NULL CHECK (
                subject_kind IN ('record','criterion','file','symbol','evidence','other')
            ),
            subject_ref TEXT NOT NULL,
            description TEXT NOT NULL,
            expected TEXT NOT NULL,
            actual TEXT NOT NULL,
            reproduction TEXT,
            evidence_refs TEXT NOT NULL CHECK (json_valid(evidence_refs)),
            raised_by TEXT NOT NULL,
            raised_at TEXT NOT NULL,
            resolution_proposed_by TEXT,
            resolution_proposed_at TEXT,
            resolution_note TEXT,
            closed_by TEXT,
            closed_at TEXT,
            closure_note TEXT,
            accepted_risk_reason TEXT,
            accepted_risk_scope TEXT,
            accepted_risk_until TEXT,
            UNIQUE (review_id, sequence),
            FOREIGN KEY (review_id)
                REFERENCES implementation_reviews(id)
                ON DELETE RESTRICT
        )
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_implementation_reviews_candidate
        ON implementation_reviews(candidate_id, reviewed_at, id)
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_implementation_findings_review
        ON implementation_findings(review_id, sequence)
    """)


def migrate_v19_to_v20(connection: sqlite3.Connection) -> None:
    # An acceptance is the owner's judgement about one exact candidate. It is
    # append-only: one row per candidate, never updated or deleted. The row
    # pins the facts it was given and binds to a digest. Nothing is backfilled:
    # no acceptance existed before schema 20, so existing databases gain one
    # empty table. The graph revision is not touched.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS implementation_acceptances (
            id TEXT PRIMARY KEY NOT NULL,
            candidate_id TEXT NOT NULL,
            contract_id TEXT NOT NULL,
            contract_revision INTEGER NOT NULL CHECK (contract_revision >= 1),
            checkpoint_id TEXT,
            accepted_by TEXT NOT NULL,
            accepted_at TEXT NOT NULL,
            note TEXT NOT NULL,
            accepted_risk_finding_ids TEXT NOT NULL
                CHECK (json_valid(accepted_risk_finding_ids)),
            pinned TEXT NOT NULL CHECK (json_valid(pinned)),
            readiness_digest TEXT NOT NULL CHECK (length(readiness_digest) = 64),
            digest TEXT NOT NULL CHECK (length(digest) = 64),
            UNIQUE (candidate_id),
            FOREIGN KEY (candidate_id)
                REFERENCES implementation_candidates(id)
                ON DELETE RESTRICT,
            FOREIGN KEY (checkpoint_id)
                REFERENCES implementation_checkpoints(id)
                ON DELETE RESTRICT
        )
    """)


def migrate_v20_to_v21(connection: sqlite3.Connection) -> None:
    # Rebuild the checkpoint CHECK constraints and their two dependent tables.
    # Keep the original column order, row contents, and foreign keys, including
    # the references held by historical acceptance records.
    columns = connection.execute("PRAGMA table_info(implementation_checkpoints)").fetchall()
    if any(row[1] == "baseline_commit" for row in columns):
        return

    changes = {
        "implementation_checkpoints": ("'completed'", "'completed', 'withdrawn'"),
        "implementation_checkpoint_events": ("'note'", "'note', 'withdrawn'"),
        "implementation_acceptances": None,
    }
    schemas = {}
    for table, replacement in changes.items():
        (sql,) = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if replacement is not None:
            previous, expanded = replacement
            if sql.count(previous) != 1:
                raise MigrationError(f"Unexpected checkpoint constraint in {table}.")
            sql = sql.replace(previous, expanded)
        schemas[table] = sql
        connection.execute(f"CREATE TEMP TABLE {table}_v20_rows AS SELECT * FROM {table}")

    objects = connection.execute(
        """
        SELECT sql FROM sqlite_schema
        WHERE type IN ('index', 'trigger') AND sql IS NOT NULL
          AND tbl_name IN ('implementation_checkpoints', 'implementation_checkpoint_events',
                           'implementation_acceptances')
        ORDER BY type, name
        """
    ).fetchall()
    for table in reversed(changes):
        connection.execute(f"DROP TABLE {table}")
    for table, sql in schemas.items():
        connection.execute(sql)
        connection.execute(f"INSERT INTO {table} SELECT * FROM {table}_v20_rows")
        connection.execute(f"DROP TABLE {table}_v20_rows")
    for (sql,) in objects:
        connection.execute(sql)

    # Legacy plans retain an unknown checkpoint-specific baseline. The
    # contract baseline remains available as a conservative fallback.
    connection.execute("ALTER TABLE implementation_checkpoints ADD COLUMN baseline_commit TEXT")


def migrate_v21_to_v22(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS native_delivery_story_revisions (
            story_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision > 0),
            base_graph_revision INTEGER NOT NULL CHECK (base_graph_revision >= 0),
            payload TEXT NOT NULL CHECK (json_valid(payload)),
            digest TEXT NOT NULL CHECK (length(digest) = 64),
            PRIMARY KEY (story_id, revision)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS native_delivery_story_approvals (
            story_id TEXT PRIMARY KEY,
            revision INTEGER NOT NULL,
            graph_revision INTEGER NOT NULL CHECK (graph_revision > 0),
            approved_by TEXT NOT NULL CHECK (length(trim(approved_by)) > 0),
            approved_at TEXT NOT NULL,
            FOREIGN KEY (story_id, revision)
                REFERENCES native_delivery_story_revisions(story_id, revision)
                ON DELETE RESTRICT
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS native_delivery_story_graph_records (
            record_id TEXT NOT NULL,
            record_revision INTEGER NOT NULL,
            story_id TEXT NOT NULL,
            PRIMARY KEY (record_id, record_revision),
            FOREIGN KEY (story_id) REFERENCES native_delivery_story_approvals(story_id),
            FOREIGN KEY (record_id, record_revision)
                REFERENCES engineering_record_revisions(record_id, revision)
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS implementation_authorities (
            id TEXT PRIMARY KEY,
            proposal_id TEXT UNIQUE REFERENCES proposal_approvals(proposal_id),
            story_id TEXT UNIQUE REFERENCES native_delivery_story_approvals(story_id),
            CHECK ((proposal_id IS NOT NULL) != (story_id IS NOT NULL)),
            CHECK (id = coalesce(proposal_id, story_id))
        )
    """)
    connection.execute("""
        INSERT OR IGNORE INTO implementation_authorities (id, proposal_id)
        SELECT proposal_id, proposal_id FROM proposal_approvals
    """)
    connection.execute("""
        INSERT OR IGNORE INTO implementation_authorities (id, story_id)
        SELECT story_id, story_id FROM native_delivery_story_approvals
    """)
    connection.execute("""
        CREATE TRIGGER IF NOT EXISTS implementation_legacy_authority
        AFTER INSERT ON proposal_approvals BEGIN
            INSERT INTO implementation_authorities (id, proposal_id)
            VALUES (new.proposal_id, new.proposal_id);
        END
    """)
    connection.execute("""
        CREATE TRIGGER IF NOT EXISTS implementation_native_authority
        AFTER INSERT ON native_delivery_story_approvals BEGIN
            INSERT INTO implementation_authorities (id, story_id)
            VALUES (new.story_id, new.story_id);
        END
    """)
    targets = {
        row[2] for row in connection.execute("PRAGMA foreign_key_list(implementation_contracts)")
    }
    if "implementation_authorities" not in targets:
        connection.execute("""
            CREATE TABLE implementation_contracts_v22 (
                id TEXT PRIMARY KEY,
                proposal_id TEXT NOT NULL REFERENCES implementation_authorities(id),
                scope_digest TEXT NOT NULL CHECK (length(scope_digest) = 64),
                payload TEXT NOT NULL CHECK (json_valid(payload)),
                baseline_commit TEXT,
                allowed_paths TEXT,
                current_revision INTEGER NOT NULL DEFAULT 1,
                UNIQUE (proposal_id, scope_digest)
            )
        """)
        fields = (
            "id, proposal_id, scope_digest, payload, "
            "baseline_commit, allowed_paths, current_revision"
        )
        connection.execute(f"""
            INSERT INTO implementation_contracts_v22 ({fields})
            SELECT {fields} FROM implementation_contracts
        """)
        connection.execute("DROP TABLE implementation_contracts")
        connection.execute(
            "ALTER TABLE implementation_contracts_v22 RENAME TO implementation_contracts"
        )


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
    11: migrate_v11_to_v12,
    12: migrate_v12_to_v13,
    13: migrate_v13_to_v14,
    14: migrate_v14_to_v15,
    15: migrate_v15_to_v16,
    16: migrate_v16_to_v17,
    17: migrate_v17_to_v18,
    18: migrate_v18_to_v19,
    19: migrate_v19_to_v20,
    20: migrate_v20_to_v21,
    21: migrate_v21_to_v22,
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
