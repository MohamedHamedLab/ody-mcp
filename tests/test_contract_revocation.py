import builtins
from datetime import datetime

import pytest
from mcp import Client
from test_implementation_contracts import apply_fixture, evidence_for

from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contract_freshness import (
    FreshnessReasonCode,
    FreshnessSeverity,
)
from ody_mcp.application.implementation_contract_revocation import (
    preview_contract_revision_revocation,
    revoke_contract_revision,
)
from ody_mcp.application.implementation_contracts import (
    get_implementation_contract,
    get_implementation_contract_history,
)
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.cli import main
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
    authorize_implementation,
    list_implementation_contracts,
    load_contract,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.server import build_server

COMMIT = "a" * 40
ALLOWED_PATH = "src/corrections.py"
REVOCATION_REASON = "Scope replaced by the revised contract revision."
REVOKER = "Revoking Owner"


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


def make_contract(project_store, pending, record_ids=()):
    apply_fixture(project_store, pending)
    scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        record_ids,
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    return authorize_implementation(project_store, scope, "Fixture authorizer")


def make_draft(project_store, contract, *, record_ids=()):
    return revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        record_ids=record_ids,
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )


def revision_row(project_store, contract_id, revision):
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return connection.execute(
            """
            SELECT state, digest, payload, authorized_by, authorized_at,
                   authorized_graph_revision, revoked_by, revoked_at,
                   revocation_reason, superseded_by_revision
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = ?
            """,
            (str(contract_id), revision),
        ).fetchone()


def authorized_revision_count(project_store, contract_id):
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return connection.execute(
            """
            SELECT COUNT(*)
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND state = 'authorized'
            """,
            (str(contract_id),),
        ).fetchone()[0]


def run_revocation(store, contract, revision, reason=REVOCATION_REASON, approver=REVOKER):
    return main(
        [
            "revoke-implementation",
            "--state",
            str(store.database_path),
            "--contract",
            str(contract.id),
            "--revision",
            str(revision),
            "--reason",
            reason,
            "--approver",
            approver,
        ]
    )


def governed_snapshot(project_store):
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "change_proposals",
        "change_proposal_revisions",
        "proposal_approvals",
        "implementation_evidence",
    )
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        rows = {
            table: [
                tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in tables
        }
    return project_store.get_summary().graph_revision, rows


def test_authorising_revision_two_supersedes_revision_one(project_store, pending):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)

    first_before = revision_row(project_store, contract.id, 1)
    graph_revision = project_store.get_summary().graph_revision
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)

    outcome = authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=preview.digest,
    )

    assert outcome.newly_authorized is True

    first = revision_row(project_store, contract.id, 1)
    second = revision_row(project_store, contract.id, 2)

    assert first["state"] == "superseded"
    assert first["superseded_by_revision"] == 2
    assert second["state"] == "authorized"
    assert second["superseded_by_revision"] is None
    assert authorized_revision_count(project_store, contract.id) == 1

    # Supersession changes no history, attribution, payload or digest.
    assert first["digest"] == first_before["digest"]
    assert first["payload"] == first_before["payload"]
    assert first["authorized_by"] == first_before["authorized_by"]
    assert first["authorized_at"] == first_before["authorized_at"]
    assert first["authorized_graph_revision"] == first_before["authorized_graph_revision"]
    assert first["authorized_graph_revision"] == graph_revision


