"""Tests for Markdown-first approvals, acceptances, and interactive `ody-mcp review`."""

import pytest

from ody_mcp.application.markdown_approvals import (
    accept_markdown_checkpoint,
    approve_markdown_checkpoint,
    approve_markdown_story_batch,
    list_pending_markdown_actions,
)
from ody_mcp.application.story_build_readiness import checkpoint_plan_digest
from ody_mcp.cli import main


def _seed_story(tmp_path):
    folder = tmp_path / "delivery" / "demo" / "story-one"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Story One\n\n**Status** — Draft\n", encoding="utf-8")
    cp1 = folder / "01-draft.md"
    cp1.write_text(
        "# Draft Plan\n\n**Status** — Draft\n\n## What you get\n\nA.\n", encoding="utf-8"
    )
    cp2 = folder / "02-verified.md"
    cp2_base = (
        "# Verified Plan\n\n**Status** — Implemented; awaiting review\n\n## What you get\n\nB.\n"
    )
    digest2 = checkpoint_plan_digest(cp2_base)
    cp2.write_text(
        cp2_base
        + "\n## Result\n\n"
        + f"- **Verified commit** — `{'a' * 40}`\n"
        + f"- **Verified plan digest** — `{digest2}`\n",
        encoding="utf-8",
    )
    cp3 = folder / "03-accepted.md"
    cp3.write_text("# Done\n\n**Status** — Accepted by the owner\n", encoding="utf-8")
    return folder, cp1, cp2, cp3


def test_list_pending_actions_distinguishes_approve_accept_and_done(tmp_path):
    _seed_story(tmp_path)
    actions = list_pending_markdown_actions(tmp_path)
    assert [(a.checkpoint_title, a.kind) for a in actions] == [
        ("Draft Plan", "approve_plan"),
        ("Verified Plan", "accept_checkpoint"),
    ]


def test_approve_and_accept_preserve_fields_and_reject_traversal(tmp_path):
    _, cp1, cp2, _ = _seed_story(tmp_path)

    with pytest.raises(ValueError, match="delivery/"):
        approve_markdown_checkpoint(tmp_path, "../README.md", approver="Owner")

    outside = tmp_path / "outside.md"
    outside.write_text("# Escape\n\n**Status** — Draft\n", encoding="utf-8")
    link = cp1.parent / "04-escape.md"
    link.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        approve_markdown_checkpoint(
            tmp_path, "delivery/demo/story-one/04-escape.md", approver="Owner"
        )

    approved = approve_markdown_checkpoint(
        tmp_path, "delivery/demo/story-one/01-draft.md", approver="Mohamed", note="Ship it"
    )
    assert approved.status == "Approved"
    text1 = cp1.read_text(encoding="utf-8")
    assert "**Status** — Approved" in text1
    assert "**Batch approval** — Approved by Mohamed" in text1
    assert f"**Approved plan digest** — `{approved.plan_digest}`" in text1

    accepted = accept_markdown_checkpoint(
        tmp_path, "delivery/demo/story-one/02-verified.md", owner="Mohamed"
    )
    assert accepted.verified_commit == "a" * 40
    text2 = cp2.read_text(encoding="utf-8")
    assert f"**Status** — Accepted by the owner at `{'a' * 40}`" in text2
    assert f"**Verified commit** — `{'a' * 40}`" in text2
    assert "**Owner acceptance** — Accepted by Mohamed" in text2


def test_approve_story_batch_approves_only_pending_plans(tmp_path):
    folder, cp1, _, _ = _seed_story(tmp_path)
    cp4 = folder / "04-second-draft.md"
    cp4.write_text("# Second Draft\n\n**Status** — Proposed\n", encoding="utf-8")

    results = approve_markdown_story_batch(
        tmp_path, "delivery/demo/story-one/STORY.md", approver="Owner"
    )
    assert {r.checkpoint_path for r in results} == {
        "delivery/demo/story-one/01-draft.md",
        "delivery/demo/story-one/04-second-draft.md",
    }
    assert "**Status** — Approved" in cp1.read_text(encoding="utf-8")
    assert "**Status** — Approved" in cp4.read_text(encoding="utf-8")


def test_review_cli_requires_tty_and_supports_batch_and_interactive(tmp_path, monkeypatch, capsys):
    _, cp1, cp2, _ = _seed_story(tmp_path)

    # Non-interactive refusal
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(SystemExit) as error:
        main(["review", "--project", str(tmp_path)])
    assert error.value.code == 1
    assert "interactive terminal" in capsys.readouterr().err

    # Interactive: approve cp1, skip cp2
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    answers = iter(["a", "s"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    main(["review", "--project", str(tmp_path), "--approver", "Mohamed"])
    assert "**Status** — Approved" in cp1.read_text(encoding="utf-8")
    assert "**Status** — Implemented; awaiting review" in cp2.read_text(encoding="utf-8")

    # Batch mode when no plans remain
    main(["review", "--project", str(tmp_path), "--batch", "--approver", "Mohamed"])
    assert "No pending plan approvals" in capsys.readouterr().out
