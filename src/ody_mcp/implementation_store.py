import hashlib
import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError

from .application.implementation_baseline import (
    baseline_column_values,
    capture_baseline,
    load_contract_baseline,
)
from .application.native_delivery import load_native_story, native_scope_approval
from .application.proposal_workflow import current_graph_revision
from .contract_digest import contract_payload_digest
from .domain.delivery import NativeScopeApproval
from .domain.implementation import (
    DEFAULT_WORK_TYPE,
    ContractBaseline,
    ContractRevisionState,
    ContractRevisionStatus,
    ImplementationContract,
    ImplementationRecord,
    ImplementationScope,
    ImplementationScopeArgumentError,
    WorkType,
)
from .domain.knowledge import Behavior, Requirement
from .domain.proposals import CreateRecord, ProposalStatus, ReviseRecord
from .domain.text import ensure_single_line
from .errors import AuthorizationRequiredError
from .knowledge_store import load_record
from .migrations import get_schema_version
from .proposal_store import get_approval, load_proposal, load_revision, proposal_digest
from .store import ProjectStore, require_schema_version

UNSET = object()


class ImplementationContractError(Exception):
    pass


class ImplementationContractRevisionError(
    ImplementationScopeArgumentError,
    ImplementationContractError,
):
    """A contract revision cannot be created or used as requested."""


class ContractRevisionSummary(BaseModel):
    revision: int
    state: ContractRevisionState
    digest: str
    created_at: datetime
    rationale: str | None
    is_current: bool
    authorized_by: str | None = None
    authorized_at: datetime | None = None
    authorized_graph_revision: int | None = None
    revoked_by: str | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    superseded_by_revision: int | None = None
    baseline: ContractBaseline | None = None


class ImplementationScopeConflictError(ImplementationScopeArgumentError):
    """An existing contract was authorized with different execution details."""


class ImplementationAuthorizationRequiredError(
    AuthorizationRequiredError,
    ImplementationContractError,
):
    pass


def _require_contract_schema(connection: sqlite3.Connection) -> int:
    return require_schema_version(
        connection,
        feature="Implementation contracts",
        minimum=7,
    )


def _project_repository_root(connection: sqlite3.Connection) -> str:
    row = connection.execute("SELECT repository_root FROM project WHERE singleton = 1").fetchone()
    if row is None:
        raise ImplementationContractError("Project identity does not exist.")
    return row["repository_root"]


def _execution_scope(scope: ImplementationScope) -> dict[str, Any]:
    return {
        "baseline_commit": scope.baseline_commit,
        "allowed_paths": scope.allowed_paths,
        "prohibited_paths": scope.prohibited_paths,
        "exclusions": scope.exclusions,
        "assumptions": scope.assumptions,
        "open_questions": scope.open_questions,
        "work_type": scope.work_type,
    }


def _ensure_scope_statements(execution_scope: Mapping[str, Any]) -> None:
    """Reject control characters in owner-supplied scope statements at creation."""
    for field in ("exclusions", "assumptions", "open_questions"):
        statements = execution_scope.get(field)
        if statements is None:
            continue
        for statement in statements:
            # Blank statements keep their existing rejection path; the single-line
            # rule only applies to a statement that actually carries text.
            if isinstance(statement, str) and statement.strip():
                ensure_single_line(statement, field)


