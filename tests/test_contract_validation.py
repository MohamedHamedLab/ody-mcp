from uuid import uuid4

import pytest
from mcp import Client
from test_implementation_contracts import apply_fixture

from ody_mcp.application.implementation_contract_validation import (
    ContractIssueCode,
    ContractIssueSeverity,
    validate_implementation_contract,
)
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.contract_digest import contract_payload_digest
from ody_mcp.domain.implementation import ImplementationContract
from ody_mcp.domain.knowledge import AcceptanceCriterion, Behavior
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.server import build_server

COMMIT = "a" * 40
ALLOWED_PATH = "src/corrections.py"
NOT_CHECKED = {
    ContractIssueCode.BASELINE_COMMIT_UNVERIFIED,
    ContractIssueCode.DIFF_SCOPE_UNVERIFIED,
    ContractIssueCode.VERIFICATION_SPEC_UNVERIFIED,
    ContractIssueCode.SYMBOL_RESTRICTIONS_UNSUPPORTED,
}


@pytest.fixture
def pending(project_store, graph):
    requirement, _, behavior, _ = graph
    operations = tuple(
        ReviseRecord(
            expected_revision=record.revision,
            record=record.model_copy(update={"revision": 2}),
        )
        for record in (requirement, behavior)
    )
    return draft_proposal(
        project_store,
        title="Improve information corrections",
        summary="Refine the scoped requirement and behavior.",
        rationale="Keep information corrections reviewable.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=operations,
    )


def contract_for(
    project_store,
    pending,
    *,
    record_ids=(),
    work_type="behavior_implementation",
    open_questions=(),
    baseline_commit=COMMIT,
    allowed_paths=(ALLOWED_PATH,),
):
    apply_fixture(project_store, pending)
    scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        record_ids,
        baseline_commit=baseline_commit,
        allowed_paths=allowed_paths,
        open_questions=open_questions,
        work_type=work_type,
    )
    return authorize_implementation(project_store, scope, "Fixture authorizer")


def issue_codes(result):
    return {issue.code for issue in result.issues}


def test_complete_authorized_contract_is_eligible(project_store, pending, graph):
    contract = contract_for(project_store, pending)

    result = validate_implementation_contract(project_store, contract.id)

    assert result.eligible is True
    assert result.state == "authorized"
    assert result.revision == 1
    assert result.current_revision == 1
    assert NOT_CHECKED <= issue_codes(result)
    assert not any(issue.severity == ContractIssueSeverity.ERROR for issue in result.issues)


def test_draft_revision_is_not_authorized(project_store, pending, graph):
    contract = contract_for(project_store, pending)
    revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Broaden the scope.",
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )

    explicit = validate_implementation_contract(project_store, contract.id, revision=2)
    default = validate_implementation_contract(project_store, contract.id)

    for result in (explicit, default):
        assert result.eligible is False
        assert result.state == "draft"
        assert ContractIssueCode.CONTRACT_STATE_NOT_AUTHORIZED in issue_codes(result)


def test_explicit_non_current_revision_is_reported(project_store, pending, graph):
    contract = contract_for(project_store, pending)
    revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Broaden the scope.",
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )

    result = validate_implementation_contract(project_store, contract.id, revision=1)

    assert result.eligible is False
    assert result.state == "authorized"
    assert ContractIssueCode.CONTRACT_REVISION_NOT_CURRENT in issue_codes(result)


def test_scoped_record_revised_after_authorization_is_superseded(project_store, pending, graph):
    contract = contract_for(project_store, pending)
    behavior = graph[2]
    KnowledgeStore(project_store).append_revision(
        behavior.model_copy(update={"revision": 3}),
        expected_revision=2,
    )

    result = validate_implementation_contract(project_store, contract.id)
    superseded = [
        issue for issue in result.issues if issue.code == ContractIssueCode.SCOPED_RECORD_SUPERSEDED
    ]

    assert result.eligible is False
    assert [issue.subject_id for issue in superseded] == [behavior.id]


def test_behavior_contract_without_scoped_behavior_is_not_implementable(
    project_store, pending, graph
):
    contract = contract_for(project_store, pending, record_ids=(graph[0].id,))

    result = validate_implementation_contract(project_store, contract.id)

    assert result.eligible is False
    assert ContractIssueCode.NO_IMPLEMENTABLE_BEHAVIOR in issue_codes(result)


