"""Local browser views of engineering work recorded in Ody."""

import json
import logging
import re
import secrets
import sys
import time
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
from .application.checkpoint_report import render_checkpoint_report_for
from .application.delivery_stories import (
    DeliveryStory,
    get_delivery_story,
    get_native_delivery_story,
    list_native_delivery_story_ids,
)
from .application.feature_map import read_delivery_with_feature_maps
from .application.implementation_acceptance import get_implementation_acceptance
from .application.implementation_candidates import get_implementation_candidate
from .application.implementation_checkpoints import list_implementation_checkpoints
from .application.implementation_reviews import list_review_findings
from .application.markdown_delivery import (
    MarkdownStory,
    read_checkpoint_sections,
    read_markdown_delivery,
)
from .application.proposal_document import ProposalBriefError, verify_proposal_brief_matches
from .application.proposal_queries import (
    ProposalDetail,
    ProposalListPage,
    get_proposal_detail,
    list_proposal_page,
)
from .application.queries import EngineeringQueries, RecordPage
from .application.story_graph import get_story_graph
from .board_actions import (
    SESSION_COOKIE,
    handle_action_post,
    is_valid_session,
    render_checkpoint_action_panel,
)
from .board_graph import render_delivery_svg, render_knowledge_svg
from .domain.knowledge import Behavior, Decision, RecordKind, Requirement, UserStory
from .domain.proposals import AddRelationship, CreateRecord, ProposalStatus, ReviseRecord
from .implementation_store import list_implementation_contracts
from .integrations.git import GitNotARepositoryError, resolve_repository_root
from .integrations.github_status import PULL_REQUEST_URL, read_pull_request
from .models import ProjectSummary
from .proposal_store import ProposalStoreError
from .store import ProjectMismatchError, ProjectStore

logger = logging.getLogger(__name__)
TABS = {
    "pipeline": "Pipeline",
    "feature": "Feature map",
    "graph": "Story graph",
    "delivery": "Delivery files",
    "stories": "Stories",
}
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


def proposal_records(detail: ProposalDetail) -> str:
    groups: dict[RecordKind, list[str]] = defaultdict(list)
    for operation in detail.revision.operations:
        if not isinstance(operation, CreateRecord | ReviseRecord):
            continue
        record = operation.record
        if isinstance(record, UserStory):
            content = (
                f"<p><strong>Who</strong> {h(record.actor)}</p>"
                f"<p><strong>Need</strong> {h(record.need)}</p>"
                f"<p><strong>Benefit</strong> {h(record.benefit)}</p>"
            )
        elif isinstance(record, Decision):
            selected = next(
                option for option in record.options if option.id == record.selected_option_id
            )
            content = (
                f"<p>{h(record.question)}</p><p><strong>Proposed choice</strong> "
                f"{h(selected.description)}</p><p>{h(record.rationale)}</p>"
            )
        else:
            content = f"<p>{h(record.statement)}</p>"
            if isinstance(record, Requirement) and record.rationale:
                content += f"<p>{h(record.rationale)}</p>"
            if isinstance(record, Behavior):
                content += "<p><strong>Acceptance criteria</strong></p>" + items(
                    [h(criterion.statement) for criterion in record.acceptance_criteria],
                    "",
                )
        action = "New" if isinstance(operation, CreateRecord) else "Revised"
        groups[record.kind].append(
            f"<details><summary>{h(record.title)} <small>{action}</small></summary>"
            f"{content}</details>"
        )

    sections = []
    for kind, title in (
        (RecordKind.STORY, "User stories"),
        (RecordKind.REQUIREMENT, "Business rules and requirements"),
        (RecordKind.BEHAVIOR, "Expected behavior and acceptance criteria"),
        (RecordKind.DECISION, "Design decisions"),
    ):
        if groups[kind]:
            sections.append(f"<h4>{title}</h4>" + items(groups[kind], ""))
    return "".join(sections)


