from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from ..domain.evidence import SourceCommit, VerificationOutcome
from ..domain.implementation import ContractState, ImplementationContract
from ..domain.knowledge import AcceptanceCriterion, Behavior
from ..implementation_store import load_contract, superseded_records
from ..store import ProjectStore
from .proposal_workflow import current_graph_revision
from .verification_status import ProgressStatus, RecordProgress, record_progress


class ContractVerification(BaseModel):
    source_commit: SourceCommit
    status: Literal["passed", "failed", "blocked", "incomplete"]
    progress: list[RecordProgress]
    uncovered_criteria: dict[UUID, list[AcceptanceCriterion]]


class ImplementationContractReport(BaseModel):
    contract: ImplementationContract
    state: ContractState
    graph_revision: int
    superseded_record_ids: list[UUID]
    verification: ContractVerification | None = None


def _verification_report(
    contract: ImplementationContract,
    commit: SourceCommit,
    progress: list[RecordProgress],
) -> ContractVerification:
    uncovered = {}
    for record, item in zip(contract.scope.records, progress, strict=True):
        if not isinstance(record, Behavior):
            continue
        covered = {
            criterion_id
            for evidence in item.latest_verifications_by_method
            if evidence.verification is not None
            and evidence.verification.outcome is VerificationOutcome.PASSED
            for criterion_id in evidence.verification.acceptance_criterion_ids
        }
        gaps = [
            criterion
            for criterion in record.acceptance_criteria
            if criterion.id not in covered
        ]
        if gaps:
            uncovered[record.id] = gaps

    statuses = {item.status for item in progress}
    if ProgressStatus.FAILED in statuses:
        result = "failed"
    elif ProgressStatus.BLOCKED in statuses:
        result = "blocked"
    elif statuses == {ProgressStatus.PASSED} and not uncovered:
        result = "passed"
    else:
        result = "incomplete"
    return ContractVerification(
        source_commit=commit,
        status=result,
        progress=progress,
        uncovered_criteria=uncovered,
    )


def get_implementation_contract(
    store: ProjectStore, contract_id: UUID, source_commit: SourceCommit | None = None
) -> ImplementationContractReport:
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        contract = load_contract(connection, contract_id)
        superseded = superseded_records(connection, contract.scope)
        graph_revision = current_graph_revision(connection)
        verification = None
        if source_commit is not None:
            progress = [
                record_progress(
                    connection, record, source_commit, True, contract_id=contract_id
                )
                for record in contract.scope.records
            ]
            verification = _verification_report(contract, source_commit, progress)

    return ImplementationContractReport(
        contract=contract,
        state="stale" if superseded else "authorized",
        graph_revision=graph_revision,
        superseded_record_ids=[record.id for record in superseded],
        verification=verification,
    )
