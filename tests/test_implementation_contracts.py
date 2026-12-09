from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.application.implementation_contracts import get_implementation_contract
from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import draft_proposal, revise_proposal
from ody_mcp.cli import main as runtime_main
from ody_mcp.domain.evidence import ImplementationEvidence, VerificationEvidence
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.evidence_store import EvidenceStore, EvidenceStoreError
from ody_mcp.implementation_store import (
    ImplementationContractError,
    authorize_implementation,
    list_implementation_contracts,
    preview_implementation_scope,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.server import build_server
from ody_mcp.store import SchemaUpgradeRequiredError

COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40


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


def apply_fixture(store, revision):
    return approve_proposal(
        store,
        revision.proposal_id,
        revision.revision,
        approver="Fixture owner",
        expected_digest=proposal_digest(revision),
    ).approval


@pytest.fixture
def authorized(project_store, pending):
    apply_fixture(project_store, pending)
    scope = preview_implementation_scope(project_store, pending.proposal_id, pending.revision)
    return authorize_implementation(project_store, scope, "Fixture authorizer")


def evidence_for(record, *, contract_id=None, criteria=(), outcome="passed", commit=COMMIT):
    return ImplementationEvidence(
        id=uuid4(),
        record_id=record.id,
        record_revision=record.revision,
        source_commit=commit,
        implementation_paths=("src/corrections.py",),
        verification=VerificationEvidence(
            method="Correction acceptance",
            outcome=outcome,
            summary="Observed the correction behavior.",
            references=("ci://runs/42",),
            acceptance_criterion_ids=criteria,
        ),
        contract_id=contract_id,
    )


def test_contract_requires_separate_authorization_and_exact_applied_scope(
    project_store, pending, graph
):
    with pytest.raises(ImplementationContractError, match="exact applied"):
        preview_implementation_scope(project_store, pending.proposal_id, 1)

    revised = revise_proposal(
        project_store,
        pending.proposal_id,
        expected_proposal_revision=1,
        expected_graph_revision=pending.base_graph_revision,
        title=pending.title,
        summary=pending.summary,
        rationale=pending.rationale,
        operations=pending.operations,
    )
    approval = apply_fixture(project_store, revised)
    before = project_store.get_summary()
    assert list_implementation_contracts(project_store, pending.proposal_id, 20, 0) == []
    with pytest.raises(ImplementationContractError, match="exact applied"):
        preview_implementation_scope(project_store, pending.proposal_id, 1)
    with pytest.raises(ImplementationContractError, match="created or revised"):
        preview_implementation_scope(project_store, pending.proposal_id, 2, (graph[1].id,))

    scope = preview_implementation_scope(project_store, pending.proposal_id, 2, (graph[2].id,))
    assert scope.approval == approval
    assert [record.id for record in scope.records] == [graph[2].id]
    with pytest.raises(ImplementationContractError, match="no longer matches"):
        authorize_implementation(
            project_store,
            scope.model_copy(update={"digest": "0" * 64}),
            "Fixture authorizer",
        )

    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    assert authorize_implementation(project_store, scope, "Retry") == contract
    assert contract.authorized_by == "Fixture authorizer"
    assert contract.authorized_graph_revision == before.graph_revision
    assert project_store.get_summary() == before


def test_scope_stays_valid_after_an_unrelated_change_before_approval(project_store, pending):
    KnowledgeStore(project_store).append_revision(
        Requirement(
            id=uuid4(),
            revision=1,
            title="Unrelated requirement",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement="Owners can start reviews.",
        ),
        expected_revision=0,
    )

    approval = apply_fixture(project_store, pending)

    assert approval.base_graph_revision != pending.base_graph_revision

    scope = preview_implementation_scope(project_store, pending.proposal_id, pending.revision)
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    report = get_implementation_contract(project_store, contract.id)

    assert contract.scope == scope
    assert report.contract == contract
    assert report.state == "authorized"


def test_contract_becomes_stale_when_scoped_revision_changes(project_store, authorized, graph):
    requirement, story, _, _ = graph
    knowledge = KnowledgeStore(project_store)
    knowledge.append_revision(story.model_copy(update={"revision": 2}), expected_revision=1)
    assert get_implementation_contract(project_store, authorized.id).state == "authorized"

    knowledge.append_revision(requirement.model_copy(update={"revision": 3}), expected_revision=2)
    with pytest.raises(ImplementationContractError, match="changed records"):
        authorize_implementation(project_store, authorized.scope, "Fixture authorizer")

    report = get_implementation_contract(project_store, authorized.id)
    assert report.state == "stale"
    assert report.superseded_record_ids == [requirement.id]
    assert report.contract == authorized


def test_contract_verification_scopes_commit_revision_and_criteria(
    project_store, authorized, graph
):
    requirement, behavior = (
        next(record for record in authorized.scope.records if record.id == graph[index].id)
        for index in (0, 2)
    )
    criterion_id = behavior.acceptance_criteria[0].id
    evidence = EvidenceStore(project_store)
    with pytest.raises(EvidenceStoreError, match="outside the implementation contract"):
        evidence.record(evidence_for(graph[0], contract_id=authorized.id))
    with pytest.raises(EvidenceStoreError, match="belong to the referenced behavior"):
        evidence.record(evidence_for(behavior, contract_id=authorized.id, criteria=(uuid4(),)))
    with pytest.raises(EvidenceStoreError, match="Implementation contract not found"):
        evidence.record(evidence_for(behavior, contract_id=uuid4()))

    evidence.record(evidence_for(requirement))
    evidence.record(evidence_for(requirement, contract_id=authorized.id, commit=OTHER_COMMIT))
    evidence.record(evidence_for(behavior, contract_id=authorized.id))
    report = get_implementation_contract(project_store, authorized.id, source_commit=COMMIT)
    assert report.verification.status == "stale"
    assert report.verification.uncovered_criteria == {
        behavior.id: list(behavior.acceptance_criteria)
    }

    evidence.record(evidence_for(requirement, contract_id=authorized.id))
    evidence.record(
        evidence_for(
            behavior,
            contract_id=authorized.id,
            criteria=(criterion_id,),
            outcome="failed",
        )
    )
    assert (
        get_implementation_contract(
            project_store, authorized.id, source_commit=COMMIT
        ).verification.status
        == "failed"
    )

    saved = evidence.record(
        evidence_for(behavior, contract_id=authorized.id, criteria=(criterion_id,))
    )
    report = get_implementation_contract(project_store, authorized.id, source_commit=COMMIT)
    assert report.verification.status == "failed"
    assert report.verification.uncovered_criteria == {}
    assert saved in [item.latest_evidence for item in report.verification.progress]


def test_contract_verification_uses_shared_vocabulary_and_coverage(
    project_store, authorized, graph
):
    requirement, behavior = (
        next(record for record in authorized.scope.records if record.id == graph[index].id)
        for index in (0, 2)
    )
    criterion_ids = tuple(criterion.id for criterion in behavior.acceptance_criteria)
    evidence = EvidenceStore(project_store)
    evidence.record(evidence_for(requirement, contract_id=authorized.id))
    evidence.record(evidence_for(behavior, contract_id=authorized.id, criteria=criterion_ids))

    report = get_implementation_contract(project_store, authorized.id, source_commit=COMMIT)

    assert report.verification.status == "verified"
    assert report.verification.uncovered_criteria == {}
    assert all(item.status == "verified" for item in report.verification.progress)
    covered = {item.record_id: item.covered_criterion_ids for item in report.verification.progress}
    assert covered == {requirement.id: [], behavior.id: list(criterion_ids)}


def test_contract_migration_preserves_v6_evidence_and_graph(project_store, graph, pending):
    requirement = graph[0]
    with project_store.connect() as connection:
        connection.execute("DROP INDEX idx_implementation_evidence_contract")
        connection.execute("ALTER TABLE implementation_evidence DROP COLUMN contract_id")
        connection.execute("DROP TABLE implementation_candidates")
        connection.execute("DROP TABLE implementation_contracts")
        connection.execute("DROP TABLE request_receipts")
        connection.execute("UPDATE metadata SET value = 6 WHERE key = 'schema_version'")

    evidence = EvidenceStore(project_store)
    original = evidence.record(evidence_for(requirement))
    before = project_store.get_summary()
    with pytest.raises(SchemaUpgradeRequiredError, match="migrate"):
        list_implementation_contracts(project_store, pending.proposal_id, 20, 0)

    assert project_store.migrate_schema() == CURRENT_SCHEMA_VERSION
    assert project_store.get_summary().graph_revision == before.graph_revision
    assert evidence.list(requirement.id, 1, COMMIT, 20, 0).evidence == [original]
    assert (
        evidence.record(evidence_for(requirement).model_copy(update={"id": original.id}))
        == original
    )
    assert list_implementation_contracts(project_store, pending.proposal_id, 20, 0) == []


@pytest.mark.anyio
async def test_contract_mcp_is_read_only_and_cli_requires_a_terminal(
    project_store, authorized, capsys
):
    proposal_id = authorized.scope.approval.proposal_id
    async with Client(build_server(project_store)) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert "authorize_implementation" not in names
        listed = await client.call_tool(
            "list_implementation_contracts", {"proposal_id": str(proposal_id)}
        )
        report = await client.call_tool(
            "get_implementation_contract", {"contract_id": str(authorized.id)}
        )
    assert listed.structured_content["result"] == [authorized.model_dump(mode="json")]
    assert report.structured_content["state"] == "authorized"
    assert report.structured_content["verification"] is None

    with pytest.raises(SystemExit, match="1"):
        main(
            [
                "authorize-implementation",
                "--state",
                str(project_store.database_path),
                "--proposal",
                str(proposal_id),
                "--revision",
                "1",
            ]
        )
    stderr = capsys.readouterr().err
    assert "requires an interactive terminal" in stderr
    assert "[AUTHORIZATION_REQUIRED]" in stderr
    assert list_implementation_contracts(project_store, proposal_id, 20, 0) == [authorized]


def main(argv):
    return runtime_main(argv, _legacy=True)
