import functools
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from . import profiles
from .application.acceptance import (
    AcceptanceReadiness,
)
from .application.acceptance import (
    acceptance_readiness as read_acceptance_readiness,
)
from .application.delivery_stories import (
    get_delivery_story as read_delivery_story,
)
from .application.delivery_stories import (
    get_native_delivery_story,
    list_native_delivery_story_ids,
)
from .application.delivery_stories import (
    save_delivery_story as write_delivery_story,
)
from .application.engineering_handoff import (
    EngineeringHandoff,
)
from .application.engineering_handoff import (
    get_engineering_handoff as read_engineering_handoff,
)
from .application.feature_map import DeliveryWithFeatureMaps, read_delivery_with_feature_maps
from .application.impact import (
    ImpactAnalysis,
    ImpactAnalyzer,
)
from .application.implementation_candidates import (
    get_implementation_candidate as read_implementation_candidate,
)
from .application.implementation_candidates import (
    register_implementation_candidate as register_candidate,
)
from .application.implementation_checkpoints import (
    attach_implementation_candidate as attach_candidate_to_checkpoint,
)
from .application.implementation_checkpoints import (
    complete_implementation_checkpoint as finish_checkpoint,
)
from .application.implementation_checkpoints import (
    get_implementation_checkpoint as read_implementation_checkpoint,
)
from .application.implementation_checkpoints import (
    list_implementation_checkpoints as read_implementation_checkpoints,
)
from .application.implementation_checkpoints import (
    record_implementation_checkpoint_update as record_checkpoint_update,
)
from .application.implementation_checkpoints import (
    start_implementation_checkpoint as start_checkpoint,
)
from .application.implementation_contract_validation import (
    ImplementationContractValidation,
)
from .application.implementation_contract_validation import (
    validate_implementation_contract as validate_contract,
)
from .application.implementation_contracts import (
    ContractRevisionHistory,
    ImplementationContractReport,
)
from .application.implementation_contracts import (
    get_implementation_contract as read_implementation_contract,
)
from .application.implementation_contracts import (
    get_implementation_contract_history as read_implementation_contract_history,
)
from .application.implementation_reviews import (
    get_implementation_review as read_implementation_review,
)
from .application.implementation_reviews import (
    list_review_findings as read_review_findings,
)
from .application.implementation_reviews import (
    record_implementation_review as record_review,
)
from .application.implementation_reviews import (
    record_review_finding as record_finding,
)
from .application.implementation_reviews import (
    update_review_finding as update_finding,
)
from .application.native_delivery import (
    NativeDeliveryError,
    NativeStoryPlan,
    save_native_story,
)
from .application.proposal_drafting import (
    draft_proposal,
)
from .application.proposal_drafting import (
    revise_proposal as revise_draft,
)
from .application.proposal_queries import (
    ProposalComparison,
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
from .application.proposal_queries import (
    compare_proposal_revisions as compare_revisions,
)
from .application.proposal_withdrawal import (
    withdraw_proposal as withdraw_draft,
)
from .application.proposal_workflow import ProposalValidator
from .application.queries import (
    EngineeringQueries,
    RecordPage,
    StoryContext,
)
from .application.record_provenance import (
    RecordProvenance,
)
from .application.record_provenance import (
    get_record_provenance as read_record_provenance,
)
from .application.scope_check import ScopeCheck
from .application.scope_check import check_scope as check_implementation_scope_paths
from .application.story_graph import StoryGraph
from .application.story_graph import get_story_graph as read_story_graph
from .application.traceability import (
    TraceabilityReport,
)
from .application.traceability import (
    get_traceability_report as read_traceability_report,
)
from .domain.candidates import ImplementationCandidate
from .domain.checkpoints import (
    CheckpointStatus,
    CheckpointUpdateKind,
    ImplementationCheckpoint,
    ImplementationCheckpointDetail,
    ImplementationPlan,
)
from .domain.delivery import DeliveryStoryPlan
from .domain.evidence import (
    EvidencePage,
    ImplementationEvidence,
    RecordedEvidence,
    SourceCommit,
)
from .domain.implementation import (
    DEFAULT_WORK_TYPE,
    ImplementationContract,
    WorkType,
)
from .domain.knowledge import KnowledgeRecord, RecordKind
from .domain.proposals import (
    ChangeOperation,
    ChangeProposal,
    OpenQuestion,
    ProposalProvenance,
    ProposalReviewBrief,
    ProposalStatus,
)
from .domain.relationships import StoredRelationship
from .domain.reviews import (
    FindingSeverity,
    FindingSubjectKind,
    ImplementationFinding,
    ImplementationReview,
    ImplementationReviewDetail,
    ReviewType,
)
from .error_mapping import public_failure
from .evidence_store import EvidenceStore
from .implementation_store import (
    ContractRevisionSummary,
)
from .implementation_store import (
    list_implementation_contracts as read_implementation_contracts,
)
from .implementation_store import (
    revise_implementation_contract as revise_contract,
)
from .models import ProjectSummary
from .store import ProjectStore
from .version import application_version


class _ProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operations: tuple[ChangeOperation, ...] = Field(min_length=1)
    open_questions: tuple[OpenQuestion, ...] = ()
    provenance: ProposalProvenance | None = None
    review_brief: ProposalReviewBrief | None = None


def _proposal_input(
    store: ProjectStore,
    operations: tuple[ChangeOperation, ...],
    open_questions: tuple[OpenQuestion, ...],
    operations_file: str | None,
    provenance: ProposalProvenance | None,
    review_brief: ProposalReviewBrief | None,
) -> _ProposalInput:
    if operations_file is None:
        return _ProposalInput(
            operations=operations,
            open_questions=open_questions,
            provenance=provenance,
            review_brief=review_brief,
        )
    if operations or open_questions or provenance is not None or review_brief is not None:
        raise ValueError("Use operations_file or pass the proposal content inline.")

    relative_path = Path(operations_file)
    staging_directory = Path(".ody/proposals")
    if relative_path.parent != staging_directory or relative_path.suffix != ".json":
        raise ValueError("operations_file must be a project-relative .ody/proposals/*.json file.")

    project_root = Path(store.get_summary().repository_root)
    file_path = (project_root / relative_path).resolve()
    if file_path.parent != project_root / staging_directory or not file_path.is_file():
        raise ValueError(
            "operations_file must be a regular file in the project's staging directory."
        )

    return _ProposalInput.model_validate_json(file_path.read_bytes())


def _translates_public_failures(tool: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return tool(*args, **kwargs)
        except ToolError:
            raise
        except Exception as error:
            failure = public_failure(error)
            if failure is not None:
                raise ToolError(failure.render()) from error
            raise

    return wrapper


def build_server(store: ProjectStore, profile: str = "full", *, _legacy: bool = False) -> MCPServer:
    if profile not in profiles.PROFILE_NAMES:
        raise profiles.UnknownProfileError(
            f"Unknown profile '{profile}'. Choose one of: {', '.join(profiles.PROFILE_NAMES)}."
        )

    if profile == "reader" and not store.read_only:
        raise profiles.StoreProfileMismatchError(
            "Profile 'reader' requires a read-only store; the supplied store is read-write."
        )

    if profile != "reader" and store.read_only:
        raise profiles.StoreProfileMismatchError(
            f"Profile '{profile}' requires a read-write store; the supplied store is read-only."
        )

    exposed_tool_names = set(profiles.tools_for_profile(profile, _legacy=_legacy))

    server = MCPServer("ody", version=application_version())

    queries = EngineeringQueries(store)
    impact_analyzer = ImpactAnalyzer(store)
    evidence_store = EvidenceStore(store)

    tool_names: list[str] = []
    registered_names: list[str] = []

    def _register_tool() -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(tool: Callable[..., Any]) -> Callable[..., Any]:
            wrapped = _translates_public_failures(tool)
            name = wrapped.__name__
            registered_names.append(name)
            if name in exposed_tool_names:
                server.tool()(wrapped)
                tool_names.append(name)
            return wrapped

        return decorator

    @_register_tool()
    def get_project_summary(context: Context) -> ProjectSummary:
        """
        Retrieve persistent project identity, schema version,
        and current engineering graph revision.

        Initialization does not establish implementation
        progress or specification completeness.
        """
        summary = store.get_summary(tolerate_incompatible=True)

        return summary.model_copy(
            update={
                "mcp_protocol_version": context.protocol_version,
                "profile": profile,
                "tool_inventory": sorted(tool_names),
            }
        )

    @_register_tool()
    def get_engineering_handoff(contract_id: UUID | None = None) -> EngineeringHandoff:
        """Recover the engineering context a fresh session needs in one read-only call.

        Assembles project identity, bounded approved context, the selected
        contract with derived freshness and validation, the active checkpoint
        with recent events, the attached or latest candidate, derived
        verification, the candidate's reviews and active blocking findings,
        whether the current candidate is accepted with its drift, blockers, and
        the actions currently available. Lists are bounded and report what they
        omitted. Nothing is written.
        """
        return read_engineering_handoff(store, contract_id)

    @_register_tool()
    def get_markdown_delivery(milestone: str | None = None) -> DeliveryWithFeatureMaps:
        """Read saved delivery records and feature maps with linked checkpoint status."""
        return read_delivery_with_feature_maps(
            Path(store.get_summary().repository_root), store, milestone
        )

    @_register_tool()
    def get_record(
        record_id: UUID,
        revision: int | None = None,
        at_graph_revision: int | None = None,
    ) -> KnowledgeRecord:
        """
        Retrieve an engineering record by its stable identity.

        If revision is omitted, return its latest recorded
        revision. Otherwise, return the specified revision.
        Optionally return the latest revision recorded at or
        before a graph revision. Revisions written before
        schema 9 have unknown attribution and are not returned
        by an as-of graph revision query.
        """
        return queries.get_record(
            record_id,
            revision,
            at_graph_revision=at_graph_revision,
        )

    @_register_tool()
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

    @_register_tool()
    def search_records(
        query: str,
        kind: RecordKind | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RecordPage:
        """
        Search current engineering record content using
        Unicode-aware case-insensitive substring matching.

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

    @_register_tool()
    def get_record_history(
        record_id: UUID,
    ) -> list[KnowledgeRecord]:
        """
        Retrieve all recorded revisions of an engineering
        record in ascending revision order.
        """
        return queries.get_record_history(record_id)

    @_register_tool()
    def get_record_provenance(
        record_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
    ) -> RecordProvenance:
        """Trace an exact record revision to its applied proposal, if an approval was recorded."""
        return read_record_provenance(store, record_id, revision)

    @_register_tool()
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

    @_register_tool()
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

    @_register_tool()
    def get_story_graph(
        story_id: UUID,
        source_commit: SourceCommit | None = None,
    ) -> StoryGraph:
        """
        Return a Mermaid story graph with verification status derived for
        the specified commit.

        The status is derived from recorded evidence, not recorded as a
        rollup. It is one of not_verified, partially_verified, failed,
        blocked, stale or verified. A record is verified only when every
        acceptance criterion of every behaviour in scope has a passing
        observation at the exact record revision and commit; a requirement
        needs one applicable passing observation. Evidence for another
        revision or commit is stale and does not override applicable
        evidence. A later pass cannot hide an earlier failure, and a
        passing observation without acceptance-criterion IDs cannot verify
        a behaviour. Without a requested commit, the status is
        not_verified.
        """
        return read_story_graph(store, story_id, source_commit)

    @_register_tool()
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
        Potentially affected records are prioritised over
        related context within max_records, output order is
        deterministic, and incomplete traversal is reported.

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

    @_register_tool()
    def get_traceability_report() -> TraceabilityReport:
        """
        Report project-wide structural graph errors separately from advisory
        traceability gaps, deterministically and from one read-only snapshot.

        Findings are derived only from recorded relationships and recorded
        verification observations. The report is never a gate for approval or
        implementation, and an empty report does not prove completeness.
        """
        return read_traceability_report(store)

    @_register_tool()
    def record_implementation_evidence(
        evidence: ImplementationEvidence, confirmed: bool = False
    ) -> RecordedEvidence:
        """Append confirmed source and verification references for an exact engineering revision."""
        if not confirmed:
            raise ToolError("Set confirmed=true only when recording evidence is authorized.")
        return evidence_store.record(evidence)

    @_register_tool()
    def list_implementation_evidence(
        record_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
        source_commit: SourceCommit | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> EvidencePage:
        """List recorded evidence for the current or specified revision and optional Git commit."""
        return evidence_store.list(record_id, revision, source_commit, limit, offset)

    @_register_tool()
    def get_implementation_contract(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
        source_commit: SourceCommit | None = None,
    ) -> ImplementationContractReport:
        """
        Read an owner-authorized scope, its freshness and linked
        verification for a commit.

        Omit revision to receive the highest authorized revision. Supply
        revision to address one exact revision, including a revoked or
        superseded revision whose history remains readable; a draft revision
        does not authorize work and is refused. is_current reports whether the
        returned revision is the contract's latest revision. revision_state is
        the exact stored lifecycle state: draft, authorized, revoked or
        superseded. A revoked or superseded revision reports state stale and
        its revocation or supersession attribution, and cannot authorize work.
        No MCP tool can revoke or supersede a contract revision.

        freshness.state is fresh, review_required or stale and is derived
        from the current graph on every read; it is never stored and does not
        change the graph revision or any row. Structured reasons name the
        affected record, decision or relationship in a deterministic order.
        Only changes connected to the contract's scoped records, constraining
        decisions and incident relationships affect freshness; unrelated
        graph activity is ignored. A revoked authorization is reported as
        AUTHORIZATION_REVOKED and a superseded one as AUTHORIZATION_SUPERSEDED,
        both at stale severity. The recorded repository baseline is re-checked:
        an unknown repository or missing baseline commit requires review and is
        never treated as clean. Verification coverage is still reported as
        not_checked and never changes the state.

        Verification status is derived using the same vocabulary and
        arithmetic as the story graph: not_verified, partially_verified,
        failed, blocked, stale or verified. A record is verified only when
        every acceptance criterion of every behaviour in the contract has a
        passing observation at the exact record revision and commit; a
        requirement needs one applicable passing observation. Evidence for
        another revision or commit is stale and does not override
        applicable evidence. A later pass cannot hide an earlier failure,
        and a passing observation without acceptance-criterion IDs cannot
        verify a behaviour. Without a requested commit, no verification
        report is produced.
        """
        return read_implementation_contract(store, contract_id, revision, source_commit)

    @_register_tool()
    def get_implementation_contract_history(contract_id: UUID) -> ContractRevisionHistory:
        """
        List every revision of an implementation contract in order.

        Each entry reports the revision number, state (draft, authorized,
        revoked or superseded), digest, creation time, rationale, whether it
        is current, the authorisation attribution and, where applicable, the
        revocation attribution and the revision that superseded it. A draft
        revision is not authorized scope and cannot authorize work; a revoked
        or superseded revision no longer authorizes work but keeps its history,
        attribution and evidence. No MCP tool can revoke or supersede a
        contract revision.
        """
        return read_implementation_contract_history(store, contract_id)

    @_register_tool()
    def list_implementation_contracts(
        proposal_id: UUID,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> list[ImplementationContract]:
        """
        List implementation contracts saved for an applied proposal.

        Each item is the document of the contract's current revision, regardless
        of state: authorized, draft, revoked or superseded. One contract's state
        never prevents listing the others. The item shape carries no state, so
        read the state with get_implementation_contract or
        get_implementation_contract_history.
        """
        return read_implementation_contracts(store, proposal_id, limit, offset)

    @_register_tool()
    def validate_implementation_contract(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
    ) -> ImplementationContractValidation:
        """
        Validate one implementation contract revision without modifying anything.

        Checks existence, decoding, current and authorized state, approval
        lineage, scoped revisions, behavior presence, constraining decisions,
        criterion membership and scope completeness. Baseline commit existence
        and repository identity, diff scope and path enforcement, verification
        specification coverage, and symbol-level restrictions are not checked
        here; use check_implementation_scope to evaluate changed paths against
        the scope. eligible means no known blocker, not verified safety.

        The result also carries the same derived freshness object reported by
        get_implementation_contract for the same revision, so review-level
        findings such as changed acceptance criteria, retired incident
        relationships or legacy graph attribution stay visible without
        blocking eligibility.
        """
        return validate_contract(store, contract_id, revision)

    @_register_tool()
    def revise_implementation_contract(
        contract_id: UUID,
        expected_revision: Annotated[int, Field(ge=1)],
        rationale: str,
        record_ids: tuple[UUID, ...] = (),
        baseline_commit: str | None = None,
        allowed_paths: tuple[str, ...] = (),
        prohibited_paths: tuple[str, ...] = (),
        exclusions: tuple[str, ...] = (),
        assumptions: tuple[str, ...] = (),
        open_questions: tuple[str, ...] = (),
        work_type: WorkType = DEFAULT_WORK_TYPE,
    ) -> ContractRevisionSummary:
        """
        Create the next revision of an implementation contract as a draft.

        This only stages a proposed scope change. A draft revision does not
        authorize work: scope loading, evidence recording and contract
        retrieval keep using the latest authorized revision until the owner
        authorizes the draft. No MCP tool can authorize a revision; the
        interactive owner CLI is the only path. Revision refuses while a
        previous draft is still awaiting authorization, and expected_revision
        must be the contract's current revision.
        """
        return revise_contract(
            store,
            contract_id,
            expected_revision,
            rationale,
            record_ids,
            baseline_commit=baseline_commit,
            allowed_paths=allowed_paths,
            prohibited_paths=prohibited_paths,
            exclusions=exclusions,
            assumptions=assumptions,
            open_questions=open_questions,
            work_type=work_type,
        )

    @_register_tool()
    def check_implementation_scope(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)],
        candidate_commit: str | None = None,
        include_untracked: bool = True,
    ) -> ScopeCheck:
        """
        Compare changed paths with an authorized contract's path scope.

        This detects out-of-scope change; it does not prevent an edit. It is
        read-only and never writes a row, advances the graph revision or
        mutates the repository. Prohibited paths take precedence over allowed
        paths, renamed and copied files report both sides, and untracked files
        are included unless include_untracked is false. Comparing to the
        working tree subtracts paths that were already dirty at authorization;
        a candidate commit compares baseline to candidate only. Symbol-level
        restrictions are not supported. An unknown repository or baseline, or
        an unresolvable candidate, returns checked=false with an honest reason
        rather than a clean result.
        """
        return check_implementation_scope_paths(
            store,
            contract_id,
            revision,
            candidate_commit,
            include_untracked,
        )

    @_register_tool()
    def register_implementation_candidate(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)],
        candidate_commit: str,
        created_by: str,
    ) -> ImplementationCandidate:
        """
        Register one immutable commit under one exact contract revision.

        A candidate is one immutable commit, not a branch, tag or working
        tree: those are mutable, so they are refused and a full or
        abbreviated hexadecimal object name is required. Registration
        resolves and stores the full commit and records the scope verdict
        computed at that commit. A candidate with violations is recorded,
        never refused, so the owner and reviewer see the finding. Candidates
        are append-only: registration never updates or deletes a candidate.

        A new candidate inherits nothing from an earlier candidate.
        Changing the candidate makes earlier candidate-scoped evidence
        inapplicable; verification and review must bind to the specific
        candidate. Candidate-scoped verification and review are Phase 5
        work and are not implemented yet.
        """
        return register_candidate(store, contract_id, revision, candidate_commit, created_by)

    @_register_tool()
    def get_implementation_candidate(candidate_id: UUID) -> ImplementationCandidate:
        """
        Read one immutable implementation candidate and verify its digest.

        A candidate records one commit under one contract revision and the
        scope verdict computed when it was registered. It is immutable and
        never deleted, so reading one never changes it, the graph revision or
        any other row. A candidate with violations is returned as recorded,
        not as a refusal.
        """
        return read_implementation_candidate(store, candidate_id)

    @_register_tool()
    def get_acceptance_readiness(candidate_id: UUID) -> AcceptanceReadiness:
        """Report whether a candidate has any known acceptance blocker."""
        return read_acceptance_readiness(store, candidate_id)

    @_register_tool()
    def record_implementation_review(
        candidate_id: UUID,
        review_type: ReviewType,
        reviewer: str,
        notes: str,
    ) -> ImplementationReview:
        """Record one review bound to an exact implementation candidate.

        A review binds to one exact candidate and its contract revision and does
        not transfer to a new candidate. review_type is correctness,
        architecture, tests, security, maintainability or usability. Recording a
        review does not authorise acceptance or implementation; it only records
        that the candidate was reviewed.
        """
        return record_review(store, candidate_id, review_type, reviewer, notes)

    @_register_tool()
    def record_review_finding(
        review_id: UUID,
        severity: FindingSeverity,
        blocking: bool,
        subject_kind: FindingSubjectKind,
        subject_ref: str,
        description: str,
        expected: str,
        actual: str,
        raised_by: str,
        reproduction: str | None = None,
        evidence_refs: tuple[UUID, ...] = (),
    ) -> ImplementationFinding:
        """Append one finding to a review, assigning the next sequence number.

        Findings are append-only and never deleted. severity is critical, high,
        medium, low or advisory; subject_kind is record, criterion, file,
        symbol, evidence or other. A blocking finding still open or with a
        proposed resolution blocks acceptance readiness. Evidence references are
        stored as opaque ids; recording a finding is not acceptance.
        """
        return record_finding(
            store,
            review_id,
            severity,
            blocking,
            subject_kind,
            subject_ref,
            description,
            expected,
            actual,
            reproduction,
            evidence_refs,
            raised_by,
        )

    @_register_tool()
    def update_review_finding(
        finding_id: UUID,
        action: str,
        actor: str,
        note: str | None = None,
        reason: str | None = None,
        scope: str | None = None,
        until: str | None = None,
    ) -> ImplementationFinding:
        """Move one finding through its lifecycle with attribution.

        Allowed actions are propose_resolution, withdraw_resolution, resolve,
        accept_risk and mark_not_applicable. open can move to
        resolution_proposed, accepted_risk or not_applicable;
        resolution_proposed can move to resolved or back to open on withdrawal.
        resolved, accepted_risk and not_applicable are terminal. A blocking
        finding cannot be resolved by the person who raised it or proposed its
        resolution. Names are unauthenticated local input, so that rule is
        cooperative, not a security boundary. There is no delete or in-place
        edit action.
        """
        return update_finding(
            store,
            finding_id,
            action,
            actor,
            note=note,
            reason=reason,
            scope=scope,
            until=until,
        )

    @_register_tool()
    def get_implementation_review(review_id: UUID) -> ImplementationReviewDetail:
        """Read one review with its findings in sequence order.

        Reading never edits the review, a finding or any other row. A review is
        not owner acceptance and does not authorise implementation.
        """
        return read_implementation_review(store, review_id)

    @_register_tool()
    def list_review_findings(
        candidate_id: UUID,
        status: str | None = None,
    ) -> list[ImplementationFinding]:
        """List one candidate's findings, optionally filtered by status.

        status is open, resolution_proposed, resolved, accepted_risk or
        not_applicable. Results are ordered by review time, review id and
        finding sequence. Findings are append-only and never deleted.
        """
        return read_review_findings(store, candidate_id, status)

    @_register_tool()
    def start_implementation_checkpoint(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)],
        title: str,
        objective: str,
        created_by: str,
        plan: ImplementationPlan,
    ) -> ImplementationCheckpoint:
        """Start a proposed checkpoint carrying a plan for the owner to approve.

        The contract revision must be current and authorized with a captured
        baseline. The plan's files and criteria must fit that scope. One
        checkpoint per revision may be non-terminal. Use the owner CLI to
        approve or withdraw a proposed checkpoint.
        """
        return start_checkpoint(store, contract_id, revision, title, objective, created_by, plan)

    @_register_tool()
    def record_implementation_checkpoint_update(
        checkpoint_id: UUID,
        kind: CheckpointUpdateKind,
        body: str,
        created_by: str,
    ) -> ImplementationCheckpointDetail:
        """Append one lifecycle event and perform its status transition atomically.

        kind is progress, blocker, blocker_resolved, verification_recorded or
        note. Events are append-only: no public operation edits or deletes one,
        and sequence numbers are assigned by the server from 1. A proposed
        checkpoint accepts no agent events until the owner approves it.
        Completed and withdrawn checkpoints accept no further agent events.
        """
        return record_checkpoint_update(store, checkpoint_id, kind, body, created_by)

    @_register_tool()
    def attach_implementation_candidate(
        checkpoint_id: UUID,
        candidate_id: UUID,
        created_by: str,
    ) -> ImplementationCheckpointDetail:
        """Attach a candidate that belongs to the checkpoint's contract revision.

        The candidate must have clean contract scope under the same contract
        revision. Its changed paths since the checkpoint baseline must be in
        the approved plan. A valid attachment moves in_progress to
        candidate_ready and appends one candidate_attached event.
        """
        return attach_candidate_to_checkpoint(store, checkpoint_id, candidate_id, created_by)

    @_register_tool()
    def complete_implementation_checkpoint(
        checkpoint_id: UUID,
        created_by: str,
        summary: str,
    ) -> ImplementationCheckpointDetail:
        """Record that the implementer finished the unit of work.

        Completion requires a non-empty summary, sets the status to completed
        and appends the summary as a final note event. A second completion is
        refused. Completion is not acceptance: this act does not approve the
        work, and acceptance is recorded separately through the owner CLI.
        """
        return finish_checkpoint(store, checkpoint_id, created_by, summary)

    @_register_tool()
    def get_implementation_checkpoint(checkpoint_id: UUID) -> ImplementationCheckpointDetail:
        """Read one checkpoint with its ordered, append-only events.

        Reading never edits an event, the checkpoint or any other row. A
        completed checkpoint reports that the implementer finished; it does not
        report owner acceptance.
        """
        return read_implementation_checkpoint(store, checkpoint_id)

    @_register_tool()
    def list_implementation_checkpoints(
        contract_id: UUID,
        status: CheckpointStatus | None = None,
    ) -> list[ImplementationCheckpoint]:
        """List checkpoints for a contract, optionally filtered by status.

        Status is one of proposed, open, in_progress, blocked, candidate_ready
        or completed. Completion is not acceptance.
        """
        return read_implementation_checkpoints(store, contract_id, status)

    @_register_tool()
    def save_delivery_story(
        plan: NativeStoryPlan,
        expected_graph_revision: int,
        story_id: UUID | None = None,
        expected_revision: Annotated[int, Field(ge=1)] | None = None,
        open_questions: tuple[OpenQuestion, ...] = (),
        native: bool | None = None,
    ) -> dict[str, Any]:
        """Save a draft story and ordered checkpoints.

        With native=true, write a direct, versioned story draft and its graph
        links without creating a proposal. Confirm its graph approval through
        approve-story. It authorizes planning each checkpoint within the
        approved story.
        """
        if native is False and not _legacy:
            raise NativeDeliveryError("Only native stories are available through this server.")
        if native is True or not _legacy:
            if open_questions:
                raise NativeDeliveryError(
                    "Resolve open questions before saving a native story for approval."
                )
            return save_native_story(
                store,
                plan,
                expected_graph_revision=expected_graph_revision,
                story_id=story_id,
                expected_revision=expected_revision,
            ).model_dump(mode="json")
        if plan.requirement_ids or plan.decision_ids or plan.new_requirements:
            raise NativeDeliveryError("Graph links require a native delivery story.")
        return write_delivery_story(
            store,
            DeliveryStoryPlan.model_validate(
                plan.model_dump(exclude={"requirement_ids", "decision_ids", "new_requirements"})
            ),
            expected_graph_revision,
            story_id=story_id,
            expected_revision=expected_revision,
            open_questions=open_questions,
        ).model_dump(mode="json")

    @_register_tool()
    def get_delivery_story(
        story_id: UUID | None = None, native: bool | None = None
    ) -> dict[str, Any]:
        """Read an existing delivery story or its native graph approval."""
        if native is False and not _legacy:
            raise NativeDeliveryError("Only native stories are available through this server.")
        if native is True or not _legacy:
            if story_id is None:
                ids = list_native_delivery_story_ids(store, 1, 0)
                if not ids:
                    return {"status": "no_story", "next": "Start from the current requirement."}
                story_id = ids[0]
            return get_native_delivery_story(store, story_id).model_dump(mode="json")
        if story_id is None:
            raise NativeDeliveryError("Give the archived story ID.")
        return read_delivery_story(store, story_id).model_dump(mode="json")

    @_register_tool()
    def draft_change(
        title: str,
        summary: str,
        rationale: str,
        expected_graph_revision: int,
        operations: tuple[ChangeOperation, ...] = (),
        open_questions: tuple[OpenQuestion, ...] = (),
        operations_file: str | None = None,
        provenance: ProposalProvenance | None = None,
        review_brief: ProposalReviewBrief | None = None,
        request_id: UUID | None = None,
    ) -> ProposalDraftResult:
        """
        Prepare revision 1 of a draft change proposal for human
        review.

        Use this to stage proposed record or relationship changes;
        nothing is applied and engineering knowledge is unchanged.

        A draft is not agreed engineering knowledge and does not
        authorize anything. Drafting does not run applicability
        validation. Approval and application are CLI-only.

        Pass operations, open_questions and optional provenance inline or
        together in a project-relative .ody/proposals/*.json operations_file.
        Submit the five sections in review_brief inline or inside operations_file.
        Supply request_id to make retries replay the original draft.
        """
        proposal_input = _proposal_input(
            store, operations, open_questions, operations_file, provenance, review_brief
        )
        revision = draft_proposal(
            store,
            title=title,
            summary=summary,
            rationale=rationale,
            operations=proposal_input.operations,
            open_questions=proposal_input.open_questions,
            expected_graph_revision=expected_graph_revision,
            provenance=proposal_input.provenance,
            review_brief=proposal_input.review_brief,
            request_id=request_id,
        )

        return draft_result(revision)

    @_register_tool()
    def revise_proposal(
        proposal_id: UUID,
        expected_proposal_revision: int,
        expected_graph_revision: int,
        title: str,
        summary: str,
        rationale: str,
        operations: tuple[ChangeOperation, ...] = (),
        open_questions: tuple[OpenQuestion, ...] = (),
        operations_file: str | None = None,
        provenance: ProposalProvenance | None = None,
        review_brief: ProposalReviewBrief | None = None,
        request_id: UUID | None = None,
    ) -> ProposalDraftResult:
        """
        Append a new revision to an existing draft proposal.

        Only draft proposals may be revised. Existing revisions stay
        immutable, and neither engineering knowledge nor the graph is
        modified.

        A draft revision is not agreed engineering knowledge.
        Revision does not run applicability validation or imply
        approval. Approval and application are CLI-only.

        Pass the complete operations and open_questions inline or in a
        project-relative .ody/proposals/*.json operations_file. Omit
        provenance to carry it forward, or include its replacement there.
        Submit a fresh review_brief for the new revision.
        Supply request_id to make retries replay the original revision.
        """
        proposal_input = _proposal_input(
            store, operations, open_questions, operations_file, provenance, review_brief
        )
        revision = revise_draft(
            store,
            proposal_id,
            expected_proposal_revision=expected_proposal_revision,
            expected_graph_revision=expected_graph_revision,
            title=title,
            summary=summary,
            rationale=rationale,
            operations=proposal_input.operations,
            open_questions=proposal_input.open_questions,
            provenance=proposal_input.provenance,
            review_brief=proposal_input.review_brief,
            request_id=request_id,
        )

        return draft_result(revision)

    @_register_tool()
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

    @_register_tool()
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

    @_register_tool()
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

    @_register_tool()
    def compare_proposal_revisions(
        proposal_id: UUID,
        from_revision: Annotated[int, Field(ge=1)],
        to_revision: Annotated[int, Field(ge=1)],
    ) -> ProposalComparison:
        """Compare saved proposal revisions by metadata, operation targets and open question IDs."""
        return compare_revisions(store, proposal_id, from_revision, to_revision)

    @_register_tool()
    def validate_proposal(
        proposal_id: UUID,
        revision: int,
    ) -> ProposalValidationResult:
        """
        Validate one exact proposal revision against the current
        graph without modifying anything.

        Report structural, stale and engineering-integrity issues,
        blocking questions and whether the proposal is eligible for
        human approval. The whole decision is read from one consistent
        snapshot and simulation is rolled back. Operation failures are
        reported one at a time: only the first failing operation is
        reported, not an exhaustive list. Validation does not authorize,
        approve or apply anything; approval and application are CLI-only.
        """
        return validation_result(
            ProposalValidator(store).validate(
                proposal_id,
                revision,
            )
        )

    @_register_tool()
    def withdraw_proposal(
        proposal_id: UUID,
        withdrawn_by: str,
        reason: str | None = None,
    ) -> ChangeProposal:
        """
        Abandon a draft proposal, recording who withdrew it, when and an
        optional reason.

        Withdrawal changes only the proposal's lifecycle state; it
        withdraws nothing from engineering knowledge, applies no
        operations and does not advance the graph revision. An applied
        proposal cannot be withdrawn. Repeating the call returns the
        existing withdrawal unchanged. No engineering record is retired.
        """
        return withdraw_draft(
            store,
            proposal_id,
            withdrawn_by=withdrawn_by,
            reason=reason,
        )

    manifest_names = set(profiles.TOOL_PROFILES)
    registered = set(registered_names)
    missing_from_manifest = registered - manifest_names
    unregistered_manifest = manifest_names - registered

    if missing_from_manifest or unregistered_manifest:
        problems: list[str] = []

        if missing_from_manifest:
            problems.append(
                "registered tool(s) missing from the manifest: "
                + ", ".join(sorted(missing_from_manifest))
            )

        if unregistered_manifest:
            problems.append(
                "manifest entries with no registered tool: "
                + ", ".join(sorted(unregistered_manifest))
            )

        raise profiles.ToolManifestDriftError("; ".join(problems))

    return server
