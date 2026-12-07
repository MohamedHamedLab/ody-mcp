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


class AmbiguousRecordQueryError(KnowledgeStoreError):
    pass


def _has_graph_revision_column(connection: sqlite3.Connection) -> bool:
    return (
        connection.execute(
            """
            SELECT 1
            FROM pragma_table_info('engineering_record_revisions')
            WHERE name = 'graph_revision'
            """
        ).fetchone()
        is not None
    )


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
    require_matching(record.id, record_id, error=RecordIntegrityError, context=context, field="id")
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
    graph_revision: int,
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
            raise DuplicateRecordError(f"Engineering record already exists: {record.id}")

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
                f"Expected revision {expected_revision}, but current revision is {current}."
            )

    columns = [
        "record_id",
        "revision",
        "payload",
        "created_at",
    ]
    values = [
        str(record.id),
        record.revision,
        record.model_dump_json(),
        timestamp,
    ]

    if _has_graph_revision_column(connection):
        columns.append("graph_revision")
        values.append(graph_revision)

    connection.execute(
        f"""
        INSERT INTO engineering_record_revisions (
            {", ".join(columns)}
        )
        VALUES ({", ".join("?" for _ in columns)})
        """,
        values,
    )

    return record


def load_record(
    connection: sqlite3.Connection,
    record_id: UUID,
    revision: int | None = None,
    *,
    at_graph_revision: int | None = None,
) -> KnowledgeRecord:
    if revision is not None and at_graph_revision is not None:
        raise AmbiguousRecordQueryError("Specify either revision or at_graph_revision, not both.")

    if at_graph_revision is not None:
        return _load_record_at_graph_revision(
            connection,
            record_id,
            at_graph_revision,
        )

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


def _load_record_at_graph_revision(
    connection: sqlite3.Connection,
    record_id: UUID,
    graph_revision: int,
) -> KnowledgeRecord:
    if not _has_graph_revision_column(connection):
        raise KnowledgeStoreError(
            "Record graph revision attribution requires schema 9; migrate this database first."
        )

    exists = connection.execute(
        """
        SELECT 1
        FROM engineering_records
        WHERE id = ?
        """,
        (str(record_id),),
    ).fetchone()

    if exists is None:
        raise RecordNotFoundError(f"Engineering record not found: {record_id}")

    row = connection.execute(
        """
        SELECT revision.payload, revision.record_id, revision.revision, record.kind
        FROM engineering_record_revisions AS revision
        JOIN engineering_records AS record
            ON record.id = revision.record_id
        WHERE revision.record_id = ?
          AND revision.graph_revision IS NOT NULL
          AND revision.graph_revision <= ?
        ORDER BY revision.revision DESC
        LIMIT 1
        """,
        (str(record_id), graph_revision),
    ).fetchone()

    if row is not None:
        return decode_record(
            row["payload"],
            record_id=UUID(row["record_id"]),
            revision=row["revision"],
            kind=row["kind"],
        )

    attributed = connection.execute(
        """
        SELECT 1
        FROM engineering_record_revisions
        WHERE record_id = ?
          AND graph_revision IS NOT NULL
        LIMIT 1
        """,
        (str(record_id),),
    ).fetchone()

    if attributed is None:
        raise RecordNotFoundError(
            f"Engineering record {record_id} has revisions whose graph revision "
            "attribution is unknown (written before schema 9) and no revision "
            f"at or before graph revision {graph_revision}."
        )

    raise RecordNotFoundError(
        f"Engineering record {record_id} has no revision at or before "
        f"graph revision {graph_revision}."
    )


class KnowledgeStore:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store

    def get_record(
        self,
        record_id: UUID,
        revision: int | None = None,
        *,
        at_graph_revision: int | None = None,
    ) -> KnowledgeRecord:
        with self.project_store.connect() as connection:
            return load_record(
                connection,
                record_id,
                revision,
                at_graph_revision=at_graph_revision,
            )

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

            current = connection.execute(
                """
                SELECT value
                FROM metadata
                WHERE key = 'graph_revision'
                """
            ).fetchone()

            if current is None:
                raise KnowledgeStoreError("Graph revision metadata is missing.")

            graph_revision = int(current["value"]) + 1

            insert_record_revision(
                connection,
                record,
                expected_revision=expected_revision,
                graph_revision=graph_revision,
            )

            result = connection.execute(
                """
                UPDATE metadata
                SET value = ?
                WHERE key = 'graph_revision'
                """,
                (graph_revision,),
            )

            if result.rowcount != 1:
                raise KnowledgeStoreError("Graph revision metadata is missing.")

            return record
