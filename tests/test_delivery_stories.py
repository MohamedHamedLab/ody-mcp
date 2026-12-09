"""Exercise story-first delivery through MCP, the owner CLI, and the board."""

# ruff: noqa: F811 - imported pytest fixtures are parameters below.

from uuid import UUID

import pytest
from mcp import Client
from test_acceptance_readiness import _candidate, _record_evidence, _review
from test_implementation_acceptance import _record
from test_implementation_checkpoints import _approve, plan, project_store, repository  # noqa: F401
from test_scope_check import _head, _write

from ody_mcp import board, cli
from ody_mcp.application.delivery_stories import (
    approve_delivery_story,
    get_delivery_story,
    save_delivery_story,
)
from ody_mcp.application.implementation_acceptance import (
    ImplementationAcceptanceArgumentError,
    preview_implementation_acceptance,
)
from ody_mcp.application.implementation_checkpoints import (
    ImplementationCheckpointArgumentError,
    attach_implementation_candidate,
    record_implementation_checkpoint_update,
    start_implementation_checkpoint,
)
from ody_mcp.application.proposal_queries import list_proposal_page
from ody_mcp.domain.delivery import DeliveryStep, DeliveryStoryPlan
from ody_mcp.domain.implementation import ImplementationScopeArgumentError
from ody_mcp.implementation_store import list_implementation_contracts
from ody_mcp.server import build_server

PLAN = DeliveryStoryPlan(
    title="Review facts from an answer",
    actor="Owner",
    outcome="Review two draft facts from one answer.",
    benefit="Check what Sam understood.",
    expected_behavior=("Both facts link to the source answer.",),
    approach="Save one answer and extract two facts.",
    end_to_end_check="Reload and see both draft facts with their source.",
    checkpoints=(
        DeliveryStep(
            title="Save answer", outcome="Persist the answer.", check="Reload the answer."
        ),
        DeliveryStep(
            title="Show draft facts",
            outcome="Display draft facts.",
            check="Check both draft facts.",
        ),
    ),
    allowed_paths=("src/api/",),
    source="Owner’s typed intake requirement",
)