def _load_native_scope(
    connection: sqlite3.Connection,
    approval: NativeScopeApproval,
    revision: int,
    record_ids: tuple[UUID, ...],
    execution_scope: Mapping[str, Any] | None,
) -> ImplementationScope:
    if approval.story_revision != revision:
        raise ImplementationContractError("Use the exact approved story revision.")
    story = load_native_story(connection, approval.story_id)
    rows = connection.execute(
        """
        SELECT link.record_id, link.record_revision
        FROM native_delivery_story_graph_records link
        JOIN engineering_records record ON record.id = link.record_id
        WHERE link.story_id = ? AND record.kind = 'behavior'
        """,
        (str(story.id),),
    )
    candidates = {UUID(row["record_id"]): row["record_revision"] for row in rows}
    if len(record_ids) != 1 or record_ids[0] not in candidates:
        raise ImplementationContractError("Select exactly one behavior from the approved story.")
    record = load_record(connection, record_ids[0], candidates[record_ids[0]])
    if not isinstance(record, Behavior):
        raise ImplementationContractError("The approved checkpoint must be a behavior.")
    scope = execution_scope or {}
    for path in scope.get("allowed_paths", ()):
        if not any(
            path == allowed or (allowed.endswith("/") and path.startswith(allowed))
            for allowed in story.plan.allowed_paths
        ):
            raise ImplementationScopeArgumentError("Checkpoint paths exceed the approved story.")
    digest = hashlib.sha256(
        json.dumps(
            [str(approval.id), approval.story_digest, str(record.id), record.revision],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return ImplementationScope(
        approval=approval, title=story.plan.title, records=(record,), digest=digest, **scope
    )


def _load_scope(
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
    record_ids: tuple[UUID, ...],
    execution_scope: Mapping[str, Any] | None = None,
) -> ImplementationScope:
    if get_schema_version(connection) >= 22:
        approval = native_scope_approval(connection, proposal_id)
        if approval is not None:
            return _load_native_scope(connection, approval, revision, record_ids, execution_scope)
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
    if approval.proposal_digest != proposal_digest(saved):
        raise ImplementationContractError("The proposal revision does not match its approval.")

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
            "record_revisions": [(str(record.id), record.revision) for record in records],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return ImplementationScope(
        approval=approval,
        title=saved.title,
        records=records,
        digest=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        **(execution_scope or {}),
    )


def superseded_records(
    connection: sqlite3.Connection, scope: ImplementationScope
) -> list[ImplementationRecord]:
    return [record for record in scope.records if load_record(connection, record.id) != record]


def _current_scope(
    connection: sqlite3.Connection,
    proposal_id: UUID,
    revision: int,
    record_ids: tuple[UUID, ...],
    execution_scope: Mapping[str, Any] | None = None,
) -> ImplementationScope:
    _require_contract_schema(connection)
    scope = _load_scope(connection, proposal_id, revision, record_ids, execution_scope)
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
    *,
    baseline_commit: str | None = None,
    allowed_paths: tuple[str, ...] = (),
    prohibited_paths: tuple[str, ...] = (),
    exclusions: tuple[str, ...] = (),
    assumptions: tuple[str, ...] = (),
    open_questions: tuple[str, ...] = (),
    work_type: WorkType = DEFAULT_WORK_TYPE,
) -> ImplementationScope:
    execution_scope = {
        "baseline_commit": baseline_commit,
        "allowed_paths": allowed_paths,
        "prohibited_paths": prohibited_paths,
        "exclusions": exclusions,
        "assumptions": assumptions,
        "open_questions": open_questions,
        "work_type": work_type,
    }
    _ensure_scope_statements(execution_scope)
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return _current_scope(connection, proposal_id, revision, record_ids, execution_scope)


def authorize_implementation(
    store: ProjectStore,
    scope: ImplementationScope,
    authorized_by: str,
    *,
    baseline_commit: str | None | object = UNSET,
    allowed_paths: tuple[str, ...] | object = UNSET,
    prohibited_paths: tuple[str, ...] | object = UNSET,
    exclusions: tuple[str, ...] | object = UNSET,
    assumptions: tuple[str, ...] | object = UNSET,
    open_questions: tuple[str, ...] | object = UNSET,
    work_type: WorkType | object = UNSET,
    allow_dirty: bool = False,
) -> ImplementationContract:
    """Persist the exact scope confirmed in the owner's interactive CLI."""
    if not authorized_by.strip():
        raise ImplementationContractError("An authorizer is required.")

    execution_scope = {
        "baseline_commit": scope.baseline_commit if baseline_commit is UNSET else baseline_commit,
        "allowed_paths": scope.allowed_paths if allowed_paths is UNSET else allowed_paths,
        "prohibited_paths": (
            scope.prohibited_paths if prohibited_paths is UNSET else prohibited_paths
        ),
        "exclusions": scope.exclusions if exclusions is UNSET else exclusions,
        "assumptions": scope.assumptions if assumptions is UNSET else assumptions,
        "open_questions": scope.open_questions if open_questions is UNSET else open_questions,
        "work_type": scope.work_type if work_type is UNSET else work_type,
    }
    _ensure_scope_statements(execution_scope)

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        return authorize_implementation_in_connection(
            connection,
            scope,
            authorized_by,
            execution_scope=execution_scope,
            allow_dirty=allow_dirty,
        )


def authorize_implementation_in_connection(
    connection: sqlite3.Connection,
    scope: ImplementationScope,
    authorized_by: str,
    *,
    execution_scope: Mapping[str, Any],
    allow_dirty: bool,
) -> ImplementationContract:
    """Authorize the reviewed execution scope in the caller's write transaction."""
    schema_version = require_schema_version(
        connection,
        feature="Implementation execution scope",
        minimum=11,
    )
    current = _current_scope(
        connection,
        scope.approval.proposal_id,
        scope.approval.proposal_revision,
        tuple(record.id for record in scope.records),
        execution_scope,
    )
    if current != scope:
        raise ImplementationContractError("The implementation scope no longer matches its preview.")
    existing = connection.execute(
        """
        SELECT id
        FROM implementation_contracts
        WHERE proposal_id = ? AND scope_digest = ?
        """,
        (str(current.approval.proposal_id), current.digest),
    ).fetchone()
    if existing is not None:
        contract = load_contract(connection, UUID(existing["id"]))
        if contract.scope != current:
            raise ImplementationScopeConflictError(
                "The proposal is already authorized with different execution details "
                "and cannot be re-scoped until revocation exists."
            )
        return contract

    baseline = None
    if schema_version >= 15:
        baseline = capture_baseline(
            _project_repository_root(connection),
            baseline_commit=current.baseline_commit,
            allow_dirty=allow_dirty,
        )

    contract = ImplementationContract(
        id=uuid4(),
        scope=current,
        authorized_by=authorized_by,
        authorized_at=datetime.now(UTC),
        authorized_graph_revision=current_graph_revision(connection),
    )
    payload = contract.model_dump_json()
    connection.execute(
        """
        INSERT INTO implementation_contracts (
            id, proposal_id, scope_digest, payload, baseline_commit, allowed_paths
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            str(contract.id),
            str(current.approval.proposal_id),
            current.digest,
            payload,
            current.baseline_commit,
            json.dumps(list(current.allowed_paths)),
        ),
    )

    if schema_version >= 15:
        connection.execute(
            """
            INSERT INTO implementation_contract_revisions (
                contract_id, revision, payload, digest, state, rationale, created_at,
                authorized_by, authorized_at, authorized_graph_revision,
                repository_root, baseline_commit, baseline_dirty,
                baseline_dirty_paths, baseline_captured_at
            )
            VALUES (?, 1, ?, ?, 'authorized', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(contract.id),
                payload,
                contract_payload_digest(payload),
                contract.authorized_at.isoformat(),
                contract.authorized_by,
                contract.authorized_at.isoformat(),
                contract.authorized_graph_revision,
                *baseline_column_values(baseline),
            ),
        )
    elif schema_version >= 13:
        connection.execute(
            """
            INSERT INTO implementation_contract_revisions (
                contract_id, revision, payload, digest, state, rationale, created_at,
                authorized_by, authorized_at, authorized_graph_revision
            )
            VALUES (?, 1, ?, ?, 'authorized', NULL, ?, ?, ?, ?)
            """,
            (
                str(contract.id),
                payload,
                contract_payload_digest(payload),
                contract.authorized_at.isoformat(),
                contract.authorized_by,
                contract.authorized_at.isoformat(),
                contract.authorized_graph_revision,
            ),
        )
    elif schema_version >= 12:
        connection.execute(
            """
            INSERT INTO implementation_contract_revisions (
                contract_id, revision, payload, digest, state, rationale, created_at
            )
            VALUES (?, 1, ?, ?, 'authorized', NULL, ?)
            """,
            (
                str(contract.id),
                payload,
                contract_payload_digest(payload),
                contract.authorized_at.isoformat(),
            ),
        )

    return contract


def _select_contract_revision(
    connection: sqlite3.Connection,
    contract_id: UUID,
    revision: int | None,
    schema_version: int,
) -> sqlite3.Row:
    columns = "revision, payload, digest, state"
    if schema_version >= 13:
        columns += ", authorized_by, authorized_at, authorized_graph_revision"
    if schema_version >= 14:
        columns += ", revoked_by, revoked_at, revocation_reason, superseded_by_revision"

    if revision is None:
        row = connection.execute(
            f"""
            SELECT {columns}
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND state = 'authorized'
            ORDER BY revision DESC
            LIMIT 1
            """,
            (str(contract_id),),
        ).fetchone()
        if row is None:
            raise ImplementationContractError(
                f"Implementation contract has no authorized revision: {contract_id}. "
                "Every revision is a draft, revoked or superseded, so none of them "
                "authorizes work."
            )
        return row

    row = connection.execute(
        f"""
        SELECT {columns}
        FROM implementation_contract_revisions
        WHERE contract_id = ? AND revision = ?
        """,
        (str(contract_id), revision),
    ).fetchone()
    if row is None:
        raise ImplementationContractError(
            f"Implementation contract revision {revision} not found: {contract_id}"
        )
    return row


def _unusable_revision_message(row: sqlite3.Row, contract_id: UUID) -> str:
    revision = row["revision"]
    state = row["state"]

    if state == "draft":
        return (
            f"Implementation contract revision {revision} is a draft and does "
            "not authorize work; it must be authorized by the owner first."
        )

    if state == "revoked":
        details = []
        revoked_by = row["revoked_by"] if "revoked_by" in row.keys() else None
        revoked_at = row["revoked_at"] if "revoked_at" in row.keys() else None
        reason = row["revocation_reason"] if "revocation_reason" in row.keys() else None
        if revoked_by is not None:
            details.append(f"by {revoked_by}")
        if revoked_at is not None:
            details.append(f"at {revoked_at}")
        if reason is not None:
            details.append(f"for reason: {reason}")
        suffix = f" ({', '.join(details)})" if details else ""
        return (
            f"Implementation contract {contract_id} revision {revision} does not "
            f"authorize work because it is revoked{suffix}."
        )

    if state == "superseded":
        superseded_by = (
            row["superseded_by_revision"] if "superseded_by_revision" in row.keys() else None
        )
        if superseded_by is not None:
            return (
                f"Implementation contract {contract_id} revision {revision} does not "
                f"authorize work because it is superseded by revision {superseded_by}."
            )
        return (
            f"Implementation contract {contract_id} revision {revision} does not "
            "authorize work because it is superseded by a newer authorized revision."
        )

    return (
        f"Implementation contract {contract_id} revision {revision} does not "
        f"authorize work because its state is {state}."
    )


def _overlay_authorization_attribution(
    contract: ImplementationContract,
    row: sqlite3.Row,
    contract_id: UUID,
) -> ImplementationContract:
    if row["state"] == "authorized" and (
        row["authorized_by"] is None
        or row["authorized_at"] is None
        or row["authorized_graph_revision"] is None
    ):
        raise ImplementationContractError(
            f"Implementation contract {contract_id} revision {row['revision']} is "
            "authorized without recorded authorization attribution."
        )

    updates: dict[str, Any] = {}
    if row["authorized_by"] is not None:
        updates["authorized_by"] = row["authorized_by"]
    if row["authorized_at"] is not None:
        updates["authorized_at"] = datetime.fromisoformat(row["authorized_at"])
    if row["authorized_graph_revision"] is not None:
        updates["authorized_graph_revision"] = row["authorized_graph_revision"]

    if not updates:
        return contract

    return contract.model_copy(update=updates)


def decode_contract_revision(
    contract_id: UUID,
    revision: int,
    payload: str,
    digest: str,
) -> ImplementationContract:
    try:
        contract = ImplementationContract.model_validate_json(payload)
    except ValidationError:
        raise ImplementationContractError(
            f"Implementation contract {contract_id} revision {revision} does not store "
            "an implementation contract document."
        ) from None

    if contract_payload_digest(payload) != digest:
        raise ImplementationContractError(
            f"Implementation contract {contract_id} revision {revision} does not match "
            "its recorded digest."
        )
    return contract


def _validate_stored_contract(
    connection: sqlite3.Connection,
    contract_id: UUID,
    contract_row: sqlite3.Row,
    selected_revision: int,
    contract: ImplementationContract,
) -> None:
    scope = contract.scope
    if (
        contract.id != contract_id
        or str(scope.approval.proposal_id) != contract_row["proposal_id"]
        or (selected_revision == 1 and scope.digest != contract_row["scope_digest"])
        or scope
        != _load_scope(
            connection,
            scope.approval.proposal_id,
            scope.approval.proposal_revision,
            tuple(record.id for record in scope.records),
            _execution_scope(scope),
        )
    ):
        raise ImplementationContractError("Stored contract does not match its approved scope.")


def load_contract(
    connection: sqlite3.Connection,
    contract_id: UUID,
    revision: int | None = None,
    *,
    allow_unusable_revision: bool = False,
) -> ImplementationContract:
    """Load the scope-authorizing revision of a contract.

    ``allow_unusable_revision`` is reserved for read-only retrieval of a
    revoked or superseded revision by explicit revision number. It never
    permits a draft revision and never makes a revision authorize work.
    """
    schema_version = _require_contract_schema(connection)
    row = connection.execute(
        "SELECT proposal_id, scope_digest, payload FROM implementation_contracts WHERE id = ?",
        (str(contract_id),),
    ).fetchone()
    if row is None:
        raise ImplementationContractError(f"Implementation contract not found: {contract_id}")

    if schema_version < 12:
        if revision is not None and revision != 1:
            raise ImplementationContractError(
                f"Implementation contract revision {revision} does not exist: {contract_id}"
            )
        payload = row["payload"]
        selected_revision = 1
        contract = ImplementationContract.model_validate_json(payload)
    else:
        selected = _select_contract_revision(connection, contract_id, revision, schema_version)
        selected_revision = selected["revision"]
        contract = decode_contract_revision(
            contract_id, selected_revision, selected["payload"], selected["digest"]
        )
        if schema_version >= 13:
            contract = _overlay_authorization_attribution(contract, selected, contract_id)
        state = selected["state"]
        if state != "authorized" and not (
            allow_unusable_revision and state in ("revoked", "superseded")
        ):
            raise ImplementationContractError(_unusable_revision_message(selected, contract_id))

    _validate_stored_contract(connection, contract_id, row, selected_revision, contract)
    return contract


def load_contract_document(
    connection: sqlite3.Connection,
    contract_id: UUID,
    revision: int,
) -> ImplementationContract:
    """Load one contract revision document regardless of its lifecycle state.

    Read-only retrieval for listing. Draft, revoked and superseded revisions
    are returned exactly as stored; loading one never authorizes work and never
    relaxes the checks used by scope enforcement. Identity, digest and scope
    are still verified against the contract row.
    """
    schema_version = _require_contract_schema(connection)
    row = connection.execute(
        "SELECT proposal_id, scope_digest, payload FROM implementation_contracts WHERE id = ?",
        (str(contract_id),),
    ).fetchone()
    if row is None:
        raise ImplementationContractError(f"Implementation contract not found: {contract_id}")

    if schema_version < 12:
        if revision != 1:
            raise ImplementationContractError(
                f"Implementation contract revision {revision} does not exist: {contract_id}"
            )
        contract = ImplementationContract.model_validate_json(row["payload"])
    else:
        selected = _select_contract_revision(connection, contract_id, revision, schema_version)
        contract = decode_contract_revision(
            contract_id, selected["revision"], selected["payload"], selected["digest"]
        )
        if schema_version >= 13:
            contract = _overlay_authorization_attribution(contract, selected, contract_id)

    _validate_stored_contract(connection, contract_id, row, revision, contract)
    return contract


def list_implementation_contracts(
    store: ProjectStore, proposal_id: UUID, limit: int, offset: int
) -> list[ImplementationContract]:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_version = _require_contract_schema(connection)
        if schema_version < 12:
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

        # Listing reports what exists, whatever state each revision is in.
        # current_revision is the document the contract currently stands at;
        # state stays available through the contract and history tools.
        rows = connection.execute(
            """
            SELECT id, current_revision FROM implementation_contracts
            WHERE proposal_id = ?
            ORDER BY scope_digest
            LIMIT ? OFFSET ?
            """,
            (str(proposal_id), limit, offset),
        )
        return [
            load_contract_document(connection, UUID(row["id"]), row["current_revision"])
            for row in rows
        ]


def load_contract_revision_status(
    connection: sqlite3.Connection,
    contract_id: UUID,
    revision: int,
) -> ContractRevisionStatus:
    """Read the lifecycle and revocation facts recorded for one revision."""
    schema_version = _require_contract_schema(connection)
    columns = "revision, state"
    if schema_version >= 14:
        columns += ", revoked_by, revoked_at, revocation_reason, superseded_by_revision"

    row = connection.execute(
        f"""
        SELECT {columns}
        FROM implementation_contract_revisions
        WHERE contract_id = ? AND revision = ?
        """,
        (str(contract_id), revision),
    ).fetchone()
    if row is None:
        raise ImplementationContractError(
            f"Implementation contract revision {revision} not found: {contract_id}"
        )

    return ContractRevisionStatus(
        revision=row["revision"],
        state=row["state"],
        revoked_by=row["revoked_by"] if schema_version >= 14 else None,
        revoked_at=(
            datetime.fromisoformat(row["revoked_at"])
            if schema_version >= 14 and row["revoked_at"] is not None
            else None
        ),
        revocation_reason=row["revocation_reason"] if schema_version >= 14 else None,
        superseded_by_revision=(row["superseded_by_revision"] if schema_version >= 14 else None),
        baseline=load_contract_baseline(connection, contract_id, revision),
    )


def load_contract_revision(
    connection: sqlite3.Connection,
    contract_id: UUID,
    revision: int | None = None,
    *,
    allow_unusable_revision: bool = False,
) -> tuple[ImplementationContract, int, bool]:
    schema_version = _require_contract_schema(connection)
    contract = load_contract(
        connection,
        contract_id,
        revision,
        allow_unusable_revision=allow_unusable_revision,
    )

    if schema_version < 12:
        return contract, 1, True

    row = connection.execute(
        "SELECT current_revision FROM implementation_contracts WHERE id = ?",
        (str(contract_id),),
    ).fetchone()
    if row is None:
        raise ImplementationContractError(f"Implementation contract not found: {contract_id}")

    current_revision = row["current_revision"]
    if revision is None:
        selected_revision = connection.execute(
            """
            SELECT MAX(revision)
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND state = 'authorized'
            """,
            (str(contract_id),),
        ).fetchone()[0]
    else:
        selected_revision = revision

    return contract, selected_revision, selected_revision == current_revision


def revise_implementation_contract(
    store: ProjectStore,
    contract_id: UUID,
    expected_revision: int,
    rationale: str,
    record_ids: tuple[UUID, ...] = (),
    *,
    baseline_commit: str | None = None,
    allowed_paths: tuple[str, ...] = (),
    prohibited_paths: tuple[str, ...] = (),
    exclusions: tuple[str, ...] = (),
    assumptions: tuple[str, ...] = (),
    open_questions: tuple[str, ...] = (),
    work_type: WorkType = DEFAULT_WORK_TYPE,
) -> ContractRevisionSummary:
    """Stage a draft revision of an authorized execution contract.

    A draft revision is never authorized scope. It cannot be loaded for scope
    enforcement, evidence recording or retrieval until the owner authorizes it
    through the CLI.
    """
    if not rationale.strip():
        raise ImplementationScopeArgumentError("A revision rationale is required.")

    execution_scope = {
        "baseline_commit": baseline_commit,
        "allowed_paths": allowed_paths,
        "prohibited_paths": prohibited_paths,
        "exclusions": exclusions,
        "assumptions": assumptions,
        "open_questions": open_questions,
        "work_type": work_type,
    }
    _ensure_scope_statements(execution_scope)

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        require_schema_version(
            connection,
            feature="Implementation contract revisions",
            minimum=12,
        )
        row = connection.execute(
            """
            SELECT proposal_id, current_revision
            FROM implementation_contracts
            WHERE id = ?
            """,
            (str(contract_id),),
        ).fetchone()
        if row is None:
            raise ImplementationContractError(f"Implementation contract not found: {contract_id}")

        pending = connection.execute(
            """
            SELECT revision
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND state = 'draft'
            ORDER BY revision
            LIMIT 1
            """,
            (str(contract_id),),
        ).fetchone()
        if pending is not None:
            raise ImplementationContractRevisionError(
                f"Implementation contract revision {pending['revision']} is a draft awaiting "
                "owner authorization; authorize it before revising."
            )

        current_revision = row["current_revision"]
        if expected_revision != current_revision:
            raise ImplementationContractRevisionError(
                f"Implementation contract revision {expected_revision} is not current; "
                f"the current revision is {current_revision}."
            )

        # The current revision may be revoked or superseded: a new draft lets the
        # owner recover the contract without reusing an unusable revision. A
        # still-authorized current revision is loaded exactly as before.
        base = load_contract(
            connection,
            contract_id,
            current_revision,
            allow_unusable_revision=True,
        )
        scope = _current_scope(
            connection,
            base.scope.approval.proposal_id,
            base.scope.approval.proposal_revision,
            record_ids,
            execution_scope,
        )

        new_revision = current_revision + 1
        new_contract = ImplementationContract(
            id=contract_id,
            scope=scope,
            authorized_by=base.authorized_by,
            authorized_at=base.authorized_at,
            authorized_graph_revision=base.authorized_graph_revision,
        )
        payload = new_contract.model_dump_json()
        digest = contract_payload_digest(payload)
        created_at = datetime.now(UTC)

        connection.execute(
            """
            INSERT INTO implementation_contract_revisions (
                contract_id, revision, payload, digest, state, rationale, created_at
            )
            VALUES (?, ?, ?, ?, 'draft', ?, ?)
            """,
            (
                str(contract_id),
                new_revision,
                payload,
                digest,
                rationale,
                created_at.isoformat(),
            ),
        )
        updated = connection.execute(
            """
            UPDATE implementation_contracts
            SET current_revision = ?
            WHERE id = ? AND current_revision = ?
            """,
            (new_revision, str(contract_id), current_revision),
        )
        if updated.rowcount != 1:
            raise ImplementationContractRevisionError(
                "The implementation contract revision changed concurrently."
            )

        return ContractRevisionSummary(
            revision=new_revision,
            state="draft",
            digest=digest,
            created_at=created_at,
            rationale=rationale,
            is_current=True,
        )
