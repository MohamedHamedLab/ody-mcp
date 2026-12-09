"""Owner revocation of one authorized implementation contract revision.

Revocation records a state transition. It deletes nothing: the revision
payload, digest, authorisation attribution, evidence and history remain
readable. Only the interactive owner CLI calls this module; no MCP tool
exposes it.
"""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from pydantic import BaseModel

from ..domain.implementation import (
    ContractRevisionState,
    ImplementationContract,
    ImplementationScopeArgumentError,
)
from ..implementation_store import (
    ImplementationContractError,
    decode_contract_revision,
)
from ..store import ProjectStore, require_schema_version


class ContractRevisionRevocationError(ImplementationContractError):
    """A revision cannot be revoked in its recorded state."""


class ContractRevisionRevocationPreview(BaseModel):
    contract_id: UUID
    revision: int
    current_revision: int
    state: ContractRevisionState | None
    digest: str | None
    created_at: datetime | None
    rationale: str | None
    contract: ImplementationContract | None
    authorized_by: str | None = None
    authorized_at: datetime | None = None
    authorized_graph_revision: int | None = None
    revoked_by: str | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    superseded_by_revision: int | None = None


class ContractRevisionRevocationOutcome(BaseModel):
    contract_id: UUID
    revision: int
    state: ContractRevisionState
    revoked_by: str
    revoked_at: datetime
    revocation_reason: str
    newly_revoked: bool


def _require_revocation_schema(connection) -> int:
    return require_schema_version(
        connection,
        feature="Implementation contract revision revocation",
        minimum=14,
    )


_REVISION_COLUMNS = """
    revision, payload, digest, state, rationale, created_at,
    authorized_by, authorized_at, authorized_graph_revision,
    revoked_by, revoked_at, revocation_reason, superseded_by_revision
"""


def preview_contract_revision_revocation(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
) -> ContractRevisionRevocationPreview:
    """Build a read-only preview of one exact revision for owner review."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_revocation_schema(connection)

        row = connection.execute(
            """
            SELECT current_revision
            FROM implementation_contracts
            WHERE id = ?
            """,
            (str(contract_id),),
        ).fetchone()

        if row is None:
            raise ImplementationContractError(f"Implementation contract not found: {contract_id}")

        revision_row = connection.execute(
            f"""
            SELECT {_REVISION_COLUMNS}
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = ?
            """,
            (str(contract_id), revision),
        ).fetchone()

        if revision_row is None:
            raise ImplementationContractError(
                f"Implementation contract revision {revision} not found: {contract_id}"
            )

        try:
            contract = decode_contract_revision(
                contract_id,
                revision,
                revision_row["payload"],
                revision_row["digest"],
            )
        except ImplementationContractError:
            contract = None

    return ContractRevisionRevocationPreview(
        contract_id=contract_id,
        revision=revision,
        current_revision=row["current_revision"],
        state=cast(ContractRevisionState, revision_row["state"]),
        digest=revision_row["digest"],
        created_at=datetime.fromisoformat(revision_row["created_at"]),
        rationale=revision_row["rationale"],
        contract=contract,
        authorized_by=revision_row["authorized_by"],
        authorized_at=(
            datetime.fromisoformat(revision_row["authorized_at"])
            if revision_row["authorized_at"] is not None
            else None
        ),
        authorized_graph_revision=revision_row["authorized_graph_revision"],
        revoked_by=revision_row["revoked_by"],
        revoked_at=(
            datetime.fromisoformat(revision_row["revoked_at"])
            if revision_row["revoked_at"] is not None
            else None
        ),
        revocation_reason=revision_row["revocation_reason"],
        superseded_by_revision=revision_row["superseded_by_revision"],
    )


def revoke_contract_revision(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
    reason: str,
    *,
    revoked_by: str,
) -> ContractRevisionRevocationOutcome:
    """Record the owner's revocation of one authorized revision atomically."""
    if not revoked_by.strip():
        raise ImplementationContractError("A revoker is required.")

    revocation_reason = reason.strip()

    if not revocation_reason:
        raise ImplementationScopeArgumentError("A revocation reason is required.")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _require_revocation_schema(connection)

        revision_row = connection.execute(
            f"""
            SELECT {_REVISION_COLUMNS}
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = ?
            """,
            (str(contract_id), revision),
        ).fetchone()

        if revision_row is None:
            raise ImplementationContractError(
                f"Implementation contract revision {revision} not found: {contract_id}"
            )

        state = cast(ContractRevisionState, revision_row["state"])

        if state == "revoked":
            if revision_row["revocation_reason"] == revocation_reason:
                return _existing_revocation(
                    contract_id,
                    revision,
                    revision_row["revoked_by"],
                    revision_row["revoked_at"],
                    revision_row["revocation_reason"],
                )
            raise ContractRevisionRevocationError(
                f"Implementation contract revision {revision} is already revoked with "
                "a different reason. Revocation is terminal."
            )

        if state == "superseded":
            raise ContractRevisionRevocationError(
                f"Implementation contract revision {revision} is superseded and cannot "
                "be revoked; only an authorized revision can be revoked."
            )

        if state == "draft":
            raise ContractRevisionRevocationError(
                f"Implementation contract revision {revision} is a draft and cannot be "
                "revoked; only an authorized revision can be revoked."
            )

        revoked_at = datetime.now(UTC)
        updated = connection.execute(
            """
            UPDATE implementation_contract_revisions
            SET state = 'revoked',
                revoked_by = ?,
                revoked_at = ?,
                revocation_reason = ?
            WHERE contract_id = ?
              AND revision = ?
              AND state = 'authorized'
            """,
            (
                revoked_by,
                revoked_at.isoformat(),
                revocation_reason,
                str(contract_id),
                revision,
            ),
        )

        if updated.rowcount != 1:
            raise ContractRevisionRevocationError(
                "The implementation contract revision changed concurrently."
            )

        return ContractRevisionRevocationOutcome(
            contract_id=contract_id,
            revision=revision,
            state="revoked",
            revoked_by=revoked_by,
            revoked_at=revoked_at,
            revocation_reason=revocation_reason,
            newly_revoked=True,
        )


def _existing_revocation(
    contract_id: UUID,
    revision: int,
    revoked_by: str | None,
    revoked_at: str | None,
    revocation_reason: str | None,
) -> ContractRevisionRevocationOutcome:
    if revoked_by is None or revoked_at is None or revocation_reason is None:
        raise ImplementationContractError(
            f"Implementation contract {contract_id} revision {revision} is revoked "
            "without recorded revocation attribution."
        )

    return ContractRevisionRevocationOutcome(
        contract_id=contract_id,
        revision=revision,
        state="revoked",
        revoked_by=revoked_by,
        revoked_at=datetime.fromisoformat(revoked_at),
        revocation_reason=revocation_reason,
        newly_revoked=False,
    )
