import sqlite3
from uuid import UUID

from pydantic import BaseModel, Field

from ..domain.knowledge import (
    Behavior,
    Decision,
    KnowledgeRecord,
    RecordKind,
    Requirement,
    UserStory,
)
from ..domain.relationships import (
    RelationshipKind,
    StoredRelationship,
)
from ..knowledge_store import (
    KnowledgeStore,
    decode_record,
    load_record,
)
from ..relationship_store import RelationshipStore
from ..store import ProjectStore


class RecordPage(BaseModel):
    records: list[KnowledgeRecord]
    total: int
    limit: int
    offset: int
    graph_revision: int


class StoryContext(BaseModel):
    story: UserStory

    requirements: list[Requirement] = Field(default_factory=list)

    behaviors: list[Behavior] = Field(default_factory=list)

    decisions: list[Decision] = Field(default_factory=list)

    relationships: list[StoredRelationship] = Field(default_factory=list)

    graph_revision: int


class QueryError(Exception):
    pass


class EngineeringQueries:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store
        self.knowledge = KnowledgeStore(project_store)
        self.relationships = RelationshipStore(project_store)

    def get_record(
        self,
        record_id: UUID,
        revision: int | None = None,
        *,
        at_graph_revision: int | None = None,
    ) -> KnowledgeRecord:
        return self.knowledge.get_record(
            record_id,
            revision,
            at_graph_revision=at_graph_revision,
        )

    def get_record_history(
        self,
        record_id: UUID,
    ) -> list[KnowledgeRecord]:
        return self.knowledge.get_history(record_id)

    def get_relationships(
        self,
        record_id: UUID,
        at_revision: int | None = None,
    ) -> list[StoredRelationship]:
        return self.relationships.list_relationships(
            record_id,
            at_revision=at_revision,
        )

    @staticmethod
    def _graph_revision(
        connection: sqlite3.Connection,
    ) -> int:
        row = connection.execute(
            """
            SELECT value
            FROM metadata
            WHERE key = 'graph_revision'
            """
        ).fetchone()

        if row is None:
            raise QueryError("Graph revision is missing.")

        return int(row["value"])

    @staticmethod
    def _validate_pagination(
        limit: int,
        offset: int,
    ) -> None:
        if not 1 <= limit <= 100:
            raise QueryError("Limit must be between 1 and 100.")

        if offset < 0:
            raise QueryError("Offset must not be negative.")

    def list_records(
        self,
        kind: RecordKind | None = None,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> RecordPage:
        return self._query_records(
            kind=kind,
            limit=limit,
            offset=offset,
        )

    def search_records(
        self,
        query: str,
        kind: RecordKind | None = None,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> RecordPage:
        """Search current record content with Unicode semantics.

        Matching is a case-insensitive substring test over NFC-normalised
        text: both stored text and the query are NFC-normalised and
        casefolded before ``instr``. There is no tokenisation, stemming,
        ranking or diacritic stripping, and composed (NFC) and decomposed
        (NFD) spellings of the same text match each other.
        """
        query = query.strip()

        if not query:
            raise QueryError("Search query must not be empty.")

        return self._query_records(
            kind=kind,
            search=query,
            limit=limit,
            offset=offset,
        )

    def _query_records(
        self,
        *,
        kind: RecordKind | None = None,
        search: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RecordPage:
        self._validate_pagination(limit, offset)

        base_query = """
            FROM engineering_records AS record

            JOIN engineering_record_revisions AS revision
                ON revision.record_id = record.id

            WHERE revision.revision = (
                SELECT MAX(previous.revision)
                FROM engineering_record_revisions AS previous
                WHERE previous.record_id = record.id
            )
        """

        parameters: list[str | int] = []

        if kind is not None:
            base_query += " AND record.kind = ?"
            parameters.append(kind.value)

        if search is not None:
            base_query += """
                AND EXISTS (
                    SELECT 1
                    FROM json_tree(revision.payload) AS content
                    WHERE content.type = 'text'
                      AND instr(
                          ody_casefold(content.atom),
                          ody_casefold(?)
                      ) > 0
                )
            """

            parameters.append(search)

        with self.project_store.connect() as connection:
            connection.execute("BEGIN")

            graph_revision = self._graph_revision(connection)

            total = connection.execute(
                "SELECT COUNT(*) " + base_query,
                parameters,
            ).fetchone()[0]

            rows = connection.execute(
                "SELECT revision.payload, revision.record_id, revision.revision, record.kind "
                + base_query
                + """
                    ORDER BY record.created_at, record.id
                    LIMIT ? OFFSET ?
                """,
                [*parameters, limit, offset],
            ).fetchall()

            return RecordPage(
                records=[
                    decode_record(
                        row["payload"],
                        record_id=UUID(row["record_id"]),
                        revision=row["revision"],
                        kind=row["kind"],
                    )
                    for row in rows
                ],
                total=total,
                limit=limit,
                offset=offset,
                graph_revision=graph_revision,
            )

    @staticmethod
    def _get_connected_relationships(
        connection: sqlite3.Connection,
        record_id: UUID,
    ) -> list[StoredRelationship]:
        rows = connection.execute(
            """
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

            AND relationship.retired_at_revision IS NULL

            ORDER BY
                relationship.introduced_at_revision,
                relationship.id
            """,
            (str(record_id), str(record_id)),
        ).fetchall()

        return [RelationshipStore._to_relationship(row) for row in rows]

    def get_story(
        self,
        story_id: UUID,
    ) -> StoryContext:
        with self.project_store.connect() as connection:
            connection.execute("BEGIN")

            return self.load_story(connection, story_id)

    @classmethod
    def load_story(cls, connection: sqlite3.Connection, story_id: UUID) -> StoryContext:
        graph_revision = cls._graph_revision(connection)

        story = load_record(
            connection,
            story_id,
        )

        if not isinstance(story, UserStory):
            raise QueryError(f"Record {story_id} is not a user story.")

        requirements: dict[UUID, Requirement] = {}
        behaviors: dict[UUID, Behavior] = {}
        decisions: dict[UUID, Decision] = {}
        relationships: dict[UUID, StoredRelationship] = {}

        story_relationships = cls._get_connected_relationships(
            connection,
            story_id,
        )

        for relationship in story_relationships:
            relationships[relationship.id] = relationship

            if (
                relationship.kind == RelationshipKind.BELONGS_TO
                and relationship.target.id == story_id
            ):
                record = load_record(
                    connection,
                    relationship.source.id,
                )

                if isinstance(record, Behavior):
                    behaviors[record.id] = record

        context_ids = [story_id, *behaviors]

        for record_id in context_ids:
            connected = cls._get_connected_relationships(
                connection,
                record_id,
            )

            for relationship in connected:
                relationships[relationship.id] = relationship

                if (
                    relationship.kind == RelationshipKind.SATISFIES
                    and relationship.source.id == record_id
                ):
                    record = load_record(
                        connection,
                        relationship.target.id,
                    )

                    if isinstance(record, Requirement):
                        requirements[record.id] = record

        decision_targets = [
            story_id,
            *behaviors,
            *requirements,
        ]

        for record_id in decision_targets:
            connected = cls._get_connected_relationships(
                connection,
                record_id,
            )

            for relationship in connected:
                if (
                    relationship.kind == RelationshipKind.CONSTRAINS
                    and relationship.target.id == record_id
                ):
                    relationships[relationship.id] = relationship

                    record = load_record(
                        connection,
                        relationship.source.id,
                    )

                    if isinstance(record, Decision):
                        decisions[record.id] = record

        return StoryContext(
            story=story,
            requirements=list(requirements.values()),
            behaviors=list(behaviors.values()),
            decisions=list(decisions.values()),
            relationships=list(relationships.values()),
            graph_revision=graph_revision,
        )
