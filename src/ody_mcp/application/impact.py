from collections import deque
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel

from ..domain.knowledge import RecordKind
from ..domain.relationships import (
    RelationshipKind,
    StoredRelationship,
)
from ..knowledge_store import load_record
from ..store import ProjectStore
from .queries import EngineeringQueries, QueryError


class ImpactCategory(StrEnum):
    POTENTIAL_IMPACT = "potential_impact"
    RELATED_CONTEXT = "related_context"


class ImpactStep(BaseModel):
    relationship_id: UUID
    relationship_kind: RelationshipKind
    from_record_id: UUID
    to_record_id: UUID


class ImpactRecord(BaseModel):
    record_id: UUID
    kind: RecordKind
    title: str
    revision: int
    category: ImpactCategory
    reason: str
    path: list[ImpactStep]


class ImpactAnalysis(BaseModel):
    root_record_id: UUID
    root_record_revision: int
    graph_revision: int
    potential_impact: list[ImpactRecord]
    related_context: list[ImpactRecord]
    truncated: bool


class ImpactAnalyzer:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store
        self.queries = EngineeringQueries(project_store)

    @staticmethod
    def _classify_relationship(
        current_id: UUID,
        relationship: StoredRelationship,
    ) -> tuple[UUID, ImpactCategory, str]:
        outgoing = relationship.source.id == current_id

        other_id = relationship.target.id if outgoing else relationship.source.id

        kind = relationship.kind

        if kind == RelationshipKind.SATISFIES:
            if not outgoing:
                return (
                    other_id,
                    ImpactCategory.POTENTIAL_IMPACT,
                    "Record satisfies the changed requirement.",
                )

        elif kind == RelationshipKind.DEPENDS_ON:
            if not outgoing:
                return (
                    other_id,
                    ImpactCategory.POTENTIAL_IMPACT,
                    "Record depends on the changed record.",
                )

        elif kind == RelationshipKind.CONSTRAINS:
            if outgoing:
                return (
                    other_id,
                    ImpactCategory.POTENTIAL_IMPACT,
                    "Record is constrained by the changed decision.",
                )

        elif kind == RelationshipKind.BELONGS_TO and not outgoing:
            return (
                other_id,
                ImpactCategory.POTENTIAL_IMPACT,
                "Behavior belongs to the affected story.",
            )

        return (
            other_id,
            ImpactCategory.RELATED_CONTEXT,
            "Record provides related engineering context.",
        )

    def analyze(
        self,
        record_id: UUID,
        *,
        max_depth: int = 5,
        max_records: int = 100,
    ) -> ImpactAnalysis:
        if not 1 <= max_depth <= 10:
            raise QueryError("Maximum depth must be between 1 and 10.")

        if not 1 <= max_records <= 500:
            raise QueryError("Maximum records must be between 1 and 500.")

        with self.project_store.connect() as connection:
            connection.execute("BEGIN")

            graph_revision = self.queries._graph_revision(connection)

            root = load_record(
                connection,
                record_id,
            )

            queue: deque[tuple[UUID, list[ImpactStep], int]] = deque(
                [(record_id, [], 0)]
            )

            visited = {record_id}

            potential: dict[UUID, ImpactRecord] = {}
            context: dict[UUID, ImpactRecord] = {}

            truncated = False

            while queue:
                current_id, path, depth = queue.popleft()

                relationships = self.queries._get_connected_relationships(
                    connection,
                    current_id,
                )

                for relationship in relationships:
                    other_id, category, reason = self._classify_relationship(
                        current_id,
                        relationship,
                    )

                    if other_id == record_id:
                        continue

                    if other_id in potential:
                        continue

                    if (
                        other_id in context
                        and category == ImpactCategory.RELATED_CONTEXT
                    ):
                        continue

                    if depth >= max_depth:
                        truncated = True
                        continue

                    known = other_id in potential or other_id in context

                    if not known and len(potential) + len(context) >= max_records:
                        truncated = True
                        continue

                    other = load_record(
                        connection,
                        other_id,
                    )

                    next_path = [
                        *path,
                        ImpactStep(
                            relationship_id=relationship.id,
                            relationship_kind=relationship.kind,
                            from_record_id=current_id,
                            to_record_id=other_id,
                        ),
                    ]

                    result = ImpactRecord(
                        record_id=other.id,
                        kind=other.kind,
                        title=other.title,
                        revision=other.revision,
                        category=category,
                        reason=reason,
                        path=next_path,
                    )

                    if category == ImpactCategory.POTENTIAL_IMPACT:
                        potential[other_id] = result
                        context.pop(other_id, None)

                        if other_id not in visited:
                            visited.add(other_id)

                            queue.append(
                                (
                                    other_id,
                                    next_path,
                                    depth + 1,
                                )
                            )

                    else:
                        context[other_id] = result

            return ImpactAnalysis(
                root_record_id=root.id,
                root_record_revision=root.revision,
                graph_revision=graph_revision,
                potential_impact=list(potential.values()),
                related_context=list(context.values()),
                truncated=truncated,
            )
