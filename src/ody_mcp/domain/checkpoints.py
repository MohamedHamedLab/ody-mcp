"""Durable implementation checkpoints.

A checkpoint records one coherent unit of authorised work under one exact
contract revision: its objective, lifecycle status, planned work, appended
events and the candidate attached to it. Completion means the implementer
finished the unit; it is not owner acceptance, and no acceptance record exists.

A checkpoint starts ``proposed`` with a structured plan. Only the interactive
owner CLI can approve the plan and move it to ``open``; agent tools cannot.

The module is framework-free: it imports no SQLite, MCP, CLI or filesystem code.
"""

import hashlib
import json
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .implementation import normalise_repository_path
from .knowledge import NonEmptyText

CheckpointStatus = Literal[
    "proposed",
    "open",
    "in_progress",
    "blocked",
    "candidate_ready",
    "completed",
]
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
    "proposed",
    "open",
    "in_progress",
    "blocked",
    "candidate_ready",
)


class PlanResponsibility(BaseModel):
    """One named responsibility the plan assigns."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: NonEmptyText
    what: NonEmptyText
    why: NonEmptyText


class PlanFile(BaseModel):
    """One repository file the plan intends to create or modify."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: NonEmptyText
    change: Literal["new", "modified"]
    purpose: NonEmptyText

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return normalise_repository_path(value)


class PlanFunction(BaseModel):
    """One function the plan intends to add or change."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: NonEmptyText
    file: NonEmptyText
    purpose: NonEmptyText
    proves: str

    @field_validator("file")
    @classmethod
    def _validate_file(cls, value: str) -> str:
        return normalise_repository_path(value)

    @field_validator("proves")
    @classmethod
    def _validate_proves(cls, value: str) -> str:
        trimmed = value.strip()

        if not trimmed:
            return ""

        try:
            return str(UUID(trimmed))
        except (ValueError, AttributeError, TypeError):
            raise ValueError("proves must be empty or an acceptance-criterion UUID.") from None


class PlanConcept(BaseModel):
    """One new concept the plan introduces, with its cost and rejected alternative."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: NonEmptyText
    what: NonEmptyText
    why: NonEmptyText
    cost: NonEmptyText
    alternative_rejected: NonEmptyText


class PlanCheck(BaseModel):
    """One acceptance check tied to an exact acceptance criterion."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    criterion_id: NonEmptyText
    given: NonEmptyText
    when: NonEmptyText
    then: NonEmptyText
    command: NonEmptyText

    @field_validator("criterion_id")
    @classmethod
    def _validate_criterion_id(cls, value: str) -> str:
        try:
            return str(UUID(value.strip()))
        except (ValueError, AttributeError, TypeError):
            raise ValueError("criterion_id must be an acceptance-criterion UUID.") from None


class ImplementationPlan(BaseModel):
    """The structured plan an owner reviews before a checkpoint may start.

    Collections may be empty. A present text field is never empty: an omitted
    statement means "none recorded", not a silently blank responsibility.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    approach: NonEmptyText
    responsibilities: tuple[PlanResponsibility, ...]
    files: tuple[PlanFile, ...]
    functions: tuple[PlanFunction, ...]
    new_concepts: tuple[PlanConcept, ...]
    exclusions: tuple[NonEmptyText, ...]
    decisions_needed: tuple[NonEmptyText, ...]
    checks: tuple[PlanCheck, ...]
    risks: tuple[NonEmptyText, ...]


def canonical_plan_json(plan: ImplementationPlan) -> str:
    """Return the canonical JSON document stored for one plan."""
    return json.dumps(
        plan.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def plan_digest(plan: ImplementationPlan) -> str:
    """Return the sha256 digest of a plan's canonical JSON."""
    return hashlib.sha256(canonical_plan_json(plan).encode("utf-8")).hexdigest()


class ImplementationCheckpoint(BaseModel):
    """One unit of authorised work with a lifecycle status.

    A checkpoint starts ``proposed`` and carries the plan the owner reviews.
    Only the owner CLI can approve it into ``open``. ``completed`` means the
    implementer finished the unit and never means the owner accepted it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    contract_id: UUID
    contract_revision: Annotated[int, Field(ge=1)]
    title: NonEmptyText
    objective: NonEmptyText
    status: CheckpointStatus
    plan: ImplementationPlan
    approved_by: NonEmptyText | None = None
    approved_at: datetime | None = None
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
