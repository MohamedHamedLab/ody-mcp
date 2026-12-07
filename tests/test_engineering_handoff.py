"""One read-only call that recovers the engineering context a fresh session needs.

Every test uses a temporary Git repository and a temporary database. The
handoff is an index, not a transcript or a dump: it reports bounded lists,
derived freshness and verification, named absences and the actions that are
currently available. Reading it writes nothing.
"""

import subprocess
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from mcp import Client
from test_implementation_acceptance import _clean, _preview, _record
from test_implementation_contracts import apply_fixture, evidence_for
from test_scope_check import _commit, _git, _head, _write, scope_contract

from ody_mcp.application.engineering_handoff import (
    MAX_HANDOFF_EVENTS,
    MAX_HANDOFF_OPEN_FINDINGS,
    MAX_HANDOFF_RECORDS,
    MAX_HANDOFF_REVIEWS,
    get_engineering_handoff,
)
from ody_mcp.application.implementation_candidates import (
    register_implementation_candidate,
)
from ody_mcp.application.implementation_checkpoint_approval import (
    approve_implementation_checkpoint,
    preview_checkpoint_approval,
)
from ody_mcp.application.implementation_checkpoints import (
    attach_implementation_candidate,
    complete_implementation_checkpoint,
    record_implementation_checkpoint_update,
    start_implementation_checkpoint,
)
from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contracts import get_implementation_contract
from ody_mcp.application.implementation_reviews import (
    record_implementation_review,
    record_review_finding,
    update_review_finding,
)
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain.checkpoints import (
    ImplementationPlan,
    PlanCheck,
    PlanFile,
    PlanFunction,
    PlanResponsibility,
)
from ody_mcp.domain.knowledge import Behavior, Requirement, RequirementKind
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.implementation_store import revise_implementation_contract
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_ACCEPTANCE_ABSENCE_FRAGMENTS = (
    "not recorded in this release",
    "no acceptance record exists",
    "no owner acceptance record exists",
    "acceptance (phase 7) does not exist",
    "phase 7",
)


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repository"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "owner@example.com")
    _git(root, "config", "user.name", "Fixture Owner")
    _write(root, "tracked.txt", "original\n")
    _write(root, "src/api/x.py", "X = 1\n")
    _write(root, "src/api/deep/y.py", "Y = 1\n")
    _write(root, "src/apis/sibling.py", "SIBLING = 1\n")
    _write(root, "docs/readme.md", "docs\n")
    _write(root, "scripts/tool.py", "TOOL = 1\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def project_store(tmp_path, repository):
    store = ProjectStore(tmp_path / "engineering.sqlite3")
    store.initialize(repository, "Handoff Project")
    return store


@pytest.fixture
def applied(project_store, graph):
    requirement, _, behavior, _ = graph
    operations = tuple(
        ReviseRecord(
            expected_revision=record.revision,
            record=record.model_copy(update={"revision": 2}),
        )
        for record in (requirement, behavior)
    )
    proposal = draft_proposal(
        project_store,
        title="Improve information corrections",
        summary="Refine the scoped requirement and behavior.",
        rationale="Keep information corrections reviewable.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=operations,
    )
    assert apply_fixture(project_store, proposal) is not None
    return proposal


def _contract(store, proposal, repository):
    return scope_contract(store, proposal, repository, allowed=("src/api/",))


def _plan(contract):
    behavior = next(record for record in contract.scope.records if isinstance(record, Behavior))
    criterion = behavior.acceptance_criteria[0].id

    return ImplementationPlan(
        approach="Implement the scoped correction.",
        responsibilities=(
            PlanResponsibility(name="Implementer", what="Write it.", why="Deliver the unit."),
        ),
        files=(PlanFile(path="src/api/x.py", change="modified", purpose="Carry the change."),),
        functions=(
            PlanFunction(
                name="correct",
                file="src/api/x.py",
                purpose="Apply the correction.",
                proves=str(criterion),
            ),
        ),
        new_concepts=(),
        exclusions=("No schema change.",),
        decisions_needed=(),
        checks=(
            PlanCheck(
                criterion_id=str(criterion),
                given="a value",
                when="corrected",
                then="provenance is preserved",
                command="uv run pytest",
            ),
        ),
        risks=(),
    )


def _approve(store, checkpoint):
    preview = preview_checkpoint_approval(store, checkpoint.id)
    return approve_implementation_checkpoint(store, checkpoint.id, "Owner", preview.plan_digest)


def _start(store, contract):
    checkpoint = start_implementation_checkpoint(
        store,
        contract.id,
        1,
        "Implement corrections",
        "Ship one coherent unit.",
        "Implementer",
        _plan(contract),
    )
    _approve(store, checkpoint)
    return checkpoint


def _start_revision(store, contract, revision, title="Implement corrections"):
    checkpoint = start_implementation_checkpoint(
        store,
        contract.id,
        revision,
        title,
        "Ship one coherent unit.",
        "Implementer",
        _plan(contract),
    )
    _approve(store, checkpoint)
    return checkpoint


def _authorize_revision(store, contract_id, revision):
    preview = preview_contract_revision_authorization(store, contract_id, revision)
    return authorize_contract_revision(
        store,
        contract_id,
        revision,
        "Owner",
        expected_digest=preview.digest,
    )


def _revise_and_authorize(store, contract, repository):
    revise_implementation_contract(
        store,
        contract.id,
        expected_revision=1,
        rationale="Revise the scope.",
        baseline_commit=_head(repository),
        allowed_paths=("src/api/",),
    )
    return _authorize_revision(store, contract.id, 2)


def _record_evidence(store, contract, commit):
    evidence = EvidenceStore(store)
    for record in contract.scope.records:
        criteria = (
            tuple(criterion.id for criterion in record.acceptance_criteria)
            if isinstance(record, Behavior)
            else ()
        )
        evidence.record(
            evidence_for(
                record,
                contract_id=contract.id,
                criteria=criteria,
                commit=commit,
            )
        )


@pytest.fixture
def lifecycle(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    _write(repository, "src/api/x.py", "X = 2\n")
    commit = _commit(repository, "implemented the unit")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, commit, "Implementer"
    )
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
    _record_evidence(project_store, contract, candidate.candidate_commit)
    return SimpleNamespace(contract=contract, checkpoint=checkpoint, candidate=candidate)


def _action(handoff, name):
    return next(action for action in handoff.next_actions if action.action == name)


# Full lifecycle ----------------------------------------------------------------


def test_full_lifecycle_populates_every_section(project_store, lifecycle):
    handoff = get_engineering_handoff(project_store, lifecycle.contract.id)

    assert handoff.project.name == "Handoff Project"
    assert handoff.project.graph_revision >= 1
    assert handoff.project.schema_version == 21
    assert handoff.project.schema_status == "current"
    assert handoff.project.ody_version

    assert handoff.no_contract_statement is None
    assert handoff.approved_context.total_count == 2
    assert handoff.approved_context.omitted_count == 0
    assert handoff.approved_context.statement is None
    assert [record.kind for record in handoff.approved_context.records] == [
        "behavior",
        "requirement",
    ]
    behaviour = handoff.approved_context.records[0]
    assert behaviour.acceptance_criterion_ids == tuple(
        criterion.id
        for record in lifecycle.contract.scope.records
        if isinstance(record, Behavior)
        for criterion in record.acceptance_criteria
    )

    assert handoff.contract.exists is True
    assert handoff.contract.contract_id == lifecycle.contract.id
    assert handoff.contract.revision == 1
    assert handoff.contract.revision_state == "authorized"
    assert handoff.contract.authorized_by == "Owner"
    assert handoff.contract.baseline_commit
    assert handoff.contract.allowed_paths == ("src/api/",)
    assert handoff.contract.work_type == "behavior_implementation"
    assert handoff.contract.freshness_state == "fresh"
    assert handoff.contract.validation_eligible is True

    assert handoff.checkpoint.exists is True
    assert handoff.checkpoint.checkpoint_id == lifecycle.checkpoint.id
    assert handoff.checkpoint.status == "candidate_ready"
    assert [event.sequence for event in handoff.checkpoint.events] == [1, 2]
    assert [event.kind for event in handoff.checkpoint.events] == [
        "progress",
        "candidate_attached",
    ]
    assert handoff.checkpoint.earlier_event_count == 0

    assert handoff.candidate.exists is True
    assert handoff.candidate.candidate_id == lifecycle.candidate.id
    assert handoff.candidate.commit == lifecycle.candidate.candidate_commit
    assert handoff.candidate.scope_verdict == "clean"
    assert handoff.candidate.is_attached_to_checkpoint is True

    assert handoff.verification.status == "verified"
    assert handoff.verification.source_commit == lifecycle.candidate.candidate_commit
    assert [record.record_id for record in handoff.verification.records] == [
        record.id for record in lifecycle.contract.scope.records if isinstance(record, Behavior)
    ]
    assert handoff.verification.records[0].status == "verified"
    assert handoff.verification.records[0].uncovered_criterion_ids == ()

    assert handoff.review.required is True
    assert handoff.review.available is False
    assert "no review is recorded" in handoff.review.statement.lower()
    assert handoff.acceptance.present is False
    assert handoff.acceptance.available is True
    assert "has not been accepted" in handoff.acceptance.statement
    assert "Phase 7" not in handoff.acceptance.statement

    assert handoff.blockers.blockers == ()
    assert handoff.blockers.statement

    action = _action(handoff, "request_owner_acceptance")
    assert action.available is False
    assert "No review is recorded" in action.reason


def test_verification_matches_the_contract_report(project_store, lifecycle):
    handoff = get_engineering_handoff(project_store, lifecycle.contract.id)
    report = get_implementation_contract(
        project_store,
        lifecycle.contract.id,
        source_commit=lifecycle.candidate.candidate_commit,
    )

    assert report.verification is not None
    assert handoff.verification.status == report.verification.status
    assert handoff.verification.source_commit == report.verification.source_commit

    report_status = {
        progress.record_id: progress.status for progress in report.verification.progress
    }
    for record in handoff.verification.records:
        assert record.status == report_status[record.record_id]
        expected_uncovered = next(
            (
                progress.uncovered_criteria
                for progress in report.verification.progress
                if progress.record_id == record.record_id
            ),
            [],
        )
        assert record.uncovered_criterion_ids == tuple(
            criterion.id for criterion in expected_uncovered
        )


# Absent and partial context ----------------------------------------------------


def test_no_contract_returns_project_and_named_empty_sections(project_store):
    handoff = get_engineering_handoff(project_store)

    assert handoff.project.name == "Handoff Project"
    assert handoff.no_contract_statement is not None
    assert "No implementation contract" in handoff.no_contract_statement

    assert handoff.approved_context.records == ()
    assert handoff.approved_context.statement is not None
    assert handoff.contract.exists is False
    assert handoff.contract.statement is not None
    assert handoff.checkpoint.exists is False
    assert handoff.checkpoint.statement is not None
    assert handoff.candidate.exists is False
    assert handoff.candidate.statement is not None
    assert handoff.verification.status is None
    assert handoff.verification.statement is not None
    assert handoff.blockers.statement is not None

    assert handoff.review.required is False
    assert handoff.review.available is False
    assert "no candidate" in handoff.review.statement.lower()
    assert handoff.acceptance.present is False
    assert handoff.acceptance.available is True
    assert "nothing to accept" in handoff.acceptance.statement
    assert _action(handoff, "draft_proposal").available is True
    assert _action(handoff, "request_owner_acceptance").available is False


def test_unknown_contract_id_names_the_id(project_store):
    contract_id = uuid4()
    handoff = get_engineering_handoff(project_store, contract_id)

    assert handoff.contract.exists is False
    assert handoff.no_contract_statement is not None
    assert str(contract_id) in handoff.no_contract_statement
    assert _action(handoff, "draft_proposal").available is True


def test_contract_without_a_checkpoint_names_the_absence(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.contract.exists is True
    assert handoff.checkpoint.exists is False
    assert "checkpoint" in handoff.checkpoint.statement.lower()
    assert handoff.candidate.exists is False
    assert handoff.verification.status is None
    assert _action(handoff, "start_checkpoint").available is True


def test_in_progress_checkpoint_without_a_candidate_suggests_attaching_one(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started.", "Implementer"
    )

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.checkpoint.exists is True
    assert handoff.checkpoint.status == "in_progress"
    assert handoff.candidate.exists is False
    assert "candidate" in handoff.candidate.statement.lower()
    assert _action(handoff, "attach_candidate").available is True


def test_blocked_checkpoint_populates_blockers_and_suggests_a_contract_revision(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started.", "Implementer"
    )
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "blocker", "Waiting on an owner decision.", "Implementer"
    )

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.checkpoint.status == "blocked"
    assert handoff.blockers.blockers
    assert handoff.blockers.blockers[0].source == "checkpoint"
    assert handoff.blockers.blockers[0].message == "Waiting on an owner decision."
    assert handoff.blockers.blockers[0].sequence == 2
    assert _action(handoff, "draft_contract_revision").available is True


def test_stale_contract_names_freshness_reason_and_suggests_revocation(
    project_store, applied, repository, graph
):
    contract = _contract(project_store, applied, repository)
    requirement = next(
        record for record in contract.scope.records if isinstance(record, Requirement)
    )
    KnowledgeStore(project_store).append_revision(
        requirement.model_copy(update={"revision": 3}), expected_revision=2
    )

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.contract.freshness_state == "stale"
    assert any(
        reason.code == "SCOPED_RECORD_SUPERSEDED" for reason in handoff.contract.freshness_reasons
    )
    assert any(blocker.code == "SCOPED_RECORD_SUPERSEDED" for blocker in handoff.blockers.blockers)
    assert _action(handoff, "revoke_contract").available is True


# Bounded output ----------------------------------------------------------------


def test_approved_context_is_bounded_and_reports_omissions(project_store, repository):
    knowledge = KnowledgeStore(project_store)
    records = [
        Requirement(
            id=uuid4(),
            revision=1,
            title=f"Requirement {index}",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement=f"The system must support case {index}.",
        )
        for index in range(40)
    ]
    for record in records:
        knowledge.append_revision(record, expected_revision=0)

    proposal = draft_proposal(
        project_store,
        title="Forty scoped requirements",
        summary="Exercise the bounded handoff context.",
        rationale="A handoff is an index, not a dump.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=tuple(
            ReviseRecord(
                expected_revision=1,
                record=record.model_copy(update={"revision": 2}),
            )
            for record in records
        ),
    )
    apply_fixture(project_store, proposal)
    contract = _contract(project_store, proposal, repository)

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.approved_context.total_count == 40
    assert len(handoff.approved_context.records) == MAX_HANDOFF_RECORDS == 25
    assert handoff.approved_context.omitted_count == 15


