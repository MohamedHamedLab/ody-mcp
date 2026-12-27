"""Trusted check runner that executes ``.ody.toml`` checks and records real evidence."""

import asyncio
import hashlib
import json
import os
import subprocess
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from ..domain.evidence import ImplementationEvidence, VerificationEvidence, VerificationOutcome
from ..domain.knowledge import Behavior
from ..evidence_store import EvidenceStore
from ..implementation_store import load_contract
from ..store import ProjectStore
from .generated_markdown import write_atomically
from .implementation_candidates import register_implementation_candidate
from .implementation_checkpoints import (
    attach_implementation_candidate,
    get_implementation_checkpoint,
)
from .knowledge_sync import sync_markdown_to_knowledge_graph
from .markdown_approvals import resolve_checkpoint_file, update_markdown_verification_result
from .project_config import CheckCommand, ProjectConfig, load_project_config
from .scope_check import ScopeCheck, check_scope
from .story_build_readiness import checkpoint_plan_digest

_TAIL_CHARS = 2000
RUNNER_STATUS_RELATIVE_PATH = Path(".ody/runner/status.json")
ProgressCallback = Callable[[int, int, str], Awaitable[None]]


class CheckCommandResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    command: tuple[str, ...]
    exit_code: int
    passed: bool
    duration_ms: int
    stdout_tail: str
    stderr_tail: str
    output_sha256: str
    timed_out: bool = False


class VerificationRunResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    commit: str
    working_tree_clean: bool
    configured: bool
    passed: bool
    checks: tuple[CheckCommandResult, ...]
    scope_check: ScopeCheck | None = None
    candidate_id: UUID | None = None
    evidence_recorded: int = 0
    checkpoint_path: str | None = None
    verified_plan_digest: str | None = None
    graph_synced: bool = False
    message: str = ""


