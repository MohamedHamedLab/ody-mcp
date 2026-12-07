import builtins
from datetime import datetime

import pytest
from mcp import Client
from test_implementation_contracts import apply_fixture, evidence_for

from ody_mcp.application.implementation_contract_authorization import (
    ContractRevisionAuthorizationMismatchError,
    ContractRevisionNotEligibleError,
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contracts import (
    get_implementation_contract,
    get_implementation_contract_history,
)
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.cli import main
from ody_mcp.domain.implementation import ImplementationContract
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.evidence_store import EvidenceStore, EvidenceStoreError
from ody_mcp.implementation_store import (
    ImplementationContractError,
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.server import build_server

COMMIT = "a" * 40
ALLOWED_PATH = "src/corrections.py"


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


def make_draft(
    project_store,
    contract,
    *,
    record_ids=(),
    open_questions=(),
):
    return revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        record_ids=record_ids,
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
        open_questions=open_questions,
    )


def revision_row(project_store, contract_id, revision):
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return connection.execute(
            """
            SELECT state, digest, payload, authorized_by, authorized_at,
                   authorized_graph_revision
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = ?
            """,
            (str(contract_id), revision),
        ).fetchone()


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


def test_authorising_a_draft_promotes_it(project_store, pending):
    contract = make_contract(project_store, pending)
    draft = make_draft(project_store, contract)

    preview = preview_contract_revision_authorization(project_store, contract.id, 2)

    assert preview.contract_id == contract.id
    assert preview.requested_revision == 2
    assert preview.current_revision == 2
    assert preview.state == "draft"
    assert preview.digest == draft.digest
    assert preview.validation.eligible is True

    graph_revision = project_store.get_summary().graph_revision
    outcome = authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=preview.digest,
    )

    assert outcome.newly_authorized is True
    assert outcome.state == "authorized"
    assert outcome.authorized_by == "Second Owner"
    assert outcome.authorized_graph_revision == graph_revision

    stored = revision_row(project_store, contract.id, 2)
    assert stored["state"] == "authorized"
    assert stored["authorized_by"] == "Second Owner"
    assert datetime.fromisoformat(stored["authorized_at"]) == outcome.authorized_at
    assert stored["authorized_graph_revision"] == graph_revision

    report = get_implementation_contract(project_store, contract.id, revision=2)
    assert report.revision == 2
    assert report.is_current is True
    assert report.contract.authorized_by == "Second Owner"

    scoped = report.contract.scope.records[0]
    saved = EvidenceStore(project_store).record(evidence_for(scoped, contract_id=contract.id))
    assert saved.contract_id == contract.id


def test_draft_revision_is_unusable_before_authorisation(project_store, pending, graph):
    requirement, _, behavior, _ = graph
    apply_fixture(project_store, pending)
    scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        (requirement.id,),
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    draft_scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        (behavior.id,),
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    draft = revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Move the scope to the behavior.",
        record_ids=(behavior.id,),
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    assert draft.state == "draft"

    with pytest.raises(ImplementationContractError, match="draft"):
        get_implementation_contract(project_store, contract.id, revision=2)

    with pytest.raises(EvidenceStoreError, match="outside the implementation contract"):
        EvidenceStore(project_store).record(
            evidence_for(draft_scope.records[0], contract_id=contract.id)
        )


def test_non_interactive_invocation_refuses_before_prompting(
    project_store, pending, monkeypatch, capsys
):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: False)

    def fail_prompt(*args, **kwargs):
        raise AssertionError("the command prompted without an interactive terminal")

    monkeypatch.setattr(builtins, "input", fail_prompt)

    with pytest.raises(SystemExit) as exit_info:
        main(
            [
                "authorize-implementation",
                "--state",
                str(project_store.database_path),
                "--contract",
                str(contract.id),
                "--revision",
                "2",
            ]
        )

    assert exit_info.value.code == 1
    assert "requires an interactive terminal" in capsys.readouterr().err

    stored = revision_row(project_store, contract.id, 2)
    assert stored["state"] == "draft"
    assert stored["authorized_by"] is None
    assert stored["authorized_at"] is None
    assert stored["authorized_graph_revision"] is None


@pytest.mark.parametrize(
    "answer",
    ["", "n", "no thanks", EOFError, KeyboardInterrupt],
)
def test_cancellation_changes_nothing(project_store, pending, monkeypatch, capsys, answer):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fake_input(*args, **kwargs):
        if isinstance(answer, type) and issubclass(answer, BaseException):
            raise answer()
        return answer

    monkeypatch.setattr(builtins, "input", fake_input)

    main(
        [
            "authorize-implementation",
            "--state",
            str(project_store.database_path),
            "--contract",
            str(contract.id),
            "--revision",
            "2",
        ]
    )

    stored = revision_row(project_store, contract.id, 2)
    assert stored["state"] == "draft"
    assert stored["authorized_by"] is None
    assert stored["authorized_at"] is None
    assert stored["authorized_graph_revision"] is None