def test_superseded_revision_is_unusable(project_store, pending, graph, monkeypatch, capsys):
    contract = make_contract(project_store, pending, record_ids=(graph[0].id,))
    make_draft(project_store, contract, record_ids=(graph[2].id,))
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)
    authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=preview.digest,
    )

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        with pytest.raises(ImplementationContractError, match="superseded"):
            load_contract(connection, contract.id, 1)

    stored = revision_row(project_store, contract.id, 1)
    with pytest.raises(ImplementationContractError, match="superseded"):
        authorize_contract_revision(
            project_store,
            contract.id,
            1,
            "Third Owner",
            expected_digest=stored["digest"],
        )

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr(
        builtins,
        "input",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("the command prompted for a superseded revision")
        ),
    )

    with pytest.raises(SystemExit) as exit_info:
        main(
            [
                "authorize-implementation",
                "--state",
                str(project_store.database_path),
                "--contract",
                str(contract.id),
                "--revision",
                "1",
            ]
        )

    assert exit_info.value.code == 1
    error = capsys.readouterr().err
    assert "superseded" in error
    assert "Nothing was changed." in error

    report = get_implementation_contract(project_store, contract.id, revision=1)
    assert report.revision == 1
    assert report.revision_state == "superseded"
    assert report.superseded_by_revision == 2
    assert report.freshness.state.value == "stale"
    assert report.state == "stale"
    assert report.freshness.reasons[0].code is FreshnessReasonCode.AUTHORIZATION_SUPERSEDED
    assert report.freshness.reasons[0].severity is FreshnessSeverity.STALE
    assert "revision 1" in report.freshness.reasons[0].message
    assert "revision 2" in report.freshness.reasons[0].message

    assert get_implementation_contract(project_store, contract.id).revision == 2

    # The superseded revision's records never authorize contract evidence; the
    # refusal names the superseded revision rather than an incidental scope
    # mismatch.
    superseded_scope = get_implementation_contract(
        project_store, contract.id, revision=1
    ).contract.scope
    with pytest.raises(EvidenceStoreError, match="superseded by revision 2"):
        EvidenceStore(project_store).record(
            evidence_for(superseded_scope.records[0], contract_id=contract.id)
        )

    history = get_implementation_contract_history(project_store, contract.id)
    assert [(entry.state, entry.superseded_by_revision) for entry in history.revisions] == [
        ("superseded", 2),
        ("authorized", None),
    ]


def test_owner_revocation_records_a_state_transition_and_deletes_nothing(
    project_store, pending, monkeypatch, capsys
):
    contract = make_contract(project_store, pending)
    scoped = contract.scope.records[0]
    EvidenceStore(project_store).record(evidence_for(scoped, contract_id=contract.id))

    before_row = revision_row(project_store, contract.id, 1)
    before_history = get_implementation_contract_history(project_store, contract.id)
    before_governed = governed_snapshot(project_store)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda *args, **kwargs: "y")

    run_revocation(project_store, contract, 1)

    output = capsys.readouterr().out
    assert "records a state transition and deletes nothing" in output

    stored = revision_row(project_store, contract.id, 1)
    assert stored["state"] == "revoked"
    assert stored["revoked_by"] == REVOKER
    assert stored["revocation_reason"] == REVOCATION_REASON
    assert isinstance(datetime.fromisoformat(stored["revoked_at"]), datetime)

    # Prior authorisation history, evidence and governed state are untouched.
    assert stored["digest"] == before_row["digest"]
    assert stored["payload"] == before_row["payload"]
    assert stored["authorized_by"] == before_row["authorized_by"]
    assert stored["authorized_at"] == before_row["authorized_at"]
    assert stored["authorized_graph_revision"] == before_row["authorized_graph_revision"]

    after_history = get_implementation_contract_history(project_store, contract.id)
    assert [entry.digest for entry in after_history.revisions] == [
        entry.digest for entry in before_history.revisions
    ]
    assert [entry.authorized_by for entry in after_history.revisions] == [
        entry.authorized_by for entry in before_history.revisions
    ]
    assert [entry.authorized_at for entry in after_history.revisions] == [
        entry.authorized_at for entry in before_history.revisions
    ]
    assert after_history.revisions[0].state == "revoked"
    assert after_history.revisions[0].revoked_by == REVOKER
    assert after_history.revisions[0].revocation_reason == REVOCATION_REASON
    assert after_history.revisions[0].revoked_at is not None

    assert governed_snapshot(project_store) == before_governed

    report = get_implementation_contract(project_store, contract.id, revision=1)
    assert report.revision_state == "revoked"
    assert report.revoked_by == REVOKER
    assert report.revocation_reason == REVOCATION_REASON
    assert report.state == "stale"


