"""Every command the documentation tells the owner to run must exist."""

import re
from pathlib import Path

from ody_mcp.cli import _build_parser

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = (
    ROOT / "README.md",
    ROOT / "AGENTS.md",
    ROOT / "WORKING-WITH-ODY.md",
    *sorted((ROOT / "docs").glob("*.md")),
)

COMMAND_PATTERN = re.compile(r"(?<![\w/.-])ody-mcp\s+([a-z][a-z0-9-]*)")


def _cli_commands() -> set[str]:
    parser = _build_parser()
    action = next(action for action in parser._actions if action.dest == "command")
    return set(action.choices)


def test_every_documented_command_exists():
    commands = _cli_commands()
    unknown = [
        f"{document.relative_to(ROOT)}:{line_number}: {match.group(0)}"
        for document in DOCUMENTS
        for line_number, line in enumerate(
            document.read_text(encoding="utf-8").splitlines(), start=1
        )
        for match in COMMAND_PATTERN.finditer(line)
        if match.group(1) not in commands
    ]

    assert unknown == [], (
        "Documentation names ody-mcp commands the CLI parser does not define:\n"
        + "\n".join(unknown)
    )
