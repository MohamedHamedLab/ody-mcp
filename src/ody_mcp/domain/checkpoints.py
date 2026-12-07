"""Durable implementation checkpoints.

A checkpoint records one coherent unit of authorised work under one exact
contract revision: its objective, lifecycle status, appended events and the
candidate attached to it. Completion means the implementer finished the unit;
it is not owner acceptance, and no acceptance record exists.

The module is framework-free: it imports no SQLite, MCP, CLI or filesystem code.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .knowledge import NonEmptyText

CheckpointStatus = Literal["open", "in_progress", "blocked", "candidate_ready", "completed"]
CheckpointUpdateKind = Literal[
    "progress",
    "blocker",
    "blocker_resolved",
    "verification_recorded",
    "note",
]
CheckpointEventKind = Literal[
    "progress",
    "blocker",
    "blocker_resolved",
    "candidate_attached",
    "verification_recorded",
    "note",
]

NON_TERMINAL_CHECKPOINT_STATUSES: tuple[CheckpointStatus, ...] = (
    "open",
    "in_progress",
    "blocked",
    "candidate_ready",
)


class ImplementationCheckpoint(BaseModel):
    """One unit of authorised work with a lifecycle status.

    A checkpoint is not a log of every code edit. ``completed`` means the
    implementer finished the unit and never means the owner accepted it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    contract_id: UUID
    contract_revision: Annotated[int, Field(ge=1)]
    title: NonEmptyText
    objective: NonEmptyText
    status: CheckpointStatus
    candidate_id: UUID | None = None
    created_at: datetime
    created_by: NonEmptyText
    updated_at: datetime


class ImplementationCheckpointEvent(BaseModel):
    """One append-only lifecycle event. Events are never edited or deleted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    checkpoint_id: UUID
    sequence: Annotated[int, Field(ge=1)]
    kind: CheckpointEventKind
    body: NonEmptyText
    created_at: datetime
    created_by: NonEmptyText


class ImplementationCheckpointDetail(BaseModel):
    """A checkpoint with its ordered, append-only events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    checkpoint: ImplementationCheckpoint
    events: tuple[ImplementationCheckpointEvent, ...] = ()
