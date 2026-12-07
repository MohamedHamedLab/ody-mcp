"""Local browser views of engineering work recorded in Ody."""

import json
import logging
import re
import sys
import webbrowser
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID

from .application.checkpoint_brief import render_checkpoint_brief_for
from .application.implementation_acceptance import get_implementation_acceptance
from .application.implementation_candidates import get_implementation_candidate
from .application.implementation_checkpoints import list_implementation_checkpoints
from .application.implementation_reviews import list_review_findings
from .application.proposal_document import ProposalBriefError, verify_proposal_brief_matches
from .application.proposal_queries import (
    ProposalDetail,
    ProposalListPage,
    get_proposal_detail,
    list_proposal_page,
)
from .application.queries import EngineeringQueries, RecordPage
from .application.story_graph import get_story_graph
from .domain.knowledge import RecordKind, UserStory
from .domain.proposals import AddRelationship, CreateRecord, ReviseRecord
from .implementation_store import list_implementation_contracts
from .integrations.git import GitNotARepositoryError, resolve_repository_root
from .models import ProjectSummary
from .proposal_store import ProposalStoreError
from .store import ProjectMismatchError, ProjectStore

logger = logging.getLogger(__name__)
TABS = {"pipeline": "Pipeline", "approvals": "Proposals & approvals", "graph": "Story graph"}
PAGE_SIZE = 50
DEFAULT_BOARD_PORT = 8344


class BoardError(Exception):
    """The board could not start with the supplied options."""


def h(value: object) -> str:
    return escape(str(value))


def label(value: str) -> str:
    return str(value).replace("_", " ").capitalize()


def url(**query: object) -> str:
    return "/?" + h(urlencode({key: value for key, value in query.items() if value}))


def items(content: list[str], empty: str) -> str:
    return (
        "<ul>" + "".join(f"<li>{item}</li>" for item in content) + "</ul>"
        if content
        else f"<p>{h(empty)}</p>"
    )


def _configured_state(project: Path) -> Path:
    # Keep strings intact when removing JSONC comments and trailing commas.
    string = r'"(?:[^"\\]|\\.)*"'
    paths = set()
    for directory in (project, project / ".opencode"):
        for config in (directory / "opencode.json", directory / "opencode.jsonc"):
            if not config.is_file():
                continue
            try:
                content = re.sub(
                    rf"({string})|//[^\r\n]*|/\*.*?\*/",
                    lambda token: token[1] or "",
                    config.read_text(encoding="utf-8"),
                    flags=re.S,
                )
                content = re.sub(
                    rf"({string})|,(?=\s*[}}\]])", lambda token: token[1] or "", content
                )
                command = json.loads(content)["mcp"]["servers"]["ody"]["command"]
            except KeyError:
                continue
            except (OSError, ValueError, TypeError) as error:
                raise BoardError(f"Cannot read {config.name}. Pass --state explicitly.") from error
            if not isinstance(command, list) or not all(isinstance(arg, str) for arg in command):
                raise BoardError(f"Expected a local Ody command in {config.name}. Pass --state.")

            for flag, value in zip(command, command[1:], strict=False):
                if flag == "--state":
                    paths.add(Path(value).expanduser())
    if len(paths) != 1 or not next(iter(paths)).is_absolute():
        raise BoardError(
            "Could not find one absolute Ody --state path in this project's OpenCode config. "
            "Pass --state /path/to/engineering.sqlite3."
        )
    return paths.pop()


def proposal_details(store: ProjectStore, page: ProposalListPage) -> list[ProposalDetail]:
    return [get_proposal_detail(store, entry.proposal_id) for entry in page.proposals]


def proposal_brief_path(project: Path, detail: ProposalDetail) -> Path | None:
    """Locate the exact Markdown brief when Ody has generated it."""
    directory = (project / ".ody/proposals").resolve()
    path = (
        directory / f"proposal-{str(detail.proposal_id)[:12]}-r{detail.requested_revision}.md"
    ).resolve()
    if (
        not directory.is_relative_to(project)
        or not path.is_relative_to(directory)
        or not path.is_file()
    ):
        return None

    try:
        verify_proposal_brief_matches(
            path, detail.proposal_id, detail.requested_revision, detail.digest
        )
    except (ProposalBriefError, OSError):
        return None
    return path


