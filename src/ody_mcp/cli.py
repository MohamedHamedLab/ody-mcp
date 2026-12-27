"""
Ody command-line interface.

`approve` is a cooperative governance boundary, not an authenticated
security boundary: the approver string is unverified local input and
the confirmation prompt checks human intent, not identity.

Approver resolution order:

1. `--approver`
2. the `ODY_APPROVER` environment variable
3. the local account name from `getpass.getuser()`

The preview is read before prompting. No database transaction is held
while waiting for confirmation; the approval transaction opens only
after the operator confirms.
"""

import argparse
import getpass
import os
import re
import sys
import traceback
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import get_args
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from .application.acceptance_brief import (
    AcceptanceBriefError,
    AcceptanceBriefStaleError,
    render_acceptance_brief_for,
    verify_acceptance_brief,
)
from .application.checkpoint_brief import (
    BriefStaleError,
    CheckpointBriefError,
    render_checkpoint_brief_for,
    verify_brief_matches_checkpoint,
)
from .application.checkpoint_report import render_checkpoint_report_for
from .application.contract_document import (
    ContractBriefError,
    ContractBriefStaleError,
    render_contract_document,
    verify_contract_brief_matches,
)
from .application.delivery_stories import approve_delivery_story, get_delivery_story
from .application.engineering_handoff import get_engineering_handoff
from .application.generated_markdown import write_atomically
from .application.implementation_acceptance import (
    AcceptancePreview,
    ImplementationAcceptanceArgumentError,
    preview_implementation_acceptance,
    record_implementation_acceptance,
)
from .application.implementation_baseline import BaselineInspection, inspect_baseline
from .application.implementation_checkpoint_approval import (
    CheckpointApprovalPreview,
    approve_implementation_checkpoint,
    preview_checkpoint_approval,
    withdraw_implementation_checkpoint,
)
from .application.implementation_checkpoints import ImplementationCheckpointArgumentError
from .application.implementation_contract_authorization import (
    ContractRevisionAuthorizationPreview,
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from .application.implementation_contract_revocation import (
    ContractRevisionRevocationPreview,
    preview_contract_revision_revocation,
    revoke_contract_revision,
)
from .application.knowledge_sync import sync_markdown_to_knowledge_graph
from .application.native_delivery import approve_native_story, get_native_story
from .application.project_status import render_project_status_for
from .application.proposal_approval import (
    ProposalPreview,
    approve_proposal,
    preview_proposal,
)
from .application.proposal_document import (
    ProposalBriefError,
    ProposalBriefStaleError,
    render_proposal_document,
    verify_proposal_brief_matches,
)
from .application.story_build_readiness import BuildStep, resolve_feature, story_build_readiness
from .application.story_graph import get_story_graph
from .application.traceability_document import render_traceability_document_for
from .board import DEFAULT_BOARD_PORT, BoardError, run_board, serve_board_in_background
from .cli_review import register_review_parser, run_review_command
from .domain.checkpoints import ImplementationPlan
from .domain.evidence import SourceCommit
from .domain.implementation import (
    DEFAULT_WORK_TYPE,
    ImplementationScopeArgumentError,
    WorkType,
    require_owner_execution_scope,
)
from .domain.knowledge import (
    Behavior,
    Decision,
    KnowledgeRecord,
    Requirement,
    UserStory,
)
from .domain.proposals import Approval, ProposalStatus
from .error_mapping import public_failure
from .errors import AuthorizationRequiredError
from .implementation_store import (
    ImplementationContractError,
    authorize_implementation,
    preview_implementation_scope,
)
from .integrations.git import resolve_commit
from .profiles import PROFILE_NAMES
from .server import build_server
from .store import (
    ProjectMismatchError,
    ProjectNotFoundError,
    ProjectStore,
)


def _source_commit(value: str) -> SourceCommit:
    try:
        return TypeAdapter(SourceCommit).validate_python(value)
    except ValidationError as error:
        raise argparse.ArgumentTypeError("Provide a full lowercase Git commit hash.") from error


def _baseline_commit(value: str) -> str:
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value):
        raise argparse.ArgumentTypeError("Provide a full lowercase Git commit hash.")
    return value