def proposal_card(project: Path, detail: ProposalDetail, live: str | None) -> str:
    approval = detail.approval
    decision = (
        f"Approved by {h(approval.approved_by)} on {h(approval.approved_at.date())}"
        if approval
        else "Approval pending"
        if detail.status == "draft"
        else h(label(detail.status))
    )
    review = detail.revision.review_brief
    if review is not None:
        review_link = brief_url("proposal-review", detail.proposal_id, detail.requested_revision)
        review_html = "".join(
            f"<h4>{h(heading)}</h4>" + items([h(bullet) for bullet in bullets], "")
            for heading, bullets in review.sections()
        )
        review_html += f'<p><a href="{review_link}">Open review brief as Markdown</a></p>'
    else:
        review_html = (
            '<p class="muted">This revision was saved without a structured review brief.</p>'
        )
    brief = ""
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
        "<h4>Questions to review</h4>"
        + items(questions, "No questions recorded on this revision.")
        + proposal_records(detail)
        + "<details><summary>Proposal summary and rationale</summary>"
        + f"<p>{h(detail.revision.summary)}</p><p>{h(detail.revision.rationale)}</p></details>"
        + ("<h4>References</h4>" + items([h(ref) for ref in references], "") if references else "")
        + f"<p>Proposal ID <code>{detail.proposal_id}</code></p>"
    )
    return (
        f"<article class='card'><details><summary><strong>{h(detail.revision.title)}</strong>"
        f"<small>{h(label(detail.status))} · revision {detail.current_revision} · "
        f"{decision}</small>"
        f"</summary>{review_html}<details><summary>Saved engineering records</summary>"
        f"{body}</details>{brief}</details>{story_links}</article>"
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
    svg_diagram = render_knowledge_svg(context, zoom=query.get("zoom", "normal"))
    return (
        "<h3>Approved story graph</h3>"
        f'<div class="choices">{"".join(choices)}</div><h4>{h(selected.title)}</h4>'
        f"<p>{h(selected.actor)} · {h(selected.need)} · {h(selected.benefit)}</p>"
        f'<p class="muted">{len(context.requirements)} requirements · '
        f"{len(context.behaviors)} behaviors · {len(context.decisions)} decisions · "
        f"Recorded verification {h(label(graph.status).lower())}</p>"
        + svg_diagram
        + items(relationships, "No recorded relationships for this story.")
    )


DELIVERY_STEP_LABELS = {
    "planned": "Planned",
    "ready_to_plan": "Ready to plan",
    "proposed": "Waiting for plan approval",
    "open": "Approved to build",
    "in_progress": "In progress",
    "blocked": "Blocked",
    "candidate_ready": "Ready for owner review",
    "completed": "Ready for owner review",
    "accepted": "Accepted",
    "authorization_needed": "Authorization needed",
}


DELIVERY_STORY_LABELS = {
    "draft": "Draft for discussion",
    "approved": "Approved for delivery planning",
    "accepted": "Accepted · end-to-end check verified",
    "withdrawn": "Withdrawn",
}


def delivery_story_summary(story: DeliveryStory, live: str | None) -> str:
    link = url(view="stories", story=story.id, live=live)
    count = len(story.checkpoints)
    checkpoints = f"{count} build step{'s' if count != 1 else ''}"
    active = next((step for step in story.checkpoints if step.status != "accepted"), None)
    progress = ""
    if story.status == "approved" and active is not None:
        progress = f"<p>{h(active.title)} · {DELIVERY_STEP_LABELS[active.status]}</p>"
    return (
        f'<article class="card"><h3><a href="{link}">{h(story.plan.title)}</a></h3>'
        f"<p>{h(story.plan.outcome)}</p>"
        f"<p><small>{DELIVERY_STORY_LABELS[story.status]} · {checkpoints}</small></p>"
        f"{progress}</article>"
    )


def delivery_story_card(store: ProjectStore, story: DeliveryStory) -> str:
    plan = story.plan
    checkpoints = []
    for step in story.checkpoints:
        links = ""
        if step.checkpoint_id is not None:
            brief = brief_url("checkpoint", step.checkpoint_id)
            links = f'<a href="{brief}">Checkpoint plan</a>'
            if step.status != "proposed":
                report = brief_url("checkpoint-report", step.checkpoint_id)
                links += f' · <a href="{report}">Progress and test evidence</a>'
        commit = ""
        if step.candidate_id is not None:
            candidate = get_implementation_candidate(store, step.candidate_id)
            commit = f"<p>Commit <code>{h(candidate.candidate_commit)}</code></p>"
        update = f"<p>{h(step.latest_update)}</p>" if step.latest_update else ""
        checkpoints.append(
            f"<strong>{h(step.title)}</strong> · {DELIVERY_STEP_LABELS[step.status]}"
            f"<p>{h(step.outcome)}</p>{update}{commit}<p>{links}</p>"
        )
    questions = [
        h(question.question) + (" · Blocking" if question.blocking else "")
        for question in story.open_questions
    ]
    next_action = ""
    if story.status == "draft":
        needs_answer = any(question.blocking for question in story.open_questions)
        action = (
            "Discuss the open questions in OpenCode to agree on the story."
            if needs_answer
            else "Discuss the outcome and test in OpenCode. Approve when they fit."
        )
        next_action = f"<p><strong>Your next decision</strong> {action}</p>"
    return (
        f"<article class='card'><h2>{h(plan.title)}</h2>"
        f"<p><small>{DELIVERY_STORY_LABELS[story.status]} · revision {story.revision}</small></p>"
        f"<h3>What the owner gets</h3><p>{h(plan.outcome)}</p>"
        f"{next_action}"
        f"<h3>How to tell it works</h3><p>{h(plan.end_to_end_check)}</p>"
        "<h3>Steps to build it</h3><ol>"
        + "".join(f"<li>{checkpoint}</li>" for checkpoint in checkpoints)
        + "</ol><h3>What still needs a decision</h3>"
        + items(questions, "No open questions recorded.")
        + "<details><summary>Behavior and technical scope</summary>"
        + f"<p><strong>Who and why</strong> {h(plan.actor)} · {h(plan.benefit)}</p>"
        + "<h4>Expected behavior</h4>"
        + items([h(rule) for rule in plan.expected_behavior], "")
        + f"<p><strong>Approach</strong> {h(plan.approach)}</p>"
        + f"<p><strong>Source</strong> {h(plan.source)}</p>"
        + f"<p><strong>Allowed paths</strong> {h(', '.join(plan.allowed_paths))}</p>"
        + f"<p>Story ID <code>{story.id}</code></p></details></article>"
    )


def read_brief(project: Path, store: ProjectStore, query: dict[str, str]) -> str:
    """Return the Markdown linked from a proposal or checkpoint card."""
    if Path(store.get_summary().repository_root).resolve() != project:
        raise ProjectMismatchError("Database belongs to a different project.")
    identifier = UUID(query["id"])
    if query.get("kind") == "proposal-review":
        detail = get_proposal_detail(store, identifier, int(query["revision"]))
        review = detail.revision.review_brief
        if review is not None:
            blocks = [
                f"# {detail.revision.title}",
                f"Proposal {identifier} · revision {detail.requested_revision}\n\n"
                f"Digest: `{detail.digest}`",
            ]
            for heading, bullets in review.sections():
                blocks.append(f"## {heading}\n\n" + "\n".join(f"- {bullet}" for bullet in bullets))
            return "\n\n".join(blocks) + "\n"
    elif query.get("kind") == "proposal":
        revision = int(query["revision"])
        detail = get_proposal_detail(store, identifier, revision)
        path = proposal_brief_path(project, detail)
        if path:
            return path.read_text(encoding="utf-8")
    elif query.get("kind") == "checkpoint":
        return render_checkpoint_brief_for(store, identifier)
    elif query.get("kind") == "checkpoint-report":
        return render_checkpoint_report_for(store, identifier)
    raise FileNotFoundError("Brief unavailable.")


def pagination(query: dict[str, str], page: RecordPage | ProposalListPage, offset: int) -> str:
    links = []
    if offset:
        links.append(f'<a href="{url(**(query | {"page": offset // PAGE_SIZE}))}">Previous</a>')
    if offset + PAGE_SIZE < page.total:
        links.append(f'<a href="{url(**(query | {"page": offset // PAGE_SIZE + 2}))}">Next</a>')
    return f'<nav aria-label="Results pages">{"".join(links)}</nav>' if links else ""


STYLE = """
:root{
    color-scheme:light;
    --bg:#f4f7f9;--surface:#fff;--surface-alt:#f8fafc;
    --ink:#0f2537;--muted:#526575;--line:#dce5ec;--line-strong:#bfceda;
    --accent:#0f766e;--accent-hover:#0d5f59;--accent-soft:#e6f6f4;--accent-border:#99d5ce;
    --shadow:0 1px 2px rgba(15,37,55,.05),0 1px 3px rgba(15,37,55,.04);
    --radius:14px;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
    font:15px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1280px;margin:0 auto;padding:18px clamp(14px,3vw,32px) 48px}
.kanban-shell{max-width:1440px}

/* Compact Header & Tabs */
header{border-radius:16px;background:linear-gradient(135deg,#0f2537 0%,#14384e 100%);
    color:#fff;padding:18px 24px;box-shadow:var(--shadow);
    display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:14px}
.header-brand h1{margin:0;font-size:clamp(1.25rem,2.4vw,1.65rem);line-height:1.2;
    letter-spacing:-.015em}
.header-meta{margin:.35rem 0 0;color:#c9dde6;font-size:.86rem}
.actions{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center}
.actions a{display:inline-flex;align-items:center;border-radius:8px;padding:.38rem .72rem;
    font-size:.84rem;font-weight:600;text-decoration:none;
    color:#e6f6f4;background:rgba(255,255,255,.11);border:1px solid rgba(255,255,255,.2)}
.actions a:hover{background:rgba(255,255,255,.2)}

nav{display:flex;flex-wrap:wrap;gap:.45rem;align-items:center;margin:14px 0 0}
nav[aria-label="Board views"]{margin:14px 0 16px;padding:6px;background:var(--surface);
    border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow)}
nav[aria-label="Board views"] a{border:0;border-radius:8px;padding:.45rem .88rem;
    font-size:.9rem;font-weight:600;color:var(--muted);text-decoration:none;background:transparent}
nav[aria-label="Board views"] a:hover{color:var(--ink);background:var(--surface-alt)}
nav[aria-label="Board views"] a[aria-current=page]{background:var(--accent-soft);
    color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent-border)}

a{color:var(--accent);text-underline-offset:.2em}
nav a,.choices a{border:1px solid var(--line);border-radius:8px;padding:.34rem .7rem;
    background:#fff;text-decoration:none;font-size:.86rem;font-weight:550;color:var(--ink)}
nav a:hover,.choices a:hover{border-color:var(--accent-border);background:var(--accent-soft)}
a[aria-current=true]{background:var(--accent-soft);border-color:var(--accent-border);
    color:var(--accent);font-weight:650}

/* Surfaces & Typography */
h1,h2,h3,h4,p{margin:0 0 .5em}
h2{font-size:1.3rem;letter-spacing:-.01em}
h3{font-size:1.05rem}
section{background:var(--surface);padding:20px 24px;border:1px solid var(--line);
    border-radius:var(--radius);margin:14px 0;box-shadow:var(--shadow)}
.muted,small{color:var(--muted)}
small{font-size:.82rem}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.86em;
    background:#eff4f7;padding:.08em .35em;border-radius:5px;overflow-wrap:anywhere}
pre{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:.85rem 1rem;
    white-space:pre-wrap;overflow-wrap:anywhere;font-size:.86rem}
ul,ol{margin:.5rem 0 0;padding:0;list-style:none}
li{padding:0;border:0}
button,summary{cursor:pointer}
select,button{border:1px solid var(--line-strong);border-radius:8px;padding:.4em .7em;
    font:inherit;font-size:.88rem;background:#fff;color:var(--ink)}
button:hover{background:var(--surface-alt)}
form,.choices{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center}
label{font-weight:600;font-size:.86rem}

/* KPI Strip */
.kpi-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));
    gap:.7rem;margin:.9rem 0 1.1rem}
.kpi-card{border:1px solid var(--line);border-radius:11px;padding:.7rem .9rem;
    background:var(--surface-alt)}
.kpi-card .kpi-val{display:block;font-size:1.45rem;font-weight:750;line-height:1.15;
    font-variant-numeric:tabular-nums;color:var(--ink)}
.kpi-card .kpi-lbl{display:block;font-size:.76rem;font-weight:600;color:var(--muted);
    margin-top:.15rem}
.kpi-card.active .kpi-val{color:#1d4ed8}
.kpi-card.review .kpi-val{color:#b45309}
.kpi-card.accepted .kpi-val{color:#158055}

/* Badges */
.badge{display:inline-flex;align-items:center;border-radius:999px;padding:.14rem .6rem;
    background:#e9eef3;color:#334155;font-size:.75rem;font-weight:680;white-space:nowrap}
.badge.accepted,.badge.approved{background:#dcfce7;color:#14532d}
.badge.active{background:#dbeafe;color:#1e3a8a}
.badge.review{background:#fef3c7;color:#78350f}
.badge.blocked{background:#fee2e2;color:#7f1d1d}
.badge.planned{background:#eef2f6;color:#475569}

/* Progress Bars */
.progress-row{display:flex;align-items:center;gap:.65rem;margin:.55rem 0 0;
    font-size:.82rem;color:var(--muted);font-weight:600}
progress.ody-progress{appearance:none;-webkit-appearance:none;width:180px;max-width:100%;
    height:8px;border:0;border-radius:999px;background:#e2e8f0;overflow:hidden}
progress.ody-progress::-webkit-progress-bar{background:#e2e8f0;border-radius:999px}
progress.ody-progress::-webkit-progress-value{background:#158055;border-radius:999px}
progress.ody-progress::-moz-progress-bar{background:#158055;border-radius:999px}

/* Kanban Board */
.kanban h2{margin:0}
.kanban-filters{margin:.4rem 0 1rem;padding:.75rem .9rem;border:1px solid var(--line);
    border-radius:11px;background:var(--surface-alt);align-items:end}
.kanban-filters label{display:grid;min-width:0;max-width:min(100%,22rem);gap:.22rem}
.kanban-columns{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:.85rem}
.kanban-lane{margin:0;padding:.8rem;background:var(--surface-alt);box-shadow:none;
    border-top:3px solid #94a3b8;border-radius:12px}
.kanban-lane.active{border-top-color:#2563eb}
.kanban-lane.review{border-top-color:#d97706}
.kanban-lane.accepted{border-top-color:#158055}
.kanban-lane h3{display:flex;justify-content:space-between;align-items:center;
    font-size:.9rem;margin:0;color:var(--ink)}
.kanban-lane h3 span{font-variant-numeric:tabular-nums;font-size:.78rem;
    padding:.08rem .5rem;border-radius:999px;background:#e2e8f0;color:#334155}
.kanban-lane ul{margin:.65rem 0 0;display:grid;gap:.55rem}
.kanban-card{border:1px solid var(--line);border-radius:10px;background:#fff;
    padding:.8rem;box-shadow:0 1px 2px rgba(15,37,55,.04);overflow-wrap:anywhere}
.kanban-card:hover{border-color:var(--accent-border)}
.kanban-card h4{margin:.2rem 0 .25rem;font-size:.95rem;line-height:1.3}
.kanban-card p.kanban-meta{margin:.25rem 0 0;font-size:.77rem;color:var(--muted)}
.kanban-story{display:block;font-size:.8rem;margin:0 0 .5rem;font-weight:550}
.kanban-card details{font-size:.83rem;margin-top:.5rem}
@media(max-width:960px){.kanban-columns{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){.kanban-columns{grid-template-columns:minmax(0,1fr)}}

/* Cards & Legacy Pipeline */
.lanes{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));gap:.85rem}
.lane{border:1px solid var(--line);border-radius:12px;padding:.75rem;background:var(--surface-alt)}
.lane h3{display:flex;align-items:center;justify-content:space-between;font-size:.95rem}
.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:.85rem;
    margin-top:.65rem;box-shadow:0 1px 2px rgba(15,37,55,.04)}
.card h4{margin:.75em 0 .15em;font-size:.86rem}
.card p,.card ul{margin:.45em 0 0}
.card li{border-top:1px solid var(--line);padding:.4rem 0}
.card li:first-child{border-top:0}

/* Inline SVG Graph & Knowledge Graph */
.svg-graph-scroll{overflow:auto;max-height:75vh;margin:.9rem 0 1rem;padding:12px;
    border:1px solid var(--line);border-radius:12px;background-color:#fbfdfe;
    background-image:radial-gradient(#dbe5ec 1px,transparent 1px);background-size:18px 18px}
.svg-graph{display:block;max-width:none;height:auto}
.zoom-bar{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center;margin:.5rem 0 .4rem;
    font-size:.82rem;color:var(--muted)}
.zoom-bar a{border:1px solid var(--line);border-radius:7px;padding:.2rem .58rem;
    background:#fff;text-decoration:none;color:var(--ink);font-weight:550;font-size:.8rem}
.zoom-bar a[aria-current=true]{background:var(--accent-soft);border-color:var(--accent-border);
    color:var(--accent);font-weight:650}
.running-check-banner{display:flex;flex-wrap:wrap;gap:.55rem;align-items:center;
    margin:.65rem 0 .9rem;padding:.65rem .9rem;border-radius:10px;
    background:#eff6ff;border:1px solid #93c5fd;color:#1e3a8a;font-size:.88rem}
.badge.running{background:#dbeafe;color:#1d4ed8;border:1px solid #93c5fd}
.cmd-copy{display:flex;flex-wrap:wrap;align-items:center;gap:.35rem;margin:.45rem 0 0;
    padding:.3rem .5rem;border-radius:8px;background:#f1f5f9;border:1px solid var(--line);
    font-size:.76rem}
.cmd-label{font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;
    font-size:.68rem}
.cmd-select{background:transparent;padding:0;font-size:.76rem;color:#0f172a;
    user-select:all;-webkit-user-select:all;cursor:pointer;overflow-wrap:anywhere}
.tab-toggle{margin-left:auto;font-size:.8rem;color:var(--muted)}
details.delivery-milestone>summary{cursor:pointer;list-style:none;padding:.2rem 0}
details.delivery-milestone>summary::-webkit-details-marker{display:none}
details.delivery-milestone>summary h3{display:inline-flex;align-items:center;gap:.4rem}
details.delivery-milestone>summary h3::before{content:"▸";font-size:.8em;color:var(--muted)}
details.delivery-milestone[open]>summary h3::before{content:"▾"}
.svg-node rect{transition:stroke .12s}
a:hover .svg-node rect{stroke:#0f766e;stroke-width:2}
.graph-legend{display:flex;flex-wrap:wrap;gap:.9rem;margin:.5rem 0 .2rem;
    font-size:.8rem;color:var(--muted)}
.graph-legend span{display:inline-flex;align-items:center;gap:.35rem}
.legend-dot{width:9px;height:9px;border-radius:50%;display:inline-block}
.legend-dot.accepted{background:#158055}
.legend-dot.active{background:#2563eb}
.legend-dot.review{background:#d97706}
.legend-dot.blocked{background:#dc2626}
.legend-dot.planned{background:#64748b}
.edge{display:grid;grid-template-columns:1fr minmax(5.5rem,auto) 1fr;gap:.55rem;
    align-items:center;padding:.35rem 0}
.edge span{padding:.42rem .65rem;background:#f1f6f9;border:1px solid var(--line);
    border-radius:8px;font-size:.86rem;overflow-wrap:anywhere}
.edge .relation{background:#fff;border-color:transparent;color:var(--muted);
    text-align:center;font-size:.78rem;font-weight:650}
.kg-section h3{margin:0 0 .35rem}

/* Delivery List */
.delivery-focus{background:#eff6ff;border:1px solid #bfdbfe;border-radius:12px;
    padding:.9rem 1.1rem;margin:1rem 0}
.delivery-focus ul{display:grid;gap:.35rem;margin:.45rem 0 0}
.delivery-focus li{display:flex;align-items:center;gap:.5rem;flex-wrap:wrap}
.delivery-milestone{margin:1.25rem 0}
.delivery-milestone h3{color:var(--muted);font-size:.82rem;text-transform:uppercase;
    letter-spacing:.06em;margin:0 0 .5rem}
.delivery-story{background:var(--surface-alt);border:1px solid var(--line);border-radius:12px;
    padding:1rem 1.15rem;margin:.7rem 0}
.delivery-story h4{margin:0;font-size:1.05rem}
.delivery-story>p{margin:.2rem 0 .55rem}
.checkpoints{list-style:none;margin:.6rem 0 0;padding:0;border-top:1px solid var(--line)}
.checkpoint{display:grid;grid-template-columns:2.2rem minmax(0,1fr) auto;gap:.7rem;
    align-items:start;padding:.65rem 0;border-bottom:1px solid var(--line)}
.checkpoint:last-child{border-bottom:0;padding-bottom:.1rem}
.checkpoint-number{color:var(--muted);font-variant-numeric:tabular-nums;
    font-weight:650;font-size:.85rem;padding-top:.1rem}
.checkpoint details{margin:.3rem 0 0;color:var(--muted);font-size:.88rem}
.checkpoint-open{display:inline-block;margin-top:.45rem;font-weight:650;font-size:.82rem}
.checkpoint-summary{margin:.45rem 0 0;padding:.45rem .6rem;border-radius:8px;
    background:#f4f8fa;border:1px solid var(--line);font-size:.8rem;color:var(--ink)}
.checkpoint-summary span{display:block;margin:.12rem 0}
.commit-pill{display:inline-block;font-size:.74rem;padding:.08rem .45rem;border-radius:5px;
    background:#e6eef3;color:#1e3a4c;margin-top:.2rem}

/* Checkpoint Review */
.checkpoint-review section{scroll-margin-top:1rem;max-width:860px}
.checkpoint-review h2{margin:.3rem 0 .5rem;font-size:1.45rem}
.checkpoint-review h3{margin:1rem 0 .35rem}
.checkpoint-review p,.checkpoint-review li{max-width:74ch;overflow-wrap:anywhere}
.checkpoint-review ul,.checkpoint-review ol{padding-left:1.35rem;margin:.4rem 0 .7rem}
.checkpoint-review ul{list-style:disc}
.checkpoint-review ol{list-style:decimal}
.checkpoint-review li{padding:.22rem 0}
.checkpoint-pr{margin:.5rem 0;font-size:.88rem;font-weight:550}

/* Owner Actions */
.owner-actions{margin:1rem 0;padding:.85rem 1rem;border:1px solid var(--accent-border);
    border-radius:12px;background:var(--accent-soft)}
.owner-action{margin:0;gap:.6rem;align-items:center}
.owner-action input[type=text]{border:1px solid var(--line-strong);border-radius:8px;
    padding:.38em .6em;font:inherit;font-size:.88rem;background:#fff;color:var(--ink)}
.owner-action button[type=submit]{background:var(--accent);border-color:var(--accent);
    color:#fff;font-weight:650;padding:.45em .95em}
.owner-action button[type=submit]:hover{background:var(--accent-hover)}
.notice{margin:.8rem 0;padding:.65rem .95rem;border-radius:10px;background:#dcfce7;
    border:1px solid #86efac;color:#14532d;font-size:.9rem}

/* Feature Map */
.journey>h2{margin-bottom:.6rem}
.journey-intro{background:linear-gradient(135deg,#e6f6f4 0%,#eef6fc 100%);
    border:1px solid #bddfd9;border-radius:14px;padding:1.15rem 1.35rem;margin-top:.8rem}
.journey-intro h3{margin:0;color:#103d3a;font-size:1.35rem}
.journey-intro p{margin:.3rem 0 0;max-width:70ch;color:#234c49}
.journey-index{gap:.4rem;margin:.85rem 0 1.25rem}
.journey-index a{font-size:.82rem;padding:.28rem .6rem}
.journey-steps{padding:0;margin:0;list-style:none}
.journey-step{position:relative;display:grid;grid-template-columns:2.2rem minmax(0,1fr);
    gap:.8rem;padding:0 0 1rem;scroll-margin-top:1rem}
.journey-step:not(:last-child)::before{content:"";position:absolute;inset:2.25rem auto 0 1.05rem;
    border-inline-start:2px solid #cbd9e2}
.journey-number{display:grid;place-items:center;width:2.2rem;height:2.2rem;border-radius:50%;
    font-size:.85rem;font-weight:750;background:#e2e8f0;color:#334155;z-index:1;
    box-shadow:0 0 0 3px var(--surface)}
.journey-number.accepted,.journey-number.approved{background:#158055;color:#fff}
.journey-number.active{background:#2563eb;color:#fff}
.journey-number.review{background:#d97706;color:#fff}
.journey-number.blocked{background:#dc2626;color:#fff}
.journey-card{min-width:0;border:1px solid var(--line);border-radius:12px;
    padding:1rem 1.15rem;background:var(--surface)}
.journey-card h4{margin:0 0 .6rem;font-size:1.05rem;color:var(--ink)}
.journey-card h5{margin:.75rem 0 .35rem;font-size:.8rem;text-transform:uppercase;
    letter-spacing:.05em;color:var(--muted)}
.journey-outcomes{display:grid;grid-template-columns:1fr 1fr;gap:.65rem;margin:0}
.journey-outcomes div{border-radius:9px;padding:.6rem .75rem;background:var(--surface-alt);
    border:1px solid var(--line)}
.journey-outcomes dt{font-weight:700;font-size:.76rem;color:var(--accent);
    text-transform:uppercase;letter-spacing:.04em}
.journey-outcomes dd{margin:.2rem 0 0;font-size:.9rem}
.journey-work ul{display:grid;gap:.45rem;margin:0}
.journey-work li{display:flex;align-items:start;justify-content:space-between;gap:.8rem;
    padding:.55rem .7rem;border:1px solid var(--line);border-radius:9px;
    background:var(--surface-alt)}
.journey-work .work-main{min-width:0;flex:1}
.journey-work .work-main a{font-weight:600;text-decoration:none}
.journey-work .work-main a:hover{text-decoration:underline}
.journey-work .badge{flex-shrink:0;margin-top:.1rem}
.journey-later{margin:.65rem 0 0;color:var(--muted);font-size:.86rem}
.journey-engineering{margin-top:.65rem;font-size:.86rem}
.journey-engineering ul{display:grid;gap:.25rem;margin:.35rem 0 0}
.journey-engineering li{padding:.2rem 0}
@media(max-width:640px){
    .journey-outcomes{grid-template-columns:1fr}
    .journey-work li{flex-direction:column}
    .checkpoint{grid-template-columns:1.8rem minmax(0,1fr)}
    .checkpoint>.badge{grid-column:2;justify-self:start}
    .edge{grid-template-columns:1fr}
    .edge .relation{text-align:left;padding:0 .2rem}
}
.story-status-line{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem;margin:.3rem 0 .45rem}
.status-notes{margin:.3rem 0 .5rem;font-size:.86rem;color:var(--muted)}
.status-notes summary{cursor:pointer;font-weight:600;color:var(--accent);font-size:.82rem}
.status-notes p{margin:.35rem 0 0;padding:.55rem .7rem;border-radius:8px;
    background:#fff;border:1px solid var(--line);line-height:1.5;max-width:78ch}
.dep-chips{display:flex;flex-wrap:wrap;align-items:center;gap:.35rem;margin:.38rem 0 0}
.dep-label{font-size:.75rem;font-weight:650;color:var(--muted)}
.dep-chip{display:inline-flex;align-items:center;border-radius:999px;padding:.1rem .55rem;
    font-size:.75rem;font-weight:600;background:#eef4f7;border:1px solid var(--line);
    color:var(--ink);text-decoration:none}
a.dep-chip:hover{border-color:var(--accent-border);background:var(--accent-soft);color:var(--accent)}
:focus-visible{outline:3px solid #d97706;outline-offset:2px}
"""


def delivery_phase(status: str) -> tuple[str, str]:
    status = status.strip().casefold()
    for prefix, phase, title in (
        ("accepted", "accepted", "Accepted"),
        ("implemented", "review", "Awaiting review"),
        ("awaiting", "review", "Awaiting review"),
        ("ready for review", "review", "Awaiting review"),
        ("in progress", "active", "In progress"),
        ("building", "active", "In progress"),
        ("blocked", "blocked", "Blocked"),
        ("on hold", "planned", "On hold"),
        ("approved", "approved", "Approved"),
        ("planned", "planned", "Planned"),
        ("outline", "planned", "Outline"),
        ("draft", "planned", "Draft"),
    ):
        if status.startswith(prefix):
            return phase, title

    # Classify real-world multi-sentence statuses accurately.
    if re.search(
        r"^(story )?signed off\b|^owner result accepted\b|^checkpoints? [0-9, –-]+ accepted\b"
        r"|\baccepted by the owner\b|\bsigned off by the owner\b",
        status,
    ):
        return "accepted", "Accepted"
    if re.search(
        r"\b(awaiting review|ready for (owner )?review|built and (independently )?verified"
        r"|implemented)\b",
        status,
    ):
        return "review", "Awaiting review"
    if re.search(r"\b(in progress|building)\b", status):
        return "active", "In progress"
    if re.search(r"\b(approved by the owner|plan approved|approved)\b", status):
        return "approved", "Approved"
    if re.search(r"\b(draft|outline|planned)\b", status):
        return "planned", "Draft"
    return "other", "Recorded status"


def _render_inline(text: str) -> str:
    """Safely render inline Markdown (`code`, **bold**, and http(s) links) after HTML escape."""
    escaped = h(text)
    escaped = re.sub(r"`([^`]+)`", lambda m: f"<code>{m[1]}</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", lambda m: f"<strong>{m[1]}</strong>", escaped)

    def _safe_link(match: re.Match[str]) -> str:
        label_text, href = match.group(1), match.group(2)
        if href.startswith(("https://", "http://")):
            return f'<a href="{href}" rel="noopener noreferrer">{label_text}</a>'
        return label_text

    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _safe_link, escaped)


