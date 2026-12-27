"""Tests for .ody.toml configuration, trusted check runner, and workflow MCP tools."""

# ruff: noqa: F401, F811 - imported fixtures are pytest parameters.

import json
import sys
from pathlib import Path

import pytest
from mcp import Client
from test_implementation_checkpoints import (
    _approve,
    _contract,
    _start,
    applied,
    project_store,
    repository,
)
from test_scope_check import _commit, _write

from ody_mcp.application.check_runner import run_checkpoint_verification
from ody_mcp.application.implementation_checkpoints import record_implementation_checkpoint_update
from ody_mcp.application.project_config import ProjectConfig, load_project_config
from ody_mcp.domain.knowledge import Behavior
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.server import build_server


def _write_ody_toml(root: Path, commands: list[tuple[str, list[str]]], timeout: int = 30) -> None:
    lines = ["[checks]", f"timeout_seconds = {timeout}", "commands = ["]
    for name, argv in commands:
        items = ", ".join(json.dumps(part) for part in argv)
        lines.append(f'  {{ name = "{name}", command = [{items}] }},')
    lines.append("]")
    (root / ".ody.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_load_project_config_defaults_and_validation(tmp_path):
    assert load_project_config(tmp_path) == ProjectConfig()

    (tmp_path / ".ody.toml").write_text("[checks]\nunknown_key = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid .ody.toml"):
        load_project_config(tmp_path)

    (tmp_path / ".ody.toml").unlink()
    outside = tmp_path.parent / f"{tmp_path.name}-outside.toml"
    outside.write_text("[lanes]\ndefault = 'quick'\n", encoding="utf-8")
    try:
        (tmp_path / ".ody.toml").symlink_to(outside)
        with pytest.raises(ValueError, match="regular file inside the project root"):
            load_project_config(tmp_path)
    finally:
        outside.unlink(missing_ok=True)


def test_runner_updates_markdown_result_and_preserves_approval(project_store, repository):
    checkpoint = repository / "delivery" / "demo" / "story" / "01-check.md"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text(
        "# Build check\n\n"
        "**Status** — Approved\n\n"
        "## Result\n\n"
        "- **Batch approval** — Approved by Owner on 2026-12-20\n"
        "- **Approved plan digest** — `abc`\n",
        encoding="utf-8",
    )
    _write_ody_toml(
        repository,
        [("ok", [sys.executable, "-c", "print('all good')"])],
    )
    sha = _commit(repository, "add checkpoint and config")

    result = run_checkpoint_verification(
        project_store,
        commit="HEAD",
        checkpoint_path="delivery/demo/story/01-check.md",
    )
    assert result.configured is True
    assert result.passed is True
    assert result.working_tree_clean is True
    assert result.commit == sha
    assert result.checks[0].exit_code == 0
    assert "all good" in result.checks[0].stdout_tail
    assert len(result.checks[0].output_sha256) == 64

    text = checkpoint.read_text(encoding="utf-8")
    assert "**Batch approval** — Approved by Owner on 2026-12-20" in text
    assert "**Approved plan digest** — `abc`" in text
    assert f"**Verified commit** — `{sha}`" in text
    assert result.verified_plan_digest is not None
    assert f"**Verified plan digest** — `{result.verified_plan_digest}`" in text

    # Failing check clears stale Verified commit and records Build outcome — failed.
    _write_ody_toml(
        repository,
        [
            (
                "fail",
                [sys.executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(2)"],
            )
        ],
    )
    _commit(repository, "break check")
    failed = run_checkpoint_verification(
        project_store,
        commit="HEAD",
        checkpoint_path="delivery/demo/story/01-check.md",
    )
    assert failed.passed is False
    assert failed.checks[0].exit_code == 2
    assert "boom" in failed.checks[0].stderr_tail

    updated = checkpoint.read_text(encoding="utf-8")
    assert "**Batch approval** — Approved by Owner on 2026-12-20" in updated
    assert "**Build outcome** — failed (fail)" in updated
    assert "**Verified commit**" not in updated
    assert "**Verified plan digest**" not in updated


def test_runner_refuses_to_stamp_dirty_working_tree(project_store, repository):
    checkpoint = repository / "delivery" / "demo" / "story" / "01-dirty.md"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text("# Dirty check\n\n**Status** — Approved\n", encoding="utf-8")
    _write_ody_toml(repository, [("ok", [sys.executable, "-c", "print('ok')"])])
    _commit(repository, "initial")
    _write(repository, "uncommitted.txt", "dirty\n")

    result = run_checkpoint_verification(
        project_store,
        commit="HEAD",
        checkpoint_path="delivery/demo/story/01-dirty.md",
    )
    assert result.passed is True
    assert result.working_tree_clean is False
    assert result.verified_plan_digest is None
    assert "uncommitted changes" in result.message
    assert "**Verified commit**" not in checkpoint.read_text(encoding="utf-8")


def test_runner_handles_timeout(project_store, repository):
    _write_ody_toml(
        repository,
        [("slow", [sys.executable, "-c", "import time; time.sleep(5)"])],
        timeout=1,
    )
    _commit(repository, "slow check")

    result = run_checkpoint_verification(project_store, commit="HEAD", record_evidence=False)
    assert result.passed is False
    assert result.checks[0].timed_out is True
    assert result.checks[0].exit_code == 124


def test_runner_registers_native_candidate_and_records_evidence(project_store, applied, repository):
    _write_ody_toml(repository, [("unit", [sys.executable, "-c", "print('pass')"])])
    _commit(repository, "add ody config")
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Building", "Builder"
    )
    _write(repository, "src/api/x.py", "X = 42\n")
    sha = _commit(repository, "implement x")

    result = run_checkpoint_verification(
        project_store,
        commit=sha,
        contract_id=contract.id,
        contract_revision=1,
        checkpoint_id=checkpoint.id,
    )
    assert result.passed is True
    assert result.candidate_id is not None
    assert result.evidence_recorded >= 1
    assert result.scope_check is not None
    assert result.scope_check.verdict == "clean"

    behavior = next(r for r in contract.scope.records if isinstance(r, Behavior))
    evidence_page = EvidenceStore(project_store).list(behavior.id, behavior.revision, sha, 20, 0)
    assert evidence_page.total >= 1
    assert evidence_page.evidence[0].verification is not None
    assert evidence_page.evidence[0].verification.method == "ody-runner"


@pytest.mark.anyio
async def test_workflow_profile_mcp_tools_end_to_end(project_store, applied, repository):
    _write_ody_toml(repository, [("unit", [sys.executable, "-c", "print('ok')"])])
    story = repository / "delivery" / "demo" / "s1" / "STORY.md"
    story.parent.mkdir(parents=True)
    story.write_text("# Story 1\n\n**Status** — Draft\n", encoding="utf-8")
    cp = story.parent / "01-step.md"
    cp.write_text(
        "# Step 1\n\n**Status** — Draft\n**Builds on** — Independent\n", encoding="utf-8"
    )
    _commit(repository, "add ody config and story")
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 99\n")
    sha = _commit(repository, "implement x")

    server = build_server(project_store, profile="workflow")
    async with Client(server) as client:
        readiness = await client.call_tool(
            "get_story_build_readiness", {"story": "delivery/demo/s1/STORY.md"}
        )
        assert readiness.is_error is False

        verified = await client.call_tool(
            "verify_checkpoint",
            {
                "commit": sha,
                "contract_id": str(contract.id),
                "contract_revision": 1,
                "checkpoint_path": "delivery/demo/s1/01-step.md",
            },
        )
        assert verified.is_error is False
        candidate_id = verified.structured_content["candidate_id"]
        assert candidate_id is not None

        reviewed = await client.call_tool(
            "record_checkpoint_review",
            {
                "candidate_id": candidate_id,
                "review_type": "correctness",
                "reviewer": "Reviewer",
                "summary": "Looks solid.",
                "findings": [
                    {
                        "severity": "low",
                        "blocking": False,
                        "description": "Minor naming nit.",
                    }
                ],
            },
        )
        assert reviewed.is_error is False
        assert reviewed.structured_content["review"]["review"]["reviewer"] == "Reviewer"
        assert len(reviewed.structured_content["review"]["findings"]) == 1
        assert reviewed.structured_content["acceptance_readiness"]["eligible"] is True


@pytest.mark.anyio
async def test_async_runner_reports_progress_and_clears_status_file(project_store, repository):
    from ody_mcp.application.check_runner import (
        RUNNER_STATUS_RELATIVE_PATH,
        run_checkpoint_verification_async,
    )

    _write_ody_toml(
        repository,
        [
            ("one", [sys.executable, "-c", "print('1')"]),
            ("two", [sys.executable, "-c", "print('2')"]),
        ],
    )
    _commit(repository, "two checks")

    events: list[tuple[int, int, str]] = []

    async def on_progress(done: int, total: int, message: str) -> None:
        events.append((done, total, message))

    result = await run_checkpoint_verification_async(
        project_store, commit="HEAD", progress_callback=on_progress
    )
    assert result.passed is True
    assert len(events) == 4
    assert events[0][0] == 0 and events[0][1] == 2
    assert events[-1][0] == 2 and events[-1][1] == 2
    assert not (repository / RUNNER_STATUS_RELATIVE_PATH).exists()


def test_partial_check_subset_and_dirty_tree_do_not_mark_criteria_verified(
    project_store, applied, repository
):
    _write_ody_toml(
        repository,
        [
            ("unit", [sys.executable, "-c", "print('unit ok')"]),
            ("lint", [sys.executable, "-c", "print('lint ok')"]),
        ],
    )
    _commit(repository, "two checks")
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 7\n")
    sha = _commit(repository, "change x")

    partial = run_checkpoint_verification(
        project_store,
        commit=sha,
        contract_id=contract.id,
        contract_revision=1,
        check_names=["unit"],
    )
    assert partial.passed is True
    assert "Partial check subset passed" in partial.message
    behavior = next(r for r in contract.scope.records if isinstance(r, Behavior))
    page = EvidenceStore(project_store).list(behavior.id, behavior.revision, sha, 20, 0)
    assert page.total == 1
    assert page.evidence[0].verification.acceptance_criterion_ids == ()

    # Unknown criterion IDs are rejected explicitly.
    from uuid import uuid4

    with pytest.raises(ValueError, match="Unknown acceptance_criterion_ids"):
        run_checkpoint_verification(
            project_store,
            commit=sha,
            contract_id=contract.id,
            contract_revision=1,
            acceptance_criterion_ids=[uuid4()],
        )

    # Dirty working tree prevents marking criteria verified.
    _write(repository, "dirty.txt", "temp\n")
    dirty = run_checkpoint_verification(
        project_store,
        commit=sha,
        contract_id=contract.id,
        contract_revision=1,
    )
    assert dirty.passed is True
    assert dirty.working_tree_clean is False
    assert "acceptance criteria were not marked verified" in dirty.message
