import sqlite3
from datetime import UTC, datetime
from uuid import UUID

from .domain.knowledge import RecordKind
from .domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
    StoredRelationship,
)
from .store import ProjectStore


class RelationshipStoreError(Exception):
    pass


class RelationshipNotFoundError(RelationshipStoreError):
    pass


class DuplicateRelationshipError(RelationshipStoreError):
    pass


class DependencyCycleError(RelationshipStoreError):
    pass


class MissingReferenceError(RelationshipStoreError):
    pass


class ReferenceKindMismatchError(RelationshipStoreError):
    pass


class RelationshipNotActiveError(RelationshipStoreError):
    pass


def _validate_reference(
    connection: sqlite3.Connection,
    reference: RecordReference,
) -> None:
    row = connection.execute(
        """
        SELECT kind
        FROM engineering_records
        WHERE id = ?
        """,
        (str(reference.id),),
    ).fetchone()

    if row is None:
        raise MissingReferenceError(f"Referenced record does not exist: {reference.id}")

    if row["kind"] != reference.kind.value:
        raise ReferenceKindMismatchError(
            f"Record type mismatch for {reference.id}. "
            f"Expected {reference.kind.value}, "
            f"found {row['kind']}."
        )


def _would_create_dependency_cycle(
    connection: sqlite3.Connection,
    relationship: Relationship,
) -> bool:
    if relationship.kind != RelationshipKind.DEPENDS_ON:
        return False

    row = connection.execute(
        """
        WITH RECURSIVE reachable(record_id) AS (
            SELECT target_id
            FROM engineering_relationships
            WHERE source_id = ?
              AND kind = 'depends_on'
              AND retired_at_revision IS NULL

            UNION

            SELECT relationship.target_id
            FROM engineering_relationships AS relationship
            JOIN reachable
                ON relationship.source_id =
                   reachable.record_id
            WHERE relationship.kind = 'depends_on'
              AND relationship.retired_at_revision IS NULL
        )
        SELECT 1
        FROM reachable
        WHERE record_id = ?
        LIMIT 1
        """,
        (
            str(relationship.target.id),
            str(relationship.source.id),
        ),
    ).fetchone()

    return row is not None


def insert_relationship(
    connection: sqlite3.Connection,
    relationship: Relationship,
    *,
    graph_revision: int,
) -> StoredRelationship:
    _validate_reference(connection, relationship.source)
    _validate_reference(connection, relationship.target)

    existing_id = connection.execute(
        """
        SELECT 1
        FROM engineering_relationships
        WHERE id = ?
        """,
        (str(relationship.id),),
    ).fetchone()

    if existing_id is not None:
        raise DuplicateRelationshipError("Relationship identity already exists.")

    duplicate = connection.execute(
        """
        SELECT id
        FROM engineering_relationships
        WHERE source_id = ?
          AND target_id = ?
          AND kind = ?
          AND retired_at_revision IS NULL
        """,
        (
            str(relationship.source.id),
            str(relationship.target.id),
            relationship.kind.value,
        ),
    ).fetchone()

    if duplicate is not None:
        raise DuplicateRelationshipError(
            "An equivalent active relationship already exists."
        )

    if _would_create_dependency_cycle(connection, relationship):
        raise DependencyCycleError("Relationship would introduce a dependency cycle.")

    connection.execute(
        """
        INSERT INTO engineering_relationships (
            id,
            source_id,
            target_id,
            kind,
            created_at,
            introduced_at_revision,
            retired_at_revision
        )
        VALUES (?, ?, ?, ?, ?, ?, NULL)
        """,
        (
            str(relationship.id),
            str(relationship.source.id),
            str(relationship.target.id),
            relationship.kind.value,
            datetime.now(UTC).isoformat(),
            graph_revision,
        ),
    )

    return StoredRelationship(
        **relationship.model_dump(),
        introduced_at_revision=graph_revision,
    )


def retire_relationship(
    connection: sqlite3.Connection,
    relationship_id: UUID,
    *,
    graph_revision: int,
) -> None:
    existing = connection.execute(
        """
        SELECT retired_at_revision
        FROM engineering_relationships
        WHERE id = ?
        """,
        (str(relationship_id),),
    ).fetchone()

    if existing is None:
        raise RelationshipNotFoundError(f"Relationship not found: {relationship_id}")

    if existing["retired_at_revision"] is not None:
        raise RelationshipNotActiveError(
            f"Relationship is not active: {relationship_id}"
        )

    connection.execute(
        """
        UPDATE engineering_relationships
        SET retired_at_revision = ?
        WHERE id = ?
        """,
        (
            graph_revision,
            str(relationship_id),
        ),
    )