def _story_status_block(status: str) -> str:
    phase, badge = delivery_phase(status)
    clean = status.strip()
    if not clean:
        return ""
    if len(clean) <= 120:
        return (
            f"<div class='story-status-line'>"
            f"<span class='badge {phase}'>{badge}</span>"
            f"<span class='muted'>{_render_inline(clean)}</span></div>"
        )
    return (
        f"<div class='story-status-line'>"
        f"<span class='badge {phase}'>{badge}</span>"
        f"<details class='status-notes'><summary>Status notes</summary>"
        f"<p>{_render_inline(clean)}</p></details></div>"
    )


def _builds_on_chips(project: Path, checkpoint_path: str, builds_on: str) -> str:
    text = builds_on.strip()
    if not text or text.casefold().rstrip(".") == "independent":
        return ""
    root = project.resolve()
    pattern = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
    chips: list[str] = []
    for match in pattern.finditer(text):
        label_text, relative = match.groups()
        target = (root / Path(checkpoint_path).parent / relative).resolve()
        if (
            checkpoint_path
            and target.is_relative_to(root)
            and target.suffix == ".md"
            and target.is_file()
        ):
            relative_path = target.relative_to(root).as_posix()
            if relative_path.startswith("delivery/"):
                href = url(view="checkpoint", checkpoint=relative_path)
                chips.append(f"<a class='dep-chip' href='{href}'>{h(label_text)}</a>")
                continue
        chips.append(f"<span class='dep-chip'>{h(label_text)}</span>")
    if chips:
        return (
            "<div class='dep-chips'><span class='dep-label'>Builds on</span> "
            + "".join(chips)
            + "</div>"
        )
    short = text if len(text) <= 110 else text[:109].rstrip() + "…"
    return (
        "<div class='dep-chips'><span class='dep-label'>Builds on</span> "
        f"<span class='muted' title='{h(text[:300])}'>{_render_inline(short)}</span></div>"
    )


