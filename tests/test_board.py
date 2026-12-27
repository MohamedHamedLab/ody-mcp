import errno
import http.client
import json
import socket
import sqlite3
import subprocess
import time
from pathlib import Path
from threading import Thread
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from ody_mcp import board, cli
from ody_mcp.application.proposal_document import render_proposal_document
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.cli import main
from ody_mcp.domain.knowledge import Requirement, RequirementKind, UserStory
from ody_mcp.domain.proposals import AddRelationship, CreateRecord
from ody_mcp.domain.relationships import RecordReference, Relationship, RelationshipKind
from ody_mcp.store import ProjectStore, ReadOnlyStoreError


@pytest.fixture
def running_board(project_store):
    project = Path(project_store.get_summary().repository_root).resolve()
    store = ProjectStore(project_store.database_path, read_only=True)
    server = board.create_server(project, store, 0)
    worker = Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        name="test-ody-board",
        daemon=True,
    )
    worker.start()
    try:
        yield server, project, store
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
        assert not worker.is_alive()


def get(server, path, host=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(
            "GET",
            path,
            headers={"Host": host if host is not None else f"127.0.0.1:{server.server_port}"},
        )
        response = connection.getresponse()
        headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, headers, response.read().decode("utf-8", "replace")
    finally:
        connection.close()


def test_board_discovers_opencode_state_from_a_nested_directory(project_store, monkeypatch, capsys):
    project = Path(project_store.get_summary().repository_root)
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    docs = project / "docs"
    docs.mkdir()
    (project / ".opencode").mkdir()
    command = json.dumps(["ody-mcp", "serve", "--state", str(project_store.database_path)])
    (project / ".opencode/opencode.jsonc").write_text(
        '{ "$schema": "https://example.org/config.json", /* local config */\n'
        '  "mcp": { "servers": { "ody": { // selected project\n'
        f'  "command": {command}, }}, }}, }}, }}',
        encoding="utf-8",
    )
    monkeypatch.chdir(docs)
    server = MagicMock()
    server.server_port = 8344
    listen = MagicMock(return_value=server)
    launch = MagicMock()
    monkeypatch.setattr(board, "ThreadingHTTPServer", listen)
    monkeypatch.setattr(board.webbrowser, "open", launch)

    main(["board"])

    assert listen.call_args.args[0] == ("127.0.0.1", 8344)
    server.serve_forever.assert_called_once()
    launch.assert_called_once_with("http://127.0.0.1:8344/?live=1", new=2)
    assert "http://127.0.0.1:8344/" in capsys.readouterr().out


def test_board_rejects_a_database_registered_to_another_checkout(
    project_store, tmp_path, monkeypatch, capsys
):
    listen = MagicMock()
    monkeypatch.setattr(board, "ThreadingHTTPServer", listen)
    with pytest.raises(SystemExit) as error:
        main(["board", "--project", str(tmp_path), "--state", str(project_store.database_path)])

    assert error.value.code == 1
    assert "Database belongs to a different project" in capsys.readouterr().err
    listen.assert_not_called()


def test_board_uses_saved_draft_stories_and_relationships(project_store):
    project = Path(project_store.get_summary().repository_root)
    milestone = project / "docs/milestones"
    milestone.mkdir(parents=True)
    (milestone / "README.md").write_text(
        "| 01 | [Old milestone archive](01-old/MILESTONE.md) | Done |\n",
        encoding="utf-8",
    )
    story = UserStory(
        id=uuid4(),
        revision=1,
        title="Save an answer <v1>",
        actor="Owner",
        need="Save an answer",
        benefit="Return later",
    )
    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Persist answers",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="An owner can resume.",
    )
    result = draft_proposal(
        project_store,
        title="Intake proposal",
        summary="Store an answer.",
        rationale="Resume the first section.",
        expected_graph_revision=0,
        operations=(
            CreateRecord(record=story),
            CreateRecord(record=requirement),
            AddRelationship(
                relationship=Relationship(
                    id=uuid4(),
                    source=RecordReference(id=story.id, kind=story.kind),
                    target=RecordReference(id=requirement.id, kind=requirement.kind),
                    kind=RelationshipKind.SATISFIES,
                )
            ),
        ),
    )
    reader = ProjectStore(project_store.database_path, read_only=True)
    page = board.render(project, reader, {"live": "1"}, _legacy=True)
    assert "Old milestone archive" not in page
    assert "Discussion" in page and "Intake proposal" in page
    assert "Save an answer &lt;v1&gt;" in page
    assert "Approval pending" in page

    approvals = board.render(project, reader, {"view": "approvals"}, _legacy=True)
    for heading in ("Questions to review", "User stories", "Business rules and requirements"):
        assert heading in approvals
    assert "An owner can resume." in approvals
    assert "<details><summary>Proposal summary and rationale</summary>" in approvals
    assert "Approved stories 0" in page
    assert 'http-equiv="refresh" content="20"' in page

    graph = board.render(project, reader, {"view": "graph"}, _legacy=True)
    assert "Draft story graph" in graph
    assert "No approved stories" in graph
    assert "Satisfies" in graph and "Persist answers" in graph

    brief_folder = project / ".ody/proposals"
    brief_folder.mkdir(parents=True)
    identifier = result.proposal_id
    document = render_proposal_document(project_store, identifier, 1)
    brief = brief_folder / f"proposal-{str(identifier)[:12]}-r1.md"
    brief.write_text(document, encoding="utf-8")
    assert "Open proposal Markdown" in board.render(
        project, reader, {"view": "pipeline"}, _legacy=True
    )
    params = {"kind": "proposal", "id": str(identifier), "revision": "1"}
    assert board.read_brief(project, reader, params) == document