def _git(project_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(project_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _resolve_commit_sha(project_root: Path, commit: str) -> str:
    result = _git(project_root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    if result.returncode != 0 or not result.stdout.strip():
        raise ValueError(f"Commit {commit!r} does not resolve in {project_root}.")
    return result.stdout.strip()


def _is_working_tree_clean(project_root: Path) -> bool:
    result = _git(project_root, "status", "--porcelain")
    return result.returncode == 0 and not result.stdout.strip()


def _runner_status_path(project_root: Path) -> Path | None:
    root = project_root.resolve()
    path = root / RUNNER_STATUS_RELATIVE_PATH
    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        return None
    if not path.resolve().is_relative_to(root):
        return None
    return path


def _write_runner_status(
    project_root: Path,
    *,
    checkpoint_path: str | None,
    commit: str,
    current_check: str,
    completed_checks: int,
    total_checks: int,
    started_at: float,
) -> None:
    path = _runner_status_path(project_root)
    if path is None:
        return
    payload = {
        "status": "running",
        "checkpoint_path": checkpoint_path,
        "commit": commit,
        "current_check": current_check,
        "completed_checks": completed_checks,
        "total_checks": total_checks,
        "started_at": started_at,
        "updated_at": time.time(),
        "pid": os.getpid(),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomically(path, json.dumps(payload, indent=2) + "\n")
    except OSError:
        return


def _clear_runner_status(project_root: Path) -> None:
    path = _runner_status_path(project_root)
    if path is None:
        return
    try:
        if path.exists() and not path.is_symlink():
            path.unlink()
    except OSError:
        return


def _build_command_result(
    item: CheckCommand,
    exit_code: int,
    stdout: str,
    stderr: str,
    duration_ms: int,
    timed_out: bool,
) -> CheckCommandResult:
    digest = hashlib.sha256((stdout + "\n" + stderr).encode("utf-8")).hexdigest()
    return CheckCommandResult(
        name=item.name,
        command=item.command,
        exit_code=exit_code,
        passed=(exit_code == 0 and not timed_out),
        duration_ms=duration_ms,
        stdout_tail=stdout[-_TAIL_CHARS:],
        stderr_tail=stderr[-_TAIL_CHARS:],
        output_sha256=digest,
        timed_out=timed_out,
    )


def _run_command(
    project_root: Path,
    item: CheckCommand,
    default_timeout: int,
) -> CheckCommandResult:
    timeout = item.timeout_seconds or default_timeout
    started = time.monotonic()
    timed_out = False
    try:
        completed = subprocess.run(
            list(item.command),
            cwd=project_root,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        exit_code = completed.returncode
    except subprocess.TimeoutExpired as error:
        timed_out = True
        stdout = (
            error.stdout.decode("utf-8", "replace")
            if isinstance(error.stdout, bytes)
            else (error.stdout or "")
        )
        stderr = (
            error.stderr.decode("utf-8", "replace")
            if isinstance(error.stderr, bytes)
            else (error.stderr or "")
        )
        if not stderr:
            stderr = f"Check {item.name!r} timed out after {timeout}s."
        exit_code = 124
    except FileNotFoundError as error:
        stdout = ""
        stderr = f"Executable not found for check {item.name!r}: {error}"
        exit_code = 127

    duration_ms = int((time.monotonic() - started) * 1000)
    return _build_command_result(item, exit_code, stdout, stderr, duration_ms, timed_out)


async def _terminate_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(process.wait(), timeout=2.0)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            return
        await process.wait()


async def _run_command_async(
    project_root: Path,
    item: CheckCommand,
    default_timeout: int,
) -> CheckCommandResult:
    timeout = item.timeout_seconds or default_timeout
    started = time.monotonic()
    timed_out = False
    process: asyncio.subprocess.Process | None = None
    try:
        process = await asyncio.create_subprocess_exec(
            *item.command,
            cwd=project_root,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
            stdout = stdout_bytes.decode("utf-8", "replace")
            stderr = stderr_bytes.decode("utf-8", "replace")
            exit_code = process.returncode if process.returncode is not None else 1
        except TimeoutError:
            timed_out = True
            await _terminate_process(process)
            stdout = ""
            stderr = f"Check {item.name!r} timed out after {timeout}s."
            exit_code = 124
    except asyncio.CancelledError:
        if process is not None:
            await _terminate_process(process)
        raise
    except FileNotFoundError as error:
        stdout = ""
        stderr = f"Executable not found for check {item.name!r}: {error}"
        exit_code = 127

    duration_ms = int((time.monotonic() - started) * 1000)
    return _build_command_result(item, exit_code, stdout, stderr, duration_ms, timed_out)


def _prepare_run(
    store: ProjectStore,
    *,
    commit: str,
    checkpoint_path: str | None,
    check_names: Sequence[str] | None,
) -> tuple[Path, str, bool, ProjectConfig, tuple[CheckCommand, ...], bool, str | None]:
    project_root = Path(store.get_summary().repository_root).resolve()
    resolved_sha = _resolve_commit_sha(project_root, commit)
    working_tree_clean = _is_working_tree_clean(project_root)

    config = load_project_config(project_root)
    if check_names is not None:
        available = {item.name for item in config.checks.commands}
        unknown = [name for name in check_names if name not in available]
        if unknown:
            raise ValueError(f"Unknown check name(s) in .ody.toml: {', '.join(unknown)}.")
        wanted = set(check_names)
        selected = tuple(item for item in config.checks.commands if item.name in wanted)
    else:
        selected = config.checks.commands

    is_partial_suite = (
        bool(config.checks.commands)
        and len(selected) < len(config.checks.commands)
    )
    normalized_checkpoint_path: str | None = None
    if checkpoint_path is not None:
        resolved_md = resolve_checkpoint_file(project_root, checkpoint_path)
        normalized_checkpoint_path = resolved_md.relative_to(project_root).as_posix()

    return (
        project_root,
        resolved_sha,
        working_tree_clean,
        config,
        selected,
        is_partial_suite,
        normalized_checkpoint_path,
    )


def _is_concrete_path(path: str) -> bool:
    return bool(path) and not any(ch in path for ch in ("*", "?", "[", "]"))


def _finalize_run(
    store: ProjectStore,
    *,
    project_root: Path,
    resolved_sha: str,
    working_tree_clean: bool,
    selected: tuple[CheckCommand, ...],
    is_partial_suite: bool,
    results: tuple[CheckCommandResult, ...],
    checkpoint_path: str | None,
    normalized_checkpoint_path: str | None,
    contract_id: UUID | None,
    contract_revision: int | None,
    checkpoint_id: UUID | None,
    record_evidence: bool,
    register_candidate: bool,
    author: str,
    built_summary: str | None,
    how_summary: str | None,
    acceptance_criterion_ids: Sequence[UUID] | None,
) -> VerificationRunResult:
    configured = bool(selected)
    all_passed = configured and all(result.passed for result in results)
    failing_names = [result.name for result in results if not result.passed]

    scope_result: ScopeCheck | None = None
    candidate_id: UUID | None = None
    evidence_recorded = 0
    verified_plan_digest: str | None = None
    graph_synced = False
    messages: list[str] = []

    if not configured:
        messages.append("No checks configured in .ody.toml.")

    if contract_id is not None and contract_revision is not None:
        scope_result = check_scope(
            store,
            contract_id,
            contract_revision,
            resolved_sha,
            include_untracked=False,
        )
        if register_candidate:
            candidate = register_implementation_candidate(
                store,
                contract_id,
                contract_revision,
                resolved_sha,
                author,
            )
            candidate_id = candidate.id
            if checkpoint_id is not None:
                detail = get_implementation_checkpoint(store, checkpoint_id)
                if detail.checkpoint.status == "in_progress":
                    if candidate.scope_verdict == "clean":
                        attach_implementation_candidate(store, checkpoint_id, candidate.id, author)
                    else:
                        messages.append(
                            f"Candidate registered with scope verdict '{candidate.scope_verdict}'; "
                            "not attached to checkpoint."
                        )

        if record_evidence and configured:
            with store.connect(require_schema=True) as connection:
                contract = load_contract(connection, contract_id, contract_revision)

            explicit_ids: set[UUID] | None = None
            if acceptance_criterion_ids is not None:
                known_criteria = {
                    criterion.id
                    for record in contract.scope.records
                    if isinstance(record, Behavior)
                    for criterion in record.acceptance_criteria
                }
                unknown_ids = [
                    str(cid) for cid in acceptance_criterion_ids if cid not in known_criteria
                ]
                if unknown_ids:
                    raise ValueError(
                        "Unknown acceptance_criterion_ids for this contract revision: "
                        + ", ".join(unknown_ids)
                        + "."
                    )
                explicit_ids = set(acceptance_criterion_ids)

            changed_paths = tuple(item.path for item in scope_result.changed_paths)
            concrete_allowed = tuple(
                path for path in contract.scope.allowed_paths if _is_concrete_path(path)
            )
            impl_paths = changed_paths or concrete_allowed

            if not impl_paths:
                messages.append(
                    "Verification evidence skipped: no changed or concrete allowed paths "
                    "were available for this commit."
                )
            else:
                evidence_store = EvidenceStore(store)
                outcome = VerificationOutcome.PASSED if all_passed else VerificationOutcome.FAILED
                summary_names = ", ".join(result.name for result in results)
                references = tuple(
                    f"ody-runner:{result.name}:exit={result.exit_code}:sha256={result.output_sha256}"
                    for result in results
                )
                criteria_blocked_dirty = all_passed and not working_tree_clean
                criteria_blocked_partial = (
                    all_passed and explicit_ids is None and is_partial_suite
                )
                if criteria_blocked_dirty:
                    messages.append(
                        "Checks passed, but working tree has uncommitted changes; "
                        "acceptance criteria were not marked verified."
                    )
                elif criteria_blocked_partial:
                    messages.append(
                        "Partial check subset passed; suite-level evidence recorded without "
                        "marking individual acceptance criteria verified."
                    )

                for record in contract.scope.records:
                    if not isinstance(record, Behavior):
                        continue
                    if not all_passed or criteria_blocked_dirty or criteria_blocked_partial:
                        criterion_ids: tuple[UUID, ...] = ()
                    elif explicit_ids is not None:
                        criterion_ids = tuple(
                            criterion.id
                            for criterion in record.acceptance_criteria
                            if criterion.id in explicit_ids
                        )
                    else:
                        criterion_ids = tuple(
                            criterion.id for criterion in record.acceptance_criteria
                        )

                    evidence_store.record(
                        ImplementationEvidence(
                            id=uuid4(),
                            record_id=record.id,
                            record_revision=record.revision,
                            source_commit=resolved_sha,
                            implementation_paths=impl_paths,
                            contract_id=contract_id,
                            verification=VerificationEvidence(
                                method="ody-runner",
                                outcome=outcome,
                                summary=(
                                    f"ody-runner executed {summary_names}: "
                                    f"{'passed' if all_passed else 'failed'}."
                                ),
                                references=references,
                                acceptance_criterion_ids=criterion_ids,
                            ),
                        )
                    )
                    evidence_recorded += 1

    if checkpoint_path is not None and normalized_checkpoint_path is not None:
        resolved_md = resolve_checkpoint_file(project_root, normalized_checkpoint_path)
        verified_plan_digest = checkpoint_plan_digest(resolved_md.read_text(encoding="utf-8"))
        if record_evidence and configured:
            if all_passed and not working_tree_clean:
                messages.append(
                    "Checks passed, but working tree has uncommitted changes; "
                    "Verified commit was not stamped."
                )
            else:
                update_markdown_verification_result(
                    project_root,
                    normalized_checkpoint_path,
                    commit=resolved_sha if all_passed else None,
                    plan_digest=verified_plan_digest,
                    passed=all_passed,
                    failure_summary=", ".join(failing_names),
                    built_summary=built_summary,
                    how_summary=how_summary,
                )
            if not store.read_only:
                sync_markdown_to_knowledge_graph(store, project_root)
                graph_synced = True

    if configured and not messages:
        if all_passed:
            messages.append(f"All {len(results)} check(s) passed at {resolved_sha[:8]}.")
        else:
            messages.append(f"Failed check(s): {', '.join(failing_names)}.")

    return VerificationRunResult(
        commit=resolved_sha,
        working_tree_clean=working_tree_clean,
        configured=configured,
        passed=all_passed,
        checks=results,
        scope_check=scope_result,
        candidate_id=candidate_id,
        evidence_recorded=evidence_recorded,
        checkpoint_path=normalized_checkpoint_path,
        verified_plan_digest=verified_plan_digest if (all_passed and working_tree_clean) else None,
        graph_synced=graph_synced,
        message=" ".join(messages),
    )


def run_checkpoint_verification(
    store: ProjectStore,
    *,
    commit: str = "HEAD",
    checkpoint_path: str | None = None,
    contract_id: UUID | None = None,
    contract_revision: int | None = None,
    checkpoint_id: UUID | None = None,
    check_names: Sequence[str] | None = None,
    record_evidence: bool = True,
    register_candidate: bool = True,
    author: str = "ody-runner",
    built_summary: str | None = None,
    how_summary: str | None = None,
    acceptance_criterion_ids: Sequence[UUID] | None = None,
) -> VerificationRunResult:
    """Execute configured checks directly from Ody and record real results."""
    (
        project_root,
        resolved_sha,
        working_tree_clean,
        config,
        selected,
        is_partial_suite,
        normalized_checkpoint_path,
    ) = _prepare_run(
        store,
        commit=commit,
        checkpoint_path=checkpoint_path,
        check_names=check_names,
    )

    started_at = time.time()
    collected: list[CheckCommandResult] = []
    try:
        total = len(selected)
        for index, item in enumerate(selected):
            _write_runner_status(
                project_root,
                checkpoint_path=normalized_checkpoint_path,
                commit=resolved_sha,
                current_check=item.name,
                completed_checks=index,
                total_checks=total,
                started_at=started_at,
            )
            collected.append(_run_command(project_root, item, config.checks.timeout_seconds))
    finally:
        _clear_runner_status(project_root)

    return _finalize_run(
        store,
        project_root=project_root,
        resolved_sha=resolved_sha,
        working_tree_clean=working_tree_clean,
        selected=selected,
        is_partial_suite=is_partial_suite,
        results=tuple(collected),
        checkpoint_path=checkpoint_path,
        normalized_checkpoint_path=normalized_checkpoint_path,
        contract_id=contract_id,
        contract_revision=contract_revision,
        checkpoint_id=checkpoint_id,
        record_evidence=record_evidence,
        register_candidate=register_candidate,
        author=author,
        built_summary=built_summary,
        how_summary=how_summary,
        acceptance_criterion_ids=acceptance_criterion_ids,
    )


async def run_checkpoint_verification_async(
    store: ProjectStore,
    *,
    commit: str = "HEAD",
    checkpoint_path: str | None = None,
    contract_id: UUID | None = None,
    contract_revision: int | None = None,
    checkpoint_id: UUID | None = None,
    check_names: Sequence[str] | None = None,
    record_evidence: bool = True,
    register_candidate: bool = True,
    author: str = "ody-runner",
    built_summary: str | None = None,
    how_summary: str | None = None,
    acceptance_criterion_ids: Sequence[UUID] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> VerificationRunResult:
    """Execute configured checks asynchronously with live progress updates."""
    (
        project_root,
        resolved_sha,
        working_tree_clean,
        config,
        selected,
        is_partial_suite,
        normalized_checkpoint_path,
    ) = _prepare_run(
        store,
        commit=commit,
        checkpoint_path=checkpoint_path,
        check_names=check_names,
    )

    started_at = time.time()
    collected: list[CheckCommandResult] = []
    total = len(selected)
    try:
        for index, item in enumerate(selected):
            _write_runner_status(
                project_root,
                checkpoint_path=normalized_checkpoint_path,
                commit=resolved_sha,
                current_check=item.name,
                completed_checks=index,
                total_checks=total,
                started_at=started_at,
            )
            if progress_callback is not None:
                await progress_callback(
                    index, total, f"Running check '{item.name}' ({index + 1}/{total})"
                )
            result = await _run_command_async(project_root, item, config.checks.timeout_seconds)
            collected.append(result)
            if progress_callback is not None:
                state = "passed" if result.passed else "failed"
                await progress_callback(
                    index + 1,
                    total,
                    f"Check '{item.name}' {state} ({result.duration_ms} ms)",
                )
    finally:
        _clear_runner_status(project_root)

    return _finalize_run(
        store,
        project_root=project_root,
        resolved_sha=resolved_sha,
        working_tree_clean=working_tree_clean,
        selected=selected,
        is_partial_suite=is_partial_suite,
        results=tuple(collected),
        checkpoint_path=checkpoint_path,
        normalized_checkpoint_path=normalized_checkpoint_path,
        contract_id=contract_id,
        contract_revision=contract_revision,
        checkpoint_id=checkpoint_id,
        record_evidence=record_evidence,
        register_candidate=register_candidate,
        author=author,
        built_summary=built_summary,
        how_summary=how_summary,
        acceptance_criterion_ids=acceptance_criterion_ids,
    )