def _checkpoint_rows(entry: MarkdownStory) -> list[tuple[int, str, str, str, str, str]]:
    saved = {int(Path(record.path).name[:2]): record for record in entry.checkpoints}
    outlines = {outline.number: outline for outline in entry.outlines}
    rows = []
    for number in sorted(saved.keys() | outlines.keys()):
        if record := saved.get(number):
            outline = outlines.get(number)
            title = (outline.display_title if outline else "") or record.title
            rows.append((number, title, record.status, record.outcome, record.result, record.path))
        else:
            outline = outlines[number]
            rows.append((number, outline.title, "Outline", outline.outcome, "", ""))
    return rows


def checkpoint_details(outcome: str, result: str, path: str) -> str:
    if not (outcome or result or path):
        return ""
    return (
        "<details><summary>Checkpoint details</summary>"
        + (f"<pre>{h(outcome)}</pre>" if outcome else "")
        + (f"<h4>Recorded result</h4><pre>{h(result)}</pre>" if result else "")
        + (f"<code>{h(path)}</code>" if path else "")
        + "</details>"
    )


def _checkpoint_text(body: str) -> str:
    # Render the project's planning template as text, never as executable HTML.
    def inline(value: str) -> str:
        return re.sub(
            r"`([^`]+)`|\*\*([^*]+)\*\*",
            lambda match: (
                f"<code>{match[1]}</code>" if match[1] else f"<strong>{match[2]}</strong>"
            ),
            h(value),
        )

    blocks = []
    for block in re.split(r"\n[ \t]*\n", body.strip()):
        lines = re.split(r"\n(?=### |[-*] |\d+\. )", block)
        list_tag = ""
        for line in lines:
            if line.startswith("### "):
                tag, value = "h3", line[4:]
            elif match := re.match(r"^([-*]|\d+\.) (.*)", line, re.S):
                tag = "ol" if match[1][0].isdigit() else "ul"
                value = match[2]
            else:
                tag, value = "p", line
            if tag != list_tag and list_tag:
                blocks.append(f"</{list_tag}>")
                list_tag = ""
            if tag in {"ol", "ul"}:
                if not list_tag:
                    blocks.append(f"<{tag}>")
                    list_tag = tag
                blocks.append(f"<li>{inline(value)}</li>")
            elif value:
                blocks.append(f"<{tag}>{inline(value)}</{tag}>")
        if list_tag:
            blocks.append(f"</{list_tag}>")
    return "".join(blocks)


