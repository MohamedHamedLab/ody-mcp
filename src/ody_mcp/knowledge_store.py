import sqlite3
from datetime import UTC, datetime
from uuid import UUID

from pydantic import TypeAdapter

from .domain.knowledge import KnowledgeRecord, RecordKind
from .integrity import decode_payload, require_matching
from .store import ProjectStore

record_adapter = TypeAdapter(KnowledgeRecord)


class KnowledgeStoreError(Exception):
    pass


class RecordNotFoundError(KnowledgeStoreError):
    pass


class RevisionConflictError(KnowledgeStoreError):
    pass


class DuplicateRecordError(RevisionConflictError):
    pass


class RecordKindChangeError(KnowledgeStoreError):
    pass


class RecordIntegrityError(KnowledgeStoreError):
    pass


def decode_record(
    payload: str,
    *,
    record_id: UUID,
    revision: int,
    kind: str,
) -> KnowledgeRecord:
    context = f"Engineering record {record_id} revision {revision}"
    record = decode_payload(
        record_adapter.validate_json,
        payload,
        error=RecordIntegrityError,
        context=context,
    )
    require_matching(
        record.id, record_id, error=RecordIntegrityError, context=context, field="id"
    )
    require_matching(
        record.kind.value,
        kind,
        error=RecordIntegrityError,
        context=context,
        field="kind",
    )
    require_matching(
        record.revision,
        revision,
        error=RecordIntegrityError,
        context=context,
        field="revision",
    )
    return record


def insert_record_revision(
    connection: sqlite3.Connection,
    record: KnowledgeRecord,
    *,
    expected_revision: int,
) -> KnowledgeRecord:
    timestamp = datetime.now(UTC).isoformat()

    existing = connection.execute(
        """
        SELECT kind
        FROM engineering_records
        WHERE id = ?
        """,
        (str(record.id),),
    ).fetchone()

    if existing is None:
        if expected_revision != 0 or record.revision != 1:
            raise RevisionConflictError("New records must start at revision 1.")

        connection.execute(
            """
            INSERT INTO engineering_records (
                id,
                kind,
                created_at
            )
            VALUES (?, ?, ?)
            """,
            (
                str(record.id),
                record.kind.value,
                timestamp,
            ),
        )

    else:
        if expected_revision == 0:
            raise DuplicateRecordError(
                f"Engineering record already exists: {record.id}"
            )

        if existing["kind"] != record.kind.value:
            raise RecordKindChangeError("Engineering record type cannot change.")

        current = connection.execute(
            """
            SELECT MAX(revision) AS revision
            FROM engineering_record_revisions
            WHERE record_id = ?
            """,
            (str(record.id),),
        ).fetchone()["revision"]

        if current != expected_revision or record.revision != current + 1:
            raise RevisionConflictError(
                f"Expected revision {expected_revision}, "
                f"but current revision is {current}."
            )

    connection.execute(
        """
        INSERT INTO engineering_record_revisions (
            record_id,
            revision,
            payload,
            created_at
        )
        VALUES (?, ?, ?, ?)
        """,
        (
            str(record.id),
            record.revision,
            record.model_dump_json(),
            timestamp,
        ),
    )

    return record


def load_record(
    connection: sqlite3.Connection,
    record_id: UUID,
    revision: int | None = None,
) -> KnowledgeRecord:
    if revision is None:
        row = connection.execute(
            """
            SELECT revision.payload, revision.record_id, revision.revision, record.kind
            FROM engineering_record_revisions AS revision
            JOIN engineering_records AS record
                ON record.id = revision.record_id
            WHERE revision.record_id = ?
            ORDER BY revision.revision DESC
            LIMIT 1
            """,
            (str(record_id),),
        ).fetchone()
    else:
        row = connection.execute(
            """
            SELECT revision.payload, revision.record_id, revision.revision, record.kind
            FROM engineering_record_revisions AS revision
            JOIN engineering_records AS record
                ON record.id = revision.record_id
            WHERE revision.record_id = ?
            AND revision.revision = ?
            """,
            (str(record_id), revision),
        ).fetchone()

    if row is None:
        raise RecordNotFoundError(f"Engineering record not found: {record_id}")

    return decode_record(
        row["payload"],
        record_id=UUID(row["record_id"]),
        revision=row["revision"],
        kind=row["kind"],
    )


class KnowledgeStore:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store

    def get_record(
        self,
        record_id: UUID,
        revision: int | None = None,
    ) -> KnowledgeRecord:
        with self.project_store.connect() as connection:
            return load_record(connection, record_id, revision)

    def get_history(
        self,
        record_id: UUID,
    ) -> list[KnowledgeRecord]:
        with self.project_store.connect() as connection:
            rows = connection.execute(
                """
                SELECT revision.payload, revision.record_id, revision.revision, record.kind
                FROM engineering_record_revisions AS revision
                JOIN engineering_records AS record
                    ON record.id = revision.record_id
                WHERE revision.record_id = ?
                ORDER BY revision.revision ASC
                """,
                (str(record_id),),
            ).fetchall()

            if not rows:
                raise RecordNotFoundError(f"Engineering record not found: {record_id}")

            return [
                decode_record(
                    row["payload"],
                    record_id=UUID(row["record_id"]),
                    revision=row["revision"],
                    kind=row["kind"],
                )
                for row in rows
            ]

    def list_records(
        self,
        kind: RecordKind | None = None,
    ) -> list[KnowledgeRecord]:
        query = """
            SELECT revision.payload, revision.record_id, revision.revision, record.kind
            FROM engineering_records AS record
            JOIN engineering_record_revisions AS revision
                ON revision.record_id = record.id
            WHERE revision.revision = (
                SELECT MAX(previous.revision)
                FROM engineering_record_revisions AS previous
                WHERE previous.record_id = record.id
            )
        """

        parameters = []

        if kind is not None:
            query += " AND record.kind = ?"
            parameters.append(kind.value)

        query += " ORDER BY record.created_at, record.id"

        with self.project_store.connect() as connection:
            rows = connection.execute(
                query,
                parameters,
            ).fetchall()

            return [
                decode_record(
                    row["payload"],
                    record_id=UUID(row["record_id"]),
                    revision=row["revision"],
                    kind=row["kind"],
                )
                for row in rows
            ]

    def append_revision(
        self,
        record: KnowledgeRecord,
        *,
        expected_revision: int,
    ) -> KnowledgeRecord:
        with self.project_store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            insert_record_revision(
                connection,
                record,
                expected_revision=expected_revision,
            )

            result = connection.execute(
                """
                UPDATE metadata
                SET value = value + 1
                WHERE key = 'graph_revision'
                """
            )

            if result.rowcount != 1:
                raise KnowledgeStoreError("Graph revision metadata is missing.")

            return record