@pytest.mark.anyio
async def test_story_to_accepted_code(project_store, repository, monkeypatch):
    async with Client(build_server(project_store, _legacy=True)) as client:
        created = await client.call_tool(
            "save_delivery_story",
            {"plan": PLAN.model_dump(mode="json"), "expected_graph_revision": 0},
        )
        assert not created.is_error, created.content
        story = created.structured_content
        revised = await client.call_tool(
            "save_delivery_story",
            {
                "plan": PLAN.model_dump(mode="json") | {"benefit": "See what Sam understood."},
                "expected_graph_revision": 0,
                "story_id": story["id"],
                "expected_revision": 1,
            },
        )
        assert not revised.is_error, revised.content
        assert revised.structured_content["revision"] == 2

    story = get_delivery_story(project_store, UUID(story["id"]))
    assert story.status == "draft" and project_store.get_summary().graph_revision == 0
    assert list_proposal_page(project_store).total == 0
    overview = board.render(repository, project_store, {"view": "stories"}, _legacy=True)
    assert "Draft for discussion" in overview
    assert "2 build steps" in overview
    assert "Save answer" not in overview
    story_view = {"view": "stories", "story": str(story.id)}
    detail = board.render(repository, project_store, story_view, _legacy=True)
    assert "What the owner gets" in detail
    assert "How to tell it works" in detail
    assert "Save answer" in detail
    assert "All stories" in detail

    monkeypatch.setattr(cli, "_require_interactive_terminal", lambda: None)
    monkeypatch.setattr(cli, "_confirm", lambda _: True)
    cli.main(
        [
            "approve-story",
            "--state",
            str(project_store.database_path),
            "--story",
            str(story.id),
            "--revision",
            "2",
            "--approver",
            "Owner",
        ],
        _legacy=True,
    )
    contracts = {c.id: c for c in list_implementation_contracts(project_store, story.id, 12, 0)}
    story = get_delivery_story(project_store, story.id)
    assert [step.status for step in story.checkpoints] == ["ready_to_plan", "planned"]

    def prepare(step, contract, *, all_checks=True):
        base = plan(contract)
        checks = tuple(
            base.checks[0].model_copy(update={"criterion_id": str(criterion.id)})
            for criterion in (step.criteria if all_checks else step.criteria[:1])
        )
        return start_implementation_checkpoint(
            project_store,
            contract.id,
            1,
            step.title,
            step.outcome,
            "Implementer",
            base.model_copy(update={"checks": checks}),
        )

    last = story.checkpoints[-1]
    with pytest.raises(ImplementationCheckpointArgumentError, match="next story checkpoint"):
        prepare(last, contracts[last.contract_id])

    for index, step in enumerate(story.checkpoints):
        contract = contracts[step.contract_id]
        if index == 1:
            with pytest.raises(ImplementationCheckpointArgumentError, match="end-to-end"):
                prepare(step, contract, all_checks=False)
        checkpoint = prepare(step, contract)
        assert get_delivery_story(project_store, story.id).checkpoints[index].status == "proposed"
        with pytest.raises(ImplementationCheckpointArgumentError, match="must approve"):
            record_implementation_checkpoint_update(
                project_store, checkpoint.id, "progress", "Started.", "Implementer"
            )
        _approve(project_store, checkpoint)
        record_implementation_checkpoint_update(
            project_store, checkpoint.id, "progress", "Started.", "Implementer"
        )
        assert "In progress" in board.render(
            repository, project_store, {"view": "stories"}, _legacy=True
        )
        candidate = _candidate(
            project_store,
            contract,
            repository,
            content=f"X = {index + 2}\n",
        )
        with pytest.raises(ImplementationAcceptanceArgumentError, match="Attach"):
            preview_implementation_acceptance(project_store, candidate.id)
        attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
        _review(project_store, candidate)
        record = contract.scope.records[0]
        _record_evidence(
            project_store,
            record,
            contract,
            candidate.candidate_commit,
            criteria=(record.acceptance_criteria[0].id,),
        )
        preview = preview_implementation_acceptance(
            project_store, candidate.id, checkpoint_id=checkpoint.id
        )
        if index == 1:
            assert not preview.eligible
            _record_evidence(
                project_store,
                record,
                contract,
                candidate.candidate_commit,
                criteria=(record.acceptance_criteria[1].id,),
            )
            preview = preview_implementation_acceptance(
                project_store, candidate.id, checkpoint_id=checkpoint.id
            )
        assert preview.eligible, preview.readiness
        assert "Ready for owner review" in board.render(
            repository, project_store, {"view": "stories"}, _legacy=True
        )
        inferred = preview_implementation_acceptance(project_store, candidate.id)
        assert inferred.checkpoint_id == checkpoint.id
        _record(project_store, inferred)
        with pytest.raises(ImplementationCheckpointArgumentError, match="already accepted"):
            record_implementation_checkpoint_update(
                project_store, checkpoint.id, "progress", "Restarted.", "Implementer"
            )

    final = get_delivery_story(project_store, story.id)
    assert final.status == "accepted"
    page = board.render(repository, project_store, {"view": "stories"}, _legacy=True)
    assert "Accepted · end-to-end check verified" in page
    assert "Progress and test evidence" in board.render(
        repository, project_store, story_view, _legacy=True
    )
    assert PLAN.title not in board.render(
        repository, project_store, {"view": "approvals"}, _legacy=True
    )


def test_story_approval_rolls_back_on_dirty_baseline(project_store, repository):
    story = save_delivery_story(project_store, PLAN, 0)
    _write(repository, "src/api/x.py", "X = 3\n")
    with pytest.raises(ImplementationScopeArgumentError, match="uncommitted"):
        approve_delivery_story(
            project_store,
            story.id,
            story.revision,
            approver="Owner",
            expected_digest=story.digest,
            baseline_commit=_head(repository),
        )
    assert get_delivery_story(project_store, story.id).status == "draft"
    assert project_store.get_summary().graph_revision == 0
    assert not list_implementation_contracts(project_store, story.id, 12, 0)