def test_serve_runs_the_board_on_the_same_project_until_mcp_exits(
    project_store, monkeypatch, capsys
):
    project = project_store.get_summary().repository_root
    listener = MagicMock(server_port=8899)
    listen = MagicMock(return_value=listener)
    read_only_store = MagicMock(wraps=ProjectStore)
    mcp = MagicMock()
    launch = MagicMock()
    monkeypatch.setattr(board, "ThreadingHTTPServer", listen)
    monkeypatch.setattr(board, "ProjectStore", read_only_store)
    monkeypatch.setattr(board.webbrowser, "open", launch)
    monkeypatch.setattr(cli, "build_server", lambda *args, **kwargs: mcp)

    main(
        [
            "serve",
            "--project",
            project,
            "--state",
            str(project_store.database_path),
            "--board",
            "--board-port",
            "8899",
        ]
    )

    read_only_store.assert_called_once_with(project_store.database_path, read_only=True)
    assert listen.call_args.args[0] == ("127.0.0.1", 8899)
    mcp.run.assert_called_once_with(transport="stdio")
    listener.serve_forever.assert_called_once()
    listener.shutdown.assert_called_once()
    listener.__exit__.assert_called_once()
    launch.assert_not_called()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "http://127.0.0.1:8899/" in captured.err


def test_serve_keeps_mcp_available_if_board_port_is_busy(project_store, monkeypatch, capsys):
    project = project_store.get_summary().repository_root
    listen = MagicMock(side_effect=OSError(errno.EADDRINUSE, "Address already in use"))
    mcp = MagicMock()
    monkeypatch.setattr(board, "ThreadingHTTPServer", listen)
    monkeypatch.setattr(cli, "build_server", lambda *args, **kwargs: mcp)

    main(["serve", "--project", project, "--state", str(project_store.database_path), "--board"])

    mcp.run.assert_called_once_with(transport="stdio")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Cannot listen on port 8344" in captured.err


def test_board_serves_the_pipeline_with_security_headers(running_board):
    server, _, _ = running_board
    status, headers, body = get(server, "/")

    assert status == 200
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert "Pipeline" in body
    assert "Checkpoint board" in body
    assert "Proposals &amp; approvals" not in body
    assert "Story graph" in body
    assert "default-src 'none'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store"


def test_board_refuses_a_foreign_host_header(running_board):
    server, _, _ = running_board
    status, _, body = get(server, "/", host="evil.example")

    assert status == 403
    assert "ODy Engineering Board" not in body
    assert "Story graph" not in body


