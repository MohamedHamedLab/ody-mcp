"""Regression coverage for scope, readiness, and owner checkpoint decisions."""

# Imported fixtures supply one disposable project and its applied proposal.
# ruff: noqa: F401, F811
import pytest
from test_acceptance_readiness import _behavior, _candidate, _clean, _finding, _record_evidence
from test_acceptance_readiness import _review as record_review
from test_implementation_acceptance import _cli_args, _preview, _record
from test_implementation_checkpoints import (  # noqa: F401
    _approve,
    _contract,
    _start,
    applied,
    plan,
    project_store,
    repository,
)
from test_scope_check import _head

import ody_mcp.migrations as migrations
import ody_mcp.store as stores
from ody_mcp.application.acceptance import ReadinessCode
from ody_mcp.application.acceptance_brief import render_acceptance_brief_for
from ody_mcp.application.engineering_handoff import get_engineering_handoff
from ody_mcp.application.implementation_acceptance import (
    ImplementationAcceptanceArgumentError,
    get_implementation_acceptance,
    preview_implementation_acceptance,
)
from ody_mcp.application.implementation_checkpoints import (
    ImplementationCheckpointArgumentError,
    attach_implementation_candidate,
    complete_implementation_checkpoint,
    get_implementation_checkpoint,
    record_implementation_checkpoint_update,
)
from ody_mcp.application.implementation_reviews import update_review_finding
from ody_mcp.cli import main
from ody_mcp.domain.checkpoints import PlanFile
from ody_mcp.knowledge_store import KnowledgeStore


def _action(handoff, name):
    return next(action for action in handoff.next_actions if action.action == name)


def _begin(store, contract, *, plan_value=None):
    checkpoint = _start(store, contract, plan_value=plan_value)
    _approve(store, checkpoint)
    record_implementation_checkpoint_update(
        store, checkpoint.id, "progress", "Started.", "Implementer"
    )
    return checkpoint


