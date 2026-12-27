"""Sync Markdown delivery records into the SQLite Knowledge Graph automatically."""

import re
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict

from ..domain.knowledge import AcceptanceCriterion, Behavior, KnowledgeRecord, RecordKind, UserStory
from ..domain.relationships import RecordReference, Relationship, RelationshipKind
from ..knowledge_store import RecordNotFoundError, insert_record_revision, load_record
from ..relationship_store import (
    DependencyCycleError,
    DuplicateRelationshipError,
    MissingReferenceError,
    insert_relationship,
)
from ..store import ProjectStore, _read_graph_revision
from .markdown_delivery import read_markdown_delivery

_LINK_PATTERN = re.compile(r"\[[^\]]+\]\(([^)\s]+)\)")


class KnowledgeSyncResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    graph_revision: int
    stories_synced: int
    checkpoints_synced: int
    relationships_added: int
    changed: bool


def _story_id(story_path: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"ody:md:story:{story_path}")


def _checkpoint_id(checkpoint_path: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"ody:md:checkpoint:{checkpoint_path}")


def _criterion_id(checkpoint_path: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"ody:md:criterion:{checkpoint_path}")


def _relationship_id(source_id: UUID, kind: RelationshipKind, target_id: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"ody:md:rel:{source_id}:{kind.value}:{target_id}")


def sync_markdown_to_knowledge_graph(
    store: ProjectStore,
    project_root: Path | None = None,
) -> KnowledgeSyncResult:
    """Upsert ``delivery/`` stories, checkpoints, and ``Builds on`` links into SQLite."""
    if store.read_only:
        raise ValueError("Cannot sync knowledge graph on a read-only store.")

    root = (project_root or Path(store.get_summary().repository_root)).resolve()
    delivery = read_markdown_delivery(root)

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current_graph_rev = _read_graph_revision(connection)
        next_graph_rev = current_graph_rev + 1
        changed = False
        stories_synced = 0
        checkpoints_synced = 0
        relationships_added = 0

        def upsert_record(record_id: UUID, build) -> None:
            nonlocal changed
            try:
                existing: KnowledgeRecord | None = load_record(connection, record_id)
            except RecordNotFoundError:
                existing = None

            if existing is None:
                record = build(1)
                insert_record_revision(
                    connection, record, expected_revision=0, graph_revision=next_graph_rev
                )
                changed = True
                return

            candidate = build(existing.revision)
            if candidate.model_dump(exclude={"revision"}) != existing.model_dump(
                exclude={"revision"}
            ):
                updated = build(existing.revision + 1)
                insert_record_revision(
                    connection,
                    updated,
                    expected_revision=existing.revision,
                    graph_revision=next_graph_rev,
                )
                changed = True

        def ensure_relationship(
            source_id: UUID,
            source_kind: RecordKind,
            target_id: UUID,
            target_kind: RecordKind,
            kind: RelationshipKind,
        ) -> None:
            nonlocal changed, relationships_added
            if source_id == target_id:
                return
            rel = Relationship(
                id=_relationship_id(source_id, kind, target_id),
                source=RecordReference(id=source_id, kind=source_kind),
                target=RecordReference(id=target_id, kind=target_kind),
                kind=kind,
            )
            try:
                insert_relationship(connection, rel, graph_revision=next_graph_rev)
            except (DuplicateRelationshipError, DependencyCycleError, MissingReferenceError):
                return
            relationships_added += 1
            changed = True

        checkpoint_ids_by_path: dict[Path, UUID] = {}
        for entry in delivery.stories:
            sid = _story_id(entry.story.path)
            story_need = (entry.story.outcome or entry.story.title).strip()[:500]
            story_benefit = f"[{entry.milestone}] {entry.story.status}".strip()[:500]
            upsert_record(
                sid,
                lambda rev, _sid=sid, _title=entry.story.title, _need=story_need,
                _benefit=story_benefit: UserStory(
                    id=_sid,
                    revision=rev,
                    title=_title,
                    actor="Owner",
                    need=_need,
                    benefit=_benefit,
                ),
            )
            stories_synced += 1

            for cp in entry.checkpoints:
                cid = _checkpoint_id(cp.path)
                checkpoint_ids_by_path[(root / cp.path).resolve()] = cid
                parts = [f"[{cp.status}] {cp.built_summary or cp.outcome or cp.title}".strip()]
                if cp.how_summary:
                    parts.append(f"How: {cp.how_summary}")
                if cp.verified_commit:
                    parts.append(f"Commit: {cp.verified_commit[:8]}")
                statement = " — ".join(parts)[:1000]
                criterion_text = f"Status: {cp.status}" + (
                    f" ({cp.verified_commit[:8]})" if cp.verified_commit else ""
                )
                crit_id = _criterion_id(cp.path)
                upsert_record(
                    cid,
                    lambda rev, _cid=cid, _title=cp.title, _stmt=statement,
                    _crit_id=crit_id, _crit_text=criterion_text: Behavior(
                        id=_cid,
                        revision=rev,
                        title=_title,
                        statement=_stmt,
                        acceptance_criteria=(
                            AcceptanceCriterion(id=_crit_id, statement=_crit_text),
                        ),
                    ),
                )
                checkpoints_synced += 1
                ensure_relationship(
                    cid, RecordKind.BEHAVIOR, sid, RecordKind.STORY, RelationshipKind.BELONGS_TO
                )

        for entry in delivery.stories:
            for cp in entry.checkpoints:
                if not cp.builds_on:
                    continue
                cp_abs = (root / cp.path).resolve()
                source_cid = checkpoint_ids_by_path.get(cp_abs)
                if source_cid is None:
                    continue
                for link in _LINK_PATTERN.findall(cp.builds_on):
                    target_abs = (cp_abs.parent / link).resolve()
                    target_cid = checkpoint_ids_by_path.get(target_abs)
                    if target_cid is not None:
                        ensure_relationship(
                            source_cid,
                            RecordKind.BEHAVIOR,
                            target_cid,
                            RecordKind.BEHAVIOR,
                            RelationshipKind.DEPENDS_ON,
                        )

        final_graph_rev = next_graph_rev if changed else current_graph_rev
        if changed:
            connection.execute(
                "UPDATE metadata SET value = ? WHERE key = 'graph_revision'",
                (final_graph_rev,),
            )

    return KnowledgeSyncResult(
        graph_revision=final_graph_rev,
        stories_synced=stories_synced,
        checkpoints_synced=checkpoints_synced,
        relationships_added=relationships_added,
        changed=changed,
    )