def test_board_returns_404_for_an_unknown_path(running_board):
    server, _, _ = running_board
    status, _, body = get(server, "/anything-else")

    assert status == 404
    assert "ODy Engineering Board" not in body
    assert "Story graph" not in body


def test_create_server_binds_to_loopback_and_releases_the_port(project_store):
    project = Path(project_store.get_summary().repository_root).resolve()
    store = ProjectStore(project_store.database_path, read_only=True)
    server = board.create_server(project, store, 0)
    port = server.server_port
    worker = Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        name="test-ody-board",
        daemon=True,
    )
    worker.start()
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
        assert not worker.is_alive()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))


def table_counts(database: Path) -> dict[str, int]:
    connection = sqlite3.connect(database)
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        return {
            table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }
    finally:
        connection.close()


def test_board_serving_leaves_every_table_unchanged(running_board, project_store):
    server, _, store = running_board
    database = project_store.database_path
    before = table_counts(database)

    for path in ("/", "/?view=approvals", "/?view=graph"):
        status, _, _ = get(server, path)
        assert status == 200

    assert table_counts(database) == before
    assert store.read_only is True
    with pytest.raises(ReadOnlyStoreError):
        with store.connect() as connection:
            connection.execute("CREATE TABLE board_write_probe (x)")


def test_board_returns_503_when_the_database_disappears(running_board, project_store):
    server, _, _ = running_board
    project_store.database_path.unlink()

    status, _, body = get(server, "/")

    assert status == 503
    assert "Traceback" not in body


def test_board_feature_map_resolves_saved_and_unplanned_steps(running_board, project_store):
    project = Path(project_store.get_summary().repository_root)
    folder = project / "delivery" / "demo" / "story"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text(
        "# Review intake\n\n**Status** — Draft\n\n"
        "## Checkpoints in order\n\n### Checkpoint 02 — Show gaps\n"
    )
    checkpoint = folder / "01-read.md"
    checkpoint.write_text("# Read draft\n\n**Status** — Accepted by owner\n")
    (folder / "03-follow-up.md").write_text(
        "# Show gaps\n\n**Status** — Draft\n"
        "**Builds on** — [Read the saved draft](01-read.md)\n"
    )
    (folder.parent / "FEATURE-MAP.json").write_text(
        json.dumps(
            {
                "title": "Business intake",
                "outcome": "Review a draft",
                "steps": [
                    {
                        "id": "review",
                        "action": "Open review",
                        "expected": "See draft",
                        "proof": "Open Sam. " * 65,
                        "engineering": {"database": "Reuse the draft table"},
                        "later": "Capture one answer",
                        "work": [
                            {
                                "kind": "markdown",
                                "story": "delivery/demo/story/STORY.md",
                                "checkpoint": 1,
                            },
                            {
                                "kind": "markdown",
                                "story": "delivery/demo/story/STORY.md",
                                "checkpoint": 2,
                            },
                        ],
                    },
                    {
                        "id": "publish",
                        "action": "Publish",
                        "expected": "New version",
                        "proof": "Try publish",
                    },
                ],
            }
        )
    )
    server, _, _ = running_board
    status, _, html = get(server, "/?view=graph&map=feature&milestone=demo")
    assert status == 200
    for expected in (
        "Business intake",
        "What you should see",
        "How to try it",
        "Engineering details",
        "href='#journey-demo-review'",
        "Reuse the draft table",
        "Capture one answer",
        "Accepted by owner",
        "Show gaps",
        "Outline",
        "No story or checkpoint linked yet.",
    ):
        assert expected in html
    assert "view=checkpoint" in html
    _, _, graph = get(server, "/?view=graph&milestone=demo")
    assert "Read the saved draft</a>" in graph
    checkpoint.write_text("# Read draft\n\n**Status** — Awaiting review\n")
    _, _, updated = get(server, "/?view=graph&map=feature")
    assert "Awaiting review" in updated
    assert "Accepted by owner" not in updated


