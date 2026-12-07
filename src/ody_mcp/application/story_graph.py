from collections import Counter
from uuid import UUID

from pydantic import BaseModel

from ..domain.evidence import SourceCommit
from ..migrations import get_schema_version
from ..store import ProjectStore
from .queries import EngineeringQueries, StoryContext
from .verification_status import (
    RecordProgress,
    VerificationStatus,
    aggregate_status,
    record_progress,
)


class StoryGraph(BaseModel):
    context: StoryContext
    source_commit: SourceCommit | None
    evidence_available: bool
    status: VerificationStatus
    record_counts: dict[VerificationStatus, int]
    progress: list[RecordProgress]
    mermaid: str


_STATUS_LABELS = {
    VerificationStatus.NOT_VERIFIED: "Not verified",
    VerificationStatus.PARTIALLY_VERIFIED: "Partially verified",
    VerificationStatus.FAILED: "Check failed",
    VerificationStatus.VERIFIED: "Verified",
    VerificationStatus.BLOCKED: "Verification blocked",
    VerificationStatus.STALE: "Evidence for another revision or commit",
}

_STATUS_STYLES = {
    VerificationStatus.VERIFIED: "passed",
    VerificationStatus.FAILED: "failed",
    VerificationStatus.BLOCKED: "blocked",
    VerificationStatus.PARTIALLY_VERIFIED: "partial",
    VerificationStatus.STALE: "stale",
    VerificationStatus.NOT_VERIFIED: "pending",
}

_MERMAID_ENTITIES = str.maketrans({char: f"#{ord(char)};" for char in '"#&<>[]{}`\\'})


def _render_mermaid(
    context: StoryContext,
    story_status: VerificationStatus,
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
            style = _STATUS_STYLES[status]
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
            "    classDef partial fill:#e0f2fe,stroke:#0369a1,color:#0c4a6e",
            "    classDef stale fill:#fae8ff,stroke:#a21caf,color:#701a75",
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
    status = aggregate_status(progress)
    return StoryGraph(
        context=context,
        source_commit=source_commit,
        evidence_available=evidence_available,
        status=status,
        record_counts=dict(record_counts),
        progress=progress,
        mermaid=_render_mermaid(context, status, progress, source_commit),
    )