def test_checkpoint_events_are_bounded_to_the_most_recent(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    for index in range(25):
        record_implementation_checkpoint_update(
            project_store,
            checkpoint.id,
            "progress",
            f"Step {index + 1}.",
            "Implementer",
        )

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.checkpoint.earlier_event_count == 15
    assert [event.sequence for event in handoff.checkpoint.events] == list(
        range(25 - MAX_HANDOFF_EVENTS + 1, 26)
    )
    assert handoff.checkpoint.events[-1].body == "Step 25."


def test_reviews_are_bounded_and_report_counts_and_omissions(project_store, lifecycle):
    reviews = [
        record_implementation_review(
            project_store,
            lifecycle.candidate.id,
            "correctness",
            f"Reviewer {index}",
            "Reviewed the candidate.",
        )
        for index in range(MAX_HANDOFF_REVIEWS + 1)
    ]
    findings = [
        record_review_finding(
            project_store,
            review.id,
            "high",
            index != 0,
            "file",
            f"src/api/f{index}.py",
            f"Finding {index}.",
            "Expected.",
            "Actual.",
            None,
            (),
            "Reviewer",
        )
        for index, review in enumerate(reviews)
    ]

    handoff = get_engineering_handoff(project_store, lifecycle.contract.id)

    assert handoff.review.required is True
    assert handoff.review.available is True
    assert handoff.review.statement is None
    assert len(handoff.review.reviews) == MAX_HANDOFF_REVIEWS
    assert handoff.review.omitted_review_count == 1
    assert handoff.review.finding_count == len(findings)
    assert handoff.review.blocking_finding_count == len(findings) - 1
    assert len(handoff.review.open_findings) == MAX_HANDOFF_OPEN_FINDINGS
    assert handoff.review.omitted_open_finding_count == (len(findings) - MAX_HANDOFF_OPEN_FINDINGS)
    assert any(finding.blocking is False for finding in handoff.review.open_findings)


def test_handoff_lists_non_blocking_findings_but_counts_only_active_blocking(
    project_store, lifecycle
):
    review = record_implementation_review(
        project_store,
        lifecycle.candidate.id,
        "correctness",
        "Reviewer",
        "Reviewed the candidate.",
    )
    blocking = record_review_finding(
        project_store,
        review.id,
        "high",
        True,
        "file",
        "src/api/x.py",
        "The error path is not covered.",
        "Errors are reported.",
        "Errors are swallowed.",
        None,
        (),
        "Reviewer",
    )
    non_blocking = record_review_finding(
        project_store,
        review.id,
        "low",
        False,
        "file",
        "src/api/y.py",
        "A minor naming issue.",
        "Names are clear.",
        "Names are unclear.",
        None,
        (),
        "Reviewer",
    )
    update_review_finding(project_store, blocking.id, "propose_resolution", "Proposer")
    update_review_finding(project_store, blocking.id, "resolve", "Closer")

    handoff = get_engineering_handoff(project_store, lifecycle.contract.id)

    assert handoff.review.finding_count == 2
    assert handoff.review.blocking_finding_count == 0
    assert [finding.finding_id for finding in handoff.review.open_findings] == [non_blocking.id]


# Checkpoint revision scoping ---------------------------------------------------


def test_checkpoint_under_a_superseded_revision_is_surfaced_as_a_blocker(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    _revise_and_authorize(project_store, contract, repository)

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.contract.revision == 2
    assert handoff.checkpoint.exists is False
    assert "revision 2" in handoff.checkpoint.statement

    stale = [
        blocker for blocker in handoff.blockers.blockers if blocker.source == "checkpoint_revision"
    ]
    assert len(stale) == 1
    assert stale[0].code == "CHECKPOINT_UNDER_OTHER_REVISION"
    assert stale[0].subject_id == checkpoint.id
    assert stale[0].sequence is None
    assert str(checkpoint.id) in stale[0].message
    assert "revision 1" in stale[0].message
    assert "revision 2" in stale[0].message

    action = _action(handoff, "resolve_stale_revision_checkpoint")
    assert action.available is False
    assert "must decide" in action.reason
    assert "revision 1" in action.reason
    assert "revision 2" in action.reason


def test_checkpoint_under_the_authorised_revision_is_active(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _revise_and_authorize(project_store, contract, repository)
    checkpoint = _start_revision(project_store, contract, 2, "Implement revised scope")
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the revision.", "Implementer"
    )

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.contract.revision == 2
    assert handoff.checkpoint.exists is True
    assert handoff.checkpoint.checkpoint_id == checkpoint.id
    assert not [
        blocker for blocker in handoff.blockers.blockers if blocker.source == "checkpoint_revision"
    ]


def test_two_non_terminal_checkpoints_report_the_authorised_one_as_active(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    first = _start(project_store, contract)
    record_implementation_checkpoint_update(
        project_store, first.id, "progress", "Started the unit.", "Implementer"
    )
    _revise_and_authorize(project_store, contract, repository)
    second = _start_revision(project_store, contract, 2, "Implement revised scope")
    record_implementation_checkpoint_update(
        project_store, second.id, "progress", "Started the revision.", "Implementer"
    )

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.checkpoint.checkpoint_id == second.id
    stale = [
        blocker for blocker in handoff.blockers.blockers if blocker.source == "checkpoint_revision"
    ]
    assert len(stale) == 1
    assert stale[0].subject_id == first.id
    assert stale[0].code == "CHECKPOINT_UNDER_OTHER_REVISION"
    assert str(first.id) in stale[0].message
    assert str(second.id) not in stale[0].message


def test_completed_checkpoint_under_an_older_revision_is_not_a_blocker(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    complete_implementation_checkpoint(
        project_store, checkpoint.id, "Implementer", "Finished the unit."
    )
    _revise_and_authorize(project_store, contract, repository)

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.checkpoint.exists is False
    assert not [
        blocker for blocker in handoff.blockers.blockers if blocker.source == "checkpoint_revision"
    ]


# Determinism and read-only boundaries -----------------------------------------


def test_two_calls_return_identical_json(project_store, lifecycle):
    first = get_engineering_handoff(project_store, lifecycle.contract.id)
    second = get_engineering_handoff(project_store, lifecycle.contract.id)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def _snapshot(store, repository):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        counts = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }
    return {
        "counts": counts,
        "graph_revision": store.get_summary().graph_revision,
        "git_status": _git(repository, "status", "--porcelain"),
        "head": _head(repository),
    }


def test_handoff_is_read_only(project_store, lifecycle, repository):
    before = _snapshot(project_store, repository)

    get_engineering_handoff(project_store, lifecycle.contract.id)

    after = _snapshot(project_store, repository)

    assert after == before


def test_stale_revision_checkpoint_is_read_only_and_deterministic(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    _revise_and_authorize(project_store, contract, repository)

    before = _snapshot(project_store, repository)
    first = get_engineering_handoff(project_store, contract.id)
    second = get_engineering_handoff(project_store, contract.id)
    after = _snapshot(project_store, repository)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert after == before


# MCP registration --------------------------------------------------------------


@pytest.mark.anyio
async def test_handoff_tool_is_registered(project_store, lifecycle):
    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        called = await client.call_tool(
            "get_engineering_handoff",
            {"contract_id": str(lifecycle.contract.id)},
        )

    names = {tool.name for tool in tools.tools}
    assert "get_engineering_handoff" in names
    assert len(tools.tools) == 42
    assert not called.is_error
    assert called.structured_content["contract"]["revision"] == 1


# Acceptance ------------------------------------------------------------------


def test_recorded_acceptance_is_reported_with_owner_and_drift(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    acceptance = _record(project_store, _preview(project_store, candidate)).acceptance

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.acceptance.present is True
    assert handoff.acceptance.available is True
    assert handoff.acceptance.acceptance_id == acceptance.id
    assert handoff.acceptance.accepted_by == "Owner"
    assert handoff.acceptance.accepted_at == acceptance.accepted_at
    assert handoff.acceptance.candidate_commit == candidate.candidate_commit
    assert handoff.acceptance.drift_state == "current"
    assert handoff.acceptance.drift_reasons == ()
    assert "accepted" in handoff.acceptance.statement
    assert _action(handoff, "request_owner_acceptance").available is False


def test_candidate_without_acceptance_reports_absence_not_missing_capability(
    project_store, applied, repository
):
    contract, _candidate_value, _ = _clean(project_store, applied, repository)

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.acceptance.present is False
    assert handoff.acceptance.available is True
    assert "has not been accepted" in handoff.acceptance.statement
    assert "schema 20" not in handoff.acceptance.statement
    assert "not implemented" not in handoff.acceptance.statement
    assert _action(handoff, "request_owner_acceptance").available is True


def test_no_candidate_reports_there_is_nothing_to_accept(project_store):
    handoff = get_engineering_handoff(project_store)

    assert handoff.acceptance.present is False
    assert handoff.acceptance.available is True
    assert "nothing to accept" in handoff.acceptance.statement
    assert _action(handoff, "request_owner_acceptance").available is False


def test_schema_below_20_reports_the_schema_limitation(project_store, applied, repository):
    contract, _candidate_value, _ = _clean(project_store, applied, repository)
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DROP TABLE implementation_acceptances")
        connection.execute("UPDATE metadata SET value = 19 WHERE key = 'schema_version'")

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.acceptance.present is False
    assert handoff.acceptance.available is False
    assert "schema 20" in handoff.acceptance.statement
    assert "not recorded in this release" not in handoff.acceptance.statement.lower()
    assert "not implemented" not in handoff.acceptance.statement.lower()
    assert _action(handoff, "request_owner_acceptance").available is False


def test_source_no_longer_claims_acceptance_is_absent():
    for path in REPOSITORY_ROOT.joinpath("src").rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for fragment in FORBIDDEN_ACCEPTANCE_ABSENCE_FRAGMENTS:
            assert fragment not in text, f"{path} still contains {fragment!r}"


@pytest.mark.anyio
async def test_checkpoint_completion_docstring_does_not_claim_acceptance_is_absent(project_store):
    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()

    tool = next(tool for tool in tools.tools if tool.name == "complete_implementation_checkpoint")
    description = (tool.description or "").lower()
    assert "completion is not acceptance" in description
    assert "recorded separately" in description
    assert "no acceptance record" not in description


def test_generated_acceptance_briefs_are_gitignored():
    """A generated brief at the default path does not appear as an untracked file.

    ``acceptance-brief`` writes ``.ody/acceptances/acceptance-<id>.md`` under the
    project root by default. Git must ignore that directory so rendering a brief
    does not dirty ``git status``. ``git check-ignore`` confirms the pattern
    without creating the file.
    """
    ignore_text = REPOSITORY_ROOT.joinpath(".gitignore").read_text(encoding="utf-8")
    assert ".ody/acceptances/" in ignore_text

    result = subprocess.run(
        ["git", "check-ignore", "-q", ".ody/acceptances/acceptance-example.md"],
        cwd=REPOSITORY_ROOT,
        check=False,
    )
    assert result.returncode == 0
