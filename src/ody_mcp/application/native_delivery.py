"""Version and approve delivery stories directly in the engineering graph."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict

from ..domain.delivery import DeliveryStoryPlan, NativeScopeApproval, StoryText, Title
from ..domain.implementation import ImplementationScopeArgumentError, normalise_repository_path
from ..domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    RecordKind,
    Requirement,
    RequirementKind,
    UserStory,
)
from ..domain.relationships import RecordReference, Relationship, RelationshipKind
from ..knowledge_store import insert_record_revision
from ..relationship_store import insert_relationship
from ..store import ProjectStore, _read_graph_revision, require_schema_version


class NativeDeliveryError(ImplementationScopeArgumentError):
    """An exact delivery story revision could not be saved or approved."""


class RequirementDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Title
    kind: RequirementKind
    statement: StoryText


class NativeStoryPlan(DeliveryStoryPlan):
    new_requirements: tuple[RequirementDraft, ...] = ()
    requirement_ids: tuple[UUID, ...] = ()
    decision_ids: tuple[UUID, ...] = ()


class NativeStory(BaseModel):
    id: UUID
    revision: int
    base_graph_revision: int
    digest: str
    plan: NativeStoryPlan
    status: Literal["draft", "approved"]
    approved_by: str | None = None
    approved_at: datetime | None = None
    approved_graph_revision: int | None = None


def _digest(story_id: UUID, revision: int, base_graph_revision: int, payload: str) -> str:
    data = json.dumps(
        [str(story_id), revision, base_graph_revision, json.loads(payload)],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(data.encode()).hexdigest()


def load_native_story(connection: sqlite3.Connection, story_id: UUID) -> NativeStory:
    row = connection.execute(
        """
        SELECT r.*, a.approved_by, a.approved_at, a.graph_revision
        FROM native_delivery_story_revisions r
        LEFT JOIN native_delivery_story_approvals a USING (story_id, revision)
        WHERE r.story_id = ?
        ORDER BY r.revision DESC LIMIT 1
        """,
        (str(story_id),),
    ).fetchone()
    if row is None:
        raise NativeDeliveryError("Delivery story not found.")
    digest = _digest(story_id, row["revision"], row["base_graph_revision"], row["payload"])
    if digest != row["digest"]:
        raise NativeDeliveryError("The saved story does not match its digest.")
    return NativeStory(
        id=story_id,
        revision=row["revision"],
        base_graph_revision=row["base_graph_revision"],
        digest=digest,
        plan=NativeStoryPlan.model_validate_json(row["payload"]),
        status="approved" if row["approved_by"] else "draft",
        approved_by=row["approved_by"],
        approved_at=row["approved_at"],
        approved_graph_revision=row["graph_revision"],
    )


def native_scope_approval(
    connection: sqlite3.Connection, story_id: UUID
) -> NativeScopeApproval | None:
    if (
        connection.execute(
            "SELECT 1 FROM native_delivery_story_approvals WHERE story_id = ?", (str(story_id),)
        ).fetchone()
        is None
    ):
        return None
    story = load_native_story(connection, story_id)
    if (
        story.approved_by is None
        or story.approved_at is None
        or story.approved_graph_revision != story.base_graph_revision + 1
    ):
        raise NativeDeliveryError("The native story's approval does not match its graph revision.")
    return NativeScopeApproval(
        id=uuid5(story.id, f"approval:{story.revision}"),
        story_id=story.id,
        story_revision=story.revision,
        story_digest=story.digest,
        approved_by=story.approved_by,
        approved_at=story.approved_at,
        base_graph_revision=story.base_graph_revision,
        applied_graph_revision=story.approved_graph_revision,
    )


def get_native_story(store: ProjectStore, story_id: UUID) -> NativeStory:
    with store.connect(require_schema=True) as connection:
        require_schema_version(connection, feature="Native delivery stories", minimum=22)
        return load_native_story(connection, story_id)


def save_native_story(
    store: ProjectStore,
    plan: DeliveryStoryPlan,
    *,
    expected_graph_revision: int,
    story_id: UUID | None = None,
    expected_revision: int | None = None,
) -> NativeStory:
    if (story_id is None) != (expected_revision is None):
        raise NativeDeliveryError("Pass the story ID and expected revision together.")
    paths = tuple(normalise_repository_path(path) for path in plan.allowed_paths)
    if len(paths) != len(set(paths)):
        raise NativeDeliveryError("Story allowed paths must be unique.")
    linked_plan = NativeStoryPlan.model_validate(plan.model_dump())
    for links in (linked_plan.requirement_ids, linked_plan.decision_ids):
        if len(links) != len(set(links)):
            raise NativeDeliveryError("Story record links must be unique.")
    titles = [requirement.title.casefold() for requirement in linked_plan.new_requirements]
    if len(titles) != len(set(titles)):
        raise NativeDeliveryError("New requirement titles must be unique.")
    payload = linked_plan.model_copy(update={"allowed_paths": paths}).model_dump_json()
    with store.connect(require_schema=True) as connection:
        require_schema_version(connection, feature="Native delivery stories", minimum=22)
        connection.execute("BEGIN IMMEDIATE")
        if _read_graph_revision(connection) != expected_graph_revision:
            raise NativeDeliveryError("The graph changed. Read the current graph before saving.")
        revision = 1
        if story_id is not None:
            previous = load_native_story(connection, story_id)
            if previous.status == "approved" or previous.revision != expected_revision:
                raise NativeDeliveryError("Only the current unapproved draft can be revised.")
            revision = previous.revision + 1
        else:
            story_id = uuid4()
        digest = _digest(story_id, revision, expected_graph_revision, payload)
        connection.execute(
            "INSERT INTO native_delivery_story_revisions VALUES (?, ?, ?, ?, ?)",
            (str(story_id), revision, expected_graph_revision, payload, digest),
        )
        return load_native_story(connection, story_id)


def _record_story(
    connection: sqlite3.Connection, story: NativeStory, graph_revision: int
) -> tuple[UUID, ...]:
    plan = story.plan
    record = UserStory(
        id=story.id,
        revision=1,
        title=plan.title,
        actor=plan.actor,
        need=plan.outcome,
        benefit=plan.benefit,
    )
    insert_record_revision(connection, record, expected_revision=0, graph_revision=graph_revision)
    story_ref = RecordReference(id=story.id, kind=record.kind)
    record_ids = [record.id]
    requirements = list(plan.requirement_ids)
    for draft in plan.new_requirements:
        requirement = Requirement(
            id=uuid5(story.id, f"requirement-record:{draft.title.casefold()}"),
            revision=1,
            title=draft.title,
            requirement_kind=draft.kind,
            statement=draft.statement,
        )
        insert_record_revision(
            connection, requirement, expected_revision=0, graph_revision=graph_revision
        )
        requirements.append(requirement.id)
        record_ids.append(requirement.id)
    for requirement_id in requirements:
        insert_relationship(
            connection,
            Relationship(
                id=uuid5(story.id, f"requirement:{requirement_id}"),
                source=story_ref,
                target=RecordReference(id=requirement_id, kind=RecordKind.REQUIREMENT),
                kind=RelationshipKind.SATISFIES,
            ),
            graph_revision=graph_revision,
        )
    for decision_id in plan.decision_ids:
        insert_relationship(
            connection,
            Relationship(
                id=uuid5(story.id, f"decision:{decision_id}"),
                source=RecordReference(id=decision_id, kind=RecordKind.DECISION),
                target=story_ref,
                kind=RelationshipKind.CONSTRAINS,
            ),
            graph_revision=graph_revision,
        )
    for index, step in enumerate(plan.checkpoints):
        step_id = uuid5(story.id, step.title)
        record_ids.append(step_id)
        checks = [step.check]
        if index == len(plan.checkpoints) - 1 and plan.end_to_end_check != step.check:
            checks.append(plan.end_to_end_check)
        behavior = Behavior(
            id=step_id,
            revision=1,
            title=step.title,
            statement=step.outcome,
            acceptance_criteria=tuple(
                AcceptanceCriterion(id=uuid5(step_id, str(position)), statement=check)
                for position, check in enumerate(checks)
            ),
        )
        insert_record_revision(
            connection, behavior, expected_revision=0, graph_revision=graph_revision
        )
        insert_relationship(
            connection,
            Relationship(
                id=uuid5(step_id, "belongs-to-story"),
                source=RecordReference(id=step_id, kind=behavior.kind),
                target=story_ref,
                kind=RelationshipKind.BELONGS_TO,
            ),
            graph_revision=graph_revision,
        )

    return tuple(record_ids)


def approve_native_story(
    store: ProjectStore,
    story_id: UUID,
    revision: int,
    *,
    expected_digest: str,
    approver: str,
    baseline_commit: str | None = None,
    allow_dirty: bool = False,
) -> NativeStory:
    """Apply the exact reviewed story to the graph in one transaction."""
    approver = approver.strip()
    if not approver:
        raise NativeDeliveryError("An approver is required.")
    with store.connect(require_schema=True) as connection:
        require_schema_version(connection, feature="Native delivery stories", minimum=22)
        connection.execute("BEGIN IMMEDIATE")
        story = load_native_story(connection, story_id)
        if story.revision != revision or story.digest != expected_digest:
            raise NativeDeliveryError("The story changed. Review its current revision.")
        if story.status == "approved":
            return story

        graph_revision = _read_graph_revision(connection)
        if graph_revision != story.base_graph_revision:
            raise NativeDeliveryError("The graph changed. Review and save a new draft revision.")
        next_revision = graph_revision + 1
        record_ids = _record_story(connection, story, next_revision)
        connection.execute(
            "UPDATE metadata SET value = ? WHERE key = 'graph_revision'", (next_revision,)
        )
        connection.execute(
            "INSERT INTO native_delivery_story_approvals VALUES (?, ?, ?, ?, ?)",
            (str(story_id), revision, next_revision, approver, datetime.now(UTC).isoformat()),
        )
        connection.executemany(
            "INSERT INTO native_delivery_story_graph_records VALUES (?, 1, ?)",
            ((str(record_id), str(story_id)) for record_id in record_ids),
        )
        if baseline_commit is not None:
            from ..implementation_store import (
                _current_scope,
                _project_repository_root,
                authorize_implementation_in_connection,
            )
            from ..integrations.git import resolve_commit

            if resolve_commit(_project_repository_root(connection), "HEAD") != baseline_commit:
                raise NativeDeliveryError("Git HEAD changed after story review.")
            execution_scope = {
                "baseline_commit": baseline_commit,
                "allowed_paths": story.plan.allowed_paths,
            }
            for step in story.plan.checkpoints:
                scope = _current_scope(
                    connection,
                    story.id,
                    story.revision,
                    (uuid5(story.id, step.title),),
                    execution_scope,
                )
                authorize_implementation_in_connection(
                    connection,
                    scope,
                    approver,
                    execution_scope=execution_scope,
                    allow_dirty=allow_dirty,
                )
        return load_native_story(connection, story_id)
