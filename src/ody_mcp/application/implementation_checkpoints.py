"""Durable implementation checkpoints inside an authorised contract revision.

A checkpoint records one coherent unit of authorised work: an objective, a
contract revision, a structured plan, a lifecycle status, appended events and
an attached candidate. It is not a log of every code edit.

A checkpoint starts ``proposed`` with a plan. Agent tools cannot record an event
or change its status until the interactive owner CLI approves the plan and moves
it to ``open``.

Completion records that the implementer finished the unit. It is not owner
acceptance; acceptance is recorded separately through the owner CLI. Events are
append-only: no public operation edits or deletes one, and no operation deletes
a checkpoint.

Every checkpoint exception subclasses ``ImplementationScopeArgumentError`` so it
maps to the existing INVALID_ARGUMENT vocabulary without widening the error
mapping. Contract lifecycle errors come from the existing contract loader, so a
draft, revoked or superseded revision keeps its existing ``ImplementationContractError``
message.
"""

import sqlite3
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError

from ..domain.checkpoints import (
    NON_TERMINAL_CHECKPOINT_STATUSES,
    CheckpointStatus,
    CheckpointUpdateKind,
    ImplementationCheckpoint,
    ImplementationCheckpointDetail,
    ImplementationCheckpointEvent,
    ImplementationPlan,
    canonical_plan_json,
)
from ..domain.delivery import NativeScopeApproval
from ..domain.implementation import (
    ImplementationContract,
    ImplementationScope,
    ImplementationScopeArgumentError,
    normalise_repository_path,
)
from ..domain.knowledge import Behavior
from ..domain.text import SingleLineTextError, ensure_single_line
from ..implementation_store import load_contract
from ..integrations.git import GitError, changed_entries, is_ancestor, resolve_commit
from ..proposal_store import load_revision
from ..store import ProjectStore, require_schema_version
from .delivery_stories import delivery_steps, is_delivery_contract, native_delivery_steps
from .implementation_baseline import load_contract_baseline
from .implementation_contract_freshness import FreshnessSeverity, evaluate_contract_freshness
from .scope_check import classify_path

_FEATURE = "Implementation checkpoints"
_MINIMUM_SCHEMA = 18
WITHDRAWAL_SCHEMA = 21

_CHECKPOINT_COLUMNS = (
    "id",
    "contract_id",
    "contract_revision",
    "title",
    "objective",
    "status",
    "plan",
    "approved_by",
    "approved_at",
    "candidate_id",
    "created_at",
    "created_by",
    "updated_at",
)

_EVENT_COLUMNS = (
    "id",
    "checkpoint_id",
    "sequence",
    "kind",
    "body",
    "created_at",
    "created_by",
)

_UPDATE_KINDS: frozenset[str] = frozenset(
    ("progress", "blocker", "blocker_resolved", "verification_recorded", "note")
)


class ImplementationCheckpointArgumentError(ImplementationScopeArgumentError):
    """A checkpoint argument, transition or binding is refused."""


class ImplementationCheckpointNotFoundError(ImplementationCheckpointArgumentError):
    """No implementation checkpoint is stored under the requested id."""


def _require_schema(connection) -> int:
    return require_schema_version(connection, feature=_FEATURE, minimum=_MINIMUM_SCHEMA)