def test_checkpoint_preview_link_requires_fresh_ready_state(tmp_path):
    checkpoint = "delivery/demo/story/01-read.md"
    folder = tmp_path / ".ody" / "preview"
    folder.mkdir(parents=True)
    state = {
        "checkpoint": checkpoint,
        "commit": "a" * 40,
        "status": "Ready",
        "checked_at": time.time(),
    }
    path = folder / "status.json"
    path.write_text(json.dumps(state))
    assert "Open preview" in board.checkpoint_preview_panel(tmp_path, checkpoint)
    assert board.checkpoint_preview_panel(tmp_path, "delivery/other.md") == ""
    path.write_text(json.dumps(state | {"checked_at": 0}))
    stale = board.checkpoint_preview_panel(tmp_path, checkpoint)
    assert "Stopped" in stale
    assert "Open preview" not in stale


def test_checkpoint_pr_panel_keeps_github_lifecycle_distinct(monkeypatch):
    from ody_mcp.integrations.github_status import PullRequestStatus

    url = "https://github.com/example/sample/pull/32"
    monkeypatch.setattr(
        board, "read_pull_request", lambda _: PullRequestStatus("Open", "CI passed", "main")
    )
    assert "PR #32</a> · Open · CI passed" in board.checkpoint_pull_request(url)
    monkeypatch.setattr(
        board, "read_pull_request", lambda _: PullRequestStatus("Merged", "CI passed", "main")
    )
    assert "Merged into main · CI passed" in board.checkpoint_pull_request(url)
    assert not board.checkpoint_pull_request("javascript:alert(1)")


