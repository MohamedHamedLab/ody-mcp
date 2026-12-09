"""Supported draft withdrawal (schema 10).

Withdrawal is ordinary draft management: it abandons a draft, records
attribution and time, and leaves every revision, digest and engineering
record untouched. It can only reduce what may happen, so it is not an
owner-authority operation.
"""

from uuid import UUID, uuid4

import pytest
from mcp import Client

from ody_mcp.application.proposal_approval import (
    ProposalNotDraftError,
    approve_proposal,
    preview_proposal,
)
from ody_mcp.application.proposal_drafting import draft_proposal, revise_proposal
from ody_mcp.application.proposal_queries import (
    get_proposal_detail,
    get_proposal_history_entries,
    list_proposal_page,
)
from ody_mcp.application.proposal_withdrawal import (
    InvalidWithdrawalArgumentError,
    ProposalWithdrawalError,
    withdraw_proposal,
)
from ody_mcp.application.proposal_workflow import IssueCode, ProposalValidator
from ody_mcp.cli import _render_preview
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import CreateRecord, ProposalRevision, ProposalStatus
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode
from ody_mcp.proposal_store import ProposalStateError, proposal_digest
from ody_mcp.server import build_server as runtime_server
from ody_mcp.store import SchemaUpgradeRequiredError


def requirement(title: str = "Withdrawable requirement") -> Requirement:
    return Requirement(
        id=uuid4(),
        revision=1,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=f"System must support {title}.",
    )


def draft(store, *, title: str = "Draft proposal", record: Requirement | None = None):
    return draft_proposal(
        store,
        title=title,
        summary="Draft summary",
        rationale="Draft rationale",
        operations=(CreateRecord(record=record or requirement()),),
        expected_graph_revision=0,
    )


def engineering_snapshot(store) -> dict:
    with store.connect() as connection:
        return {
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "records": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_records ORDER BY id")
            ],
            "revisions": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM engineering_record_revisions ORDER BY record_id, revision"
                )
            ],
            "relationships": [
                tuple(row)
                for row in connection.execute("SELECT * FROM engineering_relationships ORDER BY id")
            ],
        }


def full_snapshot(store) -> dict:
    with store.connect() as connection:
        return {
            **engineering_snapshot(store),
            "proposals": [
                tuple(row)
                for row in connection.execute("SELECT * FROM change_proposals ORDER BY id")
            ],
            "proposal_revisions": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM change_proposal_revisions ORDER BY proposal_id, revision"
                )
            ],
            "approvals": [
                tuple(row)
                for row in connection.execute("SELECT * FROM proposal_approvals ORDER BY id")
            ],
        }


def revision_bytes(store, proposal_id: UUID) -> list[tuple]:
    with store.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                """
                SELECT revision, payload, digest
                FROM change_proposal_revisions
                WHERE proposal_id = ?
                ORDER BY revision
                """,
                (str(proposal_id),),
            )
        ]


def test_withdrawal_records_lifecycle_without_touching_history_or_graph(project_store):
    revision = draft(project_store)
    before_engineering = engineering_snapshot(project_store)
    before_revisions = revision_bytes(project_store, revision.proposal_id)
    before_digest = proposal_digest(revision)

    withdrawn = withdraw_proposal(
        project_store,
        revision.proposal_id,
        withdrawn_by="  Engineering Lead  ",
        reason="  Superseded by a narrower proposal  ",
    )

    assert withdrawn.status is ProposalStatus.WITHDRAWN
    assert withdrawn.current_revision == 1
    assert withdrawn.withdrawn_by == "Engineering Lead"
    assert withdrawn.withdrawn_reason == "Superseded by a narrower proposal"
    assert withdrawn.withdrawn_at is not None

    after_revisions = revision_bytes(project_store, revision.proposal_id)

    assert after_revisions == before_revisions
    assert after_revisions[0][2] == before_digest
    assert engineering_snapshot(project_store) == before_engineering


