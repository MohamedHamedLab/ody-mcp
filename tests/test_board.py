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
                        "proof": "Open Sam",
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