def proposed_stories(detail: ProposalDetail) -> list[UserStory]:
    return [
        op.record
        for op in detail.revision.operations
        if isinstance(op, CreateRecord | ReviseRecord) and isinstance(op.record, UserStory)
    ]


def brief_url(kind: str, identifier: UUID, revision: int | None = None) -> str:
    return "/brief" + url(kind=kind, id=identifier, revision=revision)[1:]


def proposal_card(project: Path, detail: ProposalDetail, live: str | None) -> str:
    approval = detail.approval
    decision = (
        f"Approved by {h(approval.approved_by)} on {h(approval.approved_at.date())}"
        if approval
        else "Approval pending"
        if detail.status == "draft"
        else h(label(detail.status))
    )
    brief = '<p class="muted">No proposal brief in the default location for this revision.</p>'
    if proposal_brief_path(project, detail):
        link = brief_url("proposal", detail.proposal_id, detail.requested_revision)
        brief = f'<p><a href="{link}">Open proposal Markdown</a></p>'
    story_links = ""
    if detail.status == "draft":
        links = []
        for story in proposed_stories(detail):
            link = url(view="graph", draft=detail.proposal_id, story=story.id, live=live)
            links.append(f'<a href="{link}">{h(story.title)}</a>')
        if links:
            story_links = "<h4>Stories in this draft</h4>" + items(links, "")
    questions = [
        h(item.question) + (" · Blocking" if item.blocking else "")
        for item in detail.revision.open_questions
    ]
    references = detail.revision.provenance.source_references if detail.revision.provenance else ()
    body = (
        f"<p>{h(detail.revision.summary)}</p><p>{h(detail.revision.rationale)}</p>"
        + items(questions, "No questions recorded on this revision.")
        + ("<h4>References</h4>" + items([h(ref) for ref in references], "") if references else "")
        + f"<p>Proposal ID <code>{detail.proposal_id}</code></p>"
    )
    return (
        f"<article class='card'><details><summary><strong>{h(detail.revision.title)}</strong>"
        f"<small>{h(label(detail.status))} · revision {detail.current_revision} · "
        f"{decision}</small>"
        f"</summary>{body}</details>{story_links}{brief}</article>"
    )


CHECKPOINT_COLUMNS = {
    "proposed": "Checkpoint approval",
    "open": "Open",
    "in_progress": "In progress",
    "blocked": "Blocked",
    "candidate_ready": "Review",
    "completed": "Review",
}


def checkpoint_cards(
    store: ProjectStore, summary: ProjectSummary, details: list[ProposalDetail]
) -> dict[str, list[str]]:
    cards: dict[str, list[str]] = defaultdict(list)
    if not summary.capabilities["implementation_checkpoints"]:
        return cards

    for detail in details:
        if detail.status != "applied":
            continue
        contract_offset = 0
        while contracts := list_implementation_contracts(
            store, detail.proposal_id, PAGE_SIZE, contract_offset
        ):
            contract_offset += len(contracts)
            for contract in contracts:
                for checkpoint in list_implementation_checkpoints(store, contract.id):
                    if checkpoint.status == "withdrawn":
                        continue
                    lane = CHECKPOINT_COLUMNS[checkpoint.status]
                    decision = (
                        f"<p>Checkpoint approved by {h(checkpoint.approved_by)}</p>"
                        if checkpoint.approved_by
                        else ""
                    )
                    if checkpoint.candidate_id:
                        candidate = get_implementation_candidate(store, checkpoint.candidate_id)
                        decision += (
                            f"<p>Candidate commit <code>{h(candidate.candidate_commit)}</code></p>"
                        )
                        if summary.capabilities["implementation_reviews"]:
                            findings = list_review_findings(store, candidate.id)
                            decision += f"<p>Recorded review findings · {len(findings)}</p>"
                        if summary.capabilities["implementation_acceptance"]:
                            accepted = get_implementation_acceptance(store, candidate.id)
                            if accepted and accepted.checkpoint_id == checkpoint.id:
                                lane = "Accepted"
                                decision += (
                                    f"<p>Accepted by {h(accepted.accepted_by)} "
                                    f"on {h(accepted.accepted_at.date())}</p>"
                                )
                            else:
                                decision += "<p>Owner acceptance pending</p>"
                    brief = brief_url("checkpoint", checkpoint.id)
                    cards[lane].append(
                        f"<article class='card'><details><summary>"
                        f"<strong>{h(checkpoint.title)}</strong>"
                        f"<small>{h(label(checkpoint.status))} · {h(detail.revision.title)}</small>"
                        f"</summary><p>{h(checkpoint.objective)}</p>{decision}</details>"
                        f'<p><a href="{brief}">Open checkpoint Markdown</a></p></article>'
                    )
    return cards