def test_authorising_a_non_current_revision_is_refused(project_store, pending, monkeypatch, capsys):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)

    preview = preview_contract_revision_authorization(project_store, contract.id, 1)
    with pytest.raises(ContractRevisionAuthorizationMismatchError, match="not current"):
        authorize_contract_revision(
            project_store,
            contract.id,
            1,
            "Second Owner",
            expected_digest=preview.digest,
        )

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_prompt(*args, **kwargs):
        raise AssertionError("the command prompted for a non-current revision")

    monkeypatch.setattr(builtins, "input", fail_prompt)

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
    assert "not current" in error
    assert "Nothing was changed." in error

    assert revision_row(project_store, contract.id, 2)["state"] == "draft"


def test_validation_ineligible_revision_is_refused_and_issues_are_named(
    project_store, pending, monkeypatch, capsys
):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract, open_questions=("Is the rejection case in scope?",))

    preview = preview_contract_revision_authorization(project_store, contract.id, 2)
    assert preview.validation.eligible is False

    with pytest.raises(ContractRevisionNotEligibleError) as error:
        authorize_contract_revision(
            project_store,
            contract.id,
            2,
            "Second Owner",
            expected_digest=preview.digest,
        )

    assert "unresolved_implementation_question" in str(error.value)
    assert error.value.validation.eligible is False

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_prompt(*args, **kwargs):
        raise AssertionError("the command prompted for an ineligible revision")

    monkeypatch.setattr(builtins, "input", fail_prompt)

    with pytest.raises(SystemExit) as exit_info:
        main(
            [
                "authorize-implementation",
                "--state",
                str(project_store.database_path),
                "--contract",
                str(contract.id),
                "--revision",
                "2",
            ]
        )

    assert exit_info.value.code == 1
    error = capsys.readouterr().err
    assert "unresolved_implementation_question" in error
    assert "Nothing was changed." in error

    stored = revision_row(project_store, contract.id, 2)
    assert stored["state"] == "draft"
    assert stored["authorized_by"] is None


def test_reauthorising_the_same_revision_is_a_noop_and_a_different_digest_is_a_mismatch(
    project_store, pending
):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)

    first = authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "First Owner",
        expected_digest=preview.digest,
    )
    second = authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Other Owner",
        expected_digest=preview.digest,
    )

    assert first.newly_authorized is True
    assert second.newly_authorized is False
    assert second.authorized_by == "First Owner"
    assert second.authorized_at == first.authorized_at
    assert second.authorized_graph_revision == first.authorized_graph_revision

    with pytest.raises(ContractRevisionAuthorizationMismatchError, match="digest"):
        authorize_contract_revision(
            project_store,
            contract.id,
            2,
            "Other Owner",
            expected_digest="0" * 64,
        )

    stored = revision_row(project_store, contract.id, 2)
    assert stored["authorized_by"] == "First Owner"


def test_authorisation_leaves_records_relationships_proposals_and_evidence_unchanged(
    project_store, pending
):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)

    before = governed_snapshot(project_store)
    authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=preview.digest,
    )
    after = governed_snapshot(project_store)

    assert after == before


def test_per_revision_attribution_does_not_inherit_an_earlier_revision(project_store, pending):
    contract = make_contract(project_store, pending)
    make_draft(project_store, contract)
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)
    graph_revision = project_store.get_summary().graph_revision

    authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=preview.digest,
    )

    first = get_implementation_contract(project_store, contract.id, revision=1)
    second = get_implementation_contract(project_store, contract.id, revision=2)
    history = get_implementation_contract_history(project_store, contract.id)

    assert first.contract.authorized_by == "Fixture authorizer"
    assert second.contract.authorized_by == "Second Owner"
    assert [entry.authorized_by for entry in history.revisions] == [
        "Fixture authorizer",
        "Second Owner",
    ]
    assert [entry.authorized_graph_revision for entry in history.revisions] == [
        first.contract.authorized_graph_revision,
        graph_revision,
    ]
    assert all(entry.authorized_at is not None for entry in history.revisions)
    assert history.revisions[1].authorized_at == second.contract.authorized_at

    # Revision 2's payload still carries revision 1's attribution; retrieval
    # and history must read the revision-table columns instead.
    stored = revision_row(project_store, contract.id, 2)
    payload = ImplementationContract.model_validate_json(stored["payload"])
    assert payload.authorized_by == "Fixture authorizer"
    assert history.revisions[1].authorized_by == "Second Owner"


def test_no_mcp_tool_authorises_a_contract_revision(project_store):
    import anyio

    async def inventory():
        async with Client(build_server(project_store)) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    names = anyio.run(inventory)

    assert len(names) == 26
    assert not any("authoriz" in name for name in names)