def _build_parser(*, _legacy: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ody engineering knowledge and governance")

    commands = parser.add_subparsers(
        dest="command",
        required=True,
    )

    init_parser = commands.add_parser("init")
    init_parser.add_argument("--project", type=Path, required=True)
    init_parser.add_argument("--state", type=Path, required=True)
    init_parser.add_argument("--name")

    serve_parser = commands.add_parser("serve")
    serve_parser.add_argument("--project", type=Path, required=True)
    serve_parser.add_argument("--state", type=Path, required=True)
    serve_parser.add_argument("--profile", choices=PROFILE_NAMES, default="full")
    serve_parser.add_argument(
        "--board", action="store_true", help="Serve the local read-only board alongside MCP."
    )
    serve_parser.add_argument(
        "--board-port",
        type=int,
        default=DEFAULT_BOARD_PORT,
        help=f"Port for --board, or 0 for a free port (default {DEFAULT_BOARD_PORT}).",
    )

    status_parser = commands.add_parser("status")
    status_parser.add_argument("--state", type=Path, required=True)

    readiness_parser = commands.add_parser(
        "story-build-readiness", help="Read readiness for a Markdown story build"
    )
    readiness_parser.add_argument("--project", type=Path, default=Path.cwd())
    readiness_scope = readiness_parser.add_mutually_exclusive_group(required=True)
    readiness_scope.add_argument("--story")
    readiness_scope.add_argument("--feature")
    context_parser = commands.add_parser("feature-context", help="Locate a delivery feature")
    context_parser.add_argument("--project", type=Path, default=Path.cwd())
    context_parser.add_argument("--feature", required=True)
    context_parser.add_argument("--new", action="store_true")

    board_parser = commands.add_parser(
        "board",
        help="Open the local, read-only engineering board.",
        description=(
            "View milestones, proposals, approvals, story relationships and implementation "
            "checkpoints in your browser. Run inside your project to use its OpenCode state, "
            "or pass --state for any initialized Ody project. Press Ctrl+C to stop."
        ),
    )
    board_parser.add_argument("--project", type=Path, help="Use this project's OpenCode config.")
    board_parser.add_argument("--state", type=Path, help="Open this Ody database directly.")
    board_parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_BOARD_PORT,
        help=f"Local port, or 0 for a free port (default {DEFAULT_BOARD_PORT}).",
    )
    board_parser.add_argument(
        "--no-open", action="store_true", help="Print the link without opening your browser."
    )
    board_parser.add_argument(
        "--enable-actions",
        action="store_true",
        help="Enable session-token-protected Approve/Accept buttons for Markdown checkpoints.",
    )
    register_review_parser(commands)

    sync_parser = commands.add_parser(
        "sync",
        help="Sync Markdown delivery records into the SQLite Knowledge Graph.",
    )
    sync_parser.add_argument("--state", type=Path, required=True)
    sync_parser.add_argument("--project", type=Path, help="Project repository root.")

    handoff_parser = commands.add_parser(
        "handoff",
        help="Print the read-only engineering context a fresh session needs.",
        description=(
            "Print the engineering handoff bundle as JSON: project identity, "
            "bounded approved context, contract freshness and validation, the "
            "active checkpoint, the candidate, derived verification, reviews for "
            "the candidate, blockers, the named absence of owner acceptance, and "
            "available next actions. Read-only; no prompt."
        ),
    )
    handoff_parser.add_argument("--state", type=Path, required=True)
    handoff_parser.add_argument(
        "--contract",
        type=UUID,
        help="Contract whose highest authorized revision should be described.",
    )

    migrate_parser = commands.add_parser("migrate")
    migrate_parser.add_argument("--state", type=Path, required=True)

    brief_parser = commands.add_parser(
        "brief",
        help="Render one checkpoint plan as a locked Markdown brief.",
        description=(
            "Render the stored plan of one checkpoint as a generated Markdown "
            "brief with a machine-readable front matter digest. Read-only: no "
            "prompt and no database writes. The default path is "
            ".ody/checkpoints/checkpoint-<id>-brief.md under the project root."
        ),
    )
    brief_parser.add_argument("--state", type=Path, required=True)
    brief_parser.add_argument("--checkpoint", type=UUID, required=True)
    brief_parser.add_argument(
        "--out",
        type=Path,
        help="Write the brief to this path instead of the default .ody path.",
    )

    report_parser = commands.add_parser(
        "report",
        help="Render one checkpoint report of what was built and observed.",
        description=(
            "Render the recorded facts of one checkpoint as a generated Markdown "
            "report: what was built, what ran, results against the plan, scope, "
            "what is still open and what the report does not prove. Read-only: no "
            "prompt and no database writes. The default path is "
            ".ody/reports/checkpoint-<id>-report.md under the project root."
        ),
    )
    report_parser.add_argument("--state", type=Path, required=True)
    report_parser.add_argument("--checkpoint", type=UUID, required=True)
    report_parser.add_argument(
        "--out",
        type=Path,
        help="Write the report to this path instead of the default .ody path.",
    )

    status_report_parser = commands.add_parser(
        "status-report",
        help="Render the engineering handoff as a generated project status document.",
        description=(
            "Render the existing engineering handoff as a generated Markdown status "
            "document: where the work stands, what is blocking, what can happen next "
            "and what is not implemented yet. Read-only. The default path is "
            ".ody/status.md under the project root."
        ),
    )
    status_report_parser.add_argument("--state", type=Path, required=True)
    status_report_parser.add_argument(
        "--out",
        type=Path,
        help="Write the status document to this path instead of the default .ody path.",
    )

    traceability_parser = commands.add_parser(
        "traceability-report",
        help="Render the traceability report as a generated Markdown document.",
        description=(
            "Render the existing traceability report as a generated Markdown "
            "document: broken references, incomplete knowledge and how to read it. "
            "Read-only. The default path is .ody/traceability.md under the project root."
        ),
    )
    traceability_parser.add_argument("--state", type=Path, required=True)
    traceability_parser.add_argument(
        "--out",
        type=Path,
        help="Write the traceability document to this path instead of the default .ody path.",
    )

    if _legacy:
        proposal_brief_parser = commands.add_parser(
            "proposal-brief",
            help="Render one proposal revision as a digest-bound Markdown brief.",
            description=(
                "Render one exact proposal revision as a generated Markdown brief: what "
                "it changes, the full text of each record, relationships, open questions "
                "and whether it is ready for approval. Read-only: no prompt and no "
                "database writes. The default path is "
                ".ody/proposals/proposal-<id>-r<n>.md under the project root."
            ),
        )
        proposal_brief_parser.add_argument("--state", type=Path, required=True)
        proposal_brief_parser.add_argument("--proposal", type=UUID, required=True)
        proposal_brief_parser.add_argument("--revision", type=int, required=True)
        proposal_brief_parser.add_argument(
            "--out",
            type=Path,
            help="Write the brief to this path instead of the default .ody path.",
        )

    contract_brief_parser = commands.add_parser(
        "contract-brief",
        help="Render one contract revision as a digest-bound Markdown brief.",
        description=(
            "Render one exact implementation contract revision as a generated "
            "Markdown brief: the scoped records, the behaviour being implemented, "
            "constraining decisions, the scope being authorised, how it will be "
            "checked and what it does not check. Read-only: no prompt and no "
            "database writes. The default path is "
            ".ody/contracts/contract-<id>-r<n>.md under the project root."
        ),
    )
    contract_brief_parser.add_argument("--state", type=Path, required=True)
    contract_brief_parser.add_argument("--contract", type=UUID, required=True)
    contract_brief_parser.add_argument("--revision", type=int, required=True)
    contract_brief_parser.add_argument(
        "--out",
        type=Path,
        help="Write the brief to this path instead of the default .ody path.",
    )

    graph_parser = commands.add_parser(
        "story-graph",
        help="Print a Mermaid diagram of a story and its recorded verification.",
    )
    graph_parser.add_argument("--state", type=Path, required=True)
    graph_parser.add_argument("--story", type=UUID, required=True)
    graph_parser.add_argument("--source-commit", type=_source_commit)

    contract_parser = commands.add_parser(
        "authorize-implementation",
        help="Preview and authorize one implementation contract revision.",
    )
    contract_parser.add_argument("--state", type=Path, required=True)
    if _legacy:
        contract_parser.set_defaults(legacy_authorization=True)
        contract_parser.add_argument(
            "--proposal",
            type=UUID,
            help="Applied proposal whose implementation scope is being authorized.",
        )
    else:
        contract_parser.set_defaults(proposal=None)
    contract_parser.add_argument(
        "--contract",
        type=UUID,
        help="Implementation contract whose exact revision is being authorized.",
    )
    contract_parser.add_argument("--revision", type=int, required=True)
    contract_parser.add_argument(
        "--record",
        action="append",
        type=UUID,
        default=[],
        help="Limit scope to this requirement or behavior. Repeat for multiple records.",
    )
    contract_parser.add_argument("--approver", help="The human authorizing implementation.")
    contract_parser.add_argument(
        "--baseline-commit",
        type=_baseline_commit,
        help=(
            "Full commit hash the implementation starts from. It must resolve in the "
            "project repository at authorization."
        ),
    )
    contract_parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help=(
            "Authorize even when the working tree has uncommitted changes, recording "
            "those paths as pre-existing at authorization."
        ),
    )
    contract_parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="PATH",
        help="Repository path the work may touch. Repeat for multiple paths.",
    )
    contract_parser.add_argument(
        "--prohibit",
        action="append",
        default=[],
        metavar="PATH",
        help="Repository path the work must not touch. Repeat for multiple paths.",
    )
    contract_parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="STATEMENT",
        help=("Record a statement of what this contract does not cover. Repeat as needed."),
    )
    contract_parser.add_argument(
        "--work-type",
        choices=get_args(WorkType),
        default=None,
        help="Kind of work this implementation authorization covers.",
    )
    contract_parser.add_argument(
        "--file",
        type=Path,
        help=(
            "A rendered contract brief. In --contract mode, it must carry the same "
            "contract and revision digest as the stored revision or authorization "
            "is refused. Not valid with --proposal."
        ),
    )

    revoke_parser = commands.add_parser(
        "revoke-implementation",
        help="Revoke one authorized implementation contract revision as the owner.",
        description=(
            "Preview one exact authorized implementation contract revision, "
            "require interactive confirmation, then record its revocation "
            "atomically. Revocation records a state transition and deletes "
            "nothing. The revoker is resolved from --approver, then "
            "ODY_APPROVER, then getpass.getuser(). This is a cooperative "
            "governance boundary, not an authenticated security boundary."
        ),
    )
    revoke_parser.add_argument("--state", type=Path, required=True)
    revoke_parser.add_argument("--contract", type=UUID, required=True)
    revoke_parser.add_argument("--revision", type=int, required=True)
    revoke_parser.add_argument(
        "--reason",
        required=True,
        help="Why the authorized revision no longer permits work.",
    )
    revoke_parser.add_argument(
        "--approver",
        help=(
            "Revoker name. Falls back to ODY_APPROVER, then "
            "getpass.getuser(). The name is unverified local input."
        ),
    )

    if _legacy:
        approve_parser = commands.add_parser(
            "approve",
            help="Preview and explicitly approve one proposal revision.",
            description=(
                "Preview one exact proposal revision, require interactive "
                "confirmation, then approve and apply it atomically. "
                "The approver is resolved from --approver, then "
                "ODY_APPROVER, then getpass.getuser(). This is a "
                "cooperative governance boundary, not an authenticated "
                "security boundary."
            ),
        )
        approve_parser.add_argument("--state", type=Path, required=True)
        approve_parser.add_argument("--proposal", type=UUID, required=True)
        approve_parser.add_argument("--revision", type=int, required=True)
        approve_parser.add_argument(
            "--file",
            type=Path,
            help=(
                "A rendered proposal brief. When supplied, it must carry the same "
                "proposal, revision and digest as the stored revision or approval is "
                "refused before prompting."
            ),
        )
        approve_parser.add_argument(
            "--approver",
            help=(
                "Approver name. Falls back to ODY_APPROVER, then "
                "getpass.getuser(). The name is unverified local input."
            ),
        )

    approve_story_parser = commands.add_parser(
        "approve-story", help="Review and approve one exact delivery story and its scope."
    )
    approve_story_parser.add_argument("--state", type=Path, required=True)
    approve_story_parser.add_argument("--story", type=UUID, required=True)
    approve_story_parser.add_argument("--revision", type=int, required=True)
    approve_story_parser.add_argument("--approver")
    approve_story_parser.set_defaults(legacy=_legacy)
    approve_story_parser.add_argument(
        "--allow-dirty", action="store_true", help="Record existing working tree changes."
    )

    approve_checkpoint_parser = commands.add_parser(
        "approve-checkpoint",
        help="Preview and explicitly approve one proposed implementation checkpoint.",
        description=(
            "Preview one proposed checkpoint and its structured plan, then "
            "require interactive confirmation and move it to open atomically. "
            "A checkpoint in any other status accepts no approval. The approver "
            "is resolved from --approver, then ODY_APPROVER, then "
            "getpass.getuser(). This is a cooperative governance boundary, not "
            "an authenticated security boundary."
        ),
    )
    approve_checkpoint_parser.add_argument("--state", type=Path, required=True)
    approve_checkpoint_parser.add_argument("--checkpoint", type=UUID, required=True)
    approve_checkpoint_parser.add_argument(
        "--file",
        type=Path,
        help=(
            "A rendered checkpoint brief. When supplied, it must carry the same "
            "checkpoint and plan digest as the stored plan or approval is refused."
        ),
    )
    approve_checkpoint_parser.add_argument(
        "--approver",
        help=(
            "Approver name. Falls back to ODY_APPROVER, then "
            "getpass.getuser(). The name is unverified local input."
        ),
    )

    withdraw_checkpoint_parser = commands.add_parser(
        "withdraw-checkpoint",
        help="Interactively withdraw a proposed checkpoint and preserve its history.",
    )
    withdraw_checkpoint_parser.add_argument("--state", type=Path, required=True)
    withdraw_checkpoint_parser.add_argument("--checkpoint", type=UUID, required=True)
    withdraw_checkpoint_parser.add_argument("--reason", required=True)

    accept_implementation_parser = commands.add_parser(
        "accept-implementation",
        help="Record the owner's acceptance of one exact implementation candidate.",
        description=(
            "Preview one exact candidate with its verification, findings, accepted "
            "risks and every unchecked boundary, then require interactive "
            "confirmation and record the acceptance atomically. Readiness is "
            "recomputed inside the transaction, so a decision previewed against "
            "one set of facts cannot be recorded against another. Acceptance is "
            "the owner's judgement about this exact candidate; it does not mean "
            "the code is correct. The accepting owner is resolved from "
            "ODY_APPROVER, then getpass.getuser(). This is a cooperative "
            "governance boundary, not an authenticated security boundary."
        ),
    )
    accept_implementation_parser.add_argument("--state", type=Path, required=True)
    accept_implementation_parser.add_argument("--candidate", type=UUID, required=True)
    accept_implementation_parser.add_argument(
        "--checkpoint",
        type=UUID,
        help="Checkpoint in the same contract revision that this acceptance covers.",
    )
    accept_implementation_parser.add_argument(
        "--note",
        help="A note recorded with the acceptance. Defaults to 'No note recorded.'.",
    )
    accept_implementation_parser.add_argument(
        "--accept-risk",
        action="append",
        type=UUID,
        default=[],
        metavar="FINDING",
        help=(
            "Name a blocking finding whose risk the owner accepts. Repeat for "
            "multiple findings. This waives only BLOCKING_FINDINGS_OPEN for that "
            "exact finding id and waives no other blocking condition."
        ),
    )
    accept_implementation_parser.add_argument(
        "--file",
        type=Path,
        help=(
            "A rendered acceptance brief. It must carry the same candidate and "
            "readiness digest as the freshly previewed candidate, or acceptance "
            "is refused before prompting."
        ),
    )

    acceptance_brief_parser = commands.add_parser(
        "acceptance-brief",
        help="Render one candidate's acceptance brief as a digest-bound document.",
        description=(
            "Render one candidate's acceptance preview as a generated Markdown "
            "brief: what is being accepted, the behaviour and criteria, "
            "verification results, findings and accepted risks, what is not "
            "checked, and what acceptance does and does not mean. Read-only: no "
            "prompt and no database writes. The default path is "
            ".ody/acceptances/acceptance-<id>.md under the project root."
        ),
    )
    acceptance_brief_parser.add_argument("--state", type=Path, required=True)
    acceptance_brief_parser.add_argument("--candidate", type=UUID, required=True)
    acceptance_brief_parser.add_argument(
        "--out",
        type=Path,
        help="Write the brief to this path instead of the default .ody path.",
    )

    return parser