def pipeline(
    project: Path,
    store: ProjectStore,
    summary: ProjectSummary,
    details: list[ProposalDetail],
    stories: RecordPage,
    live: str | None,
) -> str:
    cards = checkpoint_cards(store, summary, details)
    for detail in details:
        if detail.status == "draft":
            cards["Discussion"].append(proposal_card(project, detail, live))
        elif detail.status == "applied":
            cards["Approved scope"].append(proposal_card(project, detail, live))

    lanes = ["Discussion", "Approved scope"]
    if summary.capabilities["implementation_checkpoints"]:
        lanes += [*dict.fromkeys(CHECKPOINT_COLUMNS.values()), "Accepted"]
    board = []
    for name in lanes:
        entries = cards[name]
        content = "".join(entries) if entries else '<p class="muted">No records</p>'
        board.append(
            f"<div class='lane'><h3>{h(name)} <small>{len(entries)}</small></h3>{content}</div>"
        )
    heading = ""
    if not summary.capabilities["implementation_checkpoints"]:
        heading = (
            f"<p class='muted'>Checkpoint tracking is available after a schema upgrade "
            f"from version {summary.schema_version}.</p>"
        )
    known = [
        f'<a href="{url(view="graph", story=story.id, live=live)}">{h(story.title)}</a>'
        for story in stories.records
    ]
    return (
        "<h2>Pipeline</h2>"
        + heading
        + '<div class="lanes">'
        + "".join(board)
        + "</div>"
        + ("<h3>Approved stories</h3>" + items(known, "") if known else "")
    )


def edge_html(source: str, kind: str, target: str) -> str:
    return (
        f'<div class="edge"><span>{h(source)}</span>'
        f'<span class="relation">{h(label(kind))} →</span><span>{h(target)}</span></div>'
    )


def draft_graph(details: list[ProposalDetail], query: dict[str, str]) -> str:
    drafts = [
        (detail, story)
        for detail in details
        if detail.status == "draft"
        for story in proposed_stories(detail)
    ]
    if not drafts:
        return ""

    selected, story = next(
        (
            (detail, story)
            for detail, story in drafts
            if str(detail.proposal_id) == query.get("draft") and str(story.id) == query.get("story")
        ),
        drafts[0],
    )
    options = []
    for detail, option in drafts:
        link = url(view="graph", draft=detail.proposal_id, story=option.id, live=query.get("live"))
        active = detail.proposal_id == selected.proposal_id and option.id == story.id
        options.append(
            f'<a aria-current="{str(active).lower()}" href="{link}">{h(option.title)}</a>'
        )

    titles = {
        op.record.id: op.record.title
        for op in selected.revision.operations
        if isinstance(op, CreateRecord | ReviseRecord)
    }
    edges = [
        op.relationship for op in selected.revision.operations if isinstance(op, AddRelationship)
    ]
    related = {story.id}
    for edge in edges:
        if edge.source.id == story.id or edge.target.id == story.id:
            related.update((edge.source.id, edge.target.id))
    relationships = [
        edge_html(
            titles.get(edge.source.id, str(edge.source.id)),
            edge.kind,
            titles.get(edge.target.id, str(edge.target.id)),
        )
        for edge in edges
        if edge.source.id in related and edge.target.id in related
    ]
    return (
        "<h3>Draft story graph</h3>"
        f"<p>Proposed relationships · {h(selected.revision.title)} · "
        f"Revision {selected.current_revision}</p>"
        f'<div class="choices">{"".join(options)}</div><h4>{h(story.title)}</h4>'
        f"<p>{h(story.actor)} · {h(story.need)} · {h(story.benefit)}</p>"
        + items(relationships, "No new relationships proposed for this story.")
    )