def test_read_only_board_rejects_post_action_with_405(running_board):
    server, _, _ = running_board
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(
            "POST",
            "/action",
            body="action=approve&checkpoint=delivery/a/b/01.md",
            headers={
                "Host": f"127.0.0.1:{server.server_port}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        response = connection.getresponse()
        assert response.status == 405
    finally:
        connection.close()


def test_action_enabled_board_enforces_session_token_csrf_and_updates_markdown(project_store):
    project = Path(project_store.get_summary().repository_root).resolve()
    folder = project / "delivery" / "demo" / "story"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Story\n\n**Status** — Draft\n", encoding="utf-8")
    checkpoint = folder / "01-plan.md"
    checkpoint.write_text("# Plan\n\n**Status** — Draft\n", encoding="utf-8")
    cp_rel = "delivery/demo/story/01-plan.md"

    store = ProjectStore(project_store.database_path, read_only=True)
    token = "test-session-token-123"
    server = board.create_server(project, store, 0, action_token=token)
    worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    worker.start()
    authority = f"127.0.0.1:{server.server_port}"
    try:
        # Unauthenticated GET shows no action button.
        status, _, anon_body = get(server, f"/?view=checkpoint&checkpoint={cp_rel}")
        assert status == 200
        assert "action='/action'" not in anon_body

        # Tokenized GET sets HttpOnly; SameSite=Strict cookie and renders Approve form.
        status, headers, auth_body = get(
            server, f"/?view=checkpoint&checkpoint={cp_rel}&token={token}"
        )
        assert status == 200
        assert f"ody_session={token}" in headers["set-cookie"]
        assert "HttpOnly" in headers["set-cookie"]
        assert "SameSite=Strict" in headers["set-cookie"]
        assert "Approve plan" in auth_body

        def post_action(body: str, *, cookie: str = "", origin: str | None = None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            req_headers = {
                "Host": authority,
                "Content-Type": "application/x-www-form-urlencoded",
            }
            if cookie:
                req_headers["Cookie"] = cookie
            if origin is not None:
                req_headers["Origin"] = origin
            try:
                conn.request("POST", "/action", body=body, headers=req_headers)
                resp = conn.getresponse()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                return resp.status, resp_headers, resp.read().decode("utf-8", "replace")
            finally:
                conn.close()

        from urllib.parse import urlencode

        bad_csrf = urlencode({"csrf_token": "wrong", "checkpoint": cp_rel, "action": "approve"})
        code, _, _ = post_action(bad_csrf, cookie=f"ody_session={token}")
        assert code == 403

        good_body = urlencode(
            {"csrf_token": token, "checkpoint": cp_rel, "action": "approve", "actor": "Owner"}
        )
        code, _, _ = post_action(good_body, cookie="")
        assert code == 403

        code, _, _ = post_action(
            good_body, cookie=f"ody_session={token}", origin="https://evil.example"
        )
        assert code == 403

        code, resp_headers, _ = post_action(
            good_body, cookie=f"ody_session={token}", origin=f"http://{authority}"
        )
        assert code == 303
        assert "notice=" in resp_headers["location"]
        assert "**Status** — Approved" in checkpoint.read_text(encoding="utf-8")
        # Board action also synced the SQLite Knowledge Graph automatically.
        assert project_store.get_summary().graph_revision >= 1
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_board_styles_action_controls_and_renders_built_how_summaries(running_board, project_store):
    for css_selector in (".owner-actions", ".owner-action", ".notice", ".checkpoint-summary"):
        assert css_selector in board.STYLE

    project = Path(project_store.get_summary().repository_root).resolve()
    folder = project / "delivery" / "demo" / "flow"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Flow\n\n**Status** — Active\n", encoding="utf-8")
    cp = folder / "01-step.md"
    sha = "b" * 40
    cp.write_text(
        "# Build step\n\n**Status** — Accepted by the owner\n\n"
        "## Result\n\n"
        "- **Built** — Live graph sync\n"
        "- **How** — Upserts in knowledge_sync.py\n"
        f"- **Verified commit** — `{sha}`\n",
        encoding="utf-8",
    )
    (folder.parent / "FEATURE-MAP.json").write_text(
        json.dumps(
            {
                "title": "Demo journey",
                "outcome": "Stay synced",
                "steps": [
                    {
                        "id": "sync",
                        "action": "Sync",
                        "expected": "Updated graph",
                        "proof": "Check board",
                        "work": [
                            {
                                "kind": "markdown",
                                "story": "delivery/demo/flow/STORY.md",
                                "checkpoint": 1,
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    server, _, _ = running_board
    for path in (
        "/?view=pipeline",
        "/?view=checkpoint&checkpoint=delivery/demo/flow/01-step.md",
        "/?view=graph&map=feature&milestone=demo",
    ):
        status, _, html = get(server, path)
        assert status == 200
        assert "Live graph sync" in html
        assert "Upserts in knowledge_sync.py" in html
        assert sha[:8] in html


def test_board_feature_tab_svg_graphs_and_no_duplicate_headings(running_board, project_store):
    from ody_mcp.application.knowledge_sync import sync_markdown_to_knowledge_graph

    project = Path(project_store.get_summary().repository_root).resolve()
    folder = project / "delivery" / "demo" / "journey"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Journey story\n\n**Status** — Active\n", encoding="utf-8")
    (folder / "01-base.md").write_text(
        "# Base <step>\n\n**Status** — Accepted by the owner\n**Builds on** — Independent\n",
        encoding="utf-8",
    )
    (folder / "02-next.md").write_text(
        "# Next step\n\n**Status** — In progress\n**Builds on** — [Base](01-base.md)\n",
        encoding="utf-8",
    )
    (folder.parent / "FEATURE-MAP.json").write_text(
        json.dumps(
            {
                "title": "Demo journey",
                "outcome": "Visual clarity",
                "steps": [
                    {
                        "id": "base",
                        "action": "Set up base",
                        "expected": "Ready",
                        "proof": "Check it",
                        "work": [
                            {
                                "kind": "markdown",
                                "story": "delivery/demo/journey/STORY.md",
                                "checkpoint": 1,
                            }
                        ],
                    },
                    {
                        "id": "next",
                        "action": "Run next",
                        "expected": "Working",
                        "proof": "Try it",
                        "work": [
                            {
                                "kind": "markdown",
                                "story": "delivery/demo/journey/STORY.md",
                                "checkpoint": 2,
                            }
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    writable = ProjectStore(project_store.database_path)
    sync_markdown_to_knowledge_graph(writable, project)

    server, _, _ = running_board
    status, headers, feature_html = get(server, "/?view=feature&milestone=demo")
    assert status == 200
    assert "default-src 'none'" in headers["content-security-policy"]
    assert "<script" not in feature_html.lower()
    assert "1 of 2 steps done" in feature_html
    assert "ody-progress" in feature_html
    assert "journey-number accepted" in feature_html
    assert "journey-number active" in feature_html

    status, _, graph_html = get(server, "/?view=graph&milestone=demo")
    assert status == 200
    assert "<script" not in graph_html.lower()
    assert graph_html.count("<h2>Story graph</h2>") == 1
    assert '<svg class="svg-graph"' in graph_html
    assert "Base &lt;step&gt;" in graph_html
    assert "view=checkpoint&amp;checkpoint=delivery%2Fdemo%2Fjourney%2F01-base.md" in graph_html
    assert "Knowledge graph (SQLite · rev" in graph_html


def test_board_handles_real_world_verbose_statuses_and_dep_chips(tmp_path):
    assert board.delivery_phase(
        "Owner result accepted by the owner on 2026-12-19 at `070e557`."
    ) == ("accepted", "Accepted")
    assert board.delivery_phase(
        "Story signed off by the owner on 2026-12-16 after walkthrough."
    ) == ("accepted", "Accepted")
    assert board.delivery_phase(
        "Checkpoint 01 accepted by the owner on 2026-12-15 at `fa7af07`."
    ) == ("accepted", "Accepted")
    assert board.delivery_phase(
        "Built and independently verified at `070e557`."
    ) == ("review", "Awaiting review")

    folder = tmp_path / "delivery" / "frontend" / "proto"
    folder.mkdir(parents=True)
    long_status = (
        "Checkpoint 01 accepted by the owner on 2026-12-15 at `fa7af07` and merged via "
        "[PR #48](https://github.com/example/repo/pull/48). "
        "Click [bad](javascript:alert(1)) — extra audit notes. " * 2
    )
    (folder / "STORY.md").write_text(
        f"# Retire prototypes\n\n**Status** — {long_status}\n", encoding="utf-8"
    )
    (folder / "01-move.md").write_text(
        "# Move directory\n\n**Status** — Accepted by the owner\n"
        "**Builds on** — Independent.\n",
        encoding="utf-8",
    )
    (folder / "02-delete.md").write_text(
        "# Delete prototypes\n\n**Status** — Accepted by the owner\n"
        "**Builds on** — [Checkpoint 01](01-move.md) supplies the moved directory.\n",
        encoding="utf-8",
    )

    graph_html = board.markdown_delivery_view(tmp_path, graph=True)
    assert "<details class='status-notes'><summary>Status notes</summary>" in graph_html
    assert "<code>fa7af07</code>" in graph_html
    assert 'href="https://github.com/example/repo/pull/48"' in graph_html
    assert 'href="javascript:' not in graph_html
    assert "Independent." not in graph_html
    assert "class='dep-chip'" in graph_html
    assert "Checkpoint 01</a>" in graph_html


def test_board_compact_tabs_toggle_and_copyable_build_box(running_board, project_store):
    project = Path(project_store.get_summary().repository_root).resolve()
    folder = project / "delivery" / "demo" / "ux"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# UX Story\n\n**Status** — Planned\n", encoding="utf-8")
    (folder / "01-step.md").write_text(
        "# Build UX\n\n**Status** — Planned\n**Builds on** — Independent\n", encoding="utf-8"
    )
    server, _, _ = running_board

    status, headers, compact_html = get(server, "/?view=pipeline")
    assert status == 200
    assert "default-src 'none'" in headers["content-security-policy"]
    assert "<script" not in compact_html.lower()
    assert "Show all tabs" in compact_html
    assert ">Delivery files<" not in compact_html
    assert ">Stories<" not in compact_html
    assert "/ody/build delivery/demo/ux/01-step.md" in compact_html
    assert "class='cmd-select'" in compact_html

    status, _, expanded_html = get(server, "/?view=pipeline&all_tabs=1")
    assert status == 200
    assert "Compact tabs" in expanded_html
    assert ">Delivery files<" in expanded_html
    assert ">Stories<" in expanded_html


def test_board_shows_live_runner_status_and_ignores_stale_or_symlink(running_board, project_store):
    project = Path(project_store.get_summary().repository_root).resolve()
    folder = project / "delivery" / "demo" / "live"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Live Story\n\n**Status** — Active\n", encoding="utf-8")
    (folder / "01-run.md").write_text(
        "# Run checks\n\n**Status** — In progress\n", encoding="utf-8"
    )
    status_file = project / ".ody" / "runner" / "status.json"
    status_file.parent.mkdir(parents=True)
    status_file.write_text(
        json.dumps(
            {
                "status": "running",
                "checkpoint_path": "delivery/demo/live/01-run.md",
                "current_check": "pytest",
                "completed_checks": 0,
                "total_checks": 2,
                "updated_at": time.time(),
            }
        ),
        encoding="utf-8",
    )
    server, _, _ = running_board
    _, _, html = get(server, "/?view=pipeline")
    assert "Running checks… (1/2: pytest)" in html

    _, _, cp_html = get(server, "/?view=checkpoint&checkpoint=delivery/demo/live/01-run.md")
    assert "Running checks… (1/2: pytest)" in cp_html

    # Stale runner status is ignored.
    status_file.write_text(
        json.dumps(
            {
                "status": "running",
                "checkpoint_path": "delivery/demo/live/01-run.md",
                "current_check": "stale-check",
                "completed_checks": 0,
                "total_checks": 1,
                "updated_at": time.time() - 7200,
            }
        ),
        encoding="utf-8",
    )
    _, _, stale_html = get(server, "/?view=pipeline")
    assert "stale-check" not in stale_html


def test_board_foldable_milestones_svg_zoom_and_node_subtitles(running_board, project_store):
    project = Path(project_store.get_summary().repository_root).resolve()
    folder = project / "delivery" / "demo" / "zoom"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Zoom Story\n\n**Status** — Active\n", encoding="utf-8")
    (folder / "01-sub.md").write_text(
        "# Node test\n\n**Status** — Accepted by the owner\n\n"
        "## Result\n\n"
        "- **Built** — Visible SVG subtitle\n",
        encoding="utf-8",
    )
    server, _, _ = running_board
    _, _, normal_html = get(server, "/?view=graph")
    _, _, compact_html = get(server, "/?view=graph&zoom=compact")
    _, _, wide_html = get(server, "/?view=graph&zoom=wide")

    assert "<details class='delivery-milestone' open>" in normal_html
    assert "Built: Visible SVG subtitle" in normal_html
    assert "Compact 75%" in normal_html
    assert "Wide 125%" in normal_html

    import re

    w_normal = int(re.search(r'<svg class="svg-graph"[^>]*width="(\d+)"', normal_html).group(1))
    w_compact = int(re.search(r'<svg class="svg-graph"[^>]*width="(\d+)"', compact_html).group(1))
    w_wide = int(re.search(r'<svg class="svg-graph"[^>]*width="(\d+)"', wide_html).group(1))
    assert w_compact < w_normal < w_wide


def test_board_action_surfaces_knowledge_graph_sync_error(project_store, monkeypatch):
    from urllib.parse import unquote_plus, urlencode

    from ody_mcp import board_actions

    project = Path(project_store.get_summary().repository_root).resolve()
    folder = project / "delivery" / "demo" / "syncerr"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Sync Story\n\n**Status** — Draft\n", encoding="utf-8")
    (folder / "01-plan.md").write_text("# Plan\n\n**Status** — Draft\n", encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise RuntimeError("sqlite busy")

    monkeypatch.setattr(board_actions, "sync_markdown_to_knowledge_graph", boom)
    token = "tok-123"
    body = urlencode(
        {
            "csrf_token": token,
            "checkpoint": "delivery/demo/syncerr/01-plan.md",
            "action": "approve",
            "actor": "Owner",
        }
    ).encode("utf-8")
    code, _, headers = board_actions.handle_action_post(
        project,
        action_token=token,
        host="127.0.0.1:8344",
        origin="http://127.0.0.1:8344",
        authority="127.0.0.1:8344",
        cookie_header=f"ody_session={token}",
        raw_body=body,
        state_path=project_store.database_path,
    )
    assert code == 303
    assert "Warning: Knowledge Graph sync failed" in unquote_plus(headers["Location"])