def _resolve_approver(value: str | None) -> str:
    if value is not None and value.strip():
        return value.strip()

    environment = os.environ.get("ODY_APPROVER")

    if environment is not None and environment.strip():
        return environment.strip()

    return getpass.getuser()


def _is_interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _require_interactive_terminal() -> None:
    if not _is_interactive_terminal():
        raise AuthorizationRequiredError("This command requires an interactive terminal.")


def _confirm(prompt: str = "Apply this proposal revision? [y/N]: ") -> bool:
    try:
        answer = input(prompt)

    except (EOFError, KeyboardInterrupt):
        print()

        return False

    return answer.strip().lower() in {"y", "yes"}


def _render_record(record: KnowledgeRecord, prefix: str = "") -> None:
    print(f"{prefix}{record.kind.value}: {record.title} ({record.id}, revision {record.revision})")

    if isinstance(record, Requirement):
        print(f"{prefix}  Requirement kind: {record.requirement_kind.value}")
        print(f"{prefix}  Statement: {record.statement}")
        print(f"{prefix}  Rationale: {record.rationale}")

    elif isinstance(record, UserStory):
        print(f"{prefix}  Actor: {record.actor}")
        print(f"{prefix}  Need: {record.need}")
        print(f"{prefix}  Benefit: {record.benefit}")

    elif isinstance(record, Behavior):
        print(f"{prefix}  Statement: {record.statement}")

        for criterion in record.acceptance_criteria:
            print(f"{prefix}  Criterion {criterion.id}: {criterion.statement}")

    elif isinstance(record, Decision):
        print(f"{prefix}  Question: {record.question}")

        for option in record.options:
            selected = " (selected)" if option.id == record.selected_option_id else ""
            print(f"{prefix}  Option {option.id}: {option.description}{selected}")

        print(f"{prefix}  Rationale: {record.rationale}")


def _render_reference(
    label: str,
    reference,
    title: str | None,
) -> None:
    if reference is None:
        print(f"  {label}: unresolved")

        return

    print(
        f"  {label}: {reference.kind.value} {reference.id} "
        f"({title if title is not None else 'unresolved title'})"
    )


def _render_preview(preview: ProposalPreview) -> None:
    if preview.status is ProposalStatus.WITHDRAWN:
        eligibility = "WITHDRAWN - NOT ELIGIBLE FOR APPROVAL"

    elif preview.status is ProposalStatus.APPLIED:
        eligibility = "ALREADY APPLIED"

    elif preview.eligible_for_approval:
        eligibility = "APPROVAL-ELIGIBLE"

    else:
        eligibility = "NOT ELIGIBLE FOR APPROVAL"

    print(f"Project: {preview.project.name} ({preview.project.id})")
    print(f"Repository root: {preview.project.repository_root}")
    print(f"Proposal: {preview.title}")
    print(f"Id: {preview.proposal_id}")
    print(f"Revision: {preview.revision}")
    print(f"Status: {preview.status.value}")
    print(f"Eligibility: {eligibility}")

    if preview.status is ProposalStatus.WITHDRAWN:
        withdrawn_at = preview.withdrawn_at.isoformat() if preview.withdrawn_at else "unknown"
        print(f"Withdrawn at: {withdrawn_at}")
        print(f"Withdrawn by: {preview.withdrawn_by or 'unknown'}")
        if preview.withdrawn_reason is not None:
            print(f"Withdrawn reason: {preview.withdrawn_reason}")

    print(f"Digest: {preview.digest}")
    print(
        f"Graph revision: {preview.base_graph_revision} (current {preview.current_graph_revision})"
    )
    print(f"Summary: {preview.summary}")
    print(f"Rationale: {preview.rationale}")
    if preview.review_brief is not None:
        for heading, bullets in preview.review_brief.sections():
            print(heading)
            for bullet in bullets:
                print(f"- {bullet}")

    if preview.provenance is not None:
        if preview.provenance.original_owner_intent is not None:
            print("Submitted owner intention:")
            print(preview.provenance.original_owner_intent)
        if preview.provenance.owner_decisions:
            print("Submitted owner decisions:")
            for decision in preview.provenance.owner_decisions:
                print(f"- {decision}")
        if preview.provenance.source_references:
            print("Submitted source references:")
            for reference in preview.provenance.source_references:
                print(f"- {reference}")

    print("Record creations:")

    for creation in preview.record_creations:
        _render_record(creation.record, prefix="- ")

    print("Revised records:")

    for revision in preview.record_revisions:
        print(
            f"- {revision.record_id}: revision "
            f"{revision.expected_revision} -> "
            f"{revision.proposed_revision}"
        )

        if revision.current is None:
            print(f"  Problem: {revision.problem}")
            if revision.latest_revision is not None:
                print(f"  Latest revision present: {revision.latest_revision}")
        else:
            print("  Existing content:")
            _render_record(revision.current, prefix="    ")

        print("  Proposed content:")
        _render_record(revision.proposed, prefix="    ")

        if revision.field_changes:
            print("  Field changes:")

            for change in revision.field_changes:
                print(f"    {change.field}: {change.before!r} -> {change.after!r}")

        changes = revision.criterion_changes

        if changes.added:
            print("  Added criteria:")

            for change in changes.added:
                print(f"    {change.criterion_id}: {change.after}")

        if changes.removed:
            print("  Removed criteria:")

            for change in changes.removed:
                print(f"    {change.criterion_id}: {change.before}")

        if changes.changed:
            print("  Changed criteria (previous evidence does not apply):")

            for change in changes.changed:
                print(f"    {change.criterion_id}: {change.before!r} -> {change.after!r}")

    print("Relationship additions:")

    for addition in preview.relationship_additions:
        print(f"- {addition.relationship_id} ({addition.kind.value})")
        _render_reference("source", addition.source, addition.source_title)
        _render_reference("target", addition.target, addition.target_title)

        if addition.problem is not None:
            print(f"  Problem: {addition.problem}")

    print("Relationship retirements:")

    for retirement in preview.relationship_retirements:
        kind = retirement.kind.value if retirement.kind is not None else "unknown"
        print(f"- {retirement.relationship_id} ({kind})")
        _render_reference("source", retirement.source, retirement.source_title)
        _render_reference("target", retirement.target, retirement.target_title)

        if retirement.problem is not None:
            print(f"  Problem: {retirement.problem}")

    if preview.blocking_questions:
        print("Blocking open questions:")

        for question in preview.blocking_questions:
            print(f"- {question.question}")

    if preview.non_blocking_questions:
        print("Non-blocking open questions:")

        for question in preview.non_blocking_questions:
            print(f"- {question.question}")

    if preview.validation.issues:
        print("Validation issues:")

        for issue in preview.validation.issues:
            print(f"- [{issue.category.value}] {issue.code.value}: {issue.message}")

    if preview.approval is not None:
        _render_approval(preview.approval)


