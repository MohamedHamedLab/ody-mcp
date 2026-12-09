"""Story-first delivery backed by Ody's existing revision and authorization ledger."""

import sqlite3
from typing import Literal
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel

from ..domain.delivery import DeliveryStoryPlan
from ..domain.implementation import (
    ImplementationContract,
    ImplementationScopeArgumentError,
    normalise_repository_path,
)
from ..domain.knowledge import AcceptanceCriterion, Behavior, UserStory
from ..domain.proposals import (
    AddRelationship,
    ChangeOperation,
    CreateRecord,
    OpenQuestion,
    ProposalRevision,
    ProposalStatus,
)
from ..domain.relationships import RecordReference, Relationship, RelationshipKind
from ..implementation_store import (
    _current_scope,
    _project_repository_root,
    authorize_implementation_in_connection,
    load_contract_document,
)
from ..integrations.git import resolve_commit
from ..migrations import get_schema_version
from ..proposal_store import load_proposal, load_revision, proposal_digest
from ..store import ProjectStore, require_schema_version
from .proposal_approval import approve_proposal_in_connection
from .proposal_drafting import draft_proposal, revise_proposal

StepStatus = Literal[
    "planned",
    "ready_to_plan",
    "proposed",
    "open",
    "in_progress",
    "blocked",
    "candidate_ready",
    "completed",
    "accepted",
    "authorization_needed",
]


class DeliveryStepState(BaseModel):
    title: str
    outcome: str
    criteria: tuple[AcceptanceCriterion, ...]
    status: StepStatus
    contract_id: UUID | None = None
    contract_revision: int | None = None
    checkpoint_id: UUID | None = None
    candidate_id: UUID | None = None
    accepted_commit: str | None = None
    latest_update: str | None = None


class DeliveryStory(BaseModel):
    id: UUID
    revision: int
    digest: str
    status: Literal["draft", "approved", "accepted", "withdrawn"]
    plan: DeliveryStoryPlan
    open_questions: tuple[OpenQuestion, ...]
    checkpoints: tuple[DeliveryStepState, ...]


def require_delivery_story(revision: ProposalRevision) -> DeliveryStoryPlan:
    if revision.delivery_story is None:
        raise ImplementationScopeArgumentError("The selected record is not a delivery story.")
    return revision.delivery_story


def _behaviors(revision: ProposalRevision) -> dict[str, Behavior]:
    return {
        op.record.title: op.record
        for op in revision.operations
        if isinstance(op, CreateRecord) and isinstance(op.record, Behavior)
    }


def _story_operations(
    plan: DeliveryStoryPlan,
    previous: ProposalRevision | None,
) -> tuple[ChangeOperation, ...]:
    previous_story = (
        next(
            (
                op.record
                for op in previous.operations
                if isinstance(op, CreateRecord) and isinstance(op.record, UserStory)
            ),
            None,
        )
        if previous is not None
        else None
    )
    prior_behaviors = _behaviors(previous) if previous is not None else {}
    story = UserStory(
        id=previous_story.id if previous_story is not None else uuid4(),
        revision=1,
        title=plan.title,
        actor=plan.actor,
        need=plan.outcome,
        benefit=plan.benefit,
    )
    operations: list[ChangeOperation] = [CreateRecord(record=story)]
    for index, step in enumerate(plan.checkpoints):
        prior = prior_behaviors.get(step.title)
        checks = [step.check]
        if index == len(plan.checkpoints) - 1 and plan.end_to_end_check != step.check:
            checks.append(plan.end_to_end_check)
        previous_ids = (
            {criterion.statement: criterion.id for criterion in prior.acceptance_criteria}
            if prior is not None
            else {}
        )
        behavior = Behavior(
            id=prior.id if prior is not None else uuid4(),
            revision=1,
            title=step.title,
            statement=step.outcome,
            acceptance_criteria=tuple(
                AcceptanceCriterion(id=previous_ids.get(check) or uuid4(), statement=check)
                for check in checks
            ),
        )
        operations.extend(
            (
                CreateRecord(record=behavior),
                AddRelationship(
                    relationship=Relationship(
                        id=uuid4(),
                        kind=RelationshipKind.BELONGS_TO,
                        source=RecordReference(id=behavior.id, kind=behavior.kind),
                        target=RecordReference(id=story.id, kind=story.kind),
                    )
                ),
            )
        )
    return tuple(operations)


