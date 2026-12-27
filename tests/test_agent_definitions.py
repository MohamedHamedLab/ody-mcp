"""The reusable agent and skill definitions must describe the server that exists.

These checks are static and deliberately narrow. The human-only command check
is a heuristic over line content: it proves that every such mention sits near
the words "human", "owner" or "never", not that an agent cannot run the
command. The skill checks parse frontmatter statically and resolve only skill
permissions declared as `skill` actions; skill names mentioned in prose are not
resolved. The OpenCode policy and the operator remain the cooperating controls.
"""

import asyncio
import re
from pathlib import Path

from ody_mcp.profiles import PROFILE_NAMES, tools_for_profile
from ody_mcp.server import build_server

AGENTS_DIR = Path(__file__).resolve().parent.parent / ".opencode" / "agents"
SKILLS_DIR = Path(__file__).resolve().parent.parent / ".opencode" / "skills"
FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
NAME_LINE = re.compile(r"^name:\s*(\S+)\s*$", re.MULTILINE)
DESCRIPTION_LINE = re.compile(r"^description:\s*(.*)$", re.MULTILINE)
SKILL_PERMISSION = re.compile(
    r"- action: skill\s*\n\s+resource: \"?([A-Za-z0-9_-]+)\"?", re.MULTILINE
)

ODY_TOOL = re.compile(r"\body_([a-z][a-z0-9_]*)\b")
BACKTICKED = re.compile(r"`([^`]+)`")
TOOL_NAME = re.compile(
    r"^(get|list|search|analyze|draft|revise|validate|withdraw|record|register"
    r"|start|complete|attach|check|compare|update|verify)_[a-z0-9_]+$"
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


def _skill_files() -> list[Path]:
    return sorted(SKILLS_DIR.glob("*/SKILL.md"))


def _frontmatter(text: str) -> str | None:
    match = FRONTMATTER.match(text)
    return match.group(1) if match else None


def _description(front: str) -> str:
    match = DESCRIPTION_LINE.search(front)
    if match is None:
        return ""
    parts = [match.group(1).strip()]
    for line in front[match.end() :].splitlines():
        if line.startswith((" ", "\t")):
            parts.append(line.strip())
        elif line.strip():
            break
    return " ".join(part for part in parts if part).strip()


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
    assert unknown == [], "Agents reference tools that are not registered: " + ", ".join(unknown)


def test_agent_tool_mentions_exist_in_workflow_profile():
    workflow = tools_for_profile("workflow")
    missing: list[str] = []
    for path in _agent_files():
        text = path.read_text(encoding="utf-8")
        for name in sorted(_mentions(text)):
            if name not in workflow:
                missing.append(f"{path.name}: {name}")
    assert missing == [], "Agents reference tools missing from workflow profile: " + ", ".join(
        missing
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


def test_every_skill_directory_has_a_valid_skill_file():
    directories = sorted(path for path in SKILLS_DIR.iterdir() if path.is_dir())
    assert directories, f"No skills found under {SKILLS_DIR}"

    failures: list[str] = []
    for directory in directories:
        path = directory / "SKILL.md"
        if not path.is_file():
            failures.append(f"{directory.name}: missing SKILL.md")
            continue
        front = _frontmatter(path.read_text(encoding="utf-8"))
        if front is None:
            failures.append(f"{directory.name}: missing frontmatter")
            continue
        name = NAME_LINE.search(front)
        if name is None or name.group(1) != directory.name:
            failures.append(f"{directory.name}: name does not match directory")
        if not _description(front):
            failures.append(f"{directory.name}: empty description")

    assert failures == [], "; ".join(failures)


def test_agent_skill_references_exist():
    skill_names = {path.parent.name for path in _skill_files()}
    failures: list[str] = []
    for path in _agent_files():
        text = path.read_text(encoding="utf-8")
        for reference in SKILL_PERMISSION.findall(text):
            if reference not in skill_names:
                failures.append(f"{path.name}: {reference}")

    assert failures == [], "Agent files reference skills that do not exist: " + ", ".join(failures)


def test_skill_files_reference_registered_tools(project_store):
    registered = _registered_tools(project_store)
    unknown: list[str] = []
    for path in _skill_files():
        text = path.read_text(encoding="utf-8")
        for name in sorted(_mentions(text)):
            if name not in registered:
                unknown.append(f"{path.name}: {name}")

    assert unknown == [], "Skill files reference tools that are not registered: " + ", ".join(
        unknown
    )
