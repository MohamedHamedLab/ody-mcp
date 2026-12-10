"""Check the required structure of an Ody pull request description."""

import argparse
import re
from pathlib import Path

SECTIONS = (
    "Problem and outcome",
    "How the solution works",
    "How to verify it",
    "Handoff and review status",
)
OUTCOME_LABELS = ("Problem today", "Feature", "After this PR")
BULLET = re.compile(r"^\s*[-*] \S", re.M)
HEADING = re.compile(r"^## (\S.*?)\s*$", re.M)
FENCED_BLOCK = re.compile(r"^```[^\n]*\n.*?^```\s*$", re.M | re.S)


def check_format(markdown: str) -> list[str]:
    markdown = re.sub(r"<!--.*?-->", "", markdown, flags=re.S)
    markdown = FENCED_BLOCK.sub("", markdown)
    headings = list(HEADING.finditer(markdown))
    names = [heading[1] for heading in headings if heading[1] in SECTIONS]
    if names != list(SECTIONS):
        return ["Use these required headings once, in order: " + ", ".join(SECTIONS)]

    sections = {}
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(markdown)
        sections[heading[1]] = markdown[heading.end():end].strip()

    issues = []
    for name in SECTIONS:
        if not sections[name]:
            issues.append(f"Fill in {name}.")
    outcome = sections[SECTIONS[0]]
    for label in OUTCOME_LABELS:
        pattern = rf"^- \*\*{re.escape(label)}\*\* — (\S[^\n]*)$"
        values = re.findall(pattern, outcome, re.M)
        if len(values) != 1 or values[0].startswith("["):
            issues.append(f"Write one concrete **{label}** bullet under {SECTIONS[0]}.")

    solution = sections[SECTIONS[1]]
    steps = re.split(r"^### \d+\. \S[^\n]*$", solution, flags=re.M)
    if len(steps) == 1:
        issues.append("Use numbered action headings under How the solution works.")
    elif any(not BULLET.search(step) for step in steps[1:]):
        issues.append("Give each solution step at least one explanatory bullet.")

    if not BULLET.search(sections[SECTIONS[2]]):
        issues.append("List the observed or pending verification as bullets.")
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("body", type=Path)
    args = parser.parse_args()
    try:
        text = args.body.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        parser.exit(1, f"{error}\n")
    if issues := check_format(text):
        for issue in issues:
            print(f"- {issue}")
        return 1
    print(f"PR format passed: {args.body}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