class RelationshipStore:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store

    @staticmethod
    def _next_graph_revision(
        connection: sqlite3.Connection,
    ) -> int:
        result = connection.execute(
            """
            UPDATE metadata
            SET value = value + 1
            WHERE key = 'graph_revision'
            """
        )

        if result.rowcount != 1:
            raise RelationshipStoreError("Graph revision metadata is missing.")

        row = connection.execute(
            """
            SELECT value
            FROM metadata
            WHERE key = 'graph_revision'
            """
        ).fetchone()

        return int(row["value"])

    def add_relationship(
        self,
        relationship: Relationship,
    ) -> StoredRelationship:
        with self.project_store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            revision = self._next_graph_revision(connection)

            return insert_relationship(
                connection,
                relationship,
                graph_revision=revision,
            )

    def retire_relationship(
        self,
        relationship_id: UUID,
    ) -> int:
        with self.project_store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            existing = connection.execute(
                """
                SELECT retired_at_revision
                FROM engineering_relationships
                WHERE id = ?
                """,
                (str(relationship_id),),
            ).fetchone()

            if existing is None:
                raise RelationshipNotFoundError(
                    f"Relationship not found: {relationship_id}"
                )

            if existing["retired_at_revision"] is not None:
                return int(existing["retired_at_revision"])

            revision = self._next_graph_revision(connection)

            retire_relationship(
                connection,
                relationship_id,
                graph_revision=revision,
            )

            return revision

    def list_relationships(
        self,
        record_id: UUID,
        *,
        at_revision: int | None = None,
    ) -> list[StoredRelationship]:
        query = """
            SELECT
                relationship.*,
                source.kind AS source_kind,
                target.kind AS target_kind
            FROM engineering_relationships AS relationship
            JOIN engineering_records AS source
                ON source.id = relationship.source_id
            JOIN engineering_records AS target
                ON target.id = relationship.target_id
            WHERE (
                relationship.source_id = ?
                OR relationship.target_id = ?
            )
        """

        parameters: list[str | int] = [
            str(record_id),
            str(record_id),
        ]

        with self.project_store.connect() as connection:
            connection.execute("BEGIN")

            record = connection.execute(
                """
                SELECT 1
                FROM engineering_records
                WHERE id = ?
                """,
                (str(record_id),),
            ).fetchone()

            if record is None:
                raise RelationshipStoreError(
                    f"Engineering record not found: {record_id}"
                )

            if at_revision is None:
                query += """
                    AND relationship.retired_at_revision IS NULL
                """

            else:
                current_revision = connection.execute(
                    """
                    SELECT value
                    FROM metadata
                    WHERE key = 'graph_revision'
                    """
                ).fetchone()

                if at_revision < 0 or at_revision > int(current_revision["value"]):
                    raise RelationshipStoreError("Invalid historical graph revision.")

                query += """
                    AND relationship.introduced_at_revision <= ?
                    AND (
                        relationship.retired_at_revision IS NULL
                        OR relationship.retired_at_revision > ?
                    )
                """

                parameters.extend(
                    [
                        at_revision,
                        at_revision,
                    ]
                )

            query += """
                ORDER BY
                    relationship.introduced_at_revision,
                    relationship.id
            """

            rows = connection.execute(
                query,
                parameters,
            ).fetchall()

            return [self._to_relationship(row) for row in rows]

    @staticmethod
    def _to_relationship(
        row: sqlite3.Row,
    ) -> StoredRelationship:
        return StoredRelationship(
            id=UUID(row["id"]),
            source=RecordReference(
                id=UUID(row["source_id"]),
                kind=RecordKind(row["source_kind"]),
            ),
            target=RecordReference(
                id=UUID(row["target_id"]),
                kind=RecordKind(row["target_kind"]),
            ),
            kind=RelationshipKind(row["kind"]),
            introduced_at_revision=(row["introduced_at_revision"]),
            retired_at_revision=(row["retired_at_revision"]),
        )