def story_graph(store: ProjectStore, stories: RecordPage, query: dict[str, str]) -> str:
    if not stories.records:
        return "<p>No approved stories in the engineering graph yet.</p>"

    requested = query.get("story")
    selected = next((record for record in stories.records if str(record.id) == requested), None)
    selected = selected or stories.records[0]
    selection = {"view": "graph", "page": query.get("page"), "live": query.get("live")}
    choices = [
        f'<a aria-current="{str(record.id == selected.id).lower()}" '
        f'href="{url(**selection, story=record.id)}">'
        f"{h(record.title)}</a>"
        for record in stories.records
    ]
    graph = get_story_graph(store, selected.id)
    context = graph.context
    titles = {
        record.id: record.title
        for record in (context.story, *context.requirements, *context.behaviors, *context.decisions)
    }
    relationships = [
        edge_html(titles[edge.source.id], edge.kind, titles[edge.target.id])
        for edge in context.relationships
    ]
    return (
        "<h3>Approved story graph</h3>"
        f'<div class="choices">{"".join(choices)}</div><h4>{h(selected.title)}</h4>'
        f"<p>{h(selected.actor)} · {h(selected.need)} · {h(selected.benefit)}</p>"
        f'<p class="muted">{len(context.requirements)} requirements · '
        f"{len(context.behaviors)} behaviors · {len(context.decisions)} decisions · "
        f"Recorded verification {h(label(graph.status).lower())}</p>"
        + items(relationships, "No recorded relationships for this story.")
    )


def read_brief(project: Path, store: ProjectStore, query: dict[str, str]) -> str:
    """Return the Markdown linked from a proposal or checkpoint card."""
    if Path(store.get_summary().repository_root).resolve() != project:
        raise ProjectMismatchError("Database belongs to a different project.")
    identifier = UUID(query["id"])
    if query.get("kind") == "proposal":
        revision = int(query["revision"])
        detail = get_proposal_detail(store, identifier, revision)
        path = proposal_brief_path(project, detail)
        if path:
            return path.read_text(encoding="utf-8")
    elif query.get("kind") == "checkpoint":
        return render_checkpoint_brief_for(store, identifier)
    raise FileNotFoundError("Brief unavailable.")


def pagination(query: dict[str, str], page: RecordPage | ProposalListPage, offset: int) -> str:
    links = []
    if offset:
        links.append(f'<a href="{url(**(query | {"page": offset // PAGE_SIZE}))}">Previous</a>')
    if offset + PAGE_SIZE < page.total:
        links.append(f'<a href="{url(**(query | {"page": offset // PAGE_SIZE + 2}))}">Next</a>')
    return f'<nav aria-label="Results pages">{"".join(links)}</nav>' if links else ""


