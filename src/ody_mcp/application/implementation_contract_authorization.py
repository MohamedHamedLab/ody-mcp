"""Owner authorisation of one exact implementation contract revision.

Authorisation records the exact scope the owner saw and, on schema 15 and
later, captures the repository root, resolved baseline commit and working-tree
state at that moment. It does not check a diff or restrict symbols. Only the
interactive owner CLI calls this module; no MCP tool exposes it.
"""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from pydantic import BaseModel

from ..domain.implementation import (
    ContractBaseline,
    ContractRevisionState,
    ImplementationContract,
)
from ..implementation_store import (
    ImplementationContractError,
    decode_contract_revision,
)
from ..store import ProjectStore, require_schema_version
from .implementation_baseline import (
    BaselineInspection,
    baseline_column_values,
    capture_baseline,
    inspect_baseline,
    load_contract_baseline,
)
from .implementation_contract_validation import (
    ContractIssueSeverity,
    ImplementationContractValidation,
    validate_implementation_contract_at_connection,
)
from .proposal_workflow import current_graph_revision


class ContractRevisionAuthorizationPreview(BaseModel):
    contract_id: UUID
    requested_revision: int
    current_revision: int
    state: ContractRevisionState | None
    digest: str | None
    created_at: datetime | None
    rationale: str | None
    contract: ImplementationContract | None
    validation: ImplementationContractValidation
    baseline_capture_supported: bool = False
    baseline_inspection: BaselineInspection | None = None
    recorded_baseline: ContractBaseline | None = None


class ContractRevisionAuthorizationOutcome(BaseModel):
    contract_id: UUID
    revision: int
    revision_digest: str
    state: ContractRevisionState
    newly_authorized: bool
    authorized_by: str | None
    authorized_at: datetime | None
    authorized_graph_revision: int | None


class ContractRevisionNotEligibleError(ImplementationContractError):
    def __init__(
        self,
        contract_id: UUID,
        revision: int,
        validation: ImplementationContractValidation,
    ) -> None:
        self.validation = validation
        blocking = sorted(
            {
                issue.code.value
                for issue in validation.issues
                if issue.severity == ContractIssueSeverity.ERROR
            }
        )
        names = ", ".join(blocking) if blocking else "unknown blocking issue"
        super().__init__(
            f"Implementation contract {contract_id} revision {revision} is not "
            f"eligible for authorization: {names}."
        )


class ContractRevisionAuthorizationMismatchError(ImplementationContractError):
    pass


class ContractRevisionNotAuthorizableError(ImplementationContractError):
    """An existing revision can never be promoted to authorized again."""


def _require_authorization_schema(connection) -> int:
    return require_schema_version(
        connection,
        feature="Implementation contract revision authorization",
        minimum=14,
    )


def preview_contract_revision_authorization(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
) -> ContractRevisionAuthorizationPreview:
    """Build a read-only preview of one exact revision for owner review."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_version = _require_authorization_schema(connection)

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

        current_revision = row["current_revision"]

        revision_row = connection.execute(
            """
            SELECT revision, payload, digest, state, rationale, created_at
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

        try:
            contract = decode_contract_revision(
                contract_id,
                revision,
                revision_row["payload"],
                revision_row["digest"],
            )
        except ImplementationContractError:
            contract = None

        validation = validate_implementation_contract_at_connection(
            connection,
            contract_id,
            revision,
            require_authorized=False,
        )

        baseline_capture_supported = schema_version >= 15
        baseline_inspection = None
        recorded_baseline = None

        if baseline_capture_supported:
            project = connection.execute(
                "SELECT repository_root FROM project WHERE singleton = 1"
            ).fetchone()
            if project is not None:
                baseline_inspection = inspect_baseline(
                    project["repository_root"],
                    baseline_commit=(contract.scope.baseline_commit if contract else None),
                )
            recorded_baseline = load_contract_baseline(connection, contract_id, revision)

    return ContractRevisionAuthorizationPreview(
        contract_id=contract_id,
        requested_revision=revision,
        current_revision=current_revision,
        state=state,
        digest=revision_row["digest"],
        created_at=datetime.fromisoformat(revision_row["created_at"]),
        rationale=revision_row["rationale"],
        contract=contract,
        validation=validation,
        baseline_capture_supported=baseline_capture_supported,
        baseline_inspection=baseline_inspection,
        recorded_baseline=recorded_baseline,
    )