def save_delivery_story(
    store: ProjectStore,
    plan: DeliveryStoryPlan,
    expected_graph_revision: int,
    *,
    story_id: UUID | None = None,
    expected_revision: int | None = None,
    open_questions: tuple[OpenQuestion, ...] = (),
) -> DeliveryStory:
    if (story_id is None) != (expected_revision is None):
        raise ImplementationScopeArgumentError("Pass story_id and expected_revision together.")
    paths = tuple(normalise_repository_path(path) for path in plan.allowed_paths)
    if len(paths) != len(set(paths)):
        raise ImplementationScopeArgumentError("Story allowed paths must be unique.")
    plan = plan.model_copy(update={"allowed_paths": paths})
    previous = None
    with store.connect(require_schema=True) as connection:
        require_schema_version(connection, feature="Story delivery", minimum=21)
        if story_id is not None:
            previous = load_revision(connection, story_id, expected_revision)
            require_delivery_story(previous)

    arguments = dict(
        title=plan.title,
        summary=plan.outcome,
        rationale=plan.approach,
        operations=_story_operations(plan, previous),
        open_questions=open_questions,
        expected_graph_revision=expected_graph_revision,
        delivery_story=plan,
    )
    if story_id is None:
        saved = draft_proposal(store, **arguments)
    else:
        saved = revise_proposal(
            store,
            story_id,
            expected_proposal_revision=expected_revision,
            **arguments,
        )
    return get_delivery_story(store, saved.proposal_id)


def approve_delivery_story(
    store: ProjectStore,
    story_id: UUID,
    revision: int,
    *,
    approver: str,
    expected_digest: str,
    baseline_commit: str,
    allow_dirty: bool = False,
) -> tuple[ImplementationContract, ...]:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        require_schema_version(connection, feature="Story delivery", minimum=21)
        saved = load_revision(connection, story_id, revision)
        plan = require_delivery_story(saved)
        outcome = approve_proposal_in_connection(
            connection,
            story_id,
            revision,
            approver=approver,
            expected_digest=expected_digest,
            for_delivery_story=True,
        )
        if not outcome.newly_applied:
            contracts = _step_contracts(connection, saved)
            return tuple(
                load_contract_document(connection, UUID(row["id"]), row["current_revision"])
                for row in contracts.values()
            )

        if resolve_commit(_project_repository_root(connection), "HEAD") != baseline_commit:
            raise ImplementationScopeArgumentError("Git HEAD changed after story review.")
        execution_scope = {
            "baseline_commit": baseline_commit,
            "allowed_paths": plan.allowed_paths,
        }
        return tuple(
            authorize_implementation_in_connection(
                connection,
                _current_scope(connection, story_id, revision, (behavior.id,), execution_scope),
                approver,
                execution_scope=execution_scope,
                allow_dirty=allow_dirty,
            )
            for behavior in _behaviors(saved).values()
        )


def _step_contracts(
    connection: sqlite3.Connection,
    revision: ProposalRevision,
) -> dict[str, sqlite3.Row]:
    rows = connection.execute(
        """
        SELECT id, current_revision,
               json_extract(payload, '$.scope.records[0].id') AS behavior_id
        FROM implementation_contracts
        WHERE proposal_id = ? AND json_array_length(payload, '$.scope.records') = 1
        ORDER BY rowid
        """,
        (str(revision.proposal_id),),
    )
    by_behavior: dict[str, sqlite3.Row] = {}
    for row in rows:
        by_behavior.setdefault(row["behavior_id"], row)
    return {
        title: by_behavior[str(record.id)]
        for title, record in _behaviors(revision).items()
        if str(record.id) in by_behavior
    }


def _step_checkpoint(connection: sqlite3.Connection, contract_id: str) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT c.id, c.status, c.candidate_id, i.candidate_commit AS accepted_commit,
            (SELECT e.body FROM implementation_checkpoint_events e
             WHERE e.checkpoint_id = c.id ORDER BY e.sequence DESC LIMIT 1) AS latest_update
        FROM implementation_checkpoints c
        LEFT JOIN implementation_acceptances a
            ON a.checkpoint_id = c.id AND a.candidate_id = c.candidate_id
        LEFT JOIN implementation_candidates i ON i.id = a.candidate_id
        WHERE c.contract_id = ? AND c.status != 'withdrawn'
        ORDER BY a.id IS NOT NULL DESC, c.created_at DESC, c.id DESC
        LIMIT 1
        """,
        (contract_id,),
    ).fetchone()


def native_delivery_steps(
    connection: sqlite3.Connection, story_id: UUID
) -> tuple[DeliveryStepState, ...]:
    from ..knowledge_store import load_record
    from .native_delivery import load_native_story

    story = load_native_story(connection, story_id)
    rows = connection.execute(
        """
        SELECT id, current_revision, json_extract(payload, '$.scope.records[0].id') AS behavior
        FROM implementation_contracts
        WHERE proposal_id = ? ORDER BY rowid
        """,
        (str(story_id),),
    )
    contracts = {row["behavior"]: row for row in rows}
    ready = story.status == "approved"
    steps = []
    for step in story.plan.checkpoints:
        behavior_id = uuid5(story_id, step.title)
        behavior = load_record(connection, behavior_id, 1)
        assert isinstance(behavior, Behavior)
        contract = contracts.get(str(behavior_id))
        checkpoint = _step_checkpoint(connection, contract["id"]) if contract else None
        accepted_commit = checkpoint["accepted_commit"] if checkpoint is not None else None
        status: StepStatus = "planned"
        if accepted_commit:
            status = "accepted"
        elif checkpoint:
            status = checkpoint["status"]
        elif ready:
            status = "ready_to_plan" if contract else "authorization_needed"
        if status != "accepted":
            ready = False
        steps.append(
            DeliveryStepState(
                title=step.title,
                outcome=step.outcome,
                criteria=behavior.acceptance_criteria,
                status=status,
                contract_id=contract["id"] if contract else None,
                contract_revision=contract["current_revision"] if contract else None,
                checkpoint_id=checkpoint["id"] if checkpoint else None,
                candidate_id=checkpoint["candidate_id"] if checkpoint else None,
                accepted_commit=accepted_commit,
                latest_update=checkpoint["latest_update"] if checkpoint else None,
            )
        )
    return tuple(steps)


def get_native_delivery_story(store: ProjectStore, story_id: UUID) -> DeliveryStory:
    from .native_delivery import load_native_story

    with store.connect(require_schema=True) as connection:
        require_schema_version(connection, feature="Native delivery stories", minimum=22)
        connection.execute("BEGIN")
        story = load_native_story(connection, story_id)
        if story.status == "approved":
            steps = native_delivery_steps(connection, story_id)
        else:
            steps = tuple(
                DeliveryStepState(
                    title=step.title, outcome=step.outcome, criteria=(), status="planned"
                )
                for step in story.plan.checkpoints
            )
        status = "accepted" if all(step.status == "accepted" for step in steps) else story.status
        return DeliveryStory(
            id=story.id,
            revision=story.revision,
            digest=story.digest,
            status=status,
            plan=story.plan,
            open_questions=(),
            checkpoints=steps,
        )


def list_native_delivery_story_ids(
    store: ProjectStore, limit: int, offset: int
) -> tuple[UUID, ...]:
    with store.connect(require_schema=True) as connection:
        if get_schema_version(connection) < 22:
            return ()
        rows = connection.execute(
            """
            SELECT story_id FROM native_delivery_story_revisions
            GROUP BY story_id ORDER BY max(rowid) DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        return tuple(UUID(row["story_id"]) for row in rows)