STYLE = """
:root{color-scheme:light;--ink:#162835;--muted:#4d6270;--line:#d6e2e8;--accent:#12675f}
*{box-sizing:border-box}
body{margin:0;background:#f2f6f8;color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:1040px;margin:auto;padding:clamp(16px,5vw,52px)}
header{border-radius:20px;background:#132b3b;color:white;padding:clamp(20px,4vw,38px)}
h1,h2,h3,p{margin:0 0 .6em}h1{font-size:clamp(1.7rem,5vw,2.8rem);line-height:1.12}
header p{color:#d7e7ec;margin:.6rem 0 1rem}header a{color:#beeee5}
section{
    background:#fff;padding:clamp(16px,4vw,28px);border:1px solid var(--line);
    border-radius:16px;margin:16px 0;
}
nav,.choices,form,.actions{display:flex;flex-wrap:wrap;gap:.65rem;align-items:center}
nav{margin-top:1rem}a{color:var(--accent);text-underline-offset:.22em}
nav a,.choices a{
    border:1px solid var(--line);border-radius:9px;padding:.4rem .75rem;
    background:#fff;text-decoration:none;
}
a[aria-current=page],a[aria-current=true]{background:#d5f0e9;border-color:#63a99e;color:#12483f;font-weight:650}
form{margin-bottom:1rem}label{font-weight:650}
select,button{
    border:1px solid #a4b7c3;border-radius:8px;padding:.4em .6em;
    font:inherit;max-width:100%;background:#fff;color:var(--ink);
}
button,summary{cursor:pointer}.muted,small{color:var(--muted)}small{display:block;margin-left:1em;font-size:.85rem}
ul{list-style:none;padding:0;margin:.8rem 0 0}li{border-top:1px solid var(--line);padding:.65rem 0}
li p,li ul{margin:.55em 0 .3em}li li{padding:.25em 0}code{overflow-wrap:anywhere}
.lanes{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));gap:.85rem}
.lane{border:1px solid var(--line);border-radius:12px;padding:.75rem;background:#f2f6f8}
.lane h3{display:flex;align-items:center;justify-content:space-between;font-size:1rem}
.card{background:#fff;border:1px solid var(--line);border-radius:9px;padding:.75em;margin-top:.6em}
.card h4{margin:.8em 0 .1em;font-size:.85rem}.card p,.card ul{margin:.55em 0 0}
.edge{display:grid;grid-template-columns:1fr minmax(5rem,auto) 1fr;gap:.65em;align-items:center}
.edge span{padding:.45em;background:#edf4f6;border-radius:6px;overflow-wrap:anywhere}
.edge .relation{background:#fff;color:var(--muted)}
:focus-visible{outline:3px solid #d2812b;outline-offset:2px}
@media(max-width:480px){.edge{grid-template-columns:1fr}.edge .relation{padding-inline-start:1em}}
"""


def render(project: Path, store: ProjectStore, query: dict[str, str]) -> str:
    summary = store.get_summary()
    if Path(summary.repository_root).resolve() != project:
        raise ProjectMismatchError("Database belongs to a different project.")
    view = query.get("view", "pipeline")
    if view not in TABS:
        view = "pipeline"

    live = query.get("live") == "1"
    query = {key: query[key] for key in ("draft", "story", "page", "live") if key in query}
    try:
        offset = (max(1, min(int(query.get("page", "1")), 1_000_000)) - 1) * PAGE_SIZE
    except ValueError:
        offset = 0

    stories = EngineeringQueries(store).list_records(
        RecordKind.STORY, limit=PAGE_SIZE, offset=offset if view == "graph" else 0
    )
    proposals = list_proposal_page(store, limit=PAGE_SIZE, offset=offset if view != "graph" else 0)
    details = proposal_details(store, proposals)
    tabs = [
        f'<a href="{url(view=key, live=query.get("live"))}" '
        f'aria-current="{"page" if key == view else "false"}">{h(name)}</a>'
        for key, name in TABS.items()
    ]
    query["view"] = view
    if view == "pipeline":
        content = (
            "<section>"
            + pipeline(project, store, summary, details, stories, query.get("live"))
            + pagination(query, proposals, offset)
            + "</section>"
        )
    elif view == "approvals":
        content = (
            "<section><h2>Proposals and owner approvals</h2>"
            + "".join(proposal_card(project, detail, query.get("live")) for detail in details)
            + ("<p>No saved proposals yet.</p>" if not details else "")
            + pagination(query, proposals, offset)
            + "</section>"
        )
    else:
        if "draft" in query and not any(str(p.proposal_id) == query["draft"] for p in details):
            try:
                details.append(get_proposal_detail(store, UUID(query["draft"])))
            except (ValueError, ProposalStoreError):
                pass
        approved_graph = story_graph(store, stories, query) + pagination(query, stories, offset)
        proposed_graph = draft_graph(details, query)
        content = (
            "<section><h2>Story graph</h2>"
            + (
                proposed_graph + approved_graph
                if "draft" in query
                else approved_graph + proposed_graph
            )
            + "</section>"
        )

    refresh = '<meta http-equiv="refresh" content="20">' if live else ""
    toggle = url(**(query | {"live": "" if live else "1"}))
    toggle_label = "Pause auto-refresh" if live else "Auto-refresh every 20s"
    checked = datetime.now().astimezone().strftime("%H:%M:%S %Z")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ODy Engineering Board</title>{refresh}<style>{STYLE}</style></head>