def checkpoint_preview_panel(project: Path, checkpoint: str) -> str:
    path = project / ".ody" / "preview" / "status.json"
    if path.resolve() != path:
        return ""
    try:
        with path.open() as source:
            state = json.loads(source.read(4096))
        if not isinstance(state, dict) or state.get("checkpoint") != checkpoint:
            return ""
        phase = state["status"]
        commit = state["commit"]
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            return ""
        recent = time.time() - float(state["checked_at"]) < 15
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    if not recent and phase in {"Starting", "Ready"}:
        phase = "Stopped"
    action = (
        ' <a href="http://localhost:3000/workspace/">Open preview</a>' if phase == "Ready" else ""
    )
    message = state.get("message") if phase == "Failed" else ""
    detail = f" — {h(message)}" if message else ""
    return (
        f"<p><strong>Preview</strong> — {h(phase)} · <code>{commit[:8]}</code>{detail}{action}</p>"
    )


def checkpoint_pull_request(url: str) -> str:
    if not PULL_REQUEST_URL.fullmatch(url):
        return ""
    href = h(url)
    link = f'<a href="{href}">PR #{url.rsplit("/", 1)[-1]}</a>'
    if status := read_pull_request(url):
        state = f"Merged into {status.base}" if status.state == "Merged" else status.state
        detail = f"{state} · {status.ci}"
    else:
        detail = "GitHub status unavailable"
    return f"<p class='checkpoint-pr'>{link} · {h(detail)}</p>"


def _summary_snippet(built: str, how: str, commit: str) -> str:
    parts = []
    if built:
        parts.append(f"<span><strong>Built</strong> — {h(built)}</span>")
    if how:
        parts.append(f"<span><strong>How</strong> — {h(how)}</span>")
    if commit:
        parts.append(f"<code class='commit-pill'>{h(commit[:8])}</code>")
    return f"<div class='checkpoint-summary'>{''.join(parts)}</div>" if parts else ""


def _read_runner_status(project: Path) -> dict[str, object] | None:
    path = project / ".ody" / "runner" / "status.json"
    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        return None
    if not path.is_file() or path.resolve() != path:
        return None
    try:
        with path.open(encoding="utf-8") as source:
            raw = source.read(4096)
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("status") != "running":
            return None
        updated_at = float(data.get("updated_at", 0.0))
        if time.time() - updated_at > 3600:
            return None
        return data
    except (OSError, ValueError, TypeError):
        return None


def _running_check_label(status: dict[str, object]) -> str:
    check_name = str(status.get("current_check") or "").strip()
    completed = status.get("completed_checks")
    total = status.get("total_checks")
    if isinstance(completed, int) and isinstance(total, int) and total > 0:
        step = f"{min(completed + 1, total)}/{total}"
        if check_name:
            return f"Running checks… ({step}: {check_name})"
        return f"Running checks… ({step})"
    return f"Running checks… ({check_name})" if check_name else "Running checks…"


def _build_command_box(checkpoint_path: str, phase: str) -> str:
    if not checkpoint_path or phase not in {"planned", "approved", "active"}:
        return ""
    return (
        "<div class='cmd-copy'><span class='cmd-label'>Run</span>"
        f"<code class='cmd-select'>/ody/build {h(checkpoint_path)}</code></div>"
    )


def _zoom_bar(query: dict[str, str]) -> str:
    current = query.get("zoom", "normal")
    if current not in {"compact", "normal", "wide"}:
        current = "normal"
    links = []
    for key, text in (("compact", "Compact 75%"), ("normal", "Normal 100%"), ("wide", "Wide 125%")):
        href = url(**(query | {"zoom": "" if key == "normal" else key}))
        links.append(
            f"<a href='{href}' aria-current='{'true' if key == current else 'false'}'>{text}</a>"
        )
    return "<div class='zoom-bar'><span>Zoom</span>" + "".join(links) + "</div>"


def checkpoint_review_view(
    project: Path, query: dict[str, str], *, action_token: str | None = None
) -> str:
    selected = query.get("checkpoint", "")
    runner_status = _read_runner_status(project)
    for entry in read_markdown_delivery(project).stories:
        for record in entry.checkpoints:
            if record.path != selected:
                continue
            phase, badge = delivery_phase(record.status)
            display_title = next(
                title for _, title, _, _, _, path in _checkpoint_rows(entry) if path == selected
            )
            sections = read_checkpoint_sections(project, record)
            back = url(
                view="pipeline",
                milestone=query.get("milestone"),
                delivery_story=query.get("delivery_story"),
                live=query.get("live"),
            )
            story = url(view="stories") + "#" + h(entry.story.path)
            links = "".join(
                f"<a href='#section-{index}'>{h(title)}</a>"
                for index, (title, _) in enumerate(sections)
            )
            content = "".join(
                f"<section id='section-{index}'><h2>{h(title)}</h2>"
                f"{_checkpoint_text(body)}</section>"
                for index, (title, body) in enumerate(sections)
            )
            action_panel = render_checkpoint_action_panel(
                project,
                record.path,
                record.status,
                record.result,
                action_token=action_token,
                notice=query.get("notice", ""),
            )
            running_html = ""
            if runner_status and runner_status.get("checkpoint_path") == record.path:
                running_html = (
                    "<div class='running-check-banner'>"
                    "<span class='badge running'>Running</span>"
                    f"<span>{h(_running_check_label(runner_status))}</span></div>"
                )
            return (
                f"<section class='checkpoint-review'><div class='actions'>"
                f"<a href='{back}'>Back to board</a><a href='{story}'>Open parent story</a></div>"
                f"<p class='muted'>{h(entry.milestone.replace('-', ' ').title())} · "
                f"{h(entry.story.title)}</p><h2>{h(display_title)}</h2>"
                + _story_status_block(record.status)
                + running_html
                + _summary_snippet(
                    record.built_summary, record.how_summary, record.verified_commit
                )
                + _build_command_box(record.path, phase)
                + action_panel
                + checkpoint_preview_panel(project, selected)
                + checkpoint_pull_request(record.pull_request)
                + _builds_on_chips(project, record.path, record.builds_on)
                + f"<nav aria-label='Checkpoint sections'>{links}</nav></section>"
                + (f"<div class='checkpoint-review'>{content}</div>" if content else "")
                + f"<p class='muted'><code>{h(record.path)}</code></p>"
            )
    raise KeyError(selected)


KANBAN_LANES = {
    "todo": "To do",
    "active": "In progress",
    "review": "Awaiting review",
    "accepted": "Accepted",
}