def authorize_contract_revision(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
    authorized_by: str,
    *,
    expected_digest: str,
    allow_dirty: bool = False,
) -> ContractRevisionAuthorizationOutcome:
    """Promote one exact draft revision to authorized scope atomically."""
    if not authorized_by.strip():
        raise ImplementationContractError("An authorizer is required.")

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        schema_version = _require_authorization_schema(connection)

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

        current_revision = row["current_revision"]

        revision_row = connection.execute(
            """
            SELECT revision, payload, digest, state, authorized_by, authorized_at,
                   authorized_graph_revision
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = ?
            """,
            (str(contract_id), revision),
        ).fetchone()

        if revision_row is None:
            raise ImplementationContractError(
                f"Implementation contract revision {revision} not found: {contract_id}"
            )

        stored_state = cast(ContractRevisionState, revision_row["state"])

        if stored_state in ("revoked", "superseded"):
            raise ContractRevisionNotAuthorizableError(
                f"Implementation contract revision {revision} is {stored_state} and "
                "cannot be authorized again. Its authorization is terminal; stage a "
                "new revision instead."
            )

        if revision != current_revision:
            raise ContractRevisionAuthorizationMismatchError(
                f"Implementation contract revision {revision} is not current; "
                f"the current revision is {current_revision}."
            )

        if revision_row["digest"] != expected_digest:
            raise ContractRevisionAuthorizationMismatchError(
                f"Implementation contract revision {revision} digest does not match "
                "the previewed digest."
            )

        if stored_state == "authorized":
            if (
                revision_row["authorized_by"] is None
                or revision_row["authorized_at"] is None
                or revision_row["authorized_graph_revision"] is None
            ):
                raise ImplementationContractError(
                    f"Implementation contract {contract_id} revision {revision} is "
                    "authorized without recorded authorization attribution."
                )

            return ContractRevisionAuthorizationOutcome(
                contract_id=contract_id,
                revision=revision,
                revision_digest=revision_row["digest"],
                state="authorized",
                newly_authorized=False,
                authorized_by=revision_row["authorized_by"],
                authorized_at=datetime.fromisoformat(revision_row["authorized_at"]),
                authorized_graph_revision=revision_row["authorized_graph_revision"],
            )

        validation = validate_implementation_contract_at_connection(
            connection,
            contract_id,
            revision,
            require_authorized=False,
        )

        if not validation.eligible:
            raise ContractRevisionNotEligibleError(contract_id, revision, validation)

        baseline = None
        if schema_version >= 15:
            contract = decode_contract_revision(
                contract_id,
                revision,
                revision_row["payload"],
                revision_row["digest"],
            )
            project = connection.execute(
                "SELECT repository_root FROM project WHERE singleton = 1"
            ).fetchone()
            if project is None:
                raise ImplementationContractError("Project identity does not exist.")
            baseline = capture_baseline(
                project["repository_root"],
                baseline_commit=contract.scope.baseline_commit,
                allow_dirty=allow_dirty,
            )

        authorized_at = datetime.now(UTC)
        authorized_graph_revision = current_graph_revision(connection)

        assignments = [
            "state = 'authorized'",
            "authorized_by = ?",
            "authorized_at = ?",
            "authorized_graph_revision = ?",
        ]
        parameters: list[object] = [
            authorized_by,
            authorized_at.isoformat(),
            authorized_graph_revision,
        ]

        if baseline is not None:
            assignments.extend(
                [
                    "repository_root = ?",
                    "baseline_commit = ?",
                    "baseline_dirty = ?",
                    "baseline_dirty_paths = ?",
                    "baseline_captured_at = ?",
                ]
            )
            parameters.extend(baseline_column_values(baseline))

        parameters.extend([str(contract_id), revision, expected_digest])

        updated = connection.execute(
            f"""
            UPDATE implementation_contract_revisions
            SET {", ".join(assignments)}
            WHERE contract_id = ?
              AND revision = ?
              AND state = 'draft'
              AND digest = ?
            """,
            parameters,
        )

        if updated.rowcount != 1:
            raise ContractRevisionAuthorizationMismatchError(
                "The implementation contract revision changed concurrently."
            )

        # Supersession happens in the same transaction as promotion. Only an
        # authorized revision can be superseded; drafts and already-revoked
        # revisions are untouched. Attribution, payload and digest are kept.
        connection.execute(
            """
            UPDATE implementation_contract_revisions
            SET state = 'superseded',
                superseded_by_revision = ?
            WHERE contract_id = ?
              AND revision <> ?
              AND state = 'authorized'
            """,
            (revision, str(contract_id), revision),
        )

        return ContractRevisionAuthorizationOutcome(
            contract_id=contract_id,
            revision=revision,
            revision_digest=expected_digest,
            state="authorized",
            newly_authorized=True,
            authorized_by=authorized_by,
            authorized_at=authorized_at,
            authorized_graph_revision=authorized_graph_revision,
        )
