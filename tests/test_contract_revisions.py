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
from ody_mcp.domain.implementation import (
    ImplementationContract,
    ImplementationScopeArgumentError,
)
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
    assert rows[0]["digest"] == contract_payload_digest(rows[0]["payload"])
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


def revise_with_widened_scope(store, contract):
    revised_scope = preview_implementation_scope(
        store,
        contract.scope.approval.proposal_id,
        contract.scope.approval.proposal_revision,
        allowed_paths=("src/corrections.py",),
    )
    summary = revise_implementation_contract(
        store,
        contract.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        allowed_paths=("src/corrections.py",),
    )
    return revised_scope, summary


def authorize_revision_directly(store, contract_id, revision):
    # Schema 13 makes revision-table attribution authoritative for every
    # authorized revision, so this loader-focused test writes it directly.
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        attribution = connection.execute(
            """
            SELECT authorized_by, authorized_at, authorized_graph_revision
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = 1
            """,
            (str(contract_id),),
        ).fetchone()
        connection.execute(
            """
            UPDATE implementation_contract_revisions
            SET state = 'authorized',
                authorized_by = ?,
                authorized_at = ?,
                authorized_graph_revision = ?
            WHERE contract_id = ? AND revision = ?
            """,
            (
                attribution["authorized_by"],
                attribution["authorized_at"],
                attribution["authorized_graph_revision"],
                str(contract_id),
                revision,
            ),
        )


def test_revised_revision_loads_through_the_same_document_loader(project_store, authorized):
    revised_scope, _ = revise_with_widened_scope(project_store, authorized)
    authorize_revision_directly(project_store, authorized.id, 2)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        loaded = load_contract(connection, authorized.id, revision=2)

        assert isinstance(loaded, ImplementationContract)
        assert loaded.id == authorized.id
        assert loaded.scope == revised_scope
        assert loaded.authorized_by == authorized.authorized_by
        assert loaded.authorized_at == authorized.authorized_at
        assert loaded.authorized_graph_revision == authorized.authorized_graph_revision
        assert load_contract(connection, authorized.id) == loaded

        rows = connection.execute(
            """
            SELECT revision, payload, digest
            FROM implementation_contract_revisions
            WHERE contract_id = ?
            ORDER BY revision
            """,
            (str(authorized.id),),
        ).fetchall()

    assert [row["revision"] for row in rows] == [1, 2]
    for row in rows:
        assert contract_payload_digest(row["payload"]) == row["digest"]
        assert isinstance(
            ImplementationContract.model_validate_json(row["payload"]), ImplementationContract
        )


def test_contract_retrieval_and_history_agree_across_revisions(project_store, authorized):
    revised_scope, summary = revise_with_widened_scope(project_store, authorized)
    authorize_revision_directly(project_store, authorized.id, 2)

    first = get_implementation_contract(project_store, authorized.id, revision=1)
    second = get_implementation_contract(project_store, authorized.id, revision=2)
    default = get_implementation_contract(project_store, authorized.id)
    history = get_implementation_contract_history(project_store, authorized.id)

    assert first.contract == authorized
    assert first.revision == 1
    assert first.is_current is False

    assert second.contract.scope == revised_scope
    assert second.revision == 2
    assert second.is_current is True

    assert default.revision == 2
    assert default.contract == second.contract

    assert [
        (entry.revision, entry.state, entry.is_current, entry.rationale)
        for entry in history.revisions
    ] == [
        (1, "authorized", False, None),
        (2, "authorized", True, "Widen scope to the correction module."),
    ]
    assert history.current_revision == 2
    assert history.revisions[1].digest == summary.digest

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        stored = {
            row["revision"]: row["digest"]
            for row in connection.execute(
                """
                SELECT revision, digest
                FROM implementation_contract_revisions
                WHERE contract_id = ?
                """,
                (str(authorized.id),),
            )
        }

    assert [entry.digest for entry in history.revisions] == [stored[1], stored[2]]


def test_scope_shaped_draft_revision_is_rejected_by_revision(project_store, authorized):
    legacy_scope = preview_implementation_scope(
        project_store,
        authorized.scope.approval.proposal_id,
        authorized.scope.approval.proposal_revision,
        allowed_paths=("src/corrections.py",),
    )
    payload = legacy_scope.model_dump_json()
    digest = contract_payload_digest(payload)
    created_at = "2026-01-01T00:00:00+00:00"

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        connection.execute(
            """
            INSERT INTO implementation_contract_revisions (
                contract_id, revision, payload, digest, state, rationale, created_at
            )
            VALUES (?, 2, ?, ?, 'draft', ?, ?)
            """,
            (
                str(authorized.id),
                payload,
                digest,
                "Legacy scope-shaped draft",
                created_at,
            ),
        )
        connection.execute(
            "UPDATE implementation_contracts SET current_revision = 2 WHERE id = ?",
            (str(authorized.id),),
        )

    integrity_message = (
        f"Implementation contract {authorized.id} revision 2 does not store "
        "an implementation contract document."
    )

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        with pytest.raises(ImplementationContractError) as error:
            load_contract(connection, authorized.id, revision=2)
        assert str(error.value) == integrity_message

        assert load_contract(connection, authorized.id) == authorized

        stored = connection.execute(
            """
            SELECT payload, digest
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = 2
            """,
            (str(authorized.id),),
        ).fetchone()

    assert stored["payload"] == payload
    assert stored["digest"] == digest

    with pytest.raises(ImplementationContractError) as error:
        get_implementation_contract(project_store, authorized.id, revision=2)
    assert str(error.value) == integrity_message

    history = get_implementation_contract_history(project_store, authorized.id)
    assert [entry.revision for entry in history.revisions] == [1, 2]
    assert [entry.state for entry in history.revisions] == ["authorized", "draft"]
    assert [entry.is_current for entry in history.revisions] == [False, True]
