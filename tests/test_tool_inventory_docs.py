"""The tool inventory document must agree with the registered server surface."""

import asyncio
import re
from pathlib import Path

from ody_mcp.server import build_server

INVENTORY_PATH = Path(__file__).resolve().parent.parent / "docs" / "tool-inventory.md"

NAME_PATTERN = re.compile(r"^- `([a-z][a-z0-9_]*)`", flags=re.MULTILINE)
COUNT_PATTERN = re.compile(r"(\d+)\s+tools")


def _document_text() -> str:
    return INVENTORY_PATH.read_text(encoding="utf-8")


def _registered_names(project_store) -> set[str]:
    server = build_server(project_store)
    return {tool.name for tool in asyncio.run(server.list_tools())}


def _documented_names(text: str) -> list[str]:
    return NAME_PATTERN.findall(text)


def test_every_registered_tool_is_documented(project_store):
    text = _document_text()
    documented = set(_documented_names(text))
    registered = _registered_names(project_store)

    missing = sorted(registered - documented)

    assert missing == [], f"Registered tools missing from the inventory: {missing}"


def test_every_documented_name_is_registered_and_unique(project_store):
    text = _document_text()
    documented = _documented_names(text)
    registered = _registered_names(project_store)

    unknown = sorted(set(documented) - registered)
    duplicates = sorted({name for name in documented if documented.count(name) > 1})

    assert unknown == [], f"Documented names with no registered tool: {unknown}"
    assert duplicates == [], f"Duplicated documented tool names: {duplicates}"


def test_opening_line_count_matches_the_registry(project_store):
    text = _document_text()
    first_line = text.splitlines()[0]
    match = COUNT_PATTERN.search(first_line)
    registered = _registered_names(project_store)

    assert match is not None, "The opening line does not state the tool count."
    assert int(match.group(1)) == len(registered)
    assert int(match.group(1)) == 42
