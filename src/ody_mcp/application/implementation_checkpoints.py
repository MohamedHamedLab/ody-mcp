"""Durable implementation checkpoints inside an authorised contract revision.

A checkpoint records one coherent unit of authorised work: an objective, a
contract revision, a lifecycle status, appended events and an attached
candidate. It is not a log of every code edit.

Completion records that the implementer finished the unit. It is not owner
acceptance, and no acceptance record exists. Events are append-only: no public
operation edits or deletes one, and no operation deletes a checkpoint.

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
)
from ..domain.implementation import ImplementationScopeArgumentError
from ..implementation_store import load_contract
from ..store import ProjectStore, require_schema_version
from .implementation_baseline import load_contract_baseline

_FEATURE = "Implementation checkpoints"
_MINIMUM_SCHEMA = 17

_CHECKPOINT_COLUMNS = (
    "id",
    "contract_id",
    "contract_revision",
    "title",
    "objective",
    "status",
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


def _require_baseline(connection: sqlite3.Connection, contract_id: UUID, revision: int) -> None:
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


def _checkpoint_from_row(row: sqlite3.Row) -> ImplementationCheckpoint:
    try:
        return ImplementationCheckpoint(
            id=UUID(row["id"]),
            contract_id=UUID(row["contract_id"]),
            contract_revision=row["contract_revision"],
            title=row["title"],
            objective=row["objective"],
            status=row["status"],
            candidate_id=UUID(row["candidate_id"]) if row["candidate_id"] is not None else None,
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
        SELECT {", ".join(_CHECKPOINT_COLUMNS)}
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
        SET status = ?, updated_at = ?, candidate_id = COALESCE(?, candidate_id)
        WHERE id = ?
        """,
        (
            status,
            updated_at,
            None if candidate_id is None else str(candidate_id),
            str(checkpoint_id),
        ),
    )


def _target_status(kind: CheckpointUpdateKind, current: CheckpointStatus) -> CheckpointStatus:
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
    # but a completed checkpoint is terminal and accepts no further events.
    if current != "completed":
        return current
    _refuse_transition(current, current)


def start_implementation_checkpoint(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
    title: str,
    objective: str,
    created_by: str,
) -> ImplementationCheckpoint:
    """Start one unit of authorised work under an exact contract revision."""
    _validate_revision(revision)
    title = _require_nonempty(title, "title")
    objective = _require_nonempty(objective, "objective")
    author = _require_nonempty(created_by, "author")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)
        # The existing loader keeps the draft, revoked and superseded errors.
        load_contract(connection, contract_id, revision)
        _require_baseline(connection, contract_id, revision)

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
                candidate_id, created_at, created_by, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'open', NULL, ?, ?, ?)
            """,
            (
                str(checkpoint_id),
                str(contract_id),
                revision,
                title,
                objective,
                now,
                author,
                now,
            ),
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
        target = _target_status(kind, current)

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
            SELECT contract_id, contract_revision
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
        "open",
        "in_progress",
        "blocked",
        "candidate_ready",
        "completed",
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
                SELECT {", ".join(_CHECKPOINT_COLUMNS)}
                FROM implementation_checkpoints
                WHERE contract_id = ?
                ORDER BY created_at, id
                """,
                (str(contract_id),),
            ).fetchall()
        else:
            rows = connection.execute(
                f"""
                SELECT {", ".join(_CHECKPOINT_COLUMNS)}
                FROM implementation_checkpoints
                WHERE contract_id = ? AND status = ?
                ORDER BY created_at, id
                """,
                (str(contract_id), status),
            ).fetchall()
    return [_checkpoint_from_row(row) for row in rows]