def test_non_interactive_revocation_refuses_before_prompting(
    project_store, pending, monkeypatch, capsys
):
    contract = make_contract(project_store, pending)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: False)
    monkeypatch.setattr(
        builtins,
        "input",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("the command prompted without an interactive terminal")
        ),
    )

    with pytest.raises(SystemExit) as exit_info:
        run_revocation(project_store, contract, 1)

    assert exit_info.value.code == 1
    assert "requires an interactive terminal" in capsys.readouterr().err

    stored = revision_row(project_store, contract.id, 1)
    assert stored["state"] == "authorized"
    assert stored["revoked_by"] is None
    assert stored["revoked_at"] is None
    assert stored["revocation_reason"] is None


@pytest.mark.parametrize("answer", ["", "n", "yes please", EOFError, KeyboardInterrupt])
def test_cancellation_changes_nothing(project_store, pending, monkeypatch, answer):
    contract = make_contract(project_store, pending)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fake_input(*args, **kwargs):
        if isinstance(answer, type) and issubclass(answer, BaseException):
            raise answer()
        return answer

    monkeypatch.setattr(builtins, "input", fake_input)

    run_revocation(project_store, contract, 1)

    stored = revision_row(project_store, contract.id, 1)
    assert stored["state"] == "authorized"
    assert stored["revoked_by"] is None
    assert stored["revoked_at"] is None
    assert stored["revocation_reason"] is None


@pytest.mark.parametrize("reason", ["", "   ", "\t\n"])
def test_blank_revocation_reason_is_an_invalid_argument(
    project_store, pending, monkeypatch, capsys, reason
):
    contract = make_contract(project_store, pending)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr(
        builtins,
        "input",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("the command prompted for a blank reason")
        ),
    )

    with pytest.raises(SystemExit) as exit_info:
        run_revocation(project_store, contract, 1, reason=reason)

    assert exit_info.value.code == 1
    assert "INVALID_ARGUMENT" in capsys.readouterr().err

    stored = revision_row(project_store, contract.id, 1)
    assert stored["state"] == "authorized"
    assert stored["revoked_at"] is None


def test_blank_reason_maps_to_invalid_argument(project_store, pending):
    contract = make_contract(project_store, pending)

    with pytest.raises(ImplementationScopeArgumentError) as error:
        revoke_contract_revision(
            project_store,
            contract.id,
            1,
            "   ",
            revoked_by=REVOKER,
        )

    assert public_failure(error.value).code is ErrorCode.INVALID_ARGUMENT


def test_revoking_twice_is_idempotent_for_the_same_reason(
    project_store, pending, monkeypatch, capsys
):
    contract = make_contract(project_store, pending)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda *args, **kwargs: "y")

    run_revocation(project_store, contract, 1)
    first = revision_row(project_store, contract.id, 1)

    run_revocation(project_store, contract, 1)
    second = revision_row(project_store, contract.id, 1)

    assert second["state"] == "revoked"
    assert second["revoked_at"] == first["revoked_at"]
    assert second["revocation_reason"] == REVOCATION_REASON
    assert "Nothing was changed." in capsys.readouterr().out

    with pytest.raises(ImplementationContractError, match="different reason"):
        revoke_contract_revision(
            project_store,
            contract.id,
            1,
            "A different reason.",
            revoked_by=REVOKER,
        )

    assert revision_row(project_store, contract.id, 1)["revocation_reason"] == REVOCATION_REASON


def test_revoking_a_draft_is_refused(project_store, pending, monkeypatch, capsys):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr(
        builtins,
        "input",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("the command prompted for a draft revision")
        ),
    )

    with pytest.raises(SystemExit) as exit_info:
        run_revocation(project_store, contract, 2)

    assert exit_info.value.code == 1
    error = capsys.readouterr().err
    assert "draft" in error
    assert "Nothing was changed." in error

    assert revision_row(project_store, contract.id, 2)["state"] == "draft"


def test_revoking_a_superseded_revision_is_refused(project_store, pending, monkeypatch, capsys):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)
    authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=preview.digest,
    )

    with pytest.raises(ImplementationContractError, match="superseded"):
        revoke_contract_revision(
            project_store,
            contract.id,
            1,
            REVOCATION_REASON,
            revoked_by=REVOKER,
        )

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr(
        builtins,
        "input",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("the command prompted for a superseded revision")
        ),
    )

    with pytest.raises(SystemExit) as exit_info:
        run_revocation(project_store, contract, 1)

    assert exit_info.value.code == 1
    error = capsys.readouterr().err
    assert "superseded" in error
    assert "Nothing was changed." in error