def is_delivery_contract(connection: sqlite3.Connection, contract_id: UUID | str) -> bool:
    if (
        get_schema_version(connection) >= 22
        and connection.execute(
            """
        SELECT 1 FROM implementation_contracts c
        JOIN native_delivery_story_approvals a ON a.story_id = c.proposal_id
        WHERE c.id = ?
        """,
            (str(contract_id),),
        ).fetchone()
        is not None
    ):
        return True
    return (
        connection.execute(
            """
        SELECT 1 FROM implementation_contracts c
        JOIN change_proposals p ON p.id = c.proposal_id
        JOIN change_proposal_revisions r
            ON r.proposal_id = p.id AND r.revision = p.current_revision
        WHERE c.id = ? AND json_type(r.payload, '$.delivery_story') = 'object'
        """,
            (str(contract_id),),
        ).fetchone()
        is not None
    )


def delivery_steps(
    connection: sqlite3.Connection,
    revision: ProposalRevision,
    *,
    approved: bool,
) -> tuple[DeliveryStepState, ...]:
    plan = require_delivery_story(revision)
    behaviors = _behaviors(revision)
    contracts = _step_contracts(connection, revision) if approved else {}
    steps = []
    ready = approved
    for step in plan.checkpoints:
        contract = contracts.get(step.title)
        checkpoint = _step_checkpoint(connection, contract["id"]) if contract is not None else None
        accepted_commit = checkpoint["accepted_commit"] if checkpoint is not None else None
        status: StepStatus = "planned"
        if accepted_commit is not None:
            status = "accepted"
        elif checkpoint is not None:
            status = checkpoint["status"]
        elif ready:
            status = "ready_to_plan" if contract is not None else "authorization_needed"
        steps.append(
            DeliveryStepState(
                title=step.title,
                outcome=step.outcome,
                criteria=behaviors[step.title].acceptance_criteria,
                status=status,
                contract_id=contract["id"] if contract is not None else None,
                contract_revision=contract["current_revision"] if contract is not None else None,
                checkpoint_id=checkpoint["id"] if checkpoint is not None else None,
                candidate_id=checkpoint["candidate_id"] if checkpoint is not None else None,
                accepted_commit=accepted_commit,
                latest_update=checkpoint["latest_update"] if checkpoint is not None else None,
            )
        )
        ready = ready and status == "accepted"
    return tuple(steps)


def get_delivery_story(store: ProjectStore, story_id: UUID) -> DeliveryStory:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        proposal = load_proposal(connection, story_id)
        saved = load_revision(connection, story_id, proposal.current_revision)
        plan = require_delivery_story(saved)
        steps = delivery_steps(
            connection, saved, approved=proposal.status is ProposalStatus.APPLIED
        )

    status: Literal["draft", "approved", "accepted", "withdrawn"] = "draft"
    if proposal.status is ProposalStatus.APPLIED:
        status = "accepted" if all(step.status == "accepted" for step in steps) else "approved"
    elif proposal.status is ProposalStatus.WITHDRAWN:
        status = "withdrawn"
    return DeliveryStory(
        id=story_id,
        revision=saved.revision,
        digest=proposal_digest(saved),
        status=status,
        plan=plan,
        open_questions=saved.open_questions,
        checkpoints=steps,
    )