def kanban_view(project: Path, query: dict[str, str]) -> str:
    delivery = read_markdown_delivery(project)
    runner_status = _read_runner_status(project)
    active_runner_path = (
        str(runner_status.get("checkpoint_path"))
        if runner_status and runner_status.get("checkpoint_path")
        else None
    )
    milestone = query.get("milestone", "")
    story = query.get("delivery_story", "")
    lanes: dict[str, list[str]] = {lane: [] for lane in KANBAN_LANES}
    for entry in delivery.stories:
        if milestone and entry.milestone != milestone:
            continue
        if story and entry.story.path != story:
            continue
        milestone_title = entry.milestone.replace("-", " ").title()
        parent = url(view="stories", live=query.get("live")) + "#" + h(entry.story.path)
        records = {record.path: record for record in entry.checkpoints}
        for number, title, status, outcome, result, path in _checkpoint_rows(entry):
            record = records.get(path)
            phase, badge = delivery_phase(status)
            lane = {"blocked": "active"}.get(phase, phase)
            if lane not in lanes:
                lane = "todo"
            is_running = bool(runner_status and path and path == active_runner_path)
            running_badge = (
                f" <span class='badge running'>{h(_running_check_label(runner_status))}</span>"
                if is_running and runner_status
                else ""
            )
            lanes[lane].append(
                f"<li class='kanban-card'><p class='kanban-meta'>{h(milestone_title)}"
                f" · Checkpoint {number:02d}</p><h4>{h(title)}</h4>"
                f"<a class='kanban-story' href='{parent}'>{h(entry.story.title)}</a>"
                f"<span class='badge {phase}' title='{h(status)}'>{badge}</span>"
                + running_badge
                + (
                    _summary_snippet(
                        record.built_summary, record.how_summary, record.verified_commit
                    )
                    if record
                    else ""
                )
                + _build_command_box(path, phase)
                + (
                    _builds_on_chips(project, path, record.builds_on)
                    if record and record.builds_on
                    else ""
                )
                + (checkpoint_pull_request(record.pull_request) if record else "")
                + (
                    f"<a class='checkpoint-open' href='{
                        url(
                            **(
                                query
                                | {
                                    'view': 'checkpoint',
                                    'checkpoint': path,
                                }
                            )
                        )
                    }'>Open checkpoint</a>"
                    if path
                    else checkpoint_details(outcome, result, path)
                )
                + "</li>"
            )

    def options(values: dict[str, str], selected: str) -> str:
        return "".join(
            f"<option value='{h(value)}'{' selected' if value == selected else ''}>"
            f"{h(title)}</option>"
            for value, title in values.items()
        )

    milestones = {
        entry.milestone: entry.milestone.replace("-", " ").title() for entry in delivery.stories
    }
    stories = {entry.story.path: entry.story.title for entry in delivery.stories}
    filters = (
        "<form method='get' action='/' class='kanban-filters'>"
        "<input type='hidden' name='view' value='pipeline'>"
        + ("<input type='hidden' name='live' value='1'>" if query.get("live") == "1" else "")
        + "<label>Milestone <select name='milestone'><option value=''>All milestones</option>"
        + options(milestones, milestone)
        + "</select></label><label>Story <select name='delivery_story'>"
        "<option value=''>All stories</option>"
        + options(stories, story)
        + "</select></label><button type='submit'>Apply filters</button>"
        + f"<a href='{url(view='pipeline', live=query.get('live'))}'>Clear filters</a></form>"
    )
    columns = "".join(
        f"<section class='kanban-lane {lane}' aria-labelledby='lane-{lane}'>"
        f"<h3 id='lane-{lane}'>{title} <span>{len(lanes[lane])}</span></h3>"
        + (
            f"<ul>{''.join(lanes[lane])}</ul>"
            if lanes[lane]
            else "<p class='muted'>No checkpoints</p>"
        )
        + "</section>"
        for lane, title in KANBAN_LANES.items()
    )
    total_cards = sum(len(items_list) for items_list in lanes.values())
    kpi_strip = (
        "<div class='kpi-strip'>"
        f"<div class='kpi-card'><span class='kpi-val'>{total_cards}</span>"
        "<span class='kpi-lbl'>Total checkpoints</span></div>"
        f"<div class='kpi-card'><span class='kpi-val'>{len(lanes['todo'])}</span>"
        "<span class='kpi-lbl'>To do</span></div>"
        f"<div class='kpi-card active'><span class='kpi-val'>{len(lanes['active'])}</span>"
        "<span class='kpi-lbl'>In progress</span></div>"
        f"<div class='kpi-card review'><span class='kpi-val'>{len(lanes['review'])}</span>"
        "<span class='kpi-lbl'>Awaiting review</span></div>"
        f"<div class='kpi-card accepted'><span class='kpi-val'>{len(lanes['accepted'])}</span>"
        "<span class='kpi-lbl'>Accepted</span></div>"
        "</div>"
        if total_cards
        else ""
    )
    top_banner = ""
    if runner_status and not active_runner_path:
        top_banner = (
            "<div class='running-check-banner'>"
            "<span class='badge running'>Running</span>"
            f"<span>{h(_running_check_label(runner_status))}</span></div>"
        )
    return (
        "<section class='kanban'><h2>Checkpoint board</h2>"
        "<p class='muted'>Live status from your saved delivery records.</p>"
        + top_banner
        + kpi_strip
        + (filters if delivery.stories else "")
        + f"<div class='kanban-columns'>{columns}</div></section>"
    )


def markdown_delivery_view(
    project: Path,
    *,
    graph: bool = False,
    milestone: str | None = None,
    zoom: str = "normal",
    query: dict[str, str] | None = None,
) -> str:
    delivery = read_markdown_delivery(project, milestone)
    records = {
        project / checkpoint.path: checkpoint
        for story in delivery.stories
        for checkpoint in story.checkpoints
    }
    milestones: dict[str, list[str]] = {}
    outstanding = []
    checkpoint_count = 0
    for entry in delivery.stories:
        anchor = h(entry.story.path)
        rows = []
        story_done = 0
        story_total = 0
        for number, title, status, outcome, result, path in _checkpoint_rows(entry):
            checkpoint_count += 1
            story_total += 1
            phase, badge = delivery_phase(status)
            if phase == "accepted":
                story_done += 1
            if phase in {"active", "review", "blocked"}:
                outstanding.append(
                    f"<li><a href='#{anchor}'>{h(title)}</a> "
                    f"<span class='badge {phase}'>{badge}</span></li>"
                )
            detail = ""
            if path or not graph:
                detail = (
                    f"<a class='checkpoint-open' href='{url(view='checkpoint', checkpoint=path)}'>"
                    "Open checkpoint</a>"
                    if path
                    else checkpoint_details(outcome, result, path)
                )
            if path and (record := records.get(project / path)):
                detail += _summary_snippet(
                    record.built_summary, record.how_summary, record.verified_commit
                )
                if graph and record.builds_on:
                    detail += _builds_on_chips(project, path, record.builds_on)
            rows.append(
                f"<li class='checkpoint {phase}'>"
                f"<span class='checkpoint-number'>{number:02d}</span><div>"
                f"<strong>{h(title)}</strong>{detail}</div>"
                f"<span class='badge {phase}' title='{h(status)}'>{badge}</span></li>"
            )
        checkpoint_list = (
            f"<ol class='checkpoints'>{''.join(rows)}</ol>"
            if rows
            else "<p class='muted'>No checkpoints outlined yet.</p>"
        )
        progress_html = (
            f"<div class='progress-row'>"
            f"<progress class='ody-progress' value='{story_done}' max='{story_total}'></progress>"
            f"<span>{story_done}/{story_total} accepted</span></div>"
            if story_total and not graph
            else ""
        )
        milestones.setdefault(entry.milestone, []).append(
            f"<article id='{anchor}' class='delivery-story'><h4>{h(entry.story.title)}</h4>"
            f"{_story_status_block(entry.story.status)}{progress_html}{checkpoint_list}"
            "</article>"
        )
    if not milestones:
        return "<section><h2>Delivery plan</h2><p>No delivery stories found.</p></section>"
    groups = "".join(
        f"<details class='delivery-milestone' open>"
        f"<summary><h3>{h(name.replace('-', ' ').title())}</h3></summary>"
        + "".join(cards)
        + "</details>"
        for name, cards in milestones.items()
    )
    focus = ""
    if not graph:
        focus = (
            "<aside class='delivery-focus'><h3>Needs attention</h3>"
            + (
                f"<ul>{''.join(outstanding)}</ul>"
                if outstanding
                else "<p>No checkpoints recorded as in progress, blocked, or awaiting review.</p>"
            )
            + "</aside>"
        )
    svg_panel = ""
    if graph:
        legend = (
            "<div class='graph-legend'>"
            "<span><i class='legend-dot accepted'></i>Accepted / Approved</span>"
            "<span><i class='legend-dot active'></i>In progress</span>"
            "<span><i class='legend-dot review'></i>Awaiting review</span>"
            "<span><i class='legend-dot blocked'></i>Blocked</span>"
            "<span><i class='legend-dot planned'></i>Planned / Outline</span>"
            "</div>"
        )
        svg_panel = (
            legend
            + _zoom_bar(query or {"view": "graph", "milestone": milestone or ""})
            + render_delivery_svg(
                delivery.stories,
                project,
                phase_fn=delivery_phase,
                url_fn=url,
                rows_fn=_checkpoint_rows,
                zoom=zoom,
            )
        )
    heading = "Story graph" if graph else "Delivery plan"
    explanation = (
        "<p class='muted'>Click any checkpoint node to open it. "
        "Teal arrows show <strong>Builds on</strong> prerequisites.</p>"
        if graph
        else (
            f"<p class='muted'>{len(delivery.stories)} stories · {checkpoint_count} checkpoints</p>"
        )
    )
    return (
        f"<section class='delivery {'delivery-map' if graph else ''}'><h2>{heading}</h2>"
        + explanation
        + svg_panel
        + focus
        + groups
        + (
            "<details><summary>Progress and next action</summary>"
            f"<pre>{h(delivery.progress)}</pre></details>"
            if delivery.progress and not graph
            else ""
        )
        + "</section>"
    )