def test_approving_a_withdrawn_proposal_is_refused(project_store):
    revision = draft(project_store)
    withdraw_proposal(project_store, revision.proposal_id, withdrawn_by="Owner")
    before = full_snapshot(project_store)

    with pytest.raises(ProposalNotDraftError):
        approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=proposal_digest(revision),
        )

    assert full_snapshot(project_store) == before


def test_revising_a_withdrawn_proposal_reports_not_draft(project_store):
    revision = draft(project_store)
    withdraw_proposal(project_store, revision.proposal_id, withdrawn_by="Owner")

    with pytest.raises(ProposalStateError) as error:
        revise_proposal(
            project_store,
            revision.proposal_id,
            expected_proposal_revision=1,
            expected_graph_revision=0,
            title="Another revision",
            summary="Another summary",
            rationale="Another rationale",
            operations=(CreateRecord(record=requirement("Second")),),
        )

    failure = public_failure(error.value)

    assert failure is not None
    assert failure.code is ErrorCode.PROPOSAL_NOT_DRAFT


def test_validating_a_withdrawn_proposal_is_inapplicable(project_store):
    revision = draft(project_store)
    withdraw_proposal(project_store, revision.proposal_id, withdrawn_by="Owner")

    validation = ProposalValidator(project_store).validate(revision.proposal_id, 1)

    assert validation.structurally_applicable is False
    assert validation.eligible_for_approval is False
    assert IssueCode.PROPOSAL_NOT_DRAFT in {issue.code for issue in validation.issues}


def test_withdrawing_an_applied_proposal_is_refused_and_applies_nothing(project_store):
    revision = draft(project_store)

    approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Engineering Lead",
        expected_digest=proposal_digest(revision),
    )

    before = full_snapshot(project_store)

    with pytest.raises(ProposalStateError):
        withdraw_proposal(project_store, revision.proposal_id, withdrawn_by="Owner")

    assert full_snapshot(project_store) == before


def test_second_withdrawal_returns_the_existing_withdrawal(project_store):
    revision = draft(project_store)
    first = withdraw_proposal(
        project_store,
        revision.proposal_id,
        withdrawn_by="First owner",
        reason="First reason",
    )

    second = withdraw_proposal(
        project_store,
        revision.proposal_id,
        withdrawn_by="Different owner",
        reason="Different reason",
    )

    assert second.status is ProposalStatus.WITHDRAWN
    assert second.withdrawn_at == first.withdrawn_at
    assert second.withdrawn_by == first.withdrawn_by
    assert second.withdrawn_reason == first.withdrawn_reason


def test_withdrawal_is_visible_in_lists_and_detail(project_store):
    revision = draft(project_store)
    withdraw_proposal(
        project_store,
        revision.proposal_id,
        withdrawn_by="Owner",
        reason="No longer needed",
    )

    withdrawn_page = list_proposal_page(project_store, ProposalStatus.WITHDRAWN)
    draft_page = list_proposal_page(project_store, ProposalStatus.DRAFT)
    detail = get_proposal_detail(project_store, revision.proposal_id)
    history = get_proposal_history_entries(project_store, revision.proposal_id)

    assert [entry.proposal_id for entry in withdrawn_page.proposals] == [revision.proposal_id]
    assert draft_page.proposals == []
    assert detail.status is ProposalStatus.WITHDRAWN
    assert detail.withdrawn_by == "Owner"
    assert detail.withdrawn_at is not None
    assert detail.withdrawn_reason == "No longer needed"
    assert [entry.status for entry in history] == [ProposalStatus.WITHDRAWN]
    assert history[0].withdrawn_by == "Owner"
    assert history[0].withdrawn_at == detail.withdrawn_at


def test_withdrawal_preview_is_not_eligible(project_store, capsys):
    revision = draft(project_store)
    withdraw_proposal(
        project_store,
        revision.proposal_id,
        withdrawn_by="Owner",
        reason="No longer needed",
    )

    preview = preview_proposal(project_store, revision.proposal_id, 1)

    assert preview.status is ProposalStatus.WITHDRAWN
    assert preview.eligible_for_approval is False
    assert preview.withdrawn_by == "Owner"

    _render_preview(preview)
    rendered = capsys.readouterr().out

    assert "WITHDRAWN - NOT ELIGIBLE FOR APPROVAL" in rendered
    assert "Withdrawn by: Owner" in rendered
    assert "Withdrawn reason: No longer needed" in rendered


