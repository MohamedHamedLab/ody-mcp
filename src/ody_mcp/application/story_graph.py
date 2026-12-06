from collections import Counter
from uuid import UUID

from pydantic import BaseModel

from ..domain.evidence import SourceCommit
from ..migrations import get_schema_version
from ..store import ProjectStore
from .queries import EngineeringQueries, StoryContext
from .verification_status import ProgressStatus, RecordProgress, record_progress


class StoryGraph(BaseModel):
    context: StoryContext
    source_commit: SourceCommit | None
    evidence_available: bool
    status: ProgressStatus
    record_counts: dict[ProgressStatus, int]
    progress: list[RecordProgress]
    mermaid: str


_STATUS_LABELS = {
    ProgressStatus.PASSED: "Recorded checks passed",
    ProgressStatus.FAILED: "Check failed",
    ProgressStatus.BLOCKED: "Verification blocked",
    ProgressStatus.IMPLEMENTATION_RECORDED: "Implementation recorded",
    ProgressStatus.NO_EVIDENCE: "No evidence",
    ProgressStatus.EVIDENCE_OUT_OF_SCOPE: "Evidence for another revision or commit",
    ProgressStatus.EVIDENCE_UNAVAILABLE: "Evidence storage unavailable",
    ProgressStatus.COMMIT_REQUIRED: "Choose a commit",
    ProgressStatus.INCOMPLETE_SPECIFICATION: "Missing requirements or behaviors",
    ProgressStatus.INCOMPLETE_VERIFICATION: "Verification incomplete",
}

_MERMAID_ENTITIES = str.maketrans({char: f"#{ord(char)};" for char in '"#&<>[]{}`\\'})


def _story_status(
    context: StoryContext,
    counts: Counter[ProgressStatus],
    evidence_available: bool,
    source_commit: SourceCommit | None,
) -> ProgressStatus:
    if counts[ProgressStatus.FAILED]:
        return ProgressStatus.FAILED
    if counts[ProgressStatus.BLOCKED]:
        return ProgressStatus.BLOCKED
    if not context.requirements or not context.behaviors:
        return ProgressStatus.INCOMPLETE_SPECIFICATION
    if not evidence_available:
        return ProgressStatus.EVIDENCE_UNAVAILABLE
    if source_commit is None:
        return ProgressStatus.COMMIT_REQUIRED
    if counts[ProgressStatus.PASSED] == len(context.requirements) + len(
        context.behaviors
    ):
        return ProgressStatus.PASSED
    return ProgressStatus.INCOMPLETE_VERIFICATION


def _render_mermaid(
    context: StoryContext,
    story_status: ProgressStatus,
    progress: list[RecordProgress],
    source_commit: SourceCommit | None,
) -> str:
    statuses = {item.record_id: item.status for item in progress}
    statuses[context.story.id] = story_status
    lines = [
        "flowchart LR",
        f"    %% Engineering graph revision {context.graph_revision}",
    ]
    if source_commit is not None:
        lines.append(f"    %% Source commit {source_commit}")
    for record in (
        context.story,
        *context.requirements,
        *context.behaviors,
        *context.decisions,
    ):
        title = " ".join(record.title.split()).translate(_MERMAID_ENTITIES)
        label = f"{record.kind.value.capitalize()} · {title}"
        status = statuses.get(record.id)
        if status is None:
            style = "decision"
        else:
            label += f" · {_STATUS_LABELS[status]}"
            if record.id == context.story.id and source_commit is not None:
                label += f" · commit {source_commit[:12]}"
            style = {
                ProgressStatus.PASSED: "passed",
                ProgressStatus.FAILED: "failed",
                ProgressStatus.BLOCKED: "blocked",
            }.get(status, "pending")
        lines.append(f'    n{record.id.hex}["{label}"]:::{style}')
    for relationship in context.relationships:
        label = relationship.kind.value.replace("_", " ")
        lines.append(
            f"    n{relationship.source.id.hex} -->|{label}| n{relationship.target.id.hex}"
        )
    lines.extend(
        (
            "    classDef passed fill:#dcfce7,stroke:#15803d,color:#14532d",
            "    classDef failed fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d",
            "    classDef blocked fill:#fef3c7,stroke:#b45309,color:#78350f",
            "    classDef pending fill:#f1f5f9,stroke:#64748b,color:#0f172a",
            "    classDef decision fill:#ede9fe,stroke:#6d28d9,color:#4c1d95",
        )
    )
    return "\n".join(lines)


def get_story_graph(
    store: ProjectStore, story_id: UUID, source_commit: SourceCommit | None = None
) -> StoryGraph:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        context = EngineeringQueries.load_story(connection, story_id)
        evidence_available = get_schema_version(connection) >= 6
        records = [*context.requirements, *context.behaviors]
        progress = [
            record_progress(connection, record, source_commit, evidence_available)
            for record in records
        ]

    visible_ids = {story_id, *(record.id for record in (*records, *context.decisions))}
    context.relationships = [
        relationship
        for relationship in context.relationships
        if relationship.source.id in visible_ids
        and relationship.target.id in visible_ids
    ]
    record_counts = Counter(item.status for item in progress)
    status = _story_status(context, record_counts, evidence_available, source_commit)
    return StoryGraph(
        context=context,
        source_commit=source_commit,
        evidence_available=evidence_available,
        status=status,
        record_counts=dict(record_counts),
        progress=progress,
        mermaid=_render_mermaid(context, status, progress, source_commit),
    )