def test_plan_cannot_name_a_path_outside_the_contract(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    proposed = plan(contract).model_copy(
        update={
            "files": (PlanFile(path="docs/readme.md", change="modified", purpose="Edit docs."),),
            "functions": (),
        }
    )
    with pytest.raises(ImplementationCheckpointArgumentError, match="docs/readme.md"):
        _start(project_store, contract, plan_value=proposed)


def test_attachment_refuses_an_unplanned_path_inside_contract(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _begin(project_store, contract)
    candidate = _candidate(project_store, contract, repository, path="src/api/unplanned.py")
    assert candidate.scope_verdict == "clean"
    with pytest.raises(ImplementationCheckpointArgumentError, match="src/api/unplanned.py"):
        attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
    assert (
        get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.candidate_id is None
    )


def test_second_checkpoint_uses_its_own_baseline(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    first = _begin(project_store, contract)
    first_candidate = _candidate(project_store, contract, repository)
    attach_implementation_candidate(project_store, first.id, first_candidate.id, "Implementer")
    complete_implementation_checkpoint(project_store, first.id, "Implementer", "Done.")
    proposed = plan(contract).model_copy(
        update={
            "files": (
                PlanFile(path="src/api/next.py", change="new", purpose="Add the next rule."),
            ),
            "functions": (),
        }
    )
    second = _begin(project_store, contract, plan_value=proposed)
    assert second.baseline_commit == first_candidate.candidate_commit
    candidate = _candidate(project_store, contract, repository, path="src/api/next.py")
    attached = attach_implementation_candidate(
        project_store, second.id, candidate.id, "Implementer"
    ).checkpoint
    assert attached.candidate_id == candidate.id


def test_stale_contract_refuses_new_checkpoint_and_pending_approval(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    pending = _start(project_store, contract)
    behavior = _behavior(contract)
    KnowledgeStore(project_store).append_revision(
        behavior.model_copy(update={"revision": behavior.revision + 1}),
        expected_revision=behavior.revision,
    )
    with pytest.raises(ImplementationCheckpointArgumentError, match="is stale"):
        _approve(project_store, pending)
    with pytest.raises(ImplementationCheckpointArgumentError, match="is stale"):
        _start(project_store, contract, title="Replacement")
    assert get_implementation_checkpoint(project_store, pending.id).checkpoint.status == "proposed"
    handoff = get_engineering_handoff(project_store, contract.id)
    assert not _action(handoff, "start_checkpoint").available
    assert _action(handoff, "withdraw_checkpoint").available


def test_owner_withdrawal_preserves_plan_and_allows_replacement(
    project_store, applied, repository, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    pending = _start(project_store, contract)
    arguments = [
        "withdraw-checkpoint",
        "--state",
        str(project_store.database_path),
        "--checkpoint",
        str(pending.id),
        "--reason",
        "Split into smaller steps.",
    ]
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("ody_mcp.cli._resolve_approver", lambda _: "Owner")
    monkeypatch.setattr("ody_mcp.cli._confirm", lambda _: False)
    main(arguments)
    assert get_implementation_checkpoint(project_store, pending.id).checkpoint.status == "proposed"
    monkeypatch.setattr("ody_mcp.cli._confirm", lambda _: True)
    main(arguments)
    assert "history was preserved" in capsys.readouterr().out

    withdrawn = get_implementation_checkpoint(project_store, pending.id)
    assert withdrawn.checkpoint.status == "withdrawn"
    assert withdrawn.checkpoint.plan == pending.plan
    assert len(withdrawn.events) == 1
    assert withdrawn.events[0].kind == "withdrawn"
    assert withdrawn.events[0].created_by == "Owner"
    assert withdrawn.events[0].body == "Split into smaller steps."
    assert _start(project_store, contract, title="Replacement").id != pending.id


def test_acceptance_revalidates_checkpoint_link_at_preview_and_write(
    project_store, applied, repository
):
    contract, candidate, _ = _clean(project_store, applied, repository)
    pending = _start(project_store, contract)
    candidate_preview = _preview(project_store, candidate)
    with pytest.raises(ImplementationAcceptanceArgumentError, match="no recorded owner approval"):
        preview_implementation_acceptance(project_store, candidate.id, checkpoint_id=pending.id)
    _approve(project_store, pending)
    with pytest.raises(ImplementationAcceptanceArgumentError, match="attached for review"):
        _record(project_store, candidate_preview, checkpoint=pending.id)


def test_handoff_blocks_acceptance_until_review_exists(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository, review=False)
    handoff = get_engineering_handoff(project_store, contract.id)
    action = _action(handoff, "request_owner_acceptance")
    assert not action.available
    assert "No review is recorded" in action.reason

    record_review(project_store, candidate)
    assert _action(
        get_engineering_handoff(project_store, contract.id), "request_owner_acceptance"
    ).available


def test_prior_waiver_is_visible_separately_from_owner_waivers(
    project_store, applied, repository, monkeypatch, capsys
):
    _, candidate, review = _clean(project_store, applied, repository)
    prior = _finding(project_store, review, blocking=True)
    owner_risk = _finding(project_store, review, blocking=True)
    update_review_finding(
        project_store,
        prior.id,
        "accept_risk",
        "Reviewer",
        reason="Known limit.",
        scope="Offline calls.",
    )
    preview = _preview(project_store, candidate, (owner_risk.id,))
    assert preview.eligible
    assert any(
        issue.code == ReadinessCode.PRIOR_REVIEW_RISK_WAIVER and issue.subject_id == prior.id
        for issue in preview.readiness.advisory
    )
    assert [finding.id for finding in preview.accepted_risks] == [owner_risk.id]
    assert "Previously waived during review: Reviewer." in render_acceptance_brief_for(
        project_store, candidate.id
    )

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("ody_mcp.cli._confirm", lambda _: False)
    main(_cli_args(project_store, candidate, "--accept-risk", str(owner_risk.id)))
    output = capsys.readouterr().out
    prior_block, owner_block = output.split("Risks selected by the owner for this acceptance:")
    assert str(prior.id) in prior_block and "Waived by: Reviewer" in prior_block
    assert str(owner_risk.id) in owner_block.split("Readiness:")[0]
    assert str(prior.id) not in owner_block.split("Readiness:")[0]


def test_v20_upgrade_preserves_checkpoint_events_and_acceptance_links(
    request, repository, monkeypatch
):
    with monkeypatch.context() as legacy:
        legacy.setattr(migrations, "CURRENT_SCHEMA_VERSION", 20)
        legacy.setattr(stores, "CURRENT_SCHEMA_VERSION", 20)
        store = request.getfixturevalue("project_store")
        proposal = request.getfixturevalue("applied")
        contract = _contract(store, proposal, repository)
        checkpoint = _begin(store, contract)
        candidate = _candidate(store, contract, repository)
        attach_implementation_candidate(store, checkpoint.id, candidate.id, "Implementer")
        _record_evidence(store, _behavior(contract), contract, candidate.candidate_commit)
        record_review(store, candidate)
        preview = preview_implementation_acceptance(
            store, candidate.id, checkpoint_id=checkpoint.id
        )
        accepted = _record(store, preview, checkpoint=checkpoint.id).acceptance
        checkpoint_before = get_implementation_checkpoint(store, checkpoint.id)

    assert store.migrate_schema() == 21
    assert get_implementation_checkpoint(store, checkpoint.id) == checkpoint_before
    assert get_implementation_acceptance(store, candidate.id) == accepted
    with store.connect(require_schema=True) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert _head(repository) == candidate.candidate_commit