def test_withdrawal_preserves_revised_history_and_digests(project_store):
    first = draft(project_store)
    second = revise_proposal(
        project_store,
        first.proposal_id,
        expected_proposal_revision=1,
        expected_graph_revision=0,
        title="Revised proposal",
        summary="Revised summary",
        rationale="Revised rationale",
        operations=(CreateRecord(record=requirement("Revised")),),
    )

    before_history = get_proposal_history_entries(project_store, first.proposal_id)
    before_revisions = revision_bytes(project_store, first.proposal_id)
    before_digests = [entry.digest for entry in before_history]

    withdraw_proposal(project_store, first.proposal_id, withdrawn_by="Owner")

    after_history = get_proposal_history_entries(project_store, first.proposal_id)
    after_revisions = revision_bytes(project_store, first.proposal_id)

    assert [entry.revision for entry in after_history] == [1, 2]
    assert [entry.title for entry in after_history] == ["Draft proposal", "Revised proposal"]
    assert after_revisions == before_revisions
    assert [entry.digest for entry in after_history] == before_digests
    assert after_history[1].digest == proposal_digest(second)

    with project_store.connect() as connection:
        for payload, digest in connection.execute(
            "SELECT payload, digest FROM change_proposal_revisions WHERE proposal_id = ?",
            (str(first.proposal_id),),
        ):
            assert proposal_digest(ProposalRevision.model_validate_json(payload)) == digest


@pytest.mark.anyio
async def test_withdrawal_is_an_mcp_tool(project_store):
    revision = draft(project_store, title="MCP draft")

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}

        assert "withdraw_proposal" in names

        result = await client.call_tool(
            "withdraw_proposal",
            {
                "proposal_id": str(revision.proposal_id),
                "withdrawn_by": "MCP owner",
                "reason": "Abandoned",
            },
        )

    assert not result.is_error
    assert result.structured_content["status"] == "withdrawn"
    assert result.structured_content["withdrawn_by"] == "MCP owner"
    assert result.structured_content["withdrawn_reason"] == "Abandoned"
    assert result.structured_content["withdrawn_at"] is not None


@pytest.mark.anyio
async def test_mcp_withdrawal_of_an_applied_proposal_is_refused(project_store):
    revision = draft(project_store)

    approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Engineering Lead",
        expected_digest=proposal_digest(revision),
    )

    async with Client(build_server(project_store)) as client:
        result = await client.call_tool(
            "withdraw_proposal",
            {"proposal_id": str(revision.proposal_id), "withdrawn_by": "MCP owner"},
        )

    assert result.is_error
    assert "PROPOSAL_NOT_DRAFT:" in result.content[0].text


def test_withdrawal_requires_schema_ten(project_store):
    revision = draft(project_store)

    with project_store.connect() as connection:
        connection.execute("UPDATE metadata SET value = 9 WHERE key = 'schema_version'")

    with pytest.raises(SchemaUpgradeRequiredError) as error:
        withdraw_proposal(project_store, revision.proposal_id, withdrawn_by="Owner")

    failure = public_failure(error.value)

    assert failure is not None
    assert failure.code is ErrorCode.SCHEMA_UPGRADE_REQUIRED


@pytest.mark.parametrize(
    "arguments",
    [
        {"withdrawn_by": "   "},
        {"withdrawn_by": "Owner", "reason": "   "},
    ],
)
def test_withdrawal_rejects_blank_arguments(project_store, arguments):
    revision = draft(project_store)

    with pytest.raises(InvalidWithdrawalArgumentError) as error:
        withdraw_proposal(project_store, revision.proposal_id, **arguments)

    failure = public_failure(error.value)

    assert failure is not None
    assert failure.code is ErrorCode.INVALID_ARGUMENT
    assert isinstance(error.value, ProposalWithdrawalError)


def build_server(*args, **kwargs):
    return runtime_server(*args, _legacy=True, **kwargs)