<body><main><header><h1>{h(summary.project)} Engineering Board</h1>
<p>Local · read-only · Ody schema {summary.schema_version}
· graph revision {summary.graph_revision}</p>
<p>Approved stories {stories.total} · Saved proposals {proposals.total} · Read at {h(checked)}</p>
<div class="actions">
<a href="{url(**query)}">Refresh now</a><a href="{toggle}">{toggle_label}</a></div>
</header><nav aria-label="Board views">{"".join(tabs)}</nav>{content}</main></body></html>"""


def make_handler(project: Path, store: ProjectStore) -> type[BaseHTTPRequestHandler]:
    class BoardHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            authority = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != authority:
                self.send_error(403)
                return

            request = urlsplit(self.path)
            if request.path not in {"/", "/brief"}:
                self.send_error(404)
                return
            try:
                query = {
                    key: values[-1]
                    for key, values in parse_qs(request.query, max_num_fields=12).items()
                }
                if request.path == "/brief":
                    content_type = "text/plain; charset=utf-8"
                    body = read_brief(project, store, query).encode("utf-8")
                else:
                    content_type = "text/html; charset=utf-8"
                    body = render(project, store, query).encode("utf-8")
            except (FileNotFoundError, ValueError, KeyError, ProposalStoreError):
                self.send_error(404, "This view or brief is unavailable.")
                return
            except Exception:
                logger.exception("Board could not read the project.")
                self.send_error(503, "The project cannot be read right now. Refresh to retry.")
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                "form-action 'self'; base-uri 'none'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_request(self, code="-", size="-"):
            if str(code).startswith("5"):
                super().log_request(code, size)

    return BoardHandler


def create_server(project: Path, store: ProjectStore, port: int) -> ThreadingHTTPServer:
    if not 0 <= port <= 65535:
        raise BoardError("The board port must be between 0 and 65535.")

    try:
        return ThreadingHTTPServer(("127.0.0.1", port), make_handler(project, store))
    except OSError as error:
        raise BoardError(f"Cannot listen on port {port}: {error}.") from error


def _board_address(server: ThreadingHTTPServer) -> str:
    return f"http://127.0.0.1:{server.server_port}/?live=1"


@contextmanager
def serve_board_in_background(project: Path, state: Path, port: int) -> Iterator[None]:
    """Serve the read-only board for the lifetime of an MCP connection."""
    try:
        server = create_server(project, ProjectStore(state, read_only=True), port)
    except BoardError as error:
        print(f"Ody board: {error} MCP is still available.", file=sys.stderr, flush=True)
        yield
        return

    with server:
        worker = Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="ody-board",
            daemon=True,
        )
        worker.start()
        try:
            print(f"Ody board at {_board_address(server)}", file=sys.stderr, flush=True)
            yield
        finally:
            server.shutdown()
            worker.join()


def run_board(*, project: Path | None, state: Path | None, port: int, open_browser: bool) -> None:
    """Find an existing project and serve the board until the process stops."""
    if state is None:
        try:
            project = project or resolve_repository_root(Path.cwd())
        except GitNotARepositoryError as error:
            raise BoardError("Run inside your project, or pass --project or --state.") from error
        state = _configured_state(project.expanduser().resolve())
    store = ProjectStore(state, read_only=True)
    summary = store.get_summary()
    registered_root = Path(summary.repository_root).resolve()
    if project is not None and project.expanduser().resolve() != registered_root:
        raise ProjectMismatchError("Database belongs to a different project.")

    server = create_server(registered_root, store, port)
    with server:
        address = _board_address(server)
        print(f"ODy board at {address} · Ctrl+C to stop", flush=True)
        if open_browser:
            try:
                webbrowser.open(address, new=2)
            except webbrowser.Error:
                print("Open the URL above in your browser.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nODy board stopped.", flush=True)