def _step_phase(linked_work) -> str:
    if not linked_work:
        return "planned"
    phases = [delivery_phase(item.status.replace("_", " "))[0] for item in linked_work]
    if any(p == "blocked" or i.status.casefold().startswith("on hold")
           for p, i in zip(phases, linked_work, strict=True)):
        return "blocked"
    if all(p == "accepted" for p in phases):
        return "accepted"
    if any(p == "review" for p in phases):
        return "review"
    if any(p in {"active", "accepted", "approved"} for p in phases):
        return "active"
    return "planned"


def feature_map_view(project: Path, store: ProjectStore, query: dict[str, str]) -> str:
    delivery = read_delivery_with_feature_maps(project, store, query.get("milestone") or None)
    content = ["<section class='journey'><h2>Feature map</h2>"]
    features = sorted({
        path.parent.name for path in (project / "delivery").glob("*/FEATURE-MAP.json")
        if path.is_file() and path.resolve() == path
    })
    active_view = query.get("view", "feature")
    if features:
        options = []
        for name in ["", *features]:
            target = url(
                view=active_view,
                map="feature" if active_view == "graph" else "",
                milestone=name,
                live=query.get("live"),
            )
            current = str(name == (query.get("milestone") or "")).lower()
            options.append(f"<a href='{target}' aria-current='{current}'>{h(name or 'All')}</a>")
        content.append("<nav aria-label='Features'>" + "".join(options) + "</nav>")
    if not delivery.feature_maps:
        content.append(
            "<p class='muted'>No feature map saved yet. Run <code>/ody/plan</code> to create "
            "a <code>FEATURE-MAP.json</code>.</p>"
        )
    for feature in delivery.feature_maps:
        anchors = [h(f"journey-{feature.milestone}-{step.id}") for step in feature.steps]
        step_phases = [_step_phase(step.linked_work) for step in feature.steps]
        done_count = sum(1 for p in step_phases if p == "accepted")
        total_steps = len(feature.steps)
        content.append(
            f"<div class='journey-intro'><h3>{h(feature.title)}</h3>"
            f"<p>{h(feature.outcome)}</p>"
            "<div class='progress-row'>"
            f"<progress class='ody-progress' value='{done_count}' max='{total_steps}'></progress>"
            f"<span>{done_count} of {total_steps} steps done</span></div></div>"
        )
        index = "".join(
            f"<a href='#{anchor}'>{number}. {h(step.action)}</a>"
            for number, (anchor, step) in enumerate(zip(anchors, feature.steps, strict=True), 1)
        )
        content.append(f"<nav class='journey-index' aria-label='Journey steps'>{index}</nav>")
        content.append("<ol class='journey-steps' role='list'>")
        for number, (anchor, step, s_phase) in enumerate(
            zip(anchors, feature.steps, step_phases, strict=True), 1
        ):
            marker = "✓" if s_phase == "accepted" else str(number)
            content.append(
                f"<li class='journey-step' id='{anchor}'>"
                f"<span class='journey-number {s_phase}' aria-hidden='true'>{marker}</span>"
                f"<div class='journey-card'><h4>{h(step.action)}</h4>"
                "<dl class='journey-outcomes'>"
                f"<div><dt>What you should see</dt><dd>{h(step.expected)}</dd></div>"
                f"<div><dt>How to try it</dt><dd>{h(step.proof)}</dd></div></dl>"
            )
            work = []
            for entry in step.linked_work:
                title = h(entry.title)
                if entry.checkpoint_path:
                    href = url(view="checkpoint", checkpoint=entry.checkpoint_path)
                elif entry.story_path:
                    href = url(view="stories") + "#" + h(entry.story_path)
                elif entry.story_id:
                    href = url(view="stories", story=entry.story_id)
                else:
                    href = ""
                if href:
                    title = f"<a href='{href}'>{title}</a>"
                phase, short = delivery_phase(entry.status.replace("_", " "))
                badge = entry.status if phase == "other" else short
                if entry.status.casefold().startswith("on hold"):
                    phase, badge = "blocked", "On hold"
                builds_on_html = _builds_on_chips(
                    project, entry.checkpoint_path or "", entry.builds_on
                )
                summary_html = _summary_snippet(
                    entry.built_summary, entry.how_summary, entry.verified_commit
                )
                work.append(
                    f"<div class='work-main'>{title}{builds_on_html}{summary_html}</div>"
                    f"<span class='badge {phase}' title='{h(entry.status)}'>{h(badge)}</span>"
                )
            content.append(
                "<div class='journey-work'><h5>Work behind this step</h5>"
                + items(work, "No story or checkpoint linked yet.")
                + "</div>"
            )
            layers = [
                f"<strong>{name}</strong> — {h(value)}"
                for name, value in (
                    ("Database", step.engineering.database),
                    ("Backend", step.engineering.backend),
                    ("Frontend", step.engineering.frontend),
                )
                if value
            ]
            if layers:
                content.append(
                    "<details class='journey-engineering'><summary>Engineering details</summary>"
                    + items(layers, "")
                    + "</details>"
                )
            if step.later:
                content.append(
                    f"<p class='journey-later'><strong>Later</strong> — {h(step.later)}</p>"
                )
            content.append("</div></li>")
        content.append("</ol>")
    content.extend(f"<p>{h(error)}</p>" for error in delivery.feature_map_errors)
    return "".join(content) + "</section>"


