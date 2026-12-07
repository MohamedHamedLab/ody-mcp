"""Owner approval of one proposed implementation checkpoint.

A checkpoint starts ``proposed`` with a plan. Only the interactive owner CLI
calls this module; no MCP tool exposes it. Approval records the approver and
time, validates the plan against the exact contract revision again and moves the
checkpoint to ``open``. It appends no event, touches nothing else and never
changes the graph revision.

Approval is a cooperative governance boundary, not an authenticated security
boundary: the approver name is unverified local input.
"""

import re
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ValidationError

from ..domain.checkpoints import (
    CheckpointStatus,
    ImplementationCheckpoint,
    ImplementationPlan,
    plan_digest,
)
from ..domain.implementation import ImplementationContract
from ..implementation_store import ImplementationContractError
from ..store import ProjectStore, require_schema_version
from .implementation_checkpoints import (
    WITHDRAWAL_SCHEMA,
    ImplementationCheckpointArgumentError,
    _append_event,
    _checkpoint_from_row,
    _require_nonempty,
    _require_schema,
    _select_checkpoint,
    _update_status,
    load_current_checkpoint_contract,
    validate_plan_for_scope,
)

_DIGEST_PATTERN = re.compile(r"^[a-f0-9]{64}$")


class CheckpointApprovalMismatchError(ImplementationCheckpointArgumentError):
    """The stored plan or state does not match the previewed one."""


class CheckpointApprovalPreview(BaseModel):
    """Everything the owner needs to render before approving one checkpoint."""

    checkpoint_id: UUID
    title: str
    objective: str
    status: CheckpointStatus
    plan: ImplementationPlan | None = None
    plan_digest: str | None = None
    contract_id: UUID
    contract_revision: int
    baseline_commit: str | None = None
    contract: ImplementationContract | None = None
    contract_error: str | None = None


class CheckpointApprovalOutcome(BaseModel):
    """The checkpoint after approval and whether this call changed it."""

    checkpoint: ImplementationCheckpoint
    newly_approved: bool


def _decode_plan(row) -> ImplementationPlan | None:
    try:
        return ImplementationPlan.model_validate_json(row["plan"])
    except (ValidationError, ValueError, TypeError):
        return None