def test_revoked_revision_cannot_authorize_work(project_store, pending, monkeypatch):
    contract = make_contract(project_store, pending)
    scoped = contract.scope.records[0]

    preview = preview_contract_revision_revocation(project_store, contract.id, 1)
    revoke_contract_revision(
        project_store,
        contract.id,
        1,
        REVOCATION_REASON,
        revoked_by=REVOKER,
    )

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        with pytest.raises(ImplementationContractError, match="revoked"):
            load_contract(connection, contract.id)

    with pytest.raises(EvidenceStoreError, match="revoked"):
        EvidenceStore(project_store).record(evidence_for(scoped, contract_id=contract.id))

    with pytest.raises(ImplementationContractError, match="revoked"):
        authorize_contract_revision(
            project_store,
            contract.id,
            1,
            "Second Owner",
            expected_digest=preview.digest,
        )

    with pytest.raises(ImplementationContractError, match="revoked"):
        get_implementation_contract(project_store, contract.id)

    report = get_implementation_contract(project_store, contract.id, revision=1)
    assert report.freshness.state.value == "stale"
    revoked = next(
        reason
        for reason in report.freshness.reasons
        if reason.code is FreshnessReasonCode.AUTHORIZATION_REVOKED
    )
    assert revoked.severity is FreshnessSeverity.STALE
    assert "revision 1" in revoked.message
    assert REVOKER in revoked.message
    assert REVOCATION_REASON in revoked.message


def test_history_still_works_at_schema_13(project_store, pending):
    contract = make_contract(project_store, pending)

    with project_store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE metadata SET value = 13 WHERE key = 'schema_version'")

    history = get_implementation_contract_history(project_store, contract.id)

    assert len(history.revisions) == 1
    entry = history.revisions[0]
    assert entry.state == "authorized"
    assert entry.revoked_by is None
    assert entry.revoked_at is None
    assert entry.revocation_reason is None
    assert entry.superseded_by_revision is None


def test_revocation_requires_an_authorized_revision(project_store, pending):
    contract = make_contract(project_store, pending)

    with pytest.raises(ImplementationContractError, match="not found"):
        preview_contract_revision_revocation(project_store, contract.id, 2)

    with pytest.raises(ImplementationContractError, match="not found"):
        revoke_contract_revision(
            project_store,
            contract.id,
            2,
            REVOCATION_REASON,
            revoked_by=REVOKER,
        )


def test_no_mcp_tool_revokes_or_supersedes_a_contract_revision(project_store):
    import anyio

    async def inventory():
        async with Client(build_server(project_store)) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    names = anyio.run(inventory)

    assert len(names) == 35
    assert not any("revoke" in name for name in names)
    assert not any("supersede" in name for name in names)


def _stored_document(project_store, contract_id, revision):
    row = revision_row(project_store, contract_id, revision)
    return ImplementationContract.model_validate_json(row["payload"])


def _authorize_revision(project_store, contract, revision):
    preview = preview_contract_revision_authorization(project_store, contract.id, revision)
    return authorize_contract_revision(
        project_store,
        contract.id,
        revision,
        "Second Owner",
        expected_digest=preview.digest,
    )


def test_listing_returns_a_contract_whose_only_revision_is_revoked(project_store, pending):
    contract = make_contract(project_store, pending)
    revoke_contract_revision(
        project_store,
        contract.id,
        1,
        REVOCATION_REASON,
        revoked_by=REVOKER,
    )
    stored = _stored_document(project_store, contract.id, 1)

    listed = list_implementation_contracts(project_store, pending.proposal_id, 20, 0)

    assert len(listed) == 1
    assert listed[0].id == stored.id
    assert listed[0].scope == stored.scope


def test_listing_returns_the_draft_current_revision_document(project_store, pending, graph):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract, record_ids=(graph[2].id,))
    draft = _stored_document(project_store, contract.id, 2)

    listed = list_implementation_contracts(project_store, pending.proposal_id, 20, 0)

    assert len(listed) == 1
    assert listed[0].scope == draft.scope
    assert listed[0].scope.digest != contract.scope.digest
    assert listed[0].id == contract.id


