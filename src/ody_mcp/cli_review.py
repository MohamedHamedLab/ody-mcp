"""Interactive ``ody-mcp review`` CLI for one-step Markdown approvals and acceptances."""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from .application.knowledge_sync import sync_markdown_to_knowledge_graph
from .application.markdown_approvals import (
    PendingMarkdownAction,
    accept_markdown_checkpoint,
    approve_markdown_checkpoint,
    list_pending_markdown_actions,
)
from .integrations.git import GitNotARepositoryError, resolve_repository_root
from .store import ProjectStore


def register_review_parser(commands: argparse._SubParsersAction) -> None:
    """Register the interactive ``review`` subcommand on the CLI parser."""
    review_parser = commands.add_parser(
        "review",
        help="Review, approve, or accept pending Markdown checkpoints interactively.",
        description=(
            "Walk through pending Markdown checkpoint plans and verified results in one "
            "interactive terminal session. Use --batch to approve all pending plans together."
        ),
    )
    review_parser.add_argument("--project", type=Path, help="Project repository root.")
    review_parser.add_argument("--state", type=Path, help="Optional Ody state database.")
    review_parser.add_argument("--milestone", help="Filter pending actions to one milestone.")
    review_parser.add_argument("--approver", help="Owner name recorded on decisions.")
    review_parser.add_argument(
        "--batch",
        action="store_true",
        help="Approve all pending plan approvals in one confirmation prompt.",
    )


def _resolve_project_root(project: Path | None, state: Path | None) -> Path:
    if project is not None:
        return project.expanduser().resolve()
    if state is not None:
        store = ProjectStore(state, read_only=True)
        return Path(store.get_summary().repository_root).resolve()
    try:
        return resolve_repository_root(Path.cwd())
    except GitNotARepositoryError as error:
        raise ValueError("Run inside your project repository, or pass --project.") from error


def _show_item(index: int, total: int, item: PendingMarkdownAction) -> None:
    verb = "Approve plan" if item.kind == "approve_plan" else "Accept checkpoint"
    print(f"\n[{index}/{total}] {verb}: {item.checkpoint_title}")
    print(f"  Story:      {item.story_title} ({item.milestone})")
    print(f"  Path:       {item.checkpoint_path}")
    print(f"  Status:     {item.status}")
    print(f"  Plan digest:{item.plan_digest[:12]}…")
    if item.verified_commit:
        print(f"  Verified:   {item.verified_commit}")
    print(f"  Reason:     {item.reason}")


def _print_file_section(project_root: Path, checkpoint_path: str, *, result_only: bool) -> None:
    text = (project_root / checkpoint_path).read_text(encoding="utf-8")
    if result_only and "## Result" in text:
        print("\n--- ## Result ---")
        print(text.split("## Result", 1)[1].strip()[:3000])
    else:
        print(f"\n--- {checkpoint_path} ---")
        print(text.strip()[:4000])


def run_review_command(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    *,
    require_tty: Callable[[], None],
    resolve_actor: Callable[[str | None], str],
    confirm: Callable[[str], bool],
    read_input: Callable[[str], str] | None = None,
) -> None:
    """Run the interactive ``ody-mcp review`` session."""
    require_tty()
    reader = input if read_input is None else read_input

    try:
        project_root = _resolve_project_root(args.project, args.state)
    except ValueError as error:
        parser.exit(1, f"{error}\nNothing was changed.\n")

    pending = list_pending_markdown_actions(project_root, milestone=args.milestone)
    if not pending:
        print("Nothing pending owner review.")
        return

    actor = resolve_actor(args.approver)
    any_changed = False

    def _sync_if_configured() -> None:
        if args.state is not None and args.state.is_file():
            try:
                sync_markdown_to_knowledge_graph(ProjectStore(args.state), project_root)
            except Exception:
                pass

    if args.batch:
        plans = [item for item in pending if item.kind == "approve_plan"]
        if not plans:
            print("No pending plan approvals to batch-approve.")
            return
        print(f"Pending plan approvals ({len(plans)}):")
        for item in plans:
            print(f"- {item.checkpoint_path} ({item.plan_digest[:12]}…) — {item.checkpoint_title}")
        if not confirm(f"Approve {len(plans)} plan(s) as {actor}? [y/N]: "):
            print("Batch approval cancelled. Nothing was changed.")
            return
        for item in plans:
            result = approve_markdown_checkpoint(
                project_root,
                item.checkpoint_path,
                approver=actor,
                story_or_feature=item.story_title,
            )
            any_changed = True
            print(f"Approved {result.checkpoint_path} ({result.plan_digest[:12]}…)")
        if any_changed:
            _sync_if_configured()
        return

    total = len(pending)
    for index, item in enumerate(pending, start=1):
        _show_item(index, total, item)
        prompt = (
            "  [a]pprove / [v]iew plan / [s]kip / [q]uit: "
            if item.kind == "approve_plan"
            else "  [a]ccept / [v]iew result / [s]kip / [q]uit: "
        )
        while True:
            try:
                choice = reader(prompt).strip().lower()
            except (EOFError, KeyboardInterrupt):
                if any_changed:
                    _sync_if_configured()
                print("\nReview stopped.", file=sys.stdout)
                return

            if choice in {"v", "view"}:
                _print_file_section(
                    project_root,
                    item.checkpoint_path,
                    result_only=(item.kind == "accept_checkpoint"),
                )
                continue
            if choice in {"s", "skip", ""}:
                print("  Skipped.")
                break
            if choice in {"q", "quit"}:
                if any_changed:
                    _sync_if_configured()
                print("Review stopped.")
                return
            if choice in {"a", "approve", "accept"}:
                if item.kind == "approve_plan":
                    result = approve_markdown_checkpoint(
                        project_root,
                        item.checkpoint_path,
                        approver=actor,
                        story_or_feature=item.story_title,
                    )
                    any_changed = True
                    print(f"  Approved {result.checkpoint_path} ({result.plan_digest[:12]}…)")
                else:
                    result = accept_markdown_checkpoint(
                        project_root,
                        item.checkpoint_path,
                        owner=actor,
                    )
                    any_changed = True
                    print(f"  Accepted {result.checkpoint_path} ({result.status})")
                break
            print("  Enter a, v, s, or q.")
    if any_changed:
        _sync_if_configured()