def _render_approval(approval: Approval) -> None:
    print("Existing approval:")
    print(f"- Id: {approval.id}")
    print(f"- Approver: {approval.approved_by}")
    print(f"- Approved at: {approval.approved_at.isoformat()}")
    print(f"- Proposal revision: {approval.proposal_revision}")
    print(f"- Digest: {approval.proposal_digest}")
    print(f"- Graph revision: {approval.base_graph_revision} -> {approval.applied_graph_revision}")


def _run_native_story_approval(store: ProjectStore, args: argparse.Namespace) -> None:
    story = get_native_story(store, args.story)
    if story.revision != args.revision:
        raise ImplementationScopeArgumentError("The requested story revision is no longer current.")
    if story.status == "approved":
        print("This story is already approved.")
        return
    print(f"{story.plan.title} · revision {story.revision}")
    print(story.plan.model_dump_json(indent=2))
    baseline = resolve_commit(store.get_summary().repository_root, "HEAD")
    print(f"Baseline commit: {baseline}")
    print(f"Story digest: {story.digest}")
    approver = _resolve_approver(args.approver)
    if not _confirm(f"Approve this story for the graph as {approver}? [y/N]: "):
        print("Story approval cancelled.")
        return
    approve_native_story(
        store,
        story.id,
        story.revision,
        approver=approver,
        expected_digest=story.digest,
        baseline_commit=baseline,
        allow_dirty=args.allow_dirty,
    )
    print("Story approved. Prepare its first checkpoint for owner approval before building.")


def _run_story_approval(store: ProjectStore, args: argparse.Namespace) -> None:
    _require_interactive_terminal()
    if not args.legacy:
        _run_native_story_approval(store, args)
        return
    story = get_delivery_story(store, args.story)
    if story.revision != args.revision:
        raise ImplementationScopeArgumentError("The requested story revision is no longer current.")
    if story.status != "draft":
        print(f"This story is already {story.status}. No changes were made.")
        return
    preview = preview_proposal(store, story.id, story.revision)
    if not preview.eligible_for_approval:
        for question in story.open_questions:
            if question.blocking:
                print(f"Blocking question: {question.question}")
        for issue in preview.validation.issues:
            print(issue.message)
        raise ImplementationScopeArgumentError("Resolve the story review issues before approval.")
    plan = story.plan
    baseline = resolve_commit(store.get_summary().repository_root, "HEAD")
    print(f"{plan.title} · revision {story.revision}")
    print(f"Outcome: {plan.outcome}")
    print(f"For: {plan.actor}. Benefit: {plan.benefit}")
    print(f"Source: {plan.source}")
    print("Expected behavior:")
    for rule in plan.expected_behavior:
        print(f"- {rule}")
    print(f"Approach: {plan.approach}")
    print(f"End-to-end check: {plan.end_to_end_check}")
    print("Checkpoints:")
    for step in plan.checkpoints:
        print(f"- {step.title}: {step.outcome}")
        print(f"  Check: {step.check}")
    for question in story.open_questions:
        print(f"Open question: {question.question}")
    print("Allowed paths: " + ", ".join(plan.allowed_paths))
    print(f"Baseline commit: {baseline}")
    print(f"Story digest: {story.digest}")
    if args.allow_dirty:
        print("Existing working-tree changes will be recorded as pre-existing.")
    approver = _resolve_approver(args.approver)
    if not _confirm(f"Approve this story scope as {approver}? [y/N]: "):
        print("Story approval cancelled.")
        return
    approve_delivery_story(
        store,
        story.id,
        story.revision,
        approver=approver,
        expected_digest=story.digest,
        baseline_commit=baseline,
        allow_dirty=args.allow_dirty,
    )
    print("Story approved. Prepare its first checkpoint for owner approval before building.")


def _run_approval(
    parser: argparse.ArgumentParser,
    store: ProjectStore,
    args: argparse.Namespace,
) -> None:
    _require_interactive_terminal()

    preview = preview_proposal(
        store,
        args.proposal,
        args.revision,
    )

    if args.file is not None:
        try:
            verify_proposal_brief_matches(
                args.file,
                args.proposal,
                args.revision,
                preview.digest,
            )
        except ProposalBriefStaleError as error:
            parser.exit(1, f"{error}\nNothing was changed.\n")
        except ProposalBriefError as error:
            parser.exit(
                1,
                f"Ody error [INVALID_ARGUMENT]: {error}\nNothing was changed.\n",
            )

    _render_preview(preview)

    if preview.status is ProposalStatus.APPLIED:
        if preview.approval is None:
            parser.exit(
                1,
                "Ody error: Proposal is applied without an approval record. Nothing was changed.\n",
            )

        if (
            preview.revision != preview.approval.proposal_revision
            or preview.digest != preview.approval.proposal_digest
        ):
            parser.exit(
                1,
                "Ody error [APPROVAL_MISMATCH]: The requested revision and "
                "digest do not match the recorded approval. Nothing was "
                "changed.\n",
            )

        print("Proposal is already applied. Nothing was changed.")

        return

    if not preview.eligible_for_approval:
        parser.exit(
            1,
            "Proposal is not eligible for approval. Nothing was changed.\n",
        )

    approver = _resolve_approver(args.approver)

    confirmation = (
        f"Approve proposal {preview.proposal_id} revision {preview.revision} "
        f"digest {preview.digest} as {approver}? [y/N]: "
    )

    if not _confirm(confirmation):
        print("Approval cancelled. Nothing was changed.")

        return

    outcome = approve_proposal(
        store,
        args.proposal,
        args.revision,
        approver=approver,
        expected_digest=preview.digest,
        expected_project=preview.project,
    )

    if outcome.newly_applied:
        print(
            f"Proposal {args.proposal} revision {args.revision} applied "
            f"by {outcome.approval.approved_by}."
        )
        print(f"Graph revision: {outcome.approval.applied_graph_revision}")

    else:
        print(f"Proposal was already applied; existing approval returned ({outcome.approval.id}).")


def _render_baseline_inspection(
    inspection: BaselineInspection | None,
    *,
    allow_dirty: bool,
) -> None:
    if inspection is None:
        print(
            "Baseline facts: not captured on schema versions below 15; "
            "run `ody-mcp migrate` to record them at authorization."
        )
        return

    print(f"Repository: {inspection.repository_root or 'not a Git repository'}")

    if not inspection.verified:
        print("Baseline: not verified (the registered project root is not a Git repository).")
        print("Working tree: not inspected")
        return

    if inspection.resolved_commit is not None:
        print(f"Baseline commit: {inspection.resolved_commit}")
    elif inspection.reason == "commit_not_found":
        print("Baseline commit: not found in the project repository")
    else:
        print("Baseline commit: not recorded")

    if not inspection.dirty:
        print("Working tree: clean")
        return

    print(f"Working tree: dirty ({len(inspection.dirty_paths)} path(s))")
    for item in inspection.dirty_paths:
        print(f"- {item.category}: {item.path}")

    if allow_dirty:
        print("These pre-existing paths will be recorded as pre-existing at authorization.")
    else:
        print("Authorization will be refused unless --allow-dirty is supplied.")


def _render_recorded_baseline(preview: ContractRevisionAuthorizationPreview) -> None:
    if not preview.baseline_capture_supported:
        print(
            "Recorded baseline: unavailable until `ody-mcp migrate` upgrades the "
            "database to schema 15."
        )
        return

    recorded = preview.recorded_baseline
    if recorded is None or not recorded.captured:
        print("Recorded baseline: not captured yet; the snapshot is captured at authorization.")
        return

    print(f"Recorded repository: {recorded.repository_root or 'not a Git repository'}")
    print(f"Recorded baseline commit: {recorded.baseline_commit or 'not verified'}")
    if recorded.dirty is None:
        print("Recorded working tree: not inspected")
    elif not recorded.dirty:
        print("Recorded working tree: clean")
    else:
        print(f"Recorded working tree: dirty ({len(recorded.dirty_paths)} path(s))")
        for item in recorded.dirty_paths:
            print(f"- {item.category}: {item.path}")


