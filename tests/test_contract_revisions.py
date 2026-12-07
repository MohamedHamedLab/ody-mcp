from uuid import uuid4

import pytest

from ody_mcp.application.implementation_contracts import (
    get_implementation_contract,
    get_implementation_contract_history,
)
from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.contract_digest import contract_payload_digest
from ody_mcp.domain.evidence import ImplementationEvidence, VerificationEvidence
from ody_mcp.domain.implementation import ImplementationScopeArgumentError
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode
from ody_mcp.evidence_store import EvidenceStore, EvidenceStoreError
from ody_mcp.implementation_store import (
    ImplementationContractError,
    ImplementationContractRevisionError,
    authorize_implementation,
    load_contract,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.proposal_store import proposal_digest

COMMIT = "a" * 40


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


def test_revising_authorised_contract_creates_draft_revision(project_store, authorized):
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        original = connection.execute(
            """
            SELECT payload, digest FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = 1
            """,
            (str(authorized.id),),
        ).fetchone()

    summary = revise_implementation_contract(
        project_store,
        authorized.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        allowed_paths=("src/corrections.py",),
    )

    assert summary.revision == 2
    assert summary.state == "draft"
    assert summary.rationale == "Widen scope to the correction module."
    assert summary.is_current is True

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        rows = connection.execute(
            """
            SELECT revision, payload, digest, state, rationale
            FROM implementation_contract_revisions
            WHERE contract_id = ?
            ORDER BY revision
            """,
            (str(authorized.id),),
        ).fetchall()
        current = connection.execute(
            "SELECT current_revision FROM implementation_contracts WHERE id = ?",
            (str(authorized.id),),
        ).fetchone()[0]

    assert current == 2
    assert [row["revision"] for row in rows] == [1, 2]
    assert (rows[0]["payload"], rows[0]["digest"]) == (original["payload"], original["digest"])
    assert rows[0]["state"] == "authorized"
    assert rows[0]["rationale"] is None
    assert rows[1]["state"] == "draft"
    assert rows[1]["rationale"] == "Widen scope to the correction module."
    assert rows[1]["digest"] == contract_payload_digest(rows[1]["payload"])


def test_contract_retrieval_addresses_an_exact_revision(project_store, authorized):
    before = get_implementation_contract(project_store, authorized.id)
    assert before.revision == 1
    assert before.is_current is True

    revise_implementation_contract(
        project_store,
        authorized.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        allowed_paths=("src/corrections.py",),
    )

    default = get_implementation_contract(project_store, authorized.id)
    exact = get_implementation_contract(project_store, authorized.id, revision=1)

    assert default.revision == 1
    assert default.is_current is False
    assert exact.revision == 1
    assert exact.is_current is False
    assert default.contract == exact.contract == authorized


def test_contract_history_lists_every_revision(project_store, authorized):
    summary = revise_implementation_contract(
        project_store,
        authorized.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        allowed_paths=("src/corrections.py",),
    )

    history = get_implementation_contract_history(project_store, authorized.id)

    assert history.contract_id == authorized.id
    assert history.current_revision == 2
    assert [entry.revision for entry in history.revisions] == [1, 2]
    assert [entry.state for entry in history.revisions] == ["authorized", "draft"]
    assert [entry.is_current for entry in history.revisions] == [False, True]
    assert history.revisions[0].rationale is None
    assert history.revisions[1].rationale == "Widen scope to the correction module."
    assert history.revisions[1].digest == summary.digest
    assert all(len(entry.digest) == 64 for entry in history.revisions)


def test_second_revision_is_refused_while_a_draft_is_pending(project_store, authorized):
    revise_implementation_contract(
        project_store,
        authorized.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        allowed_paths=("src/corrections.py",),
    )

    with pytest.raises(ImplementationContractRevisionError, match="revision 2 is a draft") as error:
        revise_implementation_contract(
            project_store,
            authorized.id,
            expected_revision=2,
            rationale="Try to revise the draft.",
            allowed_paths=("src/corrections.py",),
        )

    failure = public_failure(error.value)
    assert failure is not None
    assert failure.code is ErrorCode.INVALID_ARGUMENT


def test_revision_requires_a_rationale(project_store, authorized):
    with pytest.raises(ImplementationScopeArgumentError, match="rationale"):
        revise_implementation_contract(
            project_store,
            authorized.id,
            expected_revision=1,
            rationale="   ",
        )


def test_draft_revision_does_not_authorise_work(project_store, pending, graph):
    apply_fixture(project_store, pending)
    requirement, behavior = graph[0], graph[2]

    initial_scope = preview_implementation_scope(
        project_store, pending.proposal_id, pending.revision, (requirement.id,)
    )
    contract = authorize_implementation(project_store, initial_scope, "Fixture authorizer")

    revised_scope = preview_implementation_scope(
        project_store, pending.proposal_id, pending.revision, (behavior.id,)
    )
    drafted = revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Move the scope to the behavior.",
        record_ids=(behavior.id,),
    )
    assert drafted.revision == 2
    assert drafted.state == "draft"

    with pytest.raises(ImplementationContractError, match="draft"):
        get_implementation_contract(project_store, contract.id, revision=2)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        with pytest.raises(ImplementationContractError, match="draft"):
            load_contract(connection, contract.id, revision=2)
        assert load_contract(connection, contract.id) == contract

    with pytest.raises(EvidenceStoreError, match="outside the implementation contract"):
        EvidenceStore(project_store).record(
            evidence_for(revised_scope.records[0], contract_id=contract.id)
        )
