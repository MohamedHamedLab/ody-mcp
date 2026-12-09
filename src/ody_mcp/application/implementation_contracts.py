import datetime
from uuid import UUID

from pydantic import BaseModel

from ..domain.evidence import SourceCommit
from ..domain.implementation import (
    ContractBaseline,
    ContractRevisionState,
    ContractRevisionStatus,
    ContractState,
    ImplementationContract,
)
from ..domain.knowledge import AcceptanceCriterion
from ..implementation_store import (
    ContractRevisionSummary,
    ImplementationContractError,
    load_contract_revision,
    load_contract_revision_status,
)
from ..store import ProjectStore, require_schema_version
from .implementation_baseline import load_contract_baseline
from .implementation_contract_freshness import (
    ContractFreshness,
    FreshnessReasonCode,
    FreshnessState,
    evaluate_contract_freshness,
)
from .proposal_workflow import current_graph_revision
from .verification_status import (
    RecordProgress,
    VerificationStatus,
    aggregate_status,
    record_progress,
)


class ContractVerification(BaseModel):
    source_commit: SourceCommit
    status: VerificationStatus
    progress: list[RecordProgress]
    uncovered_criteria: dict[UUID, list[AcceptanceCriterion]]


class ImplementationContractReport(BaseModel):
    contract: ImplementationContract
    state: ContractState
    revision_state: ContractRevisionState
    scope_recorded: bool
    graph_revision: int
    revision: int
    is_current: bool
    superseded_record_ids: list[UUID]
    freshness: ContractFreshness
    revoked_by: str | None = None
    revoked_at: datetime.datetime | None = None
    revocation_reason: str | None = None
    superseded_by_revision: int | None = None
    baseline: ContractBaseline | None = None
    verification: ContractVerification | None = None


class ContractRevisionHistory(BaseModel):
    contract_id: UUID
    current_revision: int
    revisions: list[ContractRevisionSummary]


def _verification_report(
    contract: ImplementationContract,
    commit: SourceCommit,
    progress: list[RecordProgress],
) -> ContractVerification:
    uncovered = {
        item.record_id: item.uncovered_criteria for item in progress if item.uncovered_criteria
    }
    return ContractVerification(
        source_commit=commit,
        status=aggregate_status(progress),
        progress=progress,
        uncovered_criteria=uncovered,
    )


def get_implementation_contract(
    store: ProjectStore,
    contract_id: UUID,
    revision: int | None = None,
    source_commit: SourceCommit | None = None,
) -> ImplementationContractReport:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_version = require_schema_version(
            connection,
            feature="Implementation contracts",
            minimum=7,
        )
        contract, selected_revision, is_current = load_contract_revision(
            connection,
            contract_id,
            revision,
            allow_unusable_revision=revision is not None,
        )
        if schema_version >= 12:
            status = load_contract_revision_status(connection, contract_id, selected_revision)
        else:
            status = ContractRevisionStatus(revision=1, state="authorized")
        freshness = evaluate_contract_freshness(connection, contract, status=status)
        graph_revision = current_graph_revision(connection)
        verification = None
        if source_commit is not None:
            progress = [
                record_progress(connection, record, source_commit, True, contract_id=contract_id)
                for record in contract.scope.records
            ]
            verification = _verification_report(contract, source_commit, progress)

    return ImplementationContractReport(
        contract=contract,
        state="stale" if freshness.state is FreshnessState.STALE else "authorized",
        revision_state=status.state,
        scope_recorded=contract.scope.scope_recorded,
        graph_revision=graph_revision,
        revision=selected_revision,
        is_current=is_current,
        superseded_record_ids=[
            reason.subject_id
            for reason in freshness.reasons
            if reason.code is FreshnessReasonCode.SCOPED_RECORD_SUPERSEDED
            and reason.subject_id is not None
        ],
        freshness=freshness,
        revoked_by=status.revoked_by,
        revoked_at=status.revoked_at,
        revocation_reason=status.revocation_reason,
        superseded_by_revision=status.superseded_by_revision,
        baseline=status.baseline,
        verification=verification,
    )


def get_implementation_contract_history(
    store: ProjectStore, contract_id: UUID
) -> ContractRevisionHistory:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_version = require_schema_version(
            connection,
            feature="Implementation contract revisions",
            minimum=12,
        )
        row = connection.execute(
            "SELECT current_revision FROM implementation_contracts WHERE id = ?",
            (str(contract_id),),
        ).fetchone()
        if row is None:
            raise ImplementationContractError(f"Implementation contract not found: {contract_id}")

        current_revision = row["current_revision"]

        if schema_version >= 14:
            rows = connection.execute(
                """
                SELECT revision, state, digest, created_at, rationale,
                       authorized_by, authorized_at, authorized_graph_revision,
                       revoked_by, revoked_at, revocation_reason, superseded_by_revision
                FROM implementation_contract_revisions
                WHERE contract_id = ?
                ORDER BY revision
                """,
                (str(contract_id),),
            ).fetchall()
        elif schema_version >= 13:
            rows = connection.execute(
                """
                SELECT revision, state, digest, created_at, rationale,
                       authorized_by, authorized_at, authorized_graph_revision
                FROM implementation_contract_revisions
                WHERE contract_id = ?
                ORDER BY revision
                """,
                (str(contract_id),),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT revision, state, digest, created_at, rationale
                FROM implementation_contract_revisions
                WHERE contract_id = ?
                ORDER BY revision
                """,
                (str(contract_id),),
            ).fetchall()

        revisions = [
            ContractRevisionSummary(
                revision=revision["revision"],
                state=revision["state"],
                digest=revision["digest"],
                created_at=datetime.datetime.fromisoformat(revision["created_at"]),
                rationale=revision["rationale"],
                is_current=revision["revision"] == current_revision,
                authorized_by=(revision["authorized_by"] if schema_version >= 13 else None),
                authorized_at=(
                    datetime.datetime.fromisoformat(revision["authorized_at"])
                    if schema_version >= 13 and revision["authorized_at"] is not None
                    else None
                ),
                authorized_graph_revision=(
                    revision["authorized_graph_revision"] if schema_version >= 13 else None
                ),
                revoked_by=(revision["revoked_by"] if schema_version >= 14 else None),
                revoked_at=(
                    datetime.datetime.fromisoformat(revision["revoked_at"])
                    if schema_version >= 14 and revision["revoked_at"] is not None
                    else None
                ),
                revocation_reason=(revision["revocation_reason"] if schema_version >= 14 else None),
                superseded_by_revision=(
                    revision["superseded_by_revision"] if schema_version >= 14 else None
                ),
                baseline=load_contract_baseline(connection, contract_id, revision["revision"]),
            )
            for revision in rows
        ]

    return ContractRevisionHistory(
        contract_id=contract_id,
        current_revision=current_revision,
        revisions=revisions,
    )
