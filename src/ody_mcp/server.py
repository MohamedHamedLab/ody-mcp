import functools
import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from . import profiles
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
    get_engineering_handoff as read_engineering_handoff,
)
from .application.feature_map import read_delivery_with_feature_maps
from .application.impact import (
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
    validate_implementation_contract as validate_contract,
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
    compare_proposal_revisions as compare_revisions,
)
from .application.proposal_queries import (
    draft_result,
    get_proposal_detail,
    get_proposal_history_entries,
    list_proposal_page,
    validation_result,
)
from .application.proposal_withdrawal import (
    withdraw_proposal as withdraw_draft,
)
from .application.proposal_workflow import ProposalValidator
from .application.queries import (
    EngineeringQueries,
)
from .application.record_provenance import (
    get_record_provenance as read_record_provenance,
)
from .application.scope_check import check_scope as check_implementation_scope_paths
from .application.story_graph import get_story_graph as read_story_graph
from .application.traceability import (
    get_traceability_report as read_traceability_report,
)
from .domain.checkpoints import (
    CheckpointStatus,
    CheckpointUpdateKind,
    ImplementationPlan,
)
from .domain.delivery import DeliveryStoryPlan
from .domain.evidence import (
    ImplementationEvidence,
    SourceCommit,
)
from .domain.implementation import (
    DEFAULT_WORK_TYPE,
    WorkType,
)
from .domain.knowledge import RecordKind
from .domain.proposals import (
    ChangeOperation,
    OpenQuestion,
    ProposalProvenance,
    ProposalReviewBrief,
    ProposalStatus,
)
from .domain.reviews import (
    FindingSeverity,
    FindingSubjectKind,
    ReviewType,
)
from .error_mapping import public_failure
from .evidence_store import EvidenceStore
from .implementation_store import (
    list_implementation_contracts as read_implementation_contracts,
)
from .implementation_store import (
    revise_implementation_contract as revise_contract,
)
from .server_resources import register_resources_and_prompts
from .server_workflow import register_workflow_tools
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
    if inspect.iscoroutinefunction(tool):

        @functools.wraps(tool)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await tool(*args, **kwargs)
            except ToolError:
                raise
            except Exception as error:
                failure = public_failure(error)
                if failure is not None:
                    raise ToolError(failure.render()) from error
                raise

        return async_wrapper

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
                annotations = ToolAnnotations(**profiles.tool_annotations(name))
                server.tool(annotations=annotations)(wrapped)
                tool_names.append(name)
            return wrapped

        return decorator

    @_register_tool()
    def get_project_summary(context: Context) -> dict[str, Any]:
        """Return project identity, schema version, graph revision, profile, and exposed tools."""
        summary = store.get_summary(tolerate_incompatible=True)

        return summary.model_copy(
            update={
                "mcp_protocol_version": context.protocol_version,
                "profile": profile,
                "tool_inventory": sorted(tool_names),
            }
        ).model_dump(mode="json")

    @_register_tool()
    def get_engineering_handoff(contract_id: UUID | None = None) -> dict[str, Any]:
        """Recover bounded read-only engineering context for a fresh session in one call."""
        return read_engineering_handoff(store, contract_id).model_dump(mode="json")

    @_register_tool()
    def get_markdown_delivery(milestone: str | None = None) -> dict[str, Any]:
        """Read saved delivery records and feature maps with linked checkpoint status."""
        return read_delivery_with_feature_maps(
            Path(store.get_summary().repository_root), store, milestone
        ).model_dump(mode="json")

    @_register_tool()
    def get_record(
        record_id: UUID,
        revision: int | None = None,
        at_graph_revision: int | None = None,
    ) -> dict[str, Any]:
        """Return one record by ID, optionally at a revision or as of a graph revision."""
        return {
            "result": queries.get_record(
                record_id,
                revision,
                at_graph_revision=at_graph_revision,
            ).model_dump(mode="json")
        }

    @_register_tool()
    def list_records(
        kind: RecordKind | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Browse current engineering records, optionally filtered by kind."""
        return queries.list_records(
            kind,
            limit=limit,
            offset=offset,
        ).model_dump(mode="json")

    @_register_tool()
    def search_records(
        query: str,
        kind: RecordKind | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Case-insensitive substring search over current engineering records."""
        return queries.search_records(
            query,
            kind,
            limit=limit,
            offset=offset,
        ).model_dump(mode="json")

    @_register_tool()
    def get_record_history(
        record_id: UUID,
    ) -> list[dict[str, Any]]:
        """Return all recorded revisions of an engineering record in ascending order."""
        return [item.model_dump(mode="json") for item in queries.get_record_history(record_id)]

    @_register_tool()
    def get_record_provenance(
        record_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
    ) -> dict[str, Any]:
        """Trace a record revision to its approving story or legacy applied proposal."""
        return read_record_provenance(store, record_id, revision).model_dump(mode="json")

    @_register_tool()
    def get_relationships(
        record_id: UUID,
        at_revision: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return active or historical incoming and outgoing relationships for a record."""
        return [
            rel.model_dump(mode="json")
            for rel in queries.get_relationships(record_id, at_revision)
        ]

    @_register_tool()
    def get_story(
        story_id: UUID,
    ) -> dict[str, Any]:
        """Return a user story with linked behaviors, requirements, decisions, and edges."""
        return queries.get_story(story_id).model_dump(mode="json")

    @_register_tool()
    def get_story_graph(
        story_id: UUID,
        source_commit: SourceCommit | None = None,
    ) -> dict[str, Any]:
        """Return a Mermaid story graph with verification status derived for source_commit."""
        return read_story_graph(store, story_id, source_commit).model_dump(mode="json")

    @_register_tool()
    def analyze_impact(
        record_id: UUID,
        max_depth: int = 5,
        max_records: int = 100,
    ) -> dict[str, Any]:
        """Find potentially affected records and dependency paths (read-only)."""
        return impact_analyzer.analyze(
            record_id,
            max_depth=max_depth,
            max_records=max_records,
        ).model_dump(mode="json")

    @_register_tool()
    def get_traceability_report() -> dict[str, Any]:
        """Report structural graph errors and advisory traceability gaps (read-only)."""
        return read_traceability_report(store).model_dump(mode="json")

    @_register_tool()
    def record_implementation_evidence(
        evidence: ImplementationEvidence, confirmed: bool = False
    ) -> dict[str, Any]:
        """Append confirmed source and verification references (requires confirmed=true)."""
        if not confirmed:
            raise ToolError("Set confirmed=true only when recording evidence is authorized.")
        return evidence_store.record(evidence).model_dump(mode="json")

    @_register_tool()
    def list_implementation_evidence(
        record_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
        source_commit: SourceCommit | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """List recorded evidence for a record revision and optional Git commit."""
        return evidence_store.list(
            record_id, revision, source_commit, limit, offset
        ).model_dump(mode="json")

    @_register_tool()
    def get_implementation_contract(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
        source_commit: SourceCommit | None = None,
    ) -> dict[str, Any]:
        """Read an authorized contract revision with derived freshness and verification status.

        Omit revision for the highest authorized revision; drafts are refused.
        Freshness and verification are derived on read and never stored.
        """
        return read_implementation_contract(
            store, contract_id, revision, source_commit
        ).model_dump(mode="json")

    @_register_tool()
    def get_implementation_contract_history(contract_id: UUID) -> dict[str, Any]:
        """List every revision of an implementation contract with lifecycle state and lineage."""
        return read_implementation_contract_history(store, contract_id).model_dump(mode="json")

    @_register_tool()
    def list_implementation_contracts(
        proposal_id: UUID,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> list[dict[str, Any]]:
        """List contract documents saved for an approved story or legacy applied proposal."""
        return [
            item.model_dump(mode="json")
            for item in read_implementation_contracts(store, proposal_id, limit, offset)
        ]

    @_register_tool()
    def validate_implementation_contract(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)] | None = None,
    ) -> dict[str, Any]:
        """Validate a contract revision and return blockers plus freshness (read-only)."""
        return validate_contract(store, contract_id, revision).model_dump(mode="json")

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
    ) -> dict[str, Any]:
        """Stage a draft next contract revision; owner CLI authorization is still required."""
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
        ).model_dump(mode="json")

    @_register_tool()
    def check_implementation_scope(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)],
        candidate_commit: str | None = None,
        include_untracked: bool = True,
    ) -> dict[str, Any]:
        """Compare changed paths against a contract's allowed and prohibited path scope."""
        return check_implementation_scope_paths(
            store,
            contract_id,
            revision,
            candidate_commit,
            include_untracked,
        ).model_dump(mode="json")

    @_register_tool()
    def register_implementation_candidate(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)],
        candidate_commit: str,
        created_by: str,
    ) -> dict[str, Any]:
        """Register an immutable commit hash under an authorized contract revision.

        Records scope violations rather than refusing. Candidate-scoped verification
        and review are handled by verify_checkpoint and record_checkpoint_review.
        """
        return register_candidate(
            store, contract_id, revision, candidate_commit, created_by
        ).model_dump(mode="json")

    @_register_tool()
    def get_implementation_candidate(candidate_id: UUID) -> dict[str, Any]:
        """Read one immutable implementation candidate and verify its digest."""
        return read_implementation_candidate(store, candidate_id).model_dump(mode="json")

    @_register_tool()
    def get_acceptance_readiness(candidate_id: UUID) -> dict[str, Any]:
        """Report whether a candidate has any known acceptance blocker."""
        return read_acceptance_readiness(store, candidate_id).model_dump(mode="json")

    @_register_tool()
    def record_implementation_review(
        candidate_id: UUID,
        review_type: ReviewType,
        reviewer: str,
        notes: str,
    ) -> dict[str, Any]:
        """Record a review bound to one exact implementation candidate."""
        return record_review(store, candidate_id, review_type, reviewer, notes).model_dump(
            mode="json"
        )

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
    ) -> dict[str, Any]:
        """Append one finding to a review; open blocking findings block acceptance."""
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
        ).model_dump(mode="json")

    @_register_tool()
    def update_review_finding(
        finding_id: UUID,
        action: str,
        actor: str,
        note: str | None = None,
        reason: str | None = None,
        scope: str | None = None,
        until: str | None = None,
    ) -> dict[str, Any]:
        """Move a review finding through its lifecycle (propose/withdraw/resolve/accept_risk)."""
        return update_finding(
            store,
            finding_id,
            action,
            actor,
            note=note,
            reason=reason,
            scope=scope,
            until=until,
        ).model_dump(mode="json")

    @_register_tool()
    def get_implementation_review(review_id: UUID) -> dict[str, Any]:
        """Read one review with its findings in sequence order."""
        return read_implementation_review(store, review_id).model_dump(mode="json")

    @_register_tool()
    def list_review_findings(
        candidate_id: UUID,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List a candidate's findings, optionally filtered by status."""
        return [
            item.model_dump(mode="json")
            for item in read_review_findings(store, candidate_id, status)
        ]

    @_register_tool()
    def start_implementation_checkpoint(
        contract_id: UUID,
        revision: Annotated[int, Field(ge=1)],
        title: str,
        objective: str,
        created_by: str,
        plan: ImplementationPlan,
    ) -> dict[str, Any]:
        """Start a proposed checkpoint with a scoped plan for owner approval."""
        return start_checkpoint(
            store, contract_id, revision, title, objective, created_by, plan
        ).model_dump(mode="json")

    @_register_tool()
    def record_implementation_checkpoint_update(
        checkpoint_id: UUID,
        kind: CheckpointUpdateKind,
        body: str,
        created_by: str,
    ) -> dict[str, Any]:
        """Append one lifecycle event and transition checkpoint status atomically."""
        return record_checkpoint_update(
            store, checkpoint_id, kind, body, created_by
        ).model_dump(mode="json")

    @_register_tool()
    def attach_implementation_candidate(
        checkpoint_id: UUID,
        candidate_id: UUID,
        created_by: str,
    ) -> dict[str, Any]:
        """Attach a clean-scope candidate and move an in-progress checkpoint to candidate_ready."""
        return attach_candidate_to_checkpoint(
            store, checkpoint_id, candidate_id, created_by
        ).model_dump(mode="json")

    @_register_tool()
    def complete_implementation_checkpoint(
        checkpoint_id: UUID,
        created_by: str,
        summary: str,
    ) -> dict[str, Any]:
        """Mark implementation work completed with a summary.

        Completion is not acceptance; owner acceptance is recorded separately
        through the CLI.
        """
        return finish_checkpoint(store, checkpoint_id, created_by, summary).model_dump(
            mode="json"
        )

    @_register_tool()
    def get_implementation_checkpoint(checkpoint_id: UUID) -> dict[str, Any]:
        """Read one checkpoint with its ordered, append-only events."""
        return read_implementation_checkpoint(store, checkpoint_id).model_dump(mode="json")

    @_register_tool()
    def list_implementation_checkpoints(
        contract_id: UUID,
        status: CheckpointStatus | None = None,
    ) -> list[dict[str, Any]]:
        """List checkpoints for a contract, optionally filtered by status."""
        return [
            item.model_dump(mode="json")
            for item in read_implementation_checkpoints(store, contract_id, status)
        ]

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
    ) -> dict[str, Any]:
        """Stage revision 1 of a draft change proposal (owner approval is CLI-only)."""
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

        return draft_result(revision).model_dump(mode="json")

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
    ) -> dict[str, Any]:
        """Append a new draft revision to an existing proposal (approval is CLI-only)."""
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

        return draft_result(revision).model_dump(mode="json")

    @_register_tool()
    def get_proposal(
        proposal_id: UUID,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """Read one proposal revision with digest, base graph revision, and approval."""
        return get_proposal_detail(
            store,
            proposal_id,
            revision,
        ).model_dump(mode="json")

    @_register_tool()
    def list_proposals(
        status: ProposalStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Browse change proposals, optionally filtered by status."""
        return list_proposal_page(
            store,
            status,
            limit=limit,
            offset=offset,
        ).model_dump(mode="json")

    @_register_tool()
    def get_proposal_history(
        proposal_id: UUID,
    ) -> list[dict[str, Any]]:
        """List a proposal's revision history in ascending order."""
        return [
            item.model_dump(mode="json")
            for item in get_proposal_history_entries(store, proposal_id)
        ]

    @_register_tool()
    def compare_proposal_revisions(
        proposal_id: UUID,
        from_revision: Annotated[int, Field(ge=1)],
        to_revision: Annotated[int, Field(ge=1)],
    ) -> dict[str, Any]:
        """Compare saved proposal revisions by metadata, targets, and open questions."""
        return compare_revisions(store, proposal_id, from_revision, to_revision).model_dump(
            mode="json"
        )

    @_register_tool()
    def validate_proposal(
        proposal_id: UUID,
        revision: int,
    ) -> dict[str, Any]:
        """Validate one exact proposal revision against the current graph without modifying it."""
        return validation_result(
            ProposalValidator(store).validate(
                proposal_id,
                revision,
            )
        ).model_dump(mode="json")

    @_register_tool()
    def withdraw_proposal(
        proposal_id: UUID,
        withdrawn_by: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Withdraw a draft proposal without modifying engineering knowledge."""
        return withdraw_draft(
            store,
            proposal_id,
            withdrawn_by=withdrawn_by,
            reason=reason,
        ).model_dump(mode="json")

    register_workflow_tools(_register_tool, store)
    register_resources_and_prompts(server, store, profile)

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
