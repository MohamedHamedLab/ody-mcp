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
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from .application.proposal_approval import (
    ProposalApprovalError,
    ProposalPreview,
    approve_proposal,
    preview_proposal,
)
from .application.proposal_workflow import ProposalExecutionError
from .application.queries import QueryError
from .application.story_graph import get_story_graph
from .domain.evidence import SourceCommit
from .domain.knowledge import Behavior
from .domain.proposals import Approval, ProposalStatus
from .implementation_store import (
    ImplementationContractError,
    authorize_implementation,
    preview_implementation_scope,
)
from .knowledge_store import KnowledgeStoreError
from .migrations import MigrationError
from .proposal_store import ProposalStoreError
from .relationship_store import RelationshipStoreError
from .server import build_server
from .store import ProjectStore, ProjectStoreError


def _source_commit(value: str) -> SourceCommit:
    try:
        return TypeAdapter(SourceCommit).validate_python(value)
    except ValidationError as error:
        raise argparse.ArgumentTypeError(
            "Provide a full lowercase Git commit hash."
        ) from error


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ody engineering knowledge and governance"
    )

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

    status_parser = commands.add_parser("status")
    status_parser.add_argument("--state", type=Path, required=True)

    migrate_parser = commands.add_parser("migrate")
    migrate_parser.add_argument("--state", type=Path, required=True)

    graph_parser = commands.add_parser(
        "story-graph",
        help="Print a Mermaid diagram of a story and its recorded verification.",
    )
    graph_parser.add_argument("--state", type=Path, required=True)
    graph_parser.add_argument("--story", type=UUID, required=True)
    graph_parser.add_argument("--source-commit", type=_source_commit)

    contract_parser = commands.add_parser(
        "authorize-implementation",
        help="Preview and separately authorize a proposal's implementation scope.",
    )
    contract_parser.add_argument("--state", type=Path, required=True)
    contract_parser.add_argument("--proposal", type=UUID, required=True)
    contract_parser.add_argument("--revision", type=int, required=True)
    contract_parser.add_argument(
        "--record",
        action="append",
        type=UUID,
        default=[],
        help="Limit scope to this requirement or behavior. Repeat for multiple records.",
    )
    contract_parser.add_argument(
        "--approver", help="The human authorizing implementation."
    )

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
        "--approver",
        help=(
            "Approver name. Falls back to ODY_APPROVER, then "
            "getpass.getuser(). The name is unverified local input."
        ),
    )

    return parser


def _resolve_approver(value: str | None) -> str:
    if value is not None and value.strip():
        return value.strip()

    environment = os.environ.get("ODY_APPROVER")

    if environment is not None and environment.strip():
        return environment.strip()

    return getpass.getuser()


def _confirm(prompt: str = "Apply this proposal revision? [y/N]: ") -> bool:
    try:
        answer = input(prompt)

    except (EOFError, KeyboardInterrupt):
        print()

        return False

    return answer.strip().lower() in {"y", "yes"}


def _render_preview(preview: ProposalPreview) -> None:
    if preview.status is ProposalStatus.APPLIED:
        eligibility = "ALREADY APPLIED"

    elif preview.eligible_for_approval:
        eligibility = "APPROVAL-ELIGIBLE"

    else:
        eligibility = "NOT ELIGIBLE FOR APPROVAL"

    print(f"Proposal: {preview.title}")
    print(f"Id: {preview.proposal_id}")
    print(f"Revision: {preview.revision}")
    print(f"Eligibility: {eligibility}")
    print(f"Digest: {preview.digest}")
    print(
        f"Graph revision: {preview.base_graph_revision} "
        f"(current {preview.current_graph_revision})"
    )
    print(f"Summary: {preview.summary}")
    print(f"Rationale: {preview.rationale}")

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
        print(f"- {creation.kind.value}: {creation.title} ({creation.record_id})")

    print("Revised records:")

    for revision in preview.record_revisions:
        if revision.current is None:
            print(
                f"- {revision.record_id}: revision "
                f"{revision.expected_revision} -> "
                f"{revision.proposed_revision}"
            )
            print(f"  Problem: {revision.problem}")
            continue

        print(
            f"- {revision.record_id}: "
            f"{revision.current.title} "
            f"(revision {revision.current.revision}) -> "
            f"{revision.proposed.title} "
            f"(revision {revision.proposed.revision})"
        )

    print("Relationship additions:")

    for addition in preview.relationship_additions:
        print(
            f"- {addition.source.kind.value} "
            f"{addition.relationship_id} -> "
            f"{addition.target.kind.value} ({addition.kind.value})"
        )

    print("Relationship retirements:")

    for retirement in preview.relationship_retirements:
        if retirement.source is None or retirement.target is None:
            print(f"- {retirement.relationship_id}: {retirement.problem}")

            continue

        print(
            f"- {retirement.relationship_id}: "
            f"{retirement.source.kind.value} "
            f"{retirement.source.id} -> "
            f"{retirement.target.kind.value} "
            f"{retirement.target.id} "
            f"({retirement.kind.value})"
        )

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