def _require_nonempty(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ImplementationCheckpointArgumentError(f"A checkpoint {label} is required.")
    return value.strip()


def _validate_revision(revision: int) -> int:
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ImplementationCheckpointArgumentError(
            "Implementation contract revision must be an integer greater than or equal to 1."
        )
    return revision


def _refuse_transition(current: str, target: str) -> None:
    raise ImplementationCheckpointArgumentError(
        f"An implementation checkpoint cannot transition from {current!r} to {target!r}."
    )


def load_current_checkpoint_contract(
    connection: sqlite3.Connection, contract_id: UUID, revision: int
) -> ImplementationContract:
    contract = load_contract(connection, contract_id, revision)
    freshness = evaluate_contract_freshness(connection, contract)
    for reason in freshness.reasons:
        if reason.severity is FreshnessSeverity.STALE:
            raise ImplementationCheckpointArgumentError(
                f"Implementation contract {contract_id} revision {revision} is stale: "
                f"{reason.message}"
            )
    return contract


def validate_plan_for_scope(
    plan: ImplementationPlan,
    scope: ImplementationScope,
    *,
    contract_revision: int | None = None,
) -> None:
    """Refuse a plan that cannot execute the contract revision it belongs to."""
    revision_text = (
        f" contract revision {contract_revision}" if contract_revision is not None else ""
    )

    if scope.work_type == "behavior_implementation":
        if not plan.files:
            raise ImplementationCheckpointArgumentError(
                "A behavior_implementation plan must name at least one file."
            )
        if not plan.checks:
            raise ImplementationCheckpointArgumentError(
                "A behavior_implementation plan must name at least one acceptance check."
            )

    criterion_ids = {
        str(criterion.id)
        for record in scope.records
        if isinstance(record, Behavior)
        for criterion in record.acceptance_criteria
    }

    for check in plan.checks:
        if check.criterion_id not in criterion_ids:
            raise ImplementationCheckpointArgumentError(
                f"Plan check criterion {check.criterion_id} is not an acceptance criterion "
                f"of{revision_text}."
            )

    planned_files = {file.path for file in plan.files}
    for path in sorted(planned_files | {function.file for function in plan.functions}):
        classification = classify_path(path, scope.allowed_paths, scope.prohibited_paths)
        if classification != "allowed":
            raise ImplementationCheckpointArgumentError(
                f"Plan path {path!r} is outside the authorized{revision_text} scope "
                f"({classification})."
            )
        if path not in planned_files:
            raise ImplementationCheckpointArgumentError(
                f"Plan function file {path!r} is missing from the planned files."
            )

    for function in plan.functions:
        if function.proves and function.proves not in criterion_ids:
            raise ImplementationCheckpointArgumentError(
                f"Plan function {function.name!r} proves criterion {function.proves}, which "
                f"is not an acceptance criterion of{revision_text}."
            )


def _require_baseline(
    connection: sqlite3.Connection, contract_id: UUID, revision: int
) -> tuple[str, str]:
    baseline = load_contract_baseline(connection, contract_id, revision)
    if baseline is None:
        raise ImplementationCheckpointArgumentError(
            "The contract revision has no captured baseline; a checkpoint requires a "
            "repository root and baseline commit captured at authorization."
        )

    missing: list[str] = []
    if baseline.repository_root is None:
        missing.append("repository root")
    if baseline.baseline_commit is None:
        missing.append("baseline commit")

    if missing:
        raise ImplementationCheckpointArgumentError(
            f"The contract revision records no {' and no '.join(missing)}; a checkpoint "
            "requires a captured repository baseline."
        )

    if not baseline.captured:
        raise ImplementationCheckpointArgumentError(
            "The contract revision has no captured baseline; a checkpoint requires a "
            "repository root and baseline commit captured at authorization."
        )

    return baseline.repository_root, baseline.baseline_commit


def _checkpoint_baseline(repository: str, contract_baseline: str) -> str:
    try:
        head = resolve_commit(repository, "HEAD")
        based_on_contract = is_ancestor(repository, contract_baseline, head)
    except GitError as error:
        raise ImplementationCheckpointArgumentError(
            f"Could not capture the checkpoint baseline: {error}"
        ) from error
    if not based_on_contract:
        raise ImplementationCheckpointArgumentError(
            f"Current HEAD {head} does not descend from contract baseline {contract_baseline}."
        )
    return head


def validate_candidate_for_checkpoint(
    connection: sqlite3.Connection, row: sqlite3.Row, commit: str
) -> None:
    checkpoint = _checkpoint_from_row(row)
    repository, contract_baseline = _require_baseline(
        connection, checkpoint.contract_id, checkpoint.contract_revision
    )
    baseline = checkpoint.baseline_commit or contract_baseline
    try:
        if not is_ancestor(repository, baseline, commit):
            raise ImplementationCheckpointArgumentError(
                f"Candidate commit {commit} does not descend from checkpoint baseline {baseline}."
            )
        entries = changed_entries(repository, baseline, commit, include_untracked=False)
    except GitError as error:
        raise ImplementationCheckpointArgumentError(
            f"Could not compare the candidate with the checkpoint baseline: {error}"
        ) from error

    planned = {file.path for file in checkpoint.plan.files}
    changed = {entry.target_path for entry in entries}
    changed.update(
        entry.source_path
        for entry in entries
        if entry.status == "renamed" and entry.source_path is not None
    )
    unplanned = sorted(path for path in changed if normalise_repository_path(path) not in planned)
    if unplanned:
        raise ImplementationCheckpointArgumentError(
            "Candidate changes paths outside the approved checkpoint plan: "
            + ", ".join(repr(path) for path in unplanned)
            + "."
        )


def _checkpoint_columns(connection: sqlite3.Connection) -> str:
    baseline = (
        "baseline_commit"
        if _require_schema(connection) >= WITHDRAWAL_SCHEMA
        else ("NULL AS baseline_commit")
    )
    return ", ".join((*_CHECKPOINT_COLUMNS, baseline))


def _checkpoint_from_row(row: sqlite3.Row) -> ImplementationCheckpoint:
    try:
        return ImplementationCheckpoint(
            id=UUID(row["id"]),
            contract_id=UUID(row["contract_id"]),
            contract_revision=row["contract_revision"],
            title=row["title"],
            objective=row["objective"],
            status=row["status"],
            plan=ImplementationPlan.model_validate_json(row["plan"]),
            approved_by=row["approved_by"],
            approved_at=(
                datetime.fromisoformat(row["approved_at"])
                if row["approved_at"] is not None
                else None
            ),
            candidate_id=UUID(row["candidate_id"]) if row["candidate_id"] is not None else None,
            baseline_commit=row["baseline_commit"] if "baseline_commit" in row.keys() else None,
            created_at=datetime.fromisoformat(row["created_at"]),
            created_by=row["created_by"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
    except (ValidationError, ValueError, TypeError):
        raise ImplementationCheckpointArgumentError(
            f"Implementation checkpoint {row['id']} does not store a valid checkpoint document."
        ) from None


def _event_from_row(row: sqlite3.Row) -> ImplementationCheckpointEvent:
    try:
        return ImplementationCheckpointEvent(
            id=UUID(row["id"]),
            checkpoint_id=UUID(row["checkpoint_id"]),
            sequence=row["sequence"],
            kind=row["kind"],
            body=row["body"],
            created_at=datetime.fromisoformat(row["created_at"]),
            created_by=row["created_by"],
        )
    except (ValidationError, ValueError, TypeError):
        raise ImplementationCheckpointArgumentError(
            f"Implementation checkpoint event {row['id']} does not store a valid event."
        ) from None


def _select_checkpoint(connection: sqlite3.Connection, checkpoint_id: UUID) -> sqlite3.Row:
    row = connection.execute(
        f"""
        SELECT {_checkpoint_columns(connection)}
        FROM implementation_checkpoints
        WHERE id = ?
        """,
        (str(checkpoint_id),),
    ).fetchone()
    if row is None:
        raise ImplementationCheckpointNotFoundError(
            f"Implementation checkpoint not found: {checkpoint_id}"
        )
    return row


def _select_events(
    connection: sqlite3.Connection, checkpoint_id: UUID
) -> tuple[ImplementationCheckpointEvent, ...]:
    rows = connection.execute(
        f"""
        SELECT {", ".join(_EVENT_COLUMNS)}
        FROM implementation_checkpoint_events
        WHERE checkpoint_id = ?
        ORDER BY sequence
        """,
        (str(checkpoint_id),),
    ).fetchall()
    return tuple(_event_from_row(row) for row in rows)


def _detail(connection: sqlite3.Connection, checkpoint_id: UUID) -> ImplementationCheckpointDetail:
    row = _select_checkpoint(connection, checkpoint_id)
    return ImplementationCheckpointDetail(
        checkpoint=_checkpoint_from_row(row),
        events=_select_events(connection, checkpoint_id),
    )


def _append_event(
    connection: sqlite3.Connection,
    checkpoint_id: UUID,
    kind: str,
    body: str,
    created_by: str,
    created_at: str,
) -> None:
    next_sequence = connection.execute(
        """
        SELECT COALESCE(MAX(sequence), 0) + 1
        FROM implementation_checkpoint_events
        WHERE checkpoint_id = ?
        """,
        (str(checkpoint_id),),
    ).fetchone()[0]
    connection.execute(
        """
        INSERT INTO implementation_checkpoint_events (
            id, checkpoint_id, sequence, kind, body, created_at, created_by
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid4()),
            str(checkpoint_id),
            next_sequence,
            kind,
            body,
            created_at,
            created_by,
        ),
    )


def _update_status(
    connection: sqlite3.Connection,
    checkpoint_id: UUID,
    status: CheckpointStatus,
    updated_at: str,
    *,
    candidate_id: UUID | None = None,
) -> None:
    connection.execute(
        """
        UPDATE implementation_checkpoints
        SET status = ?, updated_at = ?,
            candidate_id = CASE WHEN ? = 'in_progress' THEN NULL
                                ELSE COALESCE(?, candidate_id) END
        WHERE id = ?
        """,
        (
            status,
            updated_at,
            status,
            None if candidate_id is None else str(candidate_id),
            str(checkpoint_id),
        ),
    )


def _target_status(kind: CheckpointUpdateKind, current: CheckpointStatus) -> CheckpointStatus:
    if current == "proposed":
        attempted: dict[CheckpointUpdateKind, str] = {
            "progress": "in_progress",
            "blocker": "blocked",
            "blocker_resolved": "in_progress",
            "verification_recorded": "verification_recorded",
            "note": "note",
        }
        raise ImplementationCheckpointArgumentError(
            f"An implementation checkpoint cannot record {kind!r} from 'proposed' "
            f"(attempted target {attempted[kind]!r}); the owner must approve the plan in "
            "the interactive CLI before any agent event is accepted."
        )

    if kind == "progress":
        if current in ("open", "in_progress", "candidate_ready"):
            return "in_progress"
        _refuse_transition(current, "in_progress")

    if kind == "blocker":
        if current == "in_progress":
            return "blocked"
        _refuse_transition(current, "blocked")

    if kind == "blocker_resolved":
        if current == "blocked":
            return "in_progress"
        _refuse_transition(current, "in_progress")

    # note and verification_recorded append an event without changing status,
    # but terminal checkpoints accept no further agent events.
    if current in NON_TERMINAL_CHECKPOINT_STATUSES:
        return current
    _refuse_transition(current, current)


def start_implementation_checkpoint(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
    title: str,
    objective: str,
    created_by: str,
    plan: ImplementationPlan,
) -> ImplementationCheckpoint:
    """Start one unit of authorised work under an exact contract revision."""
    _validate_revision(revision)
    title = _require_nonempty(title, "title")
    objective = _require_nonempty(objective, "objective")
    author = _require_nonempty(created_by, "author")

    try:
        title = ensure_single_line(title, "title")
        objective = ensure_single_line(objective, "objective")
    except SingleLineTextError as error:
        raise ImplementationCheckpointArgumentError(str(error)) from None

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        schema_version = _require_schema(connection)
        # The existing loader keeps the draft, revoked and superseded errors.
        contract = load_current_checkpoint_contract(connection, contract_id, revision)
        validate_plan_for_scope(plan, contract.scope, contract_revision=revision)
        repository, contract_baseline = _require_baseline(connection, contract_id, revision)
        baseline_commit = (
            _checkpoint_baseline(repository, contract_baseline)
            if schema_version >= WITHDRAWAL_SCHEMA
            else None
        )
        approval = contract.scope.approval
        if isinstance(approval, NativeScopeApproval):
            steps = native_delivery_steps(connection, approval.story_id)
        else:
            story_revision = load_revision(
                connection,
                approval.proposal_id,
                approval.proposal_revision,
            )
            steps = (
                delivery_steps(connection, story_revision, approved=True)
                if story_revision.delivery_story is not None
                else None
            )
        if steps is not None:
            step = next((item for item in steps if item.status != "accepted"), None)
            if step is None:
                raise ImplementationCheckpointArgumentError(
                    "All checkpoints in this story have already been accepted."
                )
            if step.contract_id != contract_id or step.title != title or step.outcome != objective:
                raise ImplementationCheckpointArgumentError(
                    "Use the scope, title and outcome of the next story checkpoint, "
                    f"{step.title!r}."
                )
            if {check.criterion_id for check in plan.checks} != {
                str(criterion.id) for criterion in step.criteria
            }:
                raise ImplementationCheckpointArgumentError(
                    "The plan must include every check for this checkpoint, including the "
                    "end-to-end story check on the final checkpoint."
                )
            for prior in steps:
                if prior.accepted_commit is not None and not is_ancestor(
                    repository, prior.accepted_commit, baseline_commit
                ):
                    raise ImplementationCheckpointArgumentError(
                        "The checkpoint must build on the previously accepted story commits."
                    )

        active = connection.execute(
            f"""
            SELECT id, status
            FROM implementation_checkpoints
            WHERE contract_id = ? AND contract_revision = ?
              AND status IN ({", ".join("?" for _ in NON_TERMINAL_CHECKPOINT_STATUSES)})
            ORDER BY created_at, id
            LIMIT 1
            """,
            (str(contract_id), revision, *NON_TERMINAL_CHECKPOINT_STATUSES),
        ).fetchone()
        if active is not None:
            raise ImplementationCheckpointArgumentError(
                f"Implementation checkpoint {active['id']} is already {active['status']} "
                f"for contract {contract_id} revision {revision}; complete or resolve it "
                "before starting another checkpoint for the same revision."
            )

        now = datetime.now(UTC).isoformat()
        checkpoint_id = uuid4()
        connection.execute(
            """
            INSERT INTO implementation_checkpoints (
                id, contract_id, contract_revision, title, objective, status,
                plan, approved_by, approved_at, candidate_id, created_at,
                created_by, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'proposed', ?, NULL, NULL, NULL, ?, ?, ?)
            """,
            (
                str(checkpoint_id),
                str(contract_id),
                revision,
                title,
                objective,
                canonical_plan_json(plan),
                now,
                author,
                now,
            ),
        )
        if baseline_commit is not None:
            connection.execute(
                "UPDATE implementation_checkpoints SET baseline_commit = ? WHERE id = ?",
                (baseline_commit, str(checkpoint_id)),
            )
        return _checkpoint_from_row(_select_checkpoint(connection, checkpoint_id))


def record_implementation_checkpoint_update(
    store: ProjectStore,
    checkpoint_id: UUID,
    kind: CheckpointUpdateKind,
    body: str,
    created_by: str,
) -> ImplementationCheckpointDetail:
    """Append one lifecycle event and perform its status transition atomically."""
    if kind not in _UPDATE_KINDS:
        raise ImplementationCheckpointArgumentError(
            f"Unsupported checkpoint update kind {kind!r}; use one of "
            f"{', '.join(sorted(_UPDATE_KINDS))}."
        )
    body = _require_nonempty(body, "event body")
    author = _require_nonempty(created_by, "event author")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)
        row = _select_checkpoint(connection, checkpoint_id)
        current = row["status"]
        if (
            kind == "progress"
            and row["candidate_id"]
            and is_delivery_contract(connection, row["contract_id"])
        ):
            accepted = connection.execute(
                "SELECT 1 FROM implementation_acceptances WHERE checkpoint_id = ?",
                (str(checkpoint_id),),
            ).fetchone()
            if accepted is not None:
                raise ImplementationCheckpointArgumentError(
                    "This story checkpoint is already accepted. Continue with the next checkpoint."
                )
        target = _target_status(kind, current)
        if kind in ("progress", "blocker_resolved"):
            load_current_checkpoint_contract(
                connection, UUID(row["contract_id"]), row["contract_revision"]
            )

        now = datetime.now(UTC).isoformat()
        _append_event(connection, checkpoint_id, kind, body, author, now)
        _update_status(connection, checkpoint_id, target, now)
        return _detail(connection, checkpoint_id)


def attach_implementation_candidate(
    store: ProjectStore,
    checkpoint_id: UUID,
    candidate_id: UUID,
    created_by: str,
) -> ImplementationCheckpointDetail:
    """Attach one candidate that belongs to the checkpoint's contract revision."""
    author = _require_nonempty(created_by, "event author")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)
        checkpoint = _select_checkpoint(connection, checkpoint_id)

        candidate = connection.execute(
            """
            SELECT contract_id, contract_revision, candidate_commit, scope_verdict
            FROM implementation_candidates
            WHERE id = ?
            """,
            (str(candidate_id),),
        ).fetchone()
        if candidate is None:
            raise ImplementationCheckpointArgumentError(
                f"Implementation candidate not found: {candidate_id}"
            )

        if (
            candidate["contract_id"] != checkpoint["contract_id"]
            or candidate["contract_revision"] != checkpoint["contract_revision"]
        ):
            raise ImplementationCheckpointArgumentError(
                f"Candidate {candidate_id} belongs to contract {candidate['contract_id']} "
                f"revision {candidate['contract_revision']}, but checkpoint "
                f"{checkpoint_id} belongs to contract {checkpoint['contract_id']} revision "
                f"{checkpoint['contract_revision']}."
            )

        current = checkpoint["status"]
        if current != "in_progress":
            _refuse_transition(current, "candidate_ready")

        load_current_checkpoint_contract(
            connection, UUID(checkpoint["contract_id"]), checkpoint["contract_revision"]
        )
        if candidate["scope_verdict"] != "clean":
            raise ImplementationCheckpointArgumentError(
                f"Candidate {candidate_id} has contract scope verdict "
                f"{candidate['scope_verdict']!r}; attachment requires clean scope."
            )
        validate_candidate_for_checkpoint(connection, checkpoint, candidate["candidate_commit"])

        now = datetime.now(UTC).isoformat()
        _append_event(
            connection,
            checkpoint_id,
            "candidate_attached",
            f"Attached candidate {candidate_id}.",
            author,
            now,
        )
        _update_status(
            connection,
            checkpoint_id,
            "candidate_ready",
            now,
            candidate_id=candidate_id,
        )
        return _detail(connection, checkpoint_id)


def complete_implementation_checkpoint(
    store: ProjectStore,
    checkpoint_id: UUID,
    created_by: str,
    summary: str,
) -> ImplementationCheckpointDetail:
    """Record that the implementer finished; this is not owner acceptance."""
    author = _require_nonempty(created_by, "event author")
    summary = _require_nonempty(summary, "completion summary")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)
        checkpoint = _select_checkpoint(connection, checkpoint_id)

        current = checkpoint["status"]
        if current not in ("in_progress", "candidate_ready"):
            _refuse_transition(current, "completed")

        now = datetime.now(UTC).isoformat()
        _append_event(connection, checkpoint_id, "note", summary, author, now)
        _update_status(connection, checkpoint_id, "completed", now)
        return _detail(connection, checkpoint_id)


def get_implementation_checkpoint(
    store: ProjectStore,
    checkpoint_id: UUID,
) -> ImplementationCheckpointDetail:
    """Read one checkpoint with its ordered, append-only events."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        return _detail(connection, checkpoint_id)


def list_implementation_checkpoints(
    store: ProjectStore,
    contract_id: UUID,
    status: CheckpointStatus | None = None,
) -> list[ImplementationCheckpoint]:
    """List checkpoints for a contract, optionally filtered by status."""
    if status is not None and status not in (
        "proposed",
        "open",
        "in_progress",
        "blocked",
        "candidate_ready",
        "completed",
        "withdrawn",
    ):
        raise ImplementationCheckpointArgumentError(
            f"Unsupported checkpoint status filter {status!r}."
        )

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        if status is None:
            rows = connection.execute(
                f"""
                SELECT {_checkpoint_columns(connection)}
                FROM implementation_checkpoints
                WHERE contract_id = ?
                ORDER BY created_at, id
                """,
                (str(contract_id),),
            ).fetchall()
        else:
            rows = connection.execute(
                f"""
                SELECT {_checkpoint_columns(connection)}
                FROM implementation_checkpoints
                WHERE contract_id = ? AND status = ?
                ORDER BY created_at, id
                """,
                (str(contract_id), status),
            ).fetchall()
    return [_checkpoint_from_row(row) for row in rows]
