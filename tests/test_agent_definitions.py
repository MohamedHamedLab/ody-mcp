"""The reusable agent definitions must describe the server that exists.

These checks are static and deliberately narrow. The human-only command check
is a heuristic over line content: it proves that every such mention sits near
the words "human", "owner" or "never", not that an agent cannot run the
command. The OpenCode policy and the operator remain the cooperating controls.
"""

import asyncio
import re
from pathlib import Path

from ody_mcp.profiles import PROFILE_NAMES
from ody_mcp.server import build_server

AGENTS_DIR = Path(__file__).resolve().parent.parent / ".opencode" / "agents"

ODY_TOOL = re.compile(r"\body_([a-z][a-z0-9_]*)\b")
BACKTICKED = re.compile(r"`([^`]+)`")
TOOL_NAME = re.compile(
    r"^(get|list|search|analyze|draft|revise|validate|withdraw|record|register"
    r"|start|complete|attach|check|compare|update)_[a-z0-9_]+$"
)
PROFILE_HEADING = re.compile(r"^## Operating profile\s*$", re.MULTILINE)
NEXT_HEADING = re.compile(r"^## ", re.MULTILINE)
HUMAN_ONLY_COMMAND = re.compile(
    r"(?<![\w-])(authorize-implementation|revoke-implementation|approve-checkpoint"
    r"|accept-implementation|approve)(?![\w-])",
    re.IGNORECASE,
)
QUALIFIER = ("human", "owner", "never")


def _agent_files() -> list[Path]:
    return sorted(AGENTS_DIR.glob("*.md"))


def _registered_tools(project_store) -> set[str]:
    server = build_server(project_store)
    return {tool.name for tool in asyncio.run(server.list_tools())}


def _mentions(text: str) -> set[str]:
    names = set(ODY_TOOL.findall(text))
    for token in BACKTICKED.findall(text):
        token = token.strip()
        if TOOL_NAME.match(token):
            names.add(token)
    return names


def _profile_section(text: str) -> str | None:
    match = PROFILE_HEADING.search(text)
    if match is None:
        return None
    rest = text[match.end() :]
    following = NEXT_HEADING.search(rest)
    return rest if following is None else rest[: following.start()]


def test_agent_definition_directory_exists():
    assert _agent_files(), f"No agent definitions found under {AGENTS_DIR}"


def test_agent_tool_mentions_are_registered(project_store):
    registered = _registered_tools(project_store)
    unknown: list[str] = []
    for path in _agent_files():
        text = path.read_text(encoding="utf-8")
        for name in sorted(_mentions(text)):
            if name not in registered:
                unknown.append(f"{path.name}: {name}")
    assert unknown == [], (
        "Agents reference tools that are not registered: " + ", ".join(unknown)
    )


def test_each_agent_declares_one_operating_profile():
    failures: list[str] = []
    for path in _agent_files():
        text = path.read_text(encoding="utf-8")
        section = _profile_section(text)
        if section is None:
            failures.append(f"{path.name}: no '## Operating profile' section")
            continue
        found = {name for name in PROFILE_NAMES if re.search(rf"\b{name}\b", section)}
        if len(found) != 1:
            failures.append(f"{path.name}: expected one profile, found {sorted(found)}")
    assert failures == [], "; ".join(failures)


def test_human_only_commands_are_only_mentioned_with_a_human_qualifier():
    failures: list[str] = []
    for path in _agent_files():
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            if HUMAN_ONLY_COMMAND.search(line) is None:
                continue
            lowered = line.lower()
            if not any(word in lowered for word in QUALIFIER):
                failures.append(f"{path.name}:{number}: {line.strip()}")
    assert failures == [], (
        "Human-only commands mentioned without 'human', 'owner' or 'never' "
        "on the same line (heuristic check): " + "; ".join(failures)
    )
