from uuid import UUID

from mcp.server import MCPServer

from .application.impact import (
    ImpactAnalysis,
    ImpactAnalyzer,
)
from .application.proposal_drafting import (
    draft_proposal,
)
from .application.proposal_drafting import (
    revise_proposal as revise_draft,
)
from .application.proposal_queries import (
    ProposalDetail,
    ProposalDraftResult,
    ProposalHistoryEntry,
    ProposalListPage,
    ProposalValidationResult,
    draft_result,
    get_proposal_detail,
    get_proposal_history_entries,
    list_proposal_page,
    validation_result,
)
from .application.proposal_workflow import ProposalValidator
from .application.queries import (
    EngineeringQueries,
    RecordPage,
    StoryContext,
)
from .domain.knowledge import KnowledgeRecord, RecordKind
from .domain.proposals import (
    ChangeOperation,
    OpenQuestion,
    ProposalStatus,
)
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

    @server.tool()
    def draft_change(
        title: str,
        summary: str,
        rationale: str,
        operations: tuple[ChangeOperation, ...],
        expected_graph_revision: int,
        open_questions: tuple[OpenQuestion, ...] = (),
    ) -> ProposalDraftResult:
        """
        Prepare revision 1 of a draft change proposal for human
        review.

        Use this to stage proposed record or relationship changes;
        nothing is applied and engineering knowledge is unchanged.

        A draft is not agreed engineering knowledge and does not
        authorize anything. Drafting does not run applicability
        validation. Approval and application are CLI-only.
        """
        revision = draft_proposal(
            store,
            title=title,
            summary=summary,
            rationale=rationale,
            operations=operations,
            open_questions=open_questions,
            expected_graph_revision=expected_graph_revision,
        )

        return draft_result(revision)

    @server.tool()
    def revise_proposal(
        proposal_id: UUID,
        expected_proposal_revision: int,
        expected_graph_revision: int,
        title: str,
        summary: str,
        rationale: str,
        operations: tuple[ChangeOperation, ...],
        open_questions: tuple[OpenQuestion, ...] = (),
    ) -> ProposalDraftResult:
        """
        Append a new revision to an existing draft proposal.

        Only draft proposals may be revised. Existing revisions stay
        immutable, and neither engineering knowledge nor the graph is
        modified.

        A draft revision is not agreed engineering knowledge.
        Revision does not run applicability validation or imply
        approval. Approval and application are CLI-only.
        """
        revision = revise_draft(
            store,
            proposal_id,
            expected_proposal_revision=expected_proposal_revision,
            expected_graph_revision=expected_graph_revision,
            title=title,
            summary=summary,
            rationale=rationale,
            operations=operations,
            open_questions=open_questions,
        )

        return draft_result(revision)

    @server.tool()
    def get_proposal(
        proposal_id: UUID,
        revision: int | None = None,
    ) -> ProposalDetail:
        """
        Retrieve one proposal revision with its digest, base graph
        revision and any recorded approval.

        If revision is omitted, return the current revision.
        Historical revisions are marked is_current=false and are not
        the proposal's current draft.

        Any approval refers to the exact revision named by
        approval.proposal_revision, which may differ from the requested
        historical revision.

        This is a read-only retrieval. A draft is not agreed
        engineering knowledge; approval is CLI-only.
        """
        return get_proposal_detail(
            store,
            proposal_id,
            revision,
        )

    @server.tool()
    def list_proposals(
        status: ProposalStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> ProposalListPage:
        """
        Browse change proposals, optionally filtered by status.

        Results are paginated and ordered deterministically.
        Drafts are proposals, not agreed engineering knowledge or
        approval. Approval is CLI-only.
        """
        return list_proposal_page(
            store,
            status,
            limit=limit,
            offset=offset,
        )

    @server.tool()
    def get_proposal_history(
        proposal_id: UUID,
    ) -> list[ProposalHistoryEntry]:
        """
        Retrieve the revision history of a proposal in ascending
        revision order.

        Each entry identifies whether it is the current revision.
        Historical revisions are discussion context, not the current
        draft and not approved engineering knowledge.

        Approval remains CLI-only.
        """
        return get_proposal_history_entries(store, proposal_id)

    @server.tool()
    def validate_proposal(
        proposal_id: UUID,
        revision: int,
    ) -> ProposalValidationResult:
        """
        Validate one exact proposal revision against the current
        graph without modifying anything.

        Report structural, stale and engineering-integrity issues,
        blocking questions and whether the proposal is eligible for
        human approval. Validation does not authorize, approve or
        apply anything; approval and application are CLI-only.
        """
        return validation_result(
            ProposalValidator(store).validate(
                proposal_id,
                revision,
            )
        )

    return server
