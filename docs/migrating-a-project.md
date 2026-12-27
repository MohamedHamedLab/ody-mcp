# Migrating a project database

A runbook for taking a real Ody project database from an older schema to the
current one. Rehearse on a copy. There is no down migration.

## Clean-machine install and upgrade

Install Ody MCP cleanly with [uv](https://docs.astral.sh/uv/):

```bash
# Install from a checkout or built wheel
uv tool install --from /path/to/ody-mcp ody-mcp

# Or build and run from the wheel directly without touching a venv
uv build
uvx --from dist/ody_mcp-*.whl ody-mcp --help

# Upgrade later (after taking a backup below)
uv tool upgrade ody-mcp
```

After upgrading the package, back up your database with `VACUUM INTO`, verify
the backup, and run `ody-mcp migrate --state "$ODY_STATE"` using the steps below.

## 1. Stop writers and back up

Stop every process that can write to the database: Ody servers, clients,
scripts and scheduled jobs. A plain file copy of a live SQLite database can
capture a torn write.

Use SQLite's consistent backup instead. The destination must not already exist:

```bash
sqlite3 "$ODY_STATE" "VACUUM INTO '$BACKUP'"
```

## 2. Verify the backup

```bash
sqlite3 "$BACKUP" "PRAGMA integrity_check;"
sqlite3 "$BACKUP" "PRAGMA foreign_key_check;"
sqlite3 "$BACKUP" "SELECT key, value FROM metadata WHERE key IN ('schema_version', 'graph_revision');"
```

`integrity_check` should report `ok`. `foreign_key_check` should print nothing.
Record the schema version and graph revision. Compare row counts before and
after migration for the tables your schema has:

```bash
sqlite3 "$BACKUP" <<'SQL'
SELECT 'engineering_records', COUNT(*) FROM engineering_records;
SELECT 'engineering_record_revisions', COUNT(*) FROM engineering_record_revisions;
SELECT 'engineering_relationships', COUNT(*) FROM engineering_relationships;
SELECT 'change_proposals', COUNT(*) FROM change_proposals;
SELECT 'change_proposal_revisions', COUNT(*) FROM change_proposal_revisions;
SELECT 'native_delivery_story_revisions', COUNT(*) FROM native_delivery_story_revisions;
SELECT 'native_delivery_story_approvals', COUNT(*) FROM native_delivery_story_approvals;
SQL
```

Add the evidence, contract, candidate, checkpoint and acceptance counts when
those tables exist in the schema you are upgrading. Proposal counts remain
relevant because those rows are preserved for history.

Check that every stored native story and legacy proposal digest still
recomputes. The stored payload is the canonical text whose SHA-256 is the
digest:

```bash
python - "$BACKUP" <<'PY'
import hashlib
import sqlite3
import sys

connection = sqlite3.connect(sys.argv[1])
checks = (
    ("legacy proposal", "SELECT proposal_id, revision, payload, digest FROM change_proposal_revisions"),
    ("native story", "SELECT story_id, revision, payload, digest FROM native_delivery_story_revisions"),
)
for label, query in checks:
    try:
        rows = connection.execute(query)
    except sqlite3.OperationalError:
        continue
    for item_id, revision, payload, digest in rows:
        actual = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        if actual != digest:
            raise SystemExit(f"{label} digest mismatch: {item_id}@{revision}")
print("all stored story and proposal digests match")
PY
```

A mismatch means the copy is not trustworthy. Stop and restore from another
backup; do not migrate it.

## 3. Migrate and inspect the copy

```bash
uv run ody-mcp migrate --state "$COPY"
uv run ody-mcp status --state "$COPY"
```

`status` must report the current schema version, the same project identity and
a graph revision no lower than the source. Then read one real record, one
native story and one legacy proposal from the copy through a reader-profile MCP
client, or render the current status:

```bash
uv run ody-mcp status-report --state "$COPY"
```

Confirm the record text, revisions, relationships, native story digest and
preserved legacy proposal digest are intact. Re-run `PRAGMA integrity_check`
and `PRAGMA foreign_key_check` on the migrated copy.

## 4. Migrate the original

Only after the copy is verified, migrate the original and keep the backup:

```bash
uv run ody-mcp migrate --state "$ODY_STATE"
uv run ody-mcp status --state "$ODY_STATE"
```

Read one record, one native story and one legacy proposal from the original,
then allow writers back.
Keep the verified backup until you are satisfied with the result.

## 5. Recover

If anything fails, stop writers and restore the verified backup. Preserve the
failed database for diagnosis instead of overwriting it.

There is no down migration. A database at a newer schema requires a newer Ody;
an older build refuses a database it does not support. A failed migration rolls
back and leaves the previous schema version intact, so the database is not
partially upgraded.
