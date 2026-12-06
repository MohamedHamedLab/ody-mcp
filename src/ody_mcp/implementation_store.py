import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from uuid import UUID, uuid4

from .application.proposal_workflow import current_graph_revision
from .domain.implementation import (
    ImplementationContract,
    ImplementationRecord,
    ImplementationScope,
)
from .domain.knowledge import Behavior, Requirement
from .domain.proposals import CreateRecord, ProposalStatus, ReviseRecord
from .errors import AuthorizationRequiredError
from .knowledge_store import load_record
from .migrations import get_schema_version
from .proposal_store import get_approval, load_proposal, load_revision, proposal_digest
from .store import ProjectStore


class ImplementationContractError(Exception):
    pass


class ImplementationAuthorizationRequiredError(
    AuthorizationRequiredError,
    ImplementationContractError,
):
    pass


def _require_contract_schema(connection: sqlite3.Connection) -> None:
    if get_schema_version(connection) < 7:
        raise ImplementationContractError(
            "Run ody-mcp migrate to enable implementation contracts."
        )


def _load_scope(
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
    record_ids: tuple[UUID, ...],
) -> ImplementationScope:
    proposal = load_proposal(connection, proposal_id)
    approval = get_approval(connection, proposal_id)
    if (
        proposal.status is not ProposalStatus.APPLIED
        or proposal.current_revision != revision
        or approval is None
        or approval.proposal_revision != revision
    ):
        raise ImplementationContractError(
            "Implementation scope requires the exact applied proposal revision."
        )

    saved = load_revision(connection, proposal_id, revision)
    if (
        approval.proposal_digest != proposal_digest(saved)
        or approval.base_graph_revision != saved.base_graph_revision
    ):
        raise ImplementationContractError(
            "The proposal revision does not match its approval."
        )

    candidates: dict[UUID, ImplementationRecord] = {
        operation.record.id: operation.record
        for operation in saved.operations
        if isinstance(operation, (CreateRecord, ReviseRecord))
        and isinstance(operation.record, (Requirement, Behavior))
    }
    selected = set(record_ids) if record_ids else candidates.keys()
    if not selected:
        raise ImplementationContractError(
            "The proposal has no requirement or behavior changes to authorize."
        )
    if not selected <= candidates.keys():
        raise ImplementationContractError(
            "Select only requirements or behaviors created or revised by this applied proposal."
        )
    records = tuple(candidates[record_id] for record_id in sorted(selected))
    canonical = json.dumps(
        {
            "approval_id": str(approval.id),
            "proposal_digest": approval.proposal_digest,
            "record_revisions": [
                (str(record.id), record.revision) for record in records
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return ImplementationScope(
        approval=approval,
        title=saved.title,
        records=records,
        digest=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def superseded_records(
    connection: sqlite3.Connection, scope: ImplementationScope
) -> list[ImplementationRecord]:
    return [
        record
        for record in scope.records
        if load_record(connection, record.id) != record
    ]


def _current_scope(
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
    record_ids: tuple[UUID, ...],
) -> ImplementationScope:
    _require_contract_schema(connection)
    scope = _load_scope(connection, proposal_id, revision, record_ids)
    if superseded_records(connection, scope):
        raise ImplementationContractError(
            "The selected scope includes changed records. Review the current approved revisions."
        )
    return scope


def preview_implementation_scope(
    store: ProjectStore,
    proposal_id: UUID,
    revision: int,
    record_ids: tuple[UUID, ...] = (),
) -> ImplementationScope:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return _current_scope(connection, proposal_id, revision, record_ids)


def authorize_implementation(
    store: ProjectStore,
    scope: ImplementationScope,
    authorized_by: str,
) -> ImplementationContract:
    """Persist the exact scope confirmed in the owner's interactive CLI."""
    if not authorized_by.strip():
        raise ImplementationContractError("An authorizer is required.")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = _current_scope(
            connection,
            scope.approval.proposal_id,
            scope.approval.proposal_revision,
            tuple(record.id for record in scope.records),
        )
        if current != scope:
            raise ImplementationContractError(
                "The implementation scope no longer matches its preview."
            )
        existing = connection.execute(
            """
            SELECT id
            FROM implementation_contracts
            WHERE proposal_id = ? AND scope_digest = ?
            """,
            (str(current.approval.proposal_id), current.digest),
        ).fetchone()
        if existing is not None:
            return load_contract(connection, UUID(existing["id"]))

        contract = ImplementationContract(
            id=uuid4(),
            scope=current,
            authorized_by=authorized_by,
            authorized_at=datetime.now(UTC),
            authorized_graph_revision=current_graph_revision(connection),
        )
        connection.execute(
            """
            INSERT INTO implementation_contracts (id, proposal_id, scope_digest, payload)
            VALUES (?, ?, ?, ?)
            """,
            (
                str(contract.id),
                str(current.approval.proposal_id),
                current.digest,
                contract.model_dump_json(),
            ),
        )
        return contract


def load_contract(
    connection: sqlite3.Connection, contract_id: UUID
) -> ImplementationContract:
    _require_contract_schema(connection)
    row = connection.execute(
        "SELECT proposal_id, scope_digest, payload FROM implementation_contracts WHERE id = ?",
        (str(contract_id),),
    ).fetchone()
    if row is None:
        raise ImplementationContractError(
            f"Implementation contract not found: {contract_id}"
        )
    contract = ImplementationContract.model_validate_json(row["payload"])
    scope = contract.scope
    if (
        contract.id != contract_id
        or str(scope.approval.proposal_id) != row["proposal_id"]
        or scope.digest != row["scope_digest"]
        or scope
        != _load_scope(
            connection,
            scope.approval.proposal_id,
            scope.approval.proposal_revision,
            tuple(record.id for record in scope.records),
        )
    ):
        raise ImplementationContractError(
            "Stored contract does not match its approved scope."
        )
    return contract


def list_implementation_contracts(
    store: ProjectStore, proposal_id: UUID, limit: int, offset: int
) -> list[ImplementationContract]:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        _require_contract_schema(connection)
        rows = connection.execute(
            """
            SELECT id FROM implementation_contracts
            WHERE proposal_id = ?
            ORDER BY scope_digest
            LIMIT ? OFFSET ?
            """,
            (str(proposal_id), limit, offset),
        )
        return [load_contract(connection, UUID(row["id"])) for row in rows]