def test_listing_an_authorized_current_revision_is_unchanged(project_store, pending):
    contract = make_contract(project_store, pending)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        authorized = load_contract(connection, contract.id)

    assert list_implementation_contracts(project_store, pending.proposal_id, 20, 0) == [authorized]


def test_listing_mixes_usable_and_revoked_contracts_in_scope_digest_order(
    project_store, pending, graph
):
    usable = make_contract(project_store, pending, record_ids=(graph[0].id,))
    revoked_scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        (graph[2].id,),
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    revoked = authorize_implementation(project_store, revoked_scope, "Fixture authorizer")
    revoke_contract_revision(
        project_store,
        revoked.id,
        1,
        REVOCATION_REASON,
        revoked_by=REVOKER,
    )

    listed = list_implementation_contracts(project_store, pending.proposal_id, 20, 0)
    expected = sorted((usable, revoked), key=lambda item: item.scope.digest)

    assert [item.id for item in listed] == [item.id for item in expected]


def test_listing_pagination_slices_the_same_order_for_mixed_states(project_store, pending, graph):
    make_contract(project_store, pending)
    second_scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        (graph[0].id,),
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    second = authorize_implementation(project_store, second_scope, "Fixture authorizer")
    third_scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        (graph[2].id,),
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    third = authorize_implementation(project_store, third_scope, "Fixture authorizer")
    revoke_contract_revision(
        project_store,
        second.id,
        1,
        REVOCATION_REASON,
        revoked_by=REVOKER,
    )
    make_draft(project_store, third)

    full = list_implementation_contracts(project_store, pending.proposal_id, 20, 0)
    assert len(full) == 3
    assert full == list_implementation_contracts(project_store, pending.proposal_id, 20, 0)

    for limit, offset in ((1, 0), (1, 1), (1, 2), (2, 0), (2, 1), (2, 2), (3, 0)):
        assert (
            list_implementation_contracts(project_store, pending.proposal_id, limit, offset)
            == full[offset : offset + limit]
        )


def test_evidence_names_a_superseded_revision(project_store, pending, graph):
    contract = make_contract(project_store, pending, record_ids=(graph[0].id,))
    make_draft(project_store, contract, record_ids=(graph[2].id,))
    _authorize_revision(project_store, contract, 2)

    superseded = _stored_document(project_store, contract.id, 1)
    with pytest.raises(EvidenceStoreError) as error:
        EvidenceStore(project_store).record(
            evidence_for(superseded.scope.records[0], contract_id=contract.id)
        )

    assert "superseded" in str(error.value)
    assert "revision 2" in str(error.value)


def test_evidence_names_a_revoked_revision(project_store, pending, graph):
    contract = make_contract(project_store, pending, record_ids=(graph[0].id,))
    revoke_contract_revision(
        project_store,
        contract.id,
        1,
        REVOCATION_REASON,
        revoked_by=REVOKER,
    )
    make_draft(project_store, contract, record_ids=(graph[2].id,))
    _authorize_revision(project_store, contract, 2)

    revoked = _stored_document(project_store, contract.id, 1)
    with pytest.raises(EvidenceStoreError) as error:
        EvidenceStore(project_store).record(
            evidence_for(revoked.scope.records[0], contract_id=contract.id)
        )

    assert "revoked" in str(error.value)
    assert "revision 1" in str(error.value)
    assert REVOCATION_REASON in str(error.value)


def test_list_shape_and_tool_count_are_unchanged(project_store, pending):
    contract = make_contract(project_store, pending)

    listed = list_implementation_contracts(project_store, pending.proposal_id, 20, 0)

    assert all(isinstance(item, ImplementationContract) for item in listed)
    assert set(ImplementationContract.model_fields) == {
        "id",
        "scope",
        "authorized_by",
        "authorized_at",
        "authorized_graph_revision",
    }
    assert [item.id for item in listed] == [contract.id]

    import anyio

    async def inventory():
        async with Client(build_server(project_store)) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    assert len(anyio.run(inventory)) == 35
