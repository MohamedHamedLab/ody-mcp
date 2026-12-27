"""Read the delivery records maintained by a project's OpenCode workflow."""

import re
from pathlib import Path

from pydantic import BaseModel


class DeliveryRecord(BaseModel):
    path: str
    title: str
    status: str
    outcome: str
    result: str
    builds_on: str = ""
    pull_request: str = ""
    built_summary: str = ""
    how_summary: str = ""
    verified_commit: str = ""


class CheckpointOutline(BaseModel):
    number: int
    title: str
    outcome: str
    display_title: str = ""


class MarkdownStory(BaseModel):
    milestone: str
    story: DeliveryRecord
    checkpoints: list[DeliveryRecord]
    outlines: list[CheckpointOutline] = []


class MarkdownDelivery(BaseModel):
    progress: str
    stories: list[MarkdownStory]


def _read(path: Path) -> str:
    # A record must live in this project's delivery tree, including its parents.
    if path.resolve() != path or not path.is_file():
        return ""
    with path.open(encoding="utf-8") as source:
        return source.read(64_000)


def read_checkpoint_sections(project: Path, record: DeliveryRecord) -> list[tuple[str, str]]:
    root = project.resolve()
    path = root / record.path
    if not path.is_relative_to(root / "delivery"):
        return []
    parts = re.split(r"^## ([^\n]+)\n", _read(path), flags=re.M)
    return list(zip(parts[1::2], parts[2::2], strict=True))


def _section(markdown: str, title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\s*\n(.*?)(?=^## |\Z)", markdown, re.M | re.S)
    return match[1].strip()[:4000] if match else ""


def _result_field(result: str, *labels: str) -> str:
    for label in labels:
        match = re.search(rf"^(?:- )?\*\*{re.escape(label)}\*\* — (.+)$", result, re.M)
        if match:
            return match.group(1).strip()
    return ""


def _record(root: Path, path: Path) -> DeliveryRecord | None:
    markdown = _read(path)
    title = re.match(r"^# (.+)$", markdown, re.M)
    status = re.search(r"^\*\*Status\*\* — (.+)$", markdown, re.M)
    if not title or not status:
        return None
    dependency = re.search(r"^(?:- )?\*\*Builds on\*\* — (.+)$", markdown, re.M)
    pull_request = re.search(r"^\*\*Pull request\*\* — (\S+)$", markdown, re.M)
    result = _section(markdown, "Result")
    return DeliveryRecord(
        path=path.relative_to(root).as_posix(),
        title=title[1],
        status=status[1].strip(),
        outcome=_section(markdown, "By the end of this checkpoint")
        or _section(markdown, "What the user gets"),
        result=result,
        builds_on=dependency[1].strip() if dependency else "",
        pull_request=pull_request[1] if pull_request else "",
        built_summary=_result_field(result, "Built", "What"),
        how_summary=_result_field(result, "How"),
        verified_commit=_result_field(result, "Verified commit").strip("`"),
    )


def _checkpoint_outlines(markdown: str) -> list[CheckpointOutline]:
    section = _section(markdown, "Checkpoints in order")
    numbered = re.compile(r"^(\d+)\. \*\*(.+?)\*\* — (.*(?:\n[ \t]+[^\n]+)*)", re.M)
    if entries := list(numbered.finditer(section)):
        return [
            CheckpointOutline(number=int(number), title=title, outcome=" ".join(body.split()))
            for number, title, body in (entry.groups() for entry in entries)
        ]
    return [
        CheckpointOutline(number=int(number), title=title, outcome="", display_title=title)
        for number, title in re.findall(r"^### Checkpoint (\d+) — (.+)$", section, re.M)
    ]


def read_markdown_delivery(project: Path, milestone: str | None = None) -> MarkdownDelivery:
    project = project.resolve()
    delivery = project / "delivery"
    stories = []
    for path in sorted(delivery.glob("*/*/STORY.md")):
        name = path.parent.parent.name
        if milestone is not None and name != milestone:
            continue
        story = _record(project, path)
        if story is None:
            continue
        checkpoints = []
        for child in sorted(path.parent.glob("[0-9][0-9]-*.md")):
            record = _record(project, child)
            if record is not None:
                checkpoints.append(record)
        stories.append(
            MarkdownStory(
                milestone=name,
                story=story,
                checkpoints=checkpoints,
                outlines=_checkpoint_outlines(_read(path)),
            )
        )
    return MarkdownDelivery(
        progress=_read(delivery / "PROGRESS.md"),
        stories=stories,
    )