def _render_contract_revision_authorization(
    preview: ContractRevisionAuthorizationPreview,
    *,
    allow_dirty: bool = False,
) -> None:
    print(f"Implementation contract: {preview.contract_id}")
    print(f"Requested revision: {preview.requested_revision}")
    print(f"Current revision: {preview.current_revision}")
    print(f"State: {preview.state or 'unreadable'}")
    print(f"Revision digest: {preview.digest or 'unavailable'}")
    print(f"Created at: {preview.created_at.isoformat() if preview.created_at else 'unknown'}")
    print(f"Rationale: {preview.rationale if preview.rationale is not None else 'none'}")

    contract = preview.contract

    if contract is None:
        print("Contract document: not decodable")
    else:
        scope = contract.scope
        print(f"Proposal: {scope.approval.proposal_id}")
        print(f"Approval: {scope.approval.id}")
        print(f"Proposal revision: {scope.approval.proposal_revision}")
        print(f"Proposal digest: {scope.approval.proposal_digest}")
        print(f"Baseline commit: {scope.baseline_commit or 'not recorded'}")
        print(f"Allowed paths: {', '.join(scope.allowed_paths) or 'none recorded'}")
        print(f"Prohibited paths: {', '.join(scope.prohibited_paths) or 'none recorded'}")

        print("Exclusions:")
        for statement in scope.exclusions or ("none recorded",):
            print(f"- {statement}")

        print("Assumptions:")
        for statement in scope.assumptions or ("none recorded",):
            print(f"- {statement}")

        print("Open questions:")
        for question in scope.open_questions or ("none recorded",):
            print(f"- {question}")

        print("Scoped records:")
        for record in scope.records:
            print(f"- {record.kind.value} {record.title} ({record.id}, revision {record.revision})")
            print(f"  Statement: {record.statement}")

            if isinstance(record, Behavior):
                for criterion in record.acceptance_criteria:
                    print(f"  Criterion {criterion.id}: {criterion.statement}")

        print(f"Work type: {scope.work_type}")

    print("Baseline snapshot:")
    _render_baseline_inspection(preview.baseline_inspection, allow_dirty=allow_dirty)
    _render_recorded_baseline(preview)

    validation = preview.validation
    print(f"Eligible: {'yes' if validation.eligible else 'no'}")
    print(f"Checked at graph revision: {validation.checked_at_graph_revision}")

    print("Validation issues:")
    for issue in validation.issues:
        subject = f" subject {issue.subject_id}" if issue.subject_id is not None else ""
        print(
            f"- [{issue.category.value}] {issue.severity.value} "
            f"{issue.code.value}{subject}: {issue.message}"
        )

    not_checked = [issue for issue in validation.issues if issue.severity.value == "not_checked"]
    print("Not checked:")
    for issue in not_checked or ():
        print(f"- {issue.code.value}: {issue.message}")


def _run_contract_revision_authorization(
    parser: argparse.ArgumentParser,
    store: ProjectStore,
    args: argparse.Namespace,
) -> None:
    _require_interactive_terminal()

    try:
        preview = preview_contract_revision_authorization(
            store,
            args.contract,
            args.revision,
        )
    except ImplementationContractError as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    _render_contract_revision_authorization(preview, allow_dirty=args.allow_dirty)
    print(
        "Authorising captures the repository, resolved baseline commit and "
        "working-tree state; it does not check a diff or restrict symbols."
    )

    if preview.digest is None:
        parser.exit(1, "Revision digest is unavailable.\nNothing was changed.\n")

    if args.file is not None:
        try:
            verify_contract_brief_matches(
                args.file,
                args.contract,
                args.revision,
                preview.digest,
            )
        except ContractBriefStaleError as error:
            parser.exit(1, f"{error}\nNothing was changed.\n")
        except ContractBriefError as error:
            parser.exit(
                1,
                f"Ody error [INVALID_ARGUMENT]: {error}\nNothing was changed.\n",
            )

    if preview.state in ("revoked", "superseded"):
        parser.exit(
            1,
            f"Implementation contract revision {preview.requested_revision} is "
            f"{preview.state} and cannot be authorized again.\nNothing was changed.\n",
        )

    if preview.requested_revision != preview.current_revision:
        parser.exit(
            1,
            f"Implementation contract revision {preview.requested_revision} is not "
            f"current; the current revision is {preview.current_revision}.\n"
            "Nothing was changed.\n",
        )

    if preview.state == "authorized":
        try:
            existing = authorize_contract_revision(
                store,
                args.contract,
                args.revision,
                _resolve_approver(args.approver),
                expected_digest=preview.digest,
                allow_dirty=args.allow_dirty,
            )
        except ImplementationContractError as error:
            parser.exit(1, f"{error}\nNothing was changed.\n")

        if not existing.newly_authorized:
            print(f"Authorized by: {existing.authorized_by}")
            print(
                "Authorized at: "
                f"{existing.authorized_at.isoformat() if existing.authorized_at else 'unknown'}"
            )
            print(f"Authorized at graph revision: {existing.authorized_graph_revision}")
            print(
                f"Implementation contract revision {preview.requested_revision} is "
                "already authorized. Nothing was changed."
            )
            return

    if not preview.validation.eligible:
        blocking = [issue for issue in preview.validation.issues if issue.severity.value == "error"]
        lines = "\n".join(f"- {issue.code.value}: {issue.message}" for issue in blocking)
        parser.exit(
            1,
            f"Implementation contract revision {preview.requested_revision} is not "
            "eligible for authorization.\n"
            f"Blocking issues:\n{lines}\nNothing was changed.\n",
        )

    authorized_by = _resolve_approver(args.approver)
    confirmation = (
        f"Authorize implementation contract {args.contract} "
        f"revision {args.revision} digest {preview.digest} as {authorized_by}? [y/N]: "
    )

    if not _confirm(confirmation):
        print("Implementation contract revision authorization cancelled. Nothing was changed.")

        return

    try:
        outcome = authorize_contract_revision(
            store,
            args.contract,
            args.revision,
            authorized_by,
            expected_digest=preview.digest,
            allow_dirty=args.allow_dirty,
        )
    except ImplementationContractError as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    print(f"Implementation contract: {outcome.contract_id}")
    print(f"Revision: {outcome.revision}")
    print(f"State: {outcome.state}")
    print(f"Authorized by: {outcome.authorized_by}")
    print(f"Authorized at graph revision: {outcome.authorized_graph_revision}")


def _render_contract_revision_revocation(
    preview: ContractRevisionRevocationPreview,
    reason: str,
) -> None:
    print(f"Implementation contract: {preview.contract_id}")
    print(f"Revision: {preview.revision}")
    print(f"Current revision: {preview.current_revision}")
    print(f"State: {preview.state or 'unreadable'}")
    print(f"Revision digest: {preview.digest or 'unavailable'}")
    print(f"Created at: {preview.created_at.isoformat() if preview.created_at else 'unknown'}")
    print(f"Rationale: {preview.rationale if preview.rationale is not None else 'none'}")
    print(f"Authorized by: {preview.authorized_by or 'unknown'}")
    print(
        "Authorized at: "
        f"{preview.authorized_at.isoformat() if preview.authorized_at else 'unknown'}"
    )
    print(f"Authorized at graph revision: {preview.authorized_graph_revision}")

    contract = preview.contract

    if contract is None:
        print("Contract document: not decodable")
    else:
        print("Scoped records:")
        for record in contract.scope.records:
            print(f"- {record.kind.value} {record.title} ({record.id}, revision {record.revision})")

    if preview.state == "revoked":
        print(f"Revoked by: {preview.revoked_by or 'unknown'}")
        print(f"Revoked at: {preview.revoked_at.isoformat() if preview.revoked_at else 'unknown'}")
        print(
            "Revocation reason: "
            f"{preview.revocation_reason if preview.revocation_reason is not None else 'none'}"
        )

    if preview.superseded_by_revision is not None:
        print(f"Superseded by revision: {preview.superseded_by_revision}")

    print(f"Reason being recorded: {reason}")
    print("Revocation records a state transition and deletes nothing.")


