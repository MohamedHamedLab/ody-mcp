from uuid import UUID

from mcp.server import MCPServer

from .application.impact import (
    ImpactAnalysis,
    ImpactAnalyzer,
)
from .application.queries import (
    EngineeringQueries,
    RecordPage,
    StoryContext,
)
from .domain.knowledge import KnowledgeRecord, RecordKind
from .domain.relationships import StoredRelationship
from .models import ProjectSummary
from .store import ProjectStore


def build_server(store: ProjectStore) -> MCPServer:
    server = MCPServer("ody")

    queries = EngineeringQueries(store)
    impact_analyzer = ImpactAnalyzer(store)

    @server.tool()
    def get_project_summary() -> ProjectSummary:
        """
        Retrieve persistent project identity, schema version,
        and current engineering graph revision.

        Initialization does not establish implementation
        progress or specification completeness.
        """
        return store.get_summary()

    @server.tool()
    def get_record(
        record_id: UUID,
        revision: int | None = None,
    ) -> KnowledgeRecord:
        """
        Retrieve an engineering record by its stable identity.

        If revision is omitted, return its latest recorded
        revision. Otherwise, return the specified revision.
        """
        return queries.get_record(
            record_id,
            revision,
        )

    @server.tool()
    def list_records(
        kind: RecordKind | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RecordPage:
        """
        Browse current engineering records.

        Optionally filter by requirement, story, behavior,
        or decision. Results are paginated.
        """
        return queries.list_records(
            kind,
            limit=limit,
            offset=offset,
        )

    @server.tool()
    def search_records(
        query: str,
        kind: RecordKind | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RecordPage:
        """
        Search current engineering record content using
        case-insensitive substring matching.

        Search results are not semantic relevance rankings.
        An empty result does not establish that a requirement
        or implementation does not exist.
        """
        return queries.search_records(
            query,
            kind,
            limit=limit,
            offset=offset,
        )

    @server.tool()
    def get_record_history(
        record_id: UUID,
    ) -> list[KnowledgeRecord]:
        """
        Retrieve all recorded revisions of an engineering
        record in ascending revision order.
        """
        return queries.get_record_history(record_id)

    @server.tool()
    def get_relationships(
        record_id: UUID,
        at_revision: int | None = None,
    ) -> list[StoredRelationship]:
        """
        Retrieve incoming and outgoing relationships.

        By default, return currently active relationships.
        Optionally retrieve relationships that existed at
        a specified graph revision.

        Relationships do not prove implementation or
        verification.
        """
        return queries.get_relationships(
            record_id,
            at_revision,
        )

    @server.tool()
    def get_story(
        story_id: UUID,
    ) -> StoryContext:
        """
        Retrieve a user story with its specified behaviors,
        linked requirements, relevant decisions, and
        engineering relationships.

        Results represent recorded engineering knowledge,
        not proof of implementation or human acceptance.
        """
        return queries.get_story(story_id)

    @server.tool()
    def analyze_impact(
        record_id: UUID,
        max_depth: int = 5,
        max_records: int = 100,
    ) -> ImpactAnalysis:
        """
        Identify potentially affected engineering records
        using recorded relationships and dependency rules.

        Returns potential impact, related context, and
        relationship paths explaining the results.

        Results are not proof that implementation changes
        are necessary or that all actual dependencies
        have been recorded.

        This operation does not modify engineering records,
        invalidate approvals, or authorize implementation.
        """
        return impact_analyzer.analyze(
            record_id,
            max_depth=max_depth,
            max_records=max_records,
        )

    return server
