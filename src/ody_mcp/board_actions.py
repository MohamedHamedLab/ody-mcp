"""Optional session-token-protected Approve/Accept actions for the local board."""

import getpass
import hmac
import logging
import re
from html import escape
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from .application.knowledge_sync import sync_markdown_to_knowledge_graph
from .application.markdown_approvals import (
    accept_markdown_checkpoint,
    approve_markdown_checkpoint,
)
from .application.story_build_readiness import _field, checkpoint_plan_digest
from .store import ProjectStore

SESSION_COOKIE = "ody_session"
MAX_ACTION_BODY_BYTES = 16_384
logger = logging.getLogger(__name__)


def _h(value: object) -> str:
    return escape(str(value))


def extract_cookie_token(cookie_header: str | None) -> str | None:
    if not cookie_header:
        return None
    cookie = SimpleCookie()
    try:
        cookie.load(cookie_header)
    except Exception:
        return None
    morsel = cookie.get(SESSION_COOKIE)
    return morsel.value if morsel is not None else None


def is_valid_session(
    action_token: str | None,
    *,
    query_token: str | None = None,
    cookie_header: str | None = None,
) -> tuple[bool, bool]:
    """Return ``(authenticated, should_set_cookie)`` using constant-time comparison."""
    if not action_token:
        return False, False
    if query_token and hmac.compare_digest(query_token, action_token):
        return True, True
    cookie_token = extract_cookie_token(cookie_header)
    if cookie_token and hmac.compare_digest(cookie_token, action_token):
        return True, False
    return False, False


def render_checkpoint_action_panel(
    project: Path,
    checkpoint_path: str,
    status: str,
    result_text: str,
    *,
    action_token: str | None,
    notice: str = "",
) -> str:
    """Render Approve/Accept POST forms only when actions are enabled and authenticated."""
    notice_html = f"<p class='notice'><strong>{_h(notice)}</strong></p>" if notice else ""
    if not action_token:
        return notice_html

    status_lower = status.casefold()
    if status_lower.startswith("accepted"):
        return notice_html

    file_path = project.resolve() / checkpoint_path
    if file_path.resolve() != file_path or not file_path.is_file():
        return notice_html

    digest = checkpoint_plan_digest(file_path.read_text(encoding="utf-8"))
    verified_commit = _field(result_text, "Verified commit").strip("`")
    verified_digest = _field(result_text, "Verified plan digest").strip("`")
    approved_digest = _field(result_text, "Approved plan digest").strip("`")

    awaiting_acceptance = bool(verified_commit and verified_digest == digest) or bool(
        re.search(
            r"\b(awaiting review|implemented|candidate ready|ready for acceptance)\b",
            status_lower,
        )
    )
    actor_hint = _h(getpass.getuser())
    forms: list[str] = []
    if awaiting_acceptance:
        action = "accept"
        label = "Accept checkpoint"
        hint = (
            f"Verified commit: <code>{_h(verified_commit)}</code>"
            if verified_commit
            else "Records owner acceptance in this checkpoint."
        )
        forms.append(
            f"<form method='post' action='/action' class='owner-action'>"
            f"<input type='hidden' name='csrf_token' value='{_h(action_token)}'>"
            f"<input type='hidden' name='checkpoint' value='{_h(checkpoint_path)}'>"
            f"<input type='hidden' name='action' value='{action}'>"
            f"<label>Owner <input type='text' name='actor' placeholder='{actor_hint}'></label>"
            f"<label>Note <input type='text' name='note' placeholder='Optional note'></label>"
            f"<button type='submit'>{label}</button>"
            f"<span class='muted'>{hint}</span></form>"
        )
    elif approved_digest != digest:
        action = "approve"
        label = "Approve plan"
        hint = f"Plan digest: <code>{_h(digest[:12])}…</code>"
        forms.append(
            f"<form method='post' action='/action' class='owner-action'>"
            f"<input type='hidden' name='csrf_token' value='{_h(action_token)}'>"
            f"<input type='hidden' name='checkpoint' value='{_h(checkpoint_path)}'>"
            f"<input type='hidden' name='action' value='{action}'>"
            f"<label>Approver <input type='text' name='actor' placeholder='{actor_hint}'></label>"
            f"<label>Note <input type='text' name='note' placeholder='Optional note'></label>"
            f"<button type='submit'>{label}</button>"
            f"<span class='muted'>{hint}</span></form>"
        )

    if not forms:
        return notice_html
    return notice_html + "<div class='owner-actions'>" + "".join(forms) + "</div>"


def handle_action_post(
    project: Path,
    *,
    action_token: str | None,
    host: str | None,
    origin: str | None,
    authority: str,
    cookie_header: str | None,
    raw_body: bytes,
    state_path: Path | None = None,
) -> tuple[int, str, dict[str, str]]:
    """Validate CSRF/Origin/Host and apply one Markdown approval or acceptance."""
    if not action_token:
        return 405, "Actions are disabled on this read-only board.", {}

    if host != authority:
        return 403, "Forbidden host.", {}

    expected_origin = f"http://{authority}"
    if origin is not None and origin != expected_origin:
        return 403, "Forbidden origin.", {}

    if len(raw_body) > MAX_ACTION_BODY_BYTES:
        return 413, "Request body too large.", {}

    authenticated, _ = is_valid_session(action_token, cookie_header=cookie_header)
    if not authenticated:
        return 403, "Missing or invalid owner session cookie.", {}

    form = {
        key: values[-1]
        for key, values in parse_qs(raw_body.decode("utf-8", "replace"), max_num_fields=12).items()
    }
    csrf_token = form.get("csrf_token", "")
    if not csrf_token or not hmac.compare_digest(csrf_token, action_token):
        return 403, "Invalid CSRF token.", {}

    checkpoint_path = form.get("checkpoint", "")
    action = form.get("action", "")
    actor = form.get("actor", "").strip() or getpass.getuser()
    note = form.get("note", "").strip()

    try:
        if action == "approve":
            result = approve_markdown_checkpoint(
                project, checkpoint_path, approver=actor, note=note
            )
            notice = f"Approved by {result.actor} ({result.plan_digest[:12]}…)."
        elif action == "accept":
            result = accept_markdown_checkpoint(
                project, checkpoint_path, owner=actor, note=note
            )
            notice = f"Accepted by {result.actor}."
        else:
            return 400, "Unknown action.", {}
    except ValueError as error:
        return 400, str(error), {}

    if state_path is not None and state_path.is_file():
        try:
            sync_markdown_to_knowledge_graph(ProjectStore(state_path), project)
        except Exception:
            logger.warning("Knowledge Graph sync failed after board action.", exc_info=True)
            notice += " (Warning: Knowledge Graph sync failed; run ody-mcp sync to retry.)"

    location = "/?" + urlencode(
        {"view": "checkpoint", "checkpoint": result.checkpoint_path, "notice": notice}
    )
    return 303, "", {"Location": location}