def _run_contract_revision_revocation(
    parser: argparse.ArgumentParser,
    store: ProjectStore,
    args: argparse.Namespace,
) -> None:
    _require_interactive_terminal()

    reason = args.reason.strip()

    if not reason:
        raise ImplementationScopeArgumentError("A revocation reason is required.")

    try:
        preview = preview_contract_revision_revocation(
            store,
            args.contract,
            args.revision,
        )
    except ImplementationContractError as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    _render_contract_revision_revocation(preview, reason)

    if preview.state == "revoked":
        if preview.revocation_reason == reason:
            print(
                f"Implementation contract revision {preview.revision} is already "
                "revoked with this reason. Nothing was changed."
            )
            return

        parser.exit(
            1,
            f"Implementation contract revision {preview.revision} is already revoked "
            "with a different reason. Nothing was changed.\n",
        )

    if preview.state != "authorized":
        parser.exit(
            1,
            f"Implementation contract revision {preview.revision} is {preview.state} "
            "and cannot be revoked; only an authorized revision can be revoked.\n"
            "Nothing was changed.\n",
        )

    revoked_by = _resolve_approver(args.approver)
    confirmation = (
        f"Revoke implementation contract {args.contract} revision "
        f"{args.revision} as {revoked_by}? [y/N]: "
    )

    if not _confirm(confirmation):
        print("Revocation cancelled. Nothing was changed.")

        return

    try:
        outcome = revoke_contract_revision(
            store,
            args.contract,
            args.revision,
            reason,
            revoked_by=revoked_by,
        )
    except ImplementationContractError as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    if not outcome.newly_revoked:
        print(
            f"Implementation contract revision {outcome.revision} is already revoked "
            "with this reason. Nothing was changed."
        )
        return

    print(f"Implementation contract: {outcome.contract_id}")
    print(f"Revision: {outcome.revision}")
    print(f"State: {outcome.state}")
    print(f"Revoked by: {outcome.revoked_by}")
    print(f"Revoked at: {outcome.revoked_at.isoformat()}")
    print(f"Revocation reason: {outcome.revocation_reason}")