def _render_approval(approval: Approval) -> None:
    print("Existing approval:")
    print(f"- Id: {approval.id}")
    print(f"- Approver: {approval.approved_by}")
    print(f"- Approved at: {approval.approved_at.isoformat()}")
    print(f"- Proposal revision: {approval.proposal_revision}")
    print(f"- Digest: {approval.proposal_digest}")
    print(
        f"- Graph revision: {approval.base_graph_revision} -> "
        f"{approval.applied_graph_revision}"
    )


def _run_approval(
    parser: argparse.ArgumentParser,
    store: ProjectStore,
    args: argparse.Namespace,
) -> None:
    preview = preview_proposal(
        store,
        args.proposal,
        args.revision,
    )

    _render_preview(preview)

    if preview.status is ProposalStatus.APPLIED:
        if preview.approval is None:
            parser.exit(
                1,
                "Ody error: Proposal is applied without an approval "
                "record. Nothing was changed.\n",
            )

        _render_approval(preview.approval)
        print("Proposal is already applied. Nothing was changed.")

        return

    if not preview.eligible_for_approval:
        parser.exit(
            1,
            "Proposal is not eligible for approval. Nothing was changed.\n",
        )

    approver = _resolve_approver(args.approver)

    if not _confirm():
        print("Approval cancelled. Nothing was changed.")

        return

    outcome = approve_proposal(
        store,
        args.proposal,
        args.revision,
        approver=approver,
        expected_digest=preview.digest,
    )

    if outcome.newly_applied:
        print(
            f"Proposal {args.proposal} revision {args.revision} applied "
            f"by {outcome.approval.approved_by}."
        )
        print(f"Graph revision: {outcome.approval.applied_graph_revision}")

    else:
        print(
            "Proposal was already applied; existing approval returned "
            f"({outcome.approval.id})."
        )


def _run_implementation_authorization(
    store: ProjectStore, args: argparse.Namespace
) -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ImplementationContractError(
            "Implementation authorization requires an interactive terminal."
        )

    scope = preview_implementation_scope(
        store, args.proposal, args.revision, tuple(args.record)
    )
    print(f"Implementation scope for {scope.title}")
    print(
        f"Applied proposal {scope.approval.proposal_id} revision {scope.approval.proposal_revision}"
    )
    print(f"Scope digest {scope.digest}")
    for record in scope.records:
        print(
            f"- {record.kind.value.title()} {record.title} ({record.id}, revision {record.revision})"
        )
        print(f"  {record.statement}")
        if isinstance(record, Behavior):
            for criterion in record.acceptance_criteria:
                print(f"  - {criterion.statement} ({criterion.id})")

    authorized_by = _resolve_approver(args.approver)
    if not _confirm(f"Authorize implementation as {authorized_by}? [y/N]: "):
        print("Implementation authorization cancelled.")
        return
    contract = authorize_implementation(store, scope, authorized_by)
    print(f"Implementation contract {contract.id} recorded for the selected scope.")


def main(argv: Sequence[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    store = ProjectStore(args.state)

    try:
        if args.command == "init":
            project_root = args.project.expanduser().resolve()

            project = store.initialize(
                repository_root=project_root,
                name=args.name or project_root.name,
            )

            print(project.model_dump_json(indent=2))

        elif args.command == "status":
            print(store.get_summary().model_dump_json(indent=2))

        elif args.command == "migrate":
            version = store.migrate_schema()

            print(f"Database schema version: {version}")

        elif args.command == "story-graph":
            print(get_story_graph(store, args.story, args.source_commit).mermaid)

        elif args.command == "authorize-implementation":
            _run_implementation_authorization(store, args)

        elif args.command == "serve":
            summary = store.get_summary()

            project_root = args.project.expanduser().resolve()

            if not project_root.is_dir():
                raise ProjectStoreError("Project directory does not exist.")

            if summary.repository_root != str(project_root):
                raise ProjectStoreError("Database belongs to a different project.")

            server = build_server(store)
            server.run(transport="stdio")

        elif args.command == "approve":
            _run_approval(parser, store, args)

    except (
        ProjectStoreError,
        MigrationError,
        ProposalStoreError,
        ProposalApprovalError,
        ProposalExecutionError,
        QueryError,
        KnowledgeStoreError,
        ImplementationContractError,
        RelationshipStoreError,
        sqlite3.Error,
    ) as error:
        parser.exit(1, f"Ody error: {error}\n")
