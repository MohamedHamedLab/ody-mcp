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

_TRAVERSAL_WORK_LIMIT = 10_000


class ImpactCategory(StrEnum):
    POTENTIAL_IMPACT = "potential_impact"
    RELATED_CONTEXT = "related_context"


class ImpactTruncationReason(StrEnum):
    RESULT_LIMIT = "result_limit"
    DEPTH_LIMIT = "depth_limit"
    WORK_LIMIT = "work_limit"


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
    truncated_reason: ImpactTruncationReason | None = None
    traversal_complete: bool = True


class ImpactAnalyzer:
    def __init__(self, project_store: ProjectStore):
        self.project_store = project_store
        self.queries = EngineeringQueries(project_store)

    @staticmethod
    def _classify_relationship(
        current_id: UUID,
        relationship: StoredRelationship,
    ) -> tuple[UUID, ImpactCategory, str]:
        """Classify an edge by whether its direction lets the change invalidate the neighbour.

        An edge propagates impact only when the changed record sits on the side
        whose revision can make the other record's content stale. The same edge
        in the opposite direction is context: revising that neighbour does not
        by itself invalidate the record being analysed.
        """
        outgoing = relationship.source.id == current_id

        other_id = relationship.target.id if outgoing else relationship.source.id

        kind = relationship.kind

        if kind == RelationshipKind.SATISFIES:
            # Incoming: the requirement moved, so the story or behavior claiming
            # to satisfy it may no longer hold. Outgoing is context because
            # revising the claimant does not by itself change the requirement.
            if not outgoing:
                return (
                    other_id,
                    ImpactCategory.POTENTIAL_IMPACT,
                    "Record satisfies the changed requirement.",
                )

        elif kind == RelationshipKind.DEPENDS_ON:
            # Incoming: the prerequisite moved, so the dependent may need to
            # change. Outgoing is context because revising the dependent does
            # not by itself require changing the prerequisite.
            if not outgoing:
                return (
                    other_id,
                    ImpactCategory.POTENTIAL_IMPACT,
                    "Record depends on the changed record.",
                )

        elif kind == RelationshipKind.CONSTRAINS:
            # Outgoing: the decision moved, so everything it constrained may
            # need to change. Incoming is context because revising a constrained
            # record does not by itself change the decision.
            if outgoing:
                return (
                    other_id,
                    ImpactCategory.POTENTIAL_IMPACT,
                    "Record is constrained by the changed decision.",
                )

        elif kind == RelationshipKind.BELONGS_TO and not outgoing:
            # Incoming: the story moved, so its behaviors may need to change.
            # Outgoing is context because revising a behavior does not by itself
            # change its parent story.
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

            queue: deque[tuple[UUID, list[ImpactStep], int]] = deque([(record_id, [], 0)])

            visited = {record_id}

            potential: dict[UUID, ImpactRecord] = {}
            context: dict[UUID, ImpactRecord] = {}

            depth_limited = False
            work_limited = False
            inspected = 0

            while queue and not work_limited:
                current_id, path, depth = queue.popleft()

                relationships = self.queries._get_connected_relationships(
                    connection,
                    current_id,
                )

                for relationship in relationships:
                    inspected += 1

                    other_id, category, reason = self._classify_relationship(
                        current_id,
                        relationship,
                    )

                    already_known = (
                        other_id == record_id
                        or other_id in potential
                        or (other_id in context and category == ImpactCategory.RELATED_CONTEXT)
                    )

                    if not already_known:
                        if depth >= max_depth:
                            depth_limited = True

                        else:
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

                                    # Only potential impact is expanded. A context
                                    # record is a leaf: it is reported, but its
                                    # neighbours are not explored.
                                    queue.append(
                                        (
                                            other_id,
                                            next_path,
                                            depth + 1,
                                        )
                                    )

                            else:
                                context[other_id] = result

                    if inspected >= _TRAVERSAL_WORK_LIMIT:
                        work_limited = True
                        break

            impact_candidates = list(potential.values())
            context_candidates = list(context.values())

            impact_selected = impact_candidates[:max_records]
            remaining = max_records - len(impact_selected)
            context_selected = context_candidates[:remaining]

            result_limited = len(impact_candidates) + len(context_candidates) > max_records

            if work_limited:
                truncated_reason = ImpactTruncationReason.WORK_LIMIT
            elif depth_limited:
                truncated_reason = ImpactTruncationReason.DEPTH_LIMIT
            elif result_limited:
                truncated_reason = ImpactTruncationReason.RESULT_LIMIT
            else:
                truncated_reason = None

            return ImpactAnalysis(
                root_record_id=root.id,
                root_record_revision=root.revision,
                graph_revision=graph_revision,
                potential_impact=impact_selected,
                related_context=context_selected,
                truncated=truncated_reason is not None,
                truncated_reason=truncated_reason,
                traversal_complete=not (work_limited or depth_limited),
            )