def preview_checkpoint_approval(
    store: ProjectStore,
    checkpoint_id: UUID,
) -> CheckpointApprovalPreview:
    """Build a read-only preview of one checkpoint for owner review."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_schema(connection)
        row = _select_checkpoint(connection, checkpoint_id)
        plan = _decode_plan(row)
        digest = plan_digest(plan) if plan is not None else None

        contract = None
        contract_error = None
        try:
            contract = load_current_checkpoint_contract(
                connection, UUID(row["contract_id"]), row["contract_revision"]
            )
            if plan is not None and row["status"] == "proposed":
                validate_plan_for_scope(
                    plan, contract.scope, contract_revision=row["contract_revision"]
                )
        except (ImplementationCheckpointArgumentError, ImplementationContractError) as error:
            contract_error = str(error)

        return CheckpointApprovalPreview(
            checkpoint_id=UUID(row["id"]),
            title=row["title"],
            objective=row["objective"],
            status=row["status"],
            plan=plan,
            plan_digest=digest,
            contract_id=UUID(row["contract_id"]),
            contract_revision=row["contract_revision"],
            baseline_commit=row["baseline_commit"],
            contract=contract,
            contract_error=contract_error,
        )


def approve_implementation_checkpoint(
    store: ProjectStore,
    checkpoint_id: UUID,
    approved_by: str,
    expected_plan_digest: str,
) -> CheckpointApprovalOutcome:
    """Move one proposed checkpoint to open after revalidating its plan."""
    approver = approved_by.strip() if isinstance(approved_by, str) else ""

    if not approver:
        raise ImplementationCheckpointArgumentError("An approver is required.")

    if not isinstance(expected_plan_digest, str) or not _DIGEST_PATTERN.fullmatch(
        expected_plan_digest
    ):
        raise ImplementationCheckpointArgumentError(
            "An expected plan digest of 64 lowercase hexadecimal characters is required."
        )

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_schema(connection)
        row = _select_checkpoint(connection, checkpoint_id)
        status = row["status"]

        if status == "open":
            if row["approved_by"] is None or row["approved_at"] is None:
                raise CheckpointApprovalMismatchError(
                    f"Implementation checkpoint {checkpoint_id} is open without a recorded "
                    "approval; its plan cannot be confirmed."
                )

            plan = _decode_plan(row)
            if plan is None:
                raise CheckpointApprovalMismatchError(
                    f"Implementation checkpoint {checkpoint_id} does not store a decodable plan."
                )

            if plan_digest(plan) == expected_plan_digest:
                return CheckpointApprovalOutcome(
                    checkpoint=_checkpoint_from_row(row),
                    newly_approved=False,
                )

            raise CheckpointApprovalMismatchError(
                f"Implementation checkpoint {checkpoint_id} stores a plan that differs from "
                "the previewed one; nothing was changed."
            )

        if status != "proposed":
            raise ImplementationCheckpointArgumentError(
                f"Implementation checkpoint {checkpoint_id} is {status!r}; only a proposed "
                "checkpoint can be approved."
            )

        plan = _decode_plan(row)
        if plan is None:
            raise ImplementationCheckpointArgumentError(
                f"Implementation checkpoint {checkpoint_id} does not store a decodable plan; "
                "it cannot be approved."
            )

        contract = load_current_checkpoint_contract(
            connection,
            UUID(row["contract_id"]),
            row["contract_revision"],
        )
        validate_plan_for_scope(
            plan,
            contract.scope,
            contract_revision=row["contract_revision"],
        )

        if plan_digest(plan) != expected_plan_digest:
            raise CheckpointApprovalMismatchError(
                f"Implementation checkpoint {checkpoint_id} stores a plan that differs from "
                "the previewed one; nothing was changed."
            )

        now = datetime.now(UTC)
        updated = connection.execute(
            """
            UPDATE implementation_checkpoints
            SET status = 'open',
                approved_by = ?,
                approved_at = ?,
                updated_at = ?
            WHERE id = ? AND status = 'proposed'
            """,
            (
                approver,
                now.isoformat(),
                now.isoformat(),
                str(checkpoint_id),
            ),
        )

        if updated.rowcount != 1:
            raise CheckpointApprovalMismatchError(
                "The implementation checkpoint changed concurrently."
            )

        return CheckpointApprovalOutcome(
            checkpoint=_checkpoint_from_row(_select_checkpoint(connection, checkpoint_id)),
            newly_approved=True,
        )


def withdraw_implementation_checkpoint(
    store: ProjectStore,
    checkpoint_id: UUID,
    withdrawn_by: str,
    reason: str,
    *,
    expected_plan_digest: str,
) -> ImplementationCheckpoint:
    """Let the owner retire one unapproved plan while keeping its history."""
    owner = _require_nonempty(withdrawn_by, "withdrawing owner")
    reason = _require_nonempty(reason, "withdrawal reason")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        require_schema_version(
            connection, feature="Checkpoint withdrawal", minimum=WITHDRAWAL_SCHEMA
        )
        row = _select_checkpoint(connection, checkpoint_id)
        if row["status"] != "proposed":
            raise ImplementationCheckpointArgumentError(
                f"Checkpoint {checkpoint_id} is {row['status']!r}; only proposed "
                "checkpoints can be withdrawn."
            )
        plan = _decode_plan(row)
        if plan is None or plan_digest(plan) != expected_plan_digest:
            raise CheckpointApprovalMismatchError(
                f"Checkpoint {checkpoint_id} no longer matches the previewed plan."
            )
        now = datetime.now(UTC).isoformat()
        _append_event(connection, checkpoint_id, "withdrawn", reason, owner, now)
        _update_status(connection, checkpoint_id, "withdrawn", now)
        return _checkpoint_from_row(_select_checkpoint(connection, checkpoint_id))