def _validate_implementation_authorization_arguments(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    if (
        not hasattr(args, "legacy_authorization")
        and args.proposal is None
        and args.contract is None
    ):
        parser.error("provide --contract for the contract revision you want to authorize.")

    if (args.proposal is None) == (args.contract is None):
        parser.error("provide exactly one of --proposal or --contract")

    if args.contract is None:
        if args.file is not None:
            raise ImplementationScopeArgumentError(
                "--file applies only to contract mode (--contract), not --proposal."
            )
        return

    proposal_only = {
        "--record": args.record,
        "--baseline-commit": args.baseline_commit,
        "--allow": args.allow,
        "--prohibit": args.prohibit,
        "--exclude": args.exclude,
        "--work-type": args.work_type,
    }
    supplied = [name for name, value in proposal_only.items() if value]
    if supplied:
        raise ImplementationScopeArgumentError(
            f"{', '.join(supplied)} apply only to proposal mode (--proposal), not --contract."
        )


def _run_implementation_authorization(store: ProjectStore, args: argparse.Namespace) -> None:
    _require_interactive_terminal()

    work_type = args.work_type or DEFAULT_WORK_TYPE

    require_owner_execution_scope(
        work_type=work_type,
        baseline_commit=args.baseline_commit,
        allowed_paths=args.allow,
    )

    scope = preview_implementation_scope(
        store,
        args.proposal,
        args.revision,
        tuple(args.record),
        baseline_commit=args.baseline_commit,
        allowed_paths=tuple(args.allow),
        prohibited_paths=tuple(args.prohibit),
        exclusions=tuple(args.exclude),
        work_type=work_type,
    )
    print(f"Implementation scope for {scope.title}")
    print(
        f"Applied proposal {scope.approval.proposal_id} revision {scope.approval.proposal_revision}"
    )
    print(f"Scope digest {scope.digest}")
    print(f"Work type: {scope.work_type}")
    print(f"Baseline commit: {scope.baseline_commit or 'not recorded'}")
    print(f"Allowed paths: {', '.join(scope.allowed_paths) or 'none recorded'}")
    print(f"Prohibited paths: {', '.join(scope.prohibited_paths) or 'none recorded'}")
    print(f"Exclusions: {'; '.join(scope.exclusions) or 'none recorded'}")

    summary = store.get_summary()
    inspection = (
        inspect_baseline(summary.repository_root, baseline_commit=args.baseline_commit)
        if summary.schema_version >= 15
        else None
    )
    print("Baseline snapshot:")
    _render_baseline_inspection(inspection, allow_dirty=args.allow_dirty)

    print(
        "Execution scope is recorded, not enforced: Ody does not check that edits "
        "stay inside the allowed paths or restrict changes to specific symbols."
    )
    for record in scope.records:
        print(
            f"- {record.kind.value.title()} {record.title} "
            f"({record.id}, revision {record.revision})"
        )
        print(f"  {record.statement}")
        if isinstance(record, Behavior):
            for criterion in record.acceptance_criteria:
                print(f"  - {criterion.statement} ({criterion.id})")

    authorized_by = _resolve_approver(args.approver)
    if not _confirm(f"Authorize implementation as {authorized_by}? [y/N]: "):
        print("Implementation authorization cancelled.")
        return
    contract = authorize_implementation(store, scope, authorized_by, allow_dirty=args.allow_dirty)
    print(f"Implementation contract {contract.id} recorded for the selected scope.")


def _render_checkpoint_plan(plan: ImplementationPlan) -> None:
    print("Plan")
    print(f"Approach: {plan.approach}")

    print("Responsibilities:")
    for responsibility in plan.responsibilities or ():
        print(f"- {responsibility.name}: {responsibility.what}")
        print(f"  Why: {responsibility.why}")

    print("Files:")
    for file in plan.files or ():
        print(f"- {file.path} ({file.change})")
        print(f"  Purpose: {file.purpose}")

    print("Functions:")
    for function in plan.functions or ():
        proves = function.proves or "none"
        print(f"- {function.name} in {function.file}")
        print(f"  Purpose: {function.purpose}")
        print(f"  Proves criterion: {proves}")

    print("New concepts:")
    for concept in plan.new_concepts or ():
        print(f"- {concept.name}: {concept.what}")
        print(f"  Why: {concept.why}")
        print(f"  Cost: {concept.cost}")
        print(f"  Rejected alternative: {concept.alternative_rejected}")

    print("Exclusions:")
    for exclusion in plan.exclusions or ():
        print(f"- {exclusion}")

    print("Decisions needed:")
    for decision in plan.decisions_needed or ():
        print(f"- {decision}")

    print("Checks:")
    for check in plan.checks or ():
        print(f"- Criterion {check.criterion_id}")
        print(f"  Given: {check.given}")
        print(f"  When: {check.when}")
        print(f"  Then: {check.then}")
        print(f"  Command: {check.command}")

    print("Risks:")
    for risk in plan.risks or ():
        print(f"- {risk}")


def _render_checkpoint_contract(preview: CheckpointApprovalPreview) -> None:
    print("Contract scope:")
    print(f"Contract: {preview.contract_id} revision {preview.contract_revision}")

    if preview.contract is None:
        print(f"Contract document: not decodable ({preview.contract_error or 'unknown error'})")
        return

    scope = preview.contract.scope
    print(f"Proposal: {scope.approval.proposal_id}")
    print(f"Work type: {scope.work_type}")
    print(f"Baseline commit: {scope.baseline_commit or 'not recorded'}")
    print(f"Allowed paths: {', '.join(scope.allowed_paths) or 'none recorded'}")
    print(f"Prohibited paths: {', '.join(scope.prohibited_paths) or 'none recorded'}")

    print("Exclusions:")
    for exclusion in scope.exclusions or ("none recorded",):
        print(f"- {exclusion}")

    print("Scoped records:")
    for record in scope.records:
        print(f"- {record.kind.value} {record.title} ({record.id}, revision {record.revision})")

        if isinstance(record, Behavior):
            for criterion in record.acceptance_criteria:
                print(f"  Criterion {criterion.id}: {criterion.statement}")


def _render_checkpoint_approval(preview: CheckpointApprovalPreview) -> None:
    print(f"Checkpoint: {preview.checkpoint_id}")
    print(f"Title: {preview.title}")
    print(f"Objective: {preview.objective}")
    print(f"Status: {preview.status}")
    if preview.baseline_commit is not None:
        print(f"Checkpoint baseline: {preview.baseline_commit}")

    if preview.plan is None:
        print("Plan: not decodable")
    else:
        print(f"Plan digest: {preview.plan_digest}")
        _render_checkpoint_plan(preview.plan)

    _render_checkpoint_contract(preview)


def _write_brief_atomically(path: Path, document: str) -> None:
    """Write the brief through the shared atomic Markdown writer."""
    write_atomically(path, document, prefix=".checkpoint-brief-")


def _run_brief(store: ProjectStore, args: argparse.Namespace) -> None:
    if args.out is not None:
        target = args.out.expanduser().resolve()
    else:
        summary = store.get_summary()
        target = (
            Path(summary.repository_root)
            / ".ody"
            / "checkpoints"
            / f"checkpoint-{str(args.checkpoint)[:12]}-brief.md"
        ).resolve()

    # Render before touching the filesystem so a broken plan writes nothing.
    document = render_checkpoint_brief_for(store, args.checkpoint)
    _write_brief_atomically(target, document)
    print(target)


def _run_proposal_brief(store: ProjectStore, args: argparse.Namespace) -> None:
    if args.out is not None:
        target = args.out.expanduser().resolve()
    else:
        summary = store.get_summary()
        target = (
            Path(summary.repository_root)
            / ".ody"
            / "proposals"
            / f"proposal-{str(args.proposal)[:12]}-r{args.revision}.md"
        ).resolve()

    # Render before touching the filesystem so a broken revision writes nothing.
    document = render_proposal_document(store, args.proposal, args.revision)
    write_atomically(target, document, prefix=".proposal-brief-")
    print(target)


def _run_contract_brief(store: ProjectStore, args: argparse.Namespace) -> None:
    if args.out is not None:
        target = args.out.expanduser().resolve()
    else:
        summary = store.get_summary()
        target = (
            Path(summary.repository_root)
            / ".ody"
            / "contracts"
            / f"contract-{str(args.contract)[:12]}-r{args.revision}.md"
        ).resolve()

    # Render before touching the filesystem so a broken revision writes nothing.
    document = render_contract_document(store, args.contract, args.revision)
    write_atomically(target, document, prefix=".contract-brief-")
    print(target)


def _run_report(store: ProjectStore, args: argparse.Namespace) -> None:
    if args.out is not None:
        target = args.out.expanduser().resolve()
    else:
        summary = store.get_summary()
        target = (
            Path(summary.repository_root)
            / ".ody"
            / "reports"
            / f"checkpoint-{str(args.checkpoint)[:12]}-report.md"
        ).resolve()

    # Render fully before writing anything so a broken report writes nothing.
    document = render_checkpoint_report_for(store, args.checkpoint)
    write_atomically(target, document)
    print(target)


def _run_status_report(store: ProjectStore, args: argparse.Namespace) -> None:
    if args.out is not None:
        target = args.out.expanduser().resolve()
    else:
        summary = store.get_summary()
        target = (Path(summary.repository_root) / ".ody" / "status.md").resolve()

    document = render_project_status_for(store)
    write_atomically(target, document)
    print(target)


def _run_traceability_report(store: ProjectStore, args: argparse.Namespace) -> None:
    if args.out is not None:
        target = args.out.expanduser().resolve()
    else:
        summary = store.get_summary()
        target = (Path(summary.repository_root) / ".ody" / "traceability.md").resolve()

    document = render_traceability_document_for(store)
    write_atomically(target, document)
    print(target)


def _run_checkpoint_approval(
    parser: argparse.ArgumentParser,
    store: ProjectStore,
    args: argparse.Namespace,
) -> None:
    _require_interactive_terminal()

    try:
        preview = preview_checkpoint_approval(store, args.checkpoint)
    except (ImplementationCheckpointArgumentError, ImplementationContractError) as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    _render_checkpoint_approval(preview)

    if preview.contract_error is not None:
        parser.exit(
            1,
            f"Implementation contract scope cannot be loaded: {preview.contract_error}\n"
            "Nothing was changed.\n",
        )

    if preview.status not in ("proposed", "open"):
        parser.exit(
            1,
            f"Implementation checkpoint {preview.checkpoint_id} is {preview.status}; "
            "only a proposed checkpoint can be approved.\nNothing was changed.\n",
        )

    if preview.plan is None or preview.plan_digest is None:
        parser.exit(
            1,
            f"Implementation checkpoint {preview.checkpoint_id} has no decodable plan.\n"
            "Nothing was changed.\n",
        )

    if args.file is not None:
        try:
            verify_brief_matches_checkpoint(
                args.file,
                preview.checkpoint_id,
                preview.plan_digest,
            )
        except BriefStaleError as error:
            parser.exit(1, f"{error}\nNothing was changed.\n")
        except CheckpointBriefError as error:
            parser.exit(
                1,
                f"Ody error [INVALID_ARGUMENT]: {error}\nNothing was changed.\n",
            )

    approver = _resolve_approver(args.approver)

    if preview.status == "open":
        try:
            outcome = approve_implementation_checkpoint(
                store,
                preview.checkpoint_id,
                approver,
                preview.plan_digest,
            )
        except (ImplementationCheckpointArgumentError, ImplementationContractError) as error:
            parser.exit(1, f"{error}\nNothing was changed.\n")

        print(f"Checkpoint: {outcome.checkpoint.id}")
        print(f"Status: {outcome.checkpoint.status}")
        print(f"Approved by: {outcome.checkpoint.approved_by}")
        approved_at = (
            outcome.checkpoint.approved_at.isoformat()
            if outcome.checkpoint.approved_at
            else "unknown"
        )
        print(f"Approved at: {approved_at}")
        print(
            "Checkpoint is already approved with this plan. Nothing was changed."
            if not outcome.newly_approved
            else "Checkpoint plan was approved concurrently."
        )
        return

    if not _confirm(f"Approve checkpoint {preview.checkpoint_id} as {approver}? [y/N]: "):
        print("Checkpoint approval cancelled. Nothing was changed.")
        return

    try:
        outcome = approve_implementation_checkpoint(
            store,
            preview.checkpoint_id,
            approver,
            preview.plan_digest,
        )
    except (ImplementationCheckpointArgumentError, ImplementationContractError) as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    print(f"Checkpoint: {outcome.checkpoint.id}")
    print(f"Status: {outcome.checkpoint.status}")
    print(f"Approved by: {outcome.checkpoint.approved_by}")
    approved_at = (
        outcome.checkpoint.approved_at.isoformat() if outcome.checkpoint.approved_at else "unknown"
    )
    print(f"Approved at: {approved_at}")


def _run_checkpoint_withdrawal(
    parser: argparse.ArgumentParser, store: ProjectStore, args: argparse.Namespace
) -> None:
    _require_interactive_terminal()
    preview = preview_checkpoint_approval(store, args.checkpoint)
    reason = args.reason.strip()
    if preview.status != "proposed" or preview.plan_digest is None or not reason:
        parser.exit(1, "Withdrawal requires a proposed checkpoint, a plan, and a reason.\n")

    owner = _resolve_approver(None)
    print(f"Checkpoint: {preview.checkpoint_id}")
    print(f"Title: {preview.title}")
    print(f"Plan digest: {preview.plan_digest}")
    print(f"Withdrawal reason: {reason}")
    if not _confirm(f"Withdraw checkpoint {preview.checkpoint_id} as {owner}? [y/N]: "):
        print("Checkpoint withdrawal cancelled. Nothing was changed.")
        return

    outcome = withdraw_implementation_checkpoint(
        store, preview.checkpoint_id, owner, reason, expected_plan_digest=preview.plan_digest
    )
    print(f"Checkpoint {outcome.id} is {outcome.status}. Its history was preserved.")


def _render_implementation_acceptance(
    preview: AcceptancePreview,
    *,
    project: str,
    project_id: str,
    checkpoint_id: UUID | None = None,
) -> None:
    contract = preview.contract
    print(f"Project: {project} ({project_id})")
    print(f"Contract: {contract.id} revision {preview.candidate.contract_revision}")
    print(f"Candidate: {preview.candidate.id}")
    print(f"Candidate commit: {preview.candidate.candidate_commit}")
    print(f"Baseline: {preview.candidate.baseline_commit}")
    print(f"Checkpoint: {checkpoint_id or 'not supplied'}")

    print("Scoped records:")
    for record in sorted(contract.scope.records, key=lambda item: str(item.id)):
        print(f"- {record.kind.value} {record.id}, revision {record.revision}: {record.title}")
        if isinstance(record, Behavior):
            print(f"  Statement: {record.statement}")
            for criterion in record.acceptance_criteria:
                print(f"  Criterion {criterion.id}: {criterion.statement}")

    print("Verification:")
    if not preview.verification:
        print("- No scoped behaviour has derived verification.")
    for item in preview.verification:
        behavior = next(
            (
                record
                for record in contract.scope.records
                if isinstance(record, Behavior) and record.id == item.record_id
            ),
            None,
        )
        title = behavior.title if behavior is not None else str(item.record_id)
        print(f"- {title} ({item.record_id}): {item.status}")
        if item.uncovered_criterion_ids:
            for criterion_id in item.uncovered_criterion_ids:
                print(f"  Uncovered criterion: {criterion_id}")
        else:
            print("  Every scoped criterion has a passing observation.")

    print("Findings:")
    if not preview.findings:
        print("- No finding is recorded for this candidate.")
    for finding in preview.findings:
        blocking = "blocking" if finding.blocking else "non-blocking"
        print(
            f"- {finding.id}: {finding.severity}, {blocking}, {finding.status}: "
            f"{finding.description}"
        )

    print("Previously waived during review:")
    prior_waivers = [
        finding
        for finding in preview.findings
        if finding.blocking and finding.status == "accepted_risk"
    ]
    if not prior_waivers:
        print("- None.")
    for finding in prior_waivers:
        print(f"- {finding.id}: {finding.description}")
        print(f"  Waived by: {finding.closed_by}")
        print(f"  Reason: {finding.accepted_risk_reason}")
        print(f"  Scope: {finding.accepted_risk_scope}")
        print(f"  Review by: {finding.accepted_risk_until or 'unspecified'}")

    print("Risks selected by the owner for this acceptance:")
    if not preview.accepted_risks:
        print("- None.")
    for finding in preview.accepted_risks:
        print(f"- {finding.id}: {finding.description}")

    print("Readiness:")
    print(f"- Eligible after waiver: {'yes' if preview.eligible else 'no'}")
    for issue in preview.readiness.blocking:
        print(f"- [blocking] {issue.code.value}: {issue.message}")
    for issue in preview.readiness.advisory:
        print(f"- [advisory] {issue.code.value}: {issue.message}")
    for issue in preview.readiness.not_checked:
        print(f"- [not_checked] {issue.code.value}: {issue.message}")

    if not preview.eligible:
        codes = ", ".join(code.value for code in preview.blocking_codes) or "unknown"
        print(f"Blocking codes: {codes}")

    print(
        "Accepting a risk waives only BLOCKING_FINDINGS_OPEN for that exact finding id "
        "and waives no other blocking condition."
    )
    print(
        "Acceptance is the owner's judgement about this exact candidate and does not "
        "mean the code is correct."
    )


def _run_implementation_acceptance(
    parser: argparse.ArgumentParser,
    store: ProjectStore,
    args: argparse.Namespace,
) -> None:
    _require_interactive_terminal()

    try:
        preview = preview_implementation_acceptance(
            store,
            args.candidate,
            tuple(args.accept_risk),
            checkpoint_id=args.checkpoint,
        )
    except (ImplementationAcceptanceArgumentError, ImplementationContractError) as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    summary = store.get_summary()
    _render_implementation_acceptance(
        preview,
        project=summary.project,
        project_id=summary.project_id,
        checkpoint_id=args.checkpoint,
    )

    if args.file is not None:
        try:
            verify_acceptance_brief(
                args.file,
                args.candidate,
                preview.readiness_digest,
            )
        except AcceptanceBriefStaleError as error:
            parser.exit(1, f"{error}\nNothing was changed.\n")
        except AcceptanceBriefError as error:
            parser.exit(
                1,
                f"Ody error [INVALID_ARGUMENT]: {error}\nNothing was changed.\n",
            )

    if preview.existing is not None:
        existing = preview.existing
        print(f"Existing acceptance: {existing.id}")
        print(f"Accepted by: {existing.accepted_by}")
        print(f"Accepted at: {existing.accepted_at.isoformat()}")
        print(f"Readiness digest: {existing.readiness_digest}")
        if preview.noop:
            print(
                "This candidate is already accepted with the same pinned facts. "
                "Nothing was changed."
            )
            return
        parser.exit(
            1,
            "An acceptance already exists for this candidate with different pinned "
            "facts; nothing was recorded.\nNothing was changed.\n",
        )

    if not preview.eligible:
        codes = ", ".join(code.value for code in preview.blocking_codes) or "unknown"
        parser.exit(
            1,
            "The candidate is not eligible for acceptance. "
            f"Blocking codes: {codes}\nNothing was changed.\n",
        )

    owner = _resolve_approver(None)

    confirmation = (
        f"Accept candidate {preview.candidate.id} commit "
        f"{preview.candidate.candidate_commit} as {owner}? [y/N]: "
    )

    if not _confirm(confirmation):
        print("Acceptance cancelled. Nothing was changed.")
        return

    try:
        outcome = record_implementation_acceptance(
            store,
            args.candidate,
            owner,
            args.note,
            tuple(args.accept_risk),
            args.checkpoint,
            expected_readiness_digest=preview.readiness_digest,
            expected_candidate_commit=preview.candidate.candidate_commit,
            expected_contract_digest=preview.contract.scope.digest,
        )
    except (ImplementationAcceptanceArgumentError, ImplementationContractError) as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    acceptance = outcome.acceptance
    print(f"Acceptance: {acceptance.id}")
    print(f"Accepted by: {acceptance.accepted_by}")
    print(f"Accepted at: {acceptance.accepted_at.isoformat()}")
    print(f"Readiness digest: {acceptance.readiness_digest}")
    if outcome.newly_recorded:
        print("Acceptance recorded.")
    else:
        print("This candidate is already accepted with the same pinned facts. Nothing was changed.")


def _run_acceptance_brief(store: ProjectStore, args: argparse.Namespace) -> None:
    if args.out is not None:
        target = args.out.expanduser().resolve()
    else:
        summary = store.get_summary()
        target = (
            Path(summary.repository_root)
            / ".ody"
            / "acceptances"
            / f"acceptance-{str(args.candidate)[:12]}.md"
        ).resolve()

    document = render_acceptance_brief_for(store, args.candidate)
    write_atomically(target, document, prefix=".acceptance-brief-")
    print(target)


def main(argv: Sequence[str] | None = None, *, _legacy: bool = False) -> None:
    parser = _build_parser(_legacy=_legacy)
    args = parser.parse_args(argv)

    try:
        if args.command == "feature-context":
            try:
                folder = resolve_feature(
                    args.project.resolve(), args.feature, must_exist=not args.new
                )
            except ValueError as error:
                parser.error(str(error))
            print(folder)
            return

        if args.command == "story-build-readiness":
            try:
                steps = story_build_readiness(args.project, args.story, feature=args.feature)
            except ValueError as error:
                parser.error(str(error))
            print(TypeAdapter(list[BuildStep]).dump_json(steps, indent=2).decode())
            return

        if args.command == "board":
            run_board(
                project=args.project,
                state=args.state,
                port=args.port,
                open_browser=not args.no_open,
                enable_actions=args.enable_actions,
            )
            return

        if args.command == "review":
            run_review_command(
                parser,
                args,
                require_tty=_require_interactive_terminal,
                resolve_actor=_resolve_approver,
                confirm=_confirm,
            )
            return

        store = ProjectStore(args.state)
        if args.command == "authorize-implementation":
            _validate_implementation_authorization_arguments(parser, args)

        if args.command == "init":
            project_root = args.project.expanduser().resolve()

            project = store.initialize(
                repository_root=project_root,
                name=args.name or project_root.name,
            )

            print(project.model_dump_json(indent=2))

        elif args.command == "status":
            print(store.get_summary().model_dump_json(indent=2))

        elif args.command == "sync":
            print(
                sync_markdown_to_knowledge_graph(store, args.project).model_dump_json(indent=2)
            )

        elif args.command == "migrate":
            version = store.migrate_schema()

            print(f"Database schema version: {version}")

        elif args.command == "handoff":
            print(get_engineering_handoff(store, args.contract).model_dump_json(indent=2))

        elif args.command == "brief":
            _run_brief(store, args)

        elif args.command == "proposal-brief":
            _run_proposal_brief(store, args)

        elif args.command == "contract-brief":
            _run_contract_brief(store, args)

        elif args.command == "acceptance-brief":
            _run_acceptance_brief(store, args)

        elif args.command == "accept-implementation":
            _run_implementation_acceptance(parser, store, args)

        elif args.command == "report":
            _run_report(store, args)

        elif args.command == "status-report":
            _run_status_report(store, args)

        elif args.command == "traceability-report":
            _run_traceability_report(store, args)

        elif args.command == "story-graph":
            print(get_story_graph(store, args.story, args.source_commit).mermaid)

        elif args.command == "authorize-implementation":
            if args.contract is not None:
                _run_contract_revision_authorization(parser, store, args)
            else:
                _run_implementation_authorization(store, args)

        elif args.command == "serve":
            serve_store = ProjectStore(
                args.state,
                read_only=(args.profile == "reader"),
            )
            summary = serve_store.get_summary()

            project_root = args.project.expanduser().resolve()

            if not project_root.is_dir():
                raise ProjectNotFoundError("Project directory does not exist.")

            if summary.repository_root != str(project_root):
                raise ProjectMismatchError("Database belongs to a different project.")

            server = build_server(serve_store, profile=args.profile)
            board_context = (
                serve_board_in_background(project_root, serve_store.database_path, args.board_port)
                if args.board
                else nullcontext()
            )
            with board_context:
                server.run(transport="stdio")

        elif args.command == "approve":
            _run_approval(parser, store, args)

        elif args.command == "approve-story":
            _run_story_approval(store, args)

        elif args.command == "approve-checkpoint":
            _run_checkpoint_approval(parser, store, args)

        elif args.command == "withdraw-checkpoint":
            _run_checkpoint_withdrawal(parser, store, args)

        elif args.command == "revoke-implementation":
            _run_contract_revision_revocation(parser, store, args)

    except BoardError as error:
        parser.exit(1, f"Ody board: {error}\n")

    # CLI boundary: every failure reaching this point is mapped or sanitized.
    except Exception as error:
        failure = public_failure(error)

        if failure is not None:
            parser.exit(1, f"Ody error [{failure.code.value}]: {failure.message}\n")

        if os.environ.get("ODY_DEBUG") == "1":
            traceback.print_exc()

        parser.exit(1, "Ody error: An unexpected internal error occurred.\n")
