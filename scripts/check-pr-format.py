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


def check_format(markdown: str, *, title: str | None = None) -> list[str]:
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
    if title is not None:
        words = re.findall(r"\S+", title)
        if not 3 <= len(words) <= 12 or len(title) > 75:
            issues.append("Use a title of 3–12 words and at most 75 characters.")
        if re.match(r"^(sam |story |checkpoint |c\d+[: ])", title, re.I):
            issues.append("Lead the title with the behavior, not the delivery label.")
        prose = re.sub(r"\]\([^)]+\)", "]", markdown)
        if len(prose.split()) > 175:
            issues.append("Keep the PR body to 175 words. Link detailed evidence.")
        if not 1 <= len(steps) - 1 <= 3:
            issues.append("Use one to three solution steps.")
        if any(len(BULLET.findall(step)) > 2 for step in steps[1:]):
            issues.append("Use at most two short bullets per solution step.")
        if not sections[SECTIONS[2]].startswith("1. "):
            issues.append("Start verification with numbered steps the reviewer can try.")
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("body", type=Path)
    parser.add_argument("--title", help="Check the exact title and body before publication.")
    args = parser.parse_args()
    try:
        text = args.body.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        parser.exit(1, f"{error}\n")
    if issues := check_format(text, title=args.title):
        for issue in issues:
            print(f"- {issue}")
        return 1
    print(f"PR format passed: {args.body}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
