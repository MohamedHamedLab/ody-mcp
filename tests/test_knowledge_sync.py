"""Tests for automatic Markdown-to-SQLite Knowledge Graph sync and `ody-mcp sync`."""

# ruff: noqa: F401, F811 - imported fixtures are pytest parameters.

import json
import sys

import pytest
from test_implementation_checkpoints import project_store, repository
from test_scope_check import _commit

from ody_mcp.application.check_runner import run_checkpoint_verification
from ody_mcp.application.knowledge_sync import (
    _checkpoint_id,
    _story_id,
    sync_markdown_to_knowledge_graph,
)
from ody_mcp.cli import main
from ody_mcp.domain.relationships import RelationshipKind
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.relationship_store import RelationshipStore


def _seed_delivery(root):
    folder = root / "delivery" / "demo" / "auth-flow"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text(
        "# Auth flow\n\n**Status** — Active\n\n## What the user gets\n\nUsers can sign in.\n",
        encoding="utf-8",
    )
    cp1 = folder / "01-token.md"
    cp1.write_text(
        "# Mint token\n\n**Status** — Accepted by the owner\n**Builds on** — Independent\n\n"
        "## Result\n\n"
        "- **Built** — Issues short-lived session token\n"
        "- **How** — HMAC signer in board_actions.py\n"
        f"- **Verified commit** — `{'a' * 40}`\n",
        encoding="utf-8",
    )
    cp2 = folder / "02-guard.md"
    cp2.write_text(
        "# Guard routes\n\n**Status** — In progress\n**Builds on** — [Mint token](01-token.md)\n",
        encoding="utf-8",
    )
    return folder, cp1, cp2


def test_sync_creates_records_relationships_and_is_idempotent(project_store, repository):
    _, cp1, _ = _seed_delivery(repository)

    first = sync_markdown_to_knowledge_graph(project_store, repository)
    assert first.changed is True
    assert first.stories_synced == 1
    assert first.checkpoints_synced == 2
    assert first.relationships_added == 3  # 2 BELONGS_TO + 1 DEPENDS_ON
    assert first.graph_revision == 1

    # Verify stored records and relationships.
    ks = KnowledgeStore(project_store)
    story = ks.get_record(_story_id("delivery/demo/auth-flow/STORY.md"))
    assert story.title == "Auth flow"
    cp1_rec = ks.get_record(_checkpoint_id("delivery/demo/auth-flow/01-token.md"))
    assert "Issues short-lived session token" in cp1_rec.statement
    assert "How: HMAC signer in board_actions.py" in cp1_rec.statement

    rs = RelationshipStore(project_store)
    cp2_rels = rs.list_relationships(_checkpoint_id("delivery/demo/auth-flow/02-guard.md"))
    rel_kinds = {rel.kind for rel in cp2_rels}
    assert rel_kinds == {RelationshipKind.BELONGS_TO, RelationshipKind.DEPENDS_ON}

    # Re-syncing unchanged Markdown does NOT bump graph_revision.
    second = sync_markdown_to_knowledge_graph(project_store, repository)
    assert second.changed is False
    assert second.graph_revision == 1
    assert second.relationships_added == 0

    # Updating Built/How bumps only that checkpoint's revision and advances graph_revision.
    cp1.write_text(
        "# Mint token\n\n**Status** — Accepted by the owner\n**Builds on** — Independent\n\n"
        "## Result\n\n"
        "- **Built** — Issues HttpOnly session token\n"
        "- **How** — HMAC signer in board_actions.py\n"
        f"- **Verified commit** — `{'a' * 40}`\n",
        encoding="utf-8",
    )
    third = sync_markdown_to_knowledge_graph(project_store, repository)
    assert third.changed is True
    assert third.graph_revision == 2
    updated_cp1 = ks.get_record(_checkpoint_id("delivery/demo/auth-flow/01-token.md"))
    assert updated_cp1.revision == 2
    assert "HttpOnly session token" in updated_cp1.statement


def test_verify_checkpoint_writes_summaries_and_auto_syncs_graph(project_store, repository):
    _, cp1, _ = _seed_delivery(repository)
    (repository / ".ody.toml").write_text(
        f'[checks]\ncommands = [{{ name = "ok", command = [{json.dumps(sys.executable)}, '
        '"-c", "print(1)"] }]\n',
        encoding="utf-8",
    )
    sha = _commit(repository, "seed delivery and config")

    result = run_checkpoint_verification(
        project_store,
        commit=sha,
        checkpoint_path="delivery/demo/auth-flow/01-token.md",
        built_summary="Added live sync command",
        how_summary="Upserts delivery MD in knowledge_sync.py",
    )
    assert result.passed is True
    assert result.graph_synced is True

    text = cp1.read_text(encoding="utf-8")
    assert "**Built** — Added live sync command" in text
    assert "**How** — Upserts delivery MD in knowledge_sync.py" in text

    ks = KnowledgeStore(project_store)
    synced = ks.get_record(_checkpoint_id("delivery/demo/auth-flow/01-token.md"))
    assert "Added live sync command" in synced.statement
    assert "knowledge_sync.py" in synced.statement


def test_sync_cli_command(project_store, repository, capsys):
    _seed_delivery(repository)
    main(["sync", "--state", str(project_store.database_path), "--project", str(repository)])
    payload = json.loads(capsys.readouterr().out)
    assert payload["changed"] is True
    assert payload["stories_synced"] == 1
    assert payload["checkpoints_synced"] == 2
    assert payload["relationships_added"] == 3


def test_sync_rejects_read_only_store(project_store, repository):
    from ody_mcp.store import ProjectStore

    ro = ProjectStore(project_store.database_path, read_only=True)
    with pytest.raises(ValueError, match="read-only"):
        sync_markdown_to_knowledge_graph(ro, repository)