def render(
    project: Path,
    store: ProjectStore,
    query: dict[str, str],
    *,
    _legacy: bool = False,
    action_token: str | None = None,
) -> str:
    summary = store.get_summary()
    if Path(summary.repository_root).resolve() != project:
        raise ProjectMismatchError("Database belongs to a different project.")
    view = query.get("view", "pipeline")
    if view not in TABS and view != "checkpoint" and not (_legacy and view == "approvals"):
        view = "pipeline"

    live = query.get("live") == "1"
    history = _legacy and view == "approvals" and query.get("history") == "1"
    query = {
        key: query[key]
        for key in (
            "draft",
            "story",
            "page",
            "live",
            "milestone",
            "delivery_story",
            "checkpoint",
            "notice",
            "map",
            "all_tabs",
            "zoom",
        )
        if key in query
    }
    if history:
        query["history"] = "1"
    try:
        offset = (max(1, min(int(query.get("page", "1")), 1_000_000)) - 1) * PAGE_SIZE
    except ValueError:
        offset = 0

    stories = EngineeringQueries(store).list_records(
        RecordKind.STORY, limit=PAGE_SIZE, offset=offset if view == "graph" else 0
    )
    if _legacy:
        proposals = list_proposal_page(
            store,
            status=ProposalStatus.WITHDRAWN if history else None,
            limit=PAGE_SIZE,
            offset=offset if view != "graph" else 0,
            exclude_withdrawn=True,
            delivery_stories=view == "stories",
        )
        details = [] if view == "stories" else proposal_details(store, proposals)
    else:
        details = []
        proposals = ProposalListPage(
            proposals=[],
            total=0,
            limit=PAGE_SIZE,
            offset=offset,
            graph_revision=summary.graph_revision,
        )
    has_native = (not _legacy) and bool(list_native_delivery_story_ids(store, 1, 0))
    show_all_tabs = _legacy or has_native or query.get("all_tabs") == "1"
    visible_keys = (
        list(TABS.keys())
        if show_all_tabs
        else [k for k in ("pipeline", "feature", "graph") if k in TABS]
        + ([view] if view in {"delivery", "stories"} else [])
    )
    tabs = [
        f'<a href="{url(view=key, live=query.get("live"), all_tabs=query.get("all_tabs"))}" '
        f'aria-current="{"page" if key == view else "false"}">{h(TABS[key])}</a>'
        for key in visible_keys
    ]
    if not _legacy and not has_native:
        toggle_tabs_href = url(
            view=view,
            live=query.get("live"),
            all_tabs="" if show_all_tabs else "1",
        )
        toggle_tabs_label = "Compact tabs" if show_all_tabs else "Show all tabs"
        tabs.append(f'<a class="tab-toggle" href="{toggle_tabs_href}">{toggle_tabs_label}</a>')
    query["view"] = view
    if _legacy and view == "pipeline":
        content = pipeline(project, store, summary, details, stories, query.get("live"))
    elif view == "checkpoint":
        content = checkpoint_review_view(project, query, action_token=action_token)
    elif view == "pipeline":
        content = kanban_view(project, query)
    elif view == "delivery":
        content = markdown_delivery_view(project)
    elif view == "stories":
        if "story" in query:
            story_id = UUID(query["story"])
            from .application.native_delivery import NativeDeliveryError

            try:
                story = get_native_delivery_story(store, story_id)
            except NativeDeliveryError:
                if not _legacy:
                    raise KeyError(story_id) from None
                story = get_delivery_story(store, story_id)

            back = url(view="stories", live=query.get("live"))
            content = (
                f'<section><p><a href="{back}">All stories</a></p>'
                + delivery_story_card(store, story)
                + "</section>"
            )
        else:
            native_ids = (
                tuple(entry.proposal_id for entry in proposals.proposals)
                if _legacy
                else list_native_delivery_story_ids(store, PAGE_SIZE + 1, offset)
            )
            load_story = get_delivery_story if _legacy else get_native_delivery_story
            cards = [
                delivery_story_summary(load_story(store, story_id), query.get("live"))
                for story_id in native_ids[:PAGE_SIZE]
            ]
            markdown = read_markdown_delivery(project).stories if not _legacy else []
            content = markdown_delivery_view(project) if markdown else ""
            if cards or not markdown:
                next_page = url(**(query | {"page": offset // PAGE_SIZE + 2}))
                content += (
                    "<section><h2>Stories</h2>"
                    "<p>Open one story to see what the owner gets, how to test it, "
                    "and the checkpoints that build it.</p>"
                    + ("".join(cards) if cards else "<p>No delivery stories saved yet.</p>")
                    + (
                        f'<a href="{next_page}">Next page</a>'
                        if len(native_ids) > PAGE_SIZE
                        else ""
                    )
                    + "</section>"
                )
    elif view == "approvals":
        switch = url(view="approvals", live=query.get("live"), history=None if history else "1")
        switch_label = "Back to proposals" if history else "View withdrawn proposals"
        heading = "Withdrawn proposals" if history else "Proposals and owner approvals"
        content = (
            f'<section><h2>{heading}</h2><p><a href="{switch}">{switch_label}</a></p>'
            + "".join(proposal_card(project, detail, query.get("live")) for detail in details)
            + ("<p>No saved proposals yet.</p>" if not details else "")
            + pagination(query, proposals, offset)
            + "</section>"
        )
    elif view == "feature" or (view == "graph" and query.get("map") == "feature"):
        content = feature_map_view(project, store, query)
    else:
        if (
            _legacy
            and "draft" in query
            and not any(str(p.proposal_id) == query["draft"] for p in details)
        ):
            try:
                details.append(get_proposal_detail(store, UUID(query["draft"])))
            except (ValueError, ProposalStoreError):
                pass
        approved_graph = story_graph(store, stories, query) + pagination(query, stories, offset)
        proposed_graph = draft_graph(details, query) if _legacy else ""
        if not _legacy and read_markdown_delivery(project).stories:
            delivery_map = markdown_delivery_view(
                project,
                graph=True,
                milestone=query.get("milestone"),
                zoom=query.get("zoom", "normal"),
                query=query,
            )
            kg_panel = (
                f"<section class='kg-section'><h3>Knowledge graph "
                f"(SQLite · rev {summary.graph_revision})</h3>"
                + approved_graph
                + "</section>"
                if stories.total
                else ""
            )
            content = delivery_map + kg_panel
        else:
            content = (
                "<section><h2>Story graph</h2>"
                + (
                    proposed_graph + approved_graph
                    if "draft" in query
                    else approved_graph + proposed_graph
                )
                + "</section>"
            )

    if view == "graph" and not _legacy:
        milestone_names = sorted(
            {entry.milestone for entry in read_markdown_delivery(project).stories}
        )
        if len(milestone_names) > 1:
            opts = []
            for name in ["", *milestone_names]:
                href = url(
                    view="graph",
                    map=query.get("map", ""),
                    milestone=name,
                    live=query.get("live"),
                )
                current = "true" if name == (query.get("milestone") or "") else "false"
                opts.append(
                    f"<a href='{href}' aria-current='{current}'>{h(name or 'All milestones')}</a>"
                )
            content = "<nav aria-label='Milestones'>" + "".join(opts) + "</nav>" + content

    nav_query = {k: v for k, v in query.items() if k not in {"token", "notice"}}
    refresh = '<meta http-equiv="refresh" content="20">' if live else ""
    toggle = url(**(nav_query | {"live": "" if live else "1"}))
    toggle_label = "Pause auto-refresh" if live else "Auto-refresh every 20s"
    count_label = {
        "stories": "Delivery stories",
    }.get(view, "Withdrawn proposals" if history else "Active and approved proposals")
    checked = datetime.now().astimezone().strftime("%H:%M:%S %Z")
    mode_label = "Local · actions enabled" if action_token else "Local · read-only"
    technical_status = (
        mode_label
        if view == "stories"
        else f"{mode_label} · schema {summary.schema_version} "
        f"· graph rev {summary.graph_revision} · Read at {checked}"
    )
    counts = (
        f"Stories {proposals.total}"
        if view == "stories"
        else f"Approved stories {stories.total} · {count_label} {proposals.total}"
    )
    meta_line = h(technical_status) if not _legacy else f"{h(technical_status)} · {h(counts)}"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ODy Engineering Board</title>{refresh}<style>{STYLE}</style></head>
<body><main class="{"kanban-shell" if view == "pipeline" else ""}">
<header><div class="header-brand"><h1>{h(summary.project)} Engineering Board</h1>
<p class="header-meta">{meta_line}</p></div>
<div class="actions">
<a href="{url(**nav_query)}">Refresh now</a><a href="{toggle}">{toggle_label}</a></div>
</header><nav aria-label="Board views">{"".join(tabs)}</nav>{content}</main></body></html>"""


def make_handler(
    project: Path, store: ProjectStore, *, action_token: str | None = None
) -> type[BaseHTTPRequestHandler]:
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
                authenticated, set_cookie = is_valid_session(
                    action_token,
                    query_token=query.get("token"),
                    cookie_header=self.headers.get("Cookie"),
                )
                active_token = action_token if authenticated else None
                if request.path == "/brief":
                    if query.get("kind") == "proposal":
                        self.send_error(
                            404, "Proposal briefs are available only in archived state."
                        )
                        return
                    content_type = "text/plain; charset=utf-8"
                    body = read_brief(project, store, query).encode("utf-8")
                else:
                    content_type = "text/html; charset=utf-8"
                    body = render(
                        project, store, query, action_token=active_token
                    ).encode("utf-8")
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
            if set_cookie and action_token:
                self.send_header(
                    "Set-Cookie",
                    f"{SESSION_COOKIE}={action_token}; HttpOnly; SameSite=Strict; Path=/",
                )
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                "form-action 'self'; base-uri 'none'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            authority = f"127.0.0.1:{self.server.server_port}"
            request = urlsplit(self.path)
            if request.path != "/action":
                self.send_error(404)
                return
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400, "Invalid Content-Length header.")
                return
            raw_body = self.rfile.read(min(max(content_length, 0), 16_385))
            status_code, message, headers = handle_action_post(
                project,
                action_token=action_token,
                host=self.headers.get("Host"),
                origin=self.headers.get("Origin"),
                authority=authority,
                cookie_header=self.headers.get("Cookie"),
                raw_body=raw_body,
                state_path=store.database_path,
            )
            if status_code >= 400:
                self.send_error(status_code, message)
                return
            self.send_response(status_code)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def log_request(self, code="-", size="-"):
            if str(code).startswith("5"):
                super().log_request(code, size)

    return BoardHandler


def create_server(
    project: Path,
    store: ProjectStore,
    port: int,
    *,
    action_token: str | None = None,
) -> ThreadingHTTPServer:
    if not 0 <= port <= 65535:
        raise BoardError("The board port must be between 0 and 65535.")

    try:
        return ThreadingHTTPServer(
            ("127.0.0.1", port), make_handler(project, store, action_token=action_token)
        )
    except OSError as error:
        raise BoardError(f"Cannot listen on port {port}: {error}.") from error


def _board_address(server: ThreadingHTTPServer, *, token: str | None = None) -> str:
    base = f"http://127.0.0.1:{server.server_port}/?live=1"
    return f"{base}&token={token}" if token else base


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


def run_board(
    *,
    project: Path | None,
    state: Path | None,
    port: int,
    open_browser: bool,
    enable_actions: bool = False,
) -> None:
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

    action_token = secrets.token_urlsafe(32) if enable_actions else None
    server = create_server(registered_root, store, port, action_token=action_token)
    with server:
        address = _board_address(server, token=action_token)
        print(f"ODy board at {address} · Ctrl+C to stop", flush=True)
        if enable_actions:
            print("Owner approval actions enabled for this session token only.", flush=True)
        if open_browser:
            try:
                webbrowser.open(address, new=2)
            except webbrowser.Error:
                print("Open the URL above in your browser.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nODy board stopped.", flush=True)