def test_open_question_blocks_eligibility(project_store, pending, graph):
    contract = contract_for(
        project_store,
        pending,
        open_questions=("Is the rejection case in scope?",),
    )

    result = validate_implementation_contract(project_store, contract.id)
    unresolved = [
        issue
        for issue in result.issues
        if issue.code == ContractIssueCode.UNRESOLVED_IMPLEMENTATION_QUESTION
    ]

    assert result.eligible is False
    assert len(unresolved) == 1
    assert "blocking" in unresolved[0].message


def test_refactor_without_behavior_is_eligible(project_store, pending, graph):
    contract = contract_for(
        project_store,
        pending,
        record_ids=(graph[0].id,),
        work_type="refactor",
        baseline_commit=None,
        allowed_paths=(),
    )

    result = validate_implementation_contract(project_store, contract.id)

    assert result.eligible is True
    assert ContractIssueCode.NO_IMPLEMENTABLE_BEHAVIOR not in issue_codes(result)


def test_criterion_outside_scoped_behavior_revision_is_reported(project_store, pending, graph):
    contract = contract_for(project_store, pending)
    forged_id = uuid4()

    with project_store.connect() as connection:
        row = connection.execute(
            """
            SELECT payload
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = 1
            """,
            (str(contract.id),),
        ).fetchone()
        document = ImplementationContract.model_validate_json(row["payload"])
        records = tuple(
            record.model_copy(
                update={
                    "acceptance_criteria": record.acceptance_criteria
                    + (AcceptanceCriterion(id=forged_id, statement="Forged criterion."),)
                }
            )
            if isinstance(record, Behavior)
            else record
            for record in document.scope.records
        )
        forged = document.model_copy(
            update={"scope": document.scope.model_copy(update={"records": records})}
        )
        payload = forged.model_dump_json()
        connection.execute(
            """
            UPDATE implementation_contract_revisions
            SET payload = ?, digest = ?
            WHERE contract_id = ? AND revision = 1
            """,
            (payload, contract_payload_digest(payload), str(contract.id)),
        )

    result = validate_implementation_contract(project_store, contract.id)
    codes = issue_codes(result)

    assert result.eligible is False
    assert ContractIssueCode.CRITERION_NOT_IN_BEHAVIOR in codes
    assert ContractIssueCode.SCOPED_RECORD_SUPERSEDED not in codes


def test_constraining_decision_revised_after_authorization_is_reported(
    project_store, pending, graph
):
    contract = contract_for(project_store, pending)
    decision = graph[3]
    KnowledgeStore(project_store).append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    result = validate_implementation_contract(project_store, contract.id)
    changed = [
        issue
        for issue in result.issues
        if issue.code == ContractIssueCode.CONSTRAINING_DECISION_CHANGED
    ]

    assert result.eligible is False
    assert [issue.subject_id for issue in changed] == [decision.id]


def test_not_checked_findings_never_flip_eligibility(project_store, pending, graph):
    contract = contract_for(project_store, pending)

    result = validate_implementation_contract(project_store, contract.id)

    assert result.issues
    assert all(issue.severity == ContractIssueSeverity.NOT_CHECKED for issue in result.issues)
    assert result.eligible is True


def test_validation_is_read_only(project_store, pending, graph):
    contract = contract_for(project_store, pending)
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "implementation_evidence",
        "change_proposals",
        "implementation_contracts",
        "implementation_contract_revisions",
    )

    def snapshot():
        with project_store.connect() as connection:
            counts = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables
            }
        return project_store.get_summary().graph_revision, counts

    before = snapshot()
    validate_implementation_contract(project_store, contract.id)
    after = snapshot()

    assert after == before


def test_validation_is_deterministic(project_store, pending, graph):
    contract = contract_for(project_store, pending)

    first = validate_implementation_contract(project_store, contract.id)
    second = validate_implementation_contract(project_store, contract.id)

    assert first.model_dump_json() == second.model_dump_json()


@pytest.mark.anyio
async def test_validation_tool_is_registered_and_returns_structured_result(
    project_store, pending, graph
):
    contract = contract_for(project_store, pending)

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        result = await client.call_tool(
            "validate_implementation_contract", {"contract_id": str(contract.id)}
        )

    names = {tool.name for tool in tools.tools}
    assert len(tools.tools) == 29
    assert "validate_implementation_contract" in names
    assert not result.is_error
    assert result.structured_content["eligible"] is True
    assert result.structured_content["contract_id"] == str(contract.id)
