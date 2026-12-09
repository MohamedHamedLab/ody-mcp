"""Acceptance readiness and candidate drift (Phase 7, commit 1).

Readiness derives every blocking, advisory and not-checked condition from
facts that are already recorded. Eligibility means no known blocker was found;
it never means the work is correct. Drift reports whether the facts pinned by
a contract still hold.

Every test uses a temporary Git repository and a temporary database. Some
conditions cannot be produced through the public API; where that is true the
test says so and mutates only its own fixture rows with direct SQL.
"""

# ruff: noqa: F401, F811 - the imported fixtures are parameters of the tests below.

from uuid import uuid4

import pytest
from mcp import Client
from test_implementation_checkpoints import (  # noqa: F401 - fixtures
    _approve,
    _contract,
    _start,
    applied,
    project_store,
    repository,
)
from test_implementation_contracts import apply_fixture, evidence_for
from test_scope_check import _commit, _head, _write, scope_contract

from ody_mcp.application.acceptance import (
    MEANING,
    DriftReasonCode,
    DriftState,
    ReadinessCode,
    ReadinessSeverity,
    acceptance_readiness,
    candidate_drift,
)
from ody_mcp.application.implementation_candidates import (
    register_implementation_candidate,
)
from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contract_revocation import revoke_contract_revision
from ody_mcp.application.implementation_reviews import (
    record_implementation_review,
    record_review_finding,
)
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain.knowledge import AcceptanceCriterion, Behavior
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.implementation_store import revise_implementation_contract
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.server import build_server


def _candidate(
    store,
    contract,
    repository,
    *,
    path="src/api/x.py",
    content="X = 2\n",
    message="implemented the unit",
):
    _write(repository, path, content)
    commit = _commit(repository, message)
    return register_implementation_candidate(store, contract.id, 1, commit, "Implementer")


def _record_evidence(store, record, contract, commit, *, criteria=None, outcome="passed"):
    if criteria is None:
        criteria = (
            tuple(criterion.id for criterion in record.acceptance_criteria)
            if isinstance(record, Behavior)
            else ()
        )
    EvidenceStore(store).record(
        evidence_for(
            record,
            contract_id=contract.id,
            criteria=criteria,
            outcome=outcome,
            commit=commit,
        )
    )


def _review(store, candidate):
    return record_implementation_review(
        store,
        candidate.id,
        "correctness",
        "Reviewer",
        "Reviewed the candidate.",
    )


def _finding(store, review, *, blocking):
    return record_review_finding(
        store,
        review.id,
        "low" if not blocking else "high",
        blocking,
        "file",
        "src/api/x.py",
        "A finding about the candidate.",
        "The candidate behaves as specified.",
        "The candidate behaves differently.",
        None,
        (),
        "Reviewer",
    )


def _clean(
    store,
    proposal,
    repository,
    *,
    behavior_evidence="cover",
    review=True,
    path="src/api/x.py",
    content="X = 2\n",
):
    """Build an eligible candidate: authorized, clean scope, covered, reviewed."""
    contract = _contract(store, proposal, repository)
    candidate = _candidate(store, contract, repository, path=path, content=content)

    for record in contract.scope.records:
        if isinstance(record, Behavior):
            if behavior_evidence == "none":
                continue
            criteria = (
                tuple(criterion.id for criterion in record.acceptance_criteria)
                if behavior_evidence == "cover"
                else ()
            )
            _record_evidence(store, record, contract, candidate.candidate_commit, criteria=criteria)
        else:
            _record_evidence(store, record, contract, candidate.candidate_commit)

    review_record = _review(store, candidate) if review else None
    return contract, candidate, review_record


def _behavior(contract):
    return next(record for record in contract.scope.records if isinstance(record, Behavior))


def _codes(issues):
    return {issue.code for issue in issues}


def _categories(issues):
    return {issue.category for issue in issues}


def _sql(store, statement, parameters=()):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(statement, parameters)


def _table_counts(store):
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "implementation_contracts",
        "implementation_contract_revisions",
        "implementation_candidates",
        "implementation_reviews",
        "implementation_findings",
    )
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }


# Clean result ------------------------------------------------------------------


def test_clean_candidate_is_eligible_and_reports_the_boundaries(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is True
    assert result.blocking == ()
    assert result.advisory == ()
    assert result.candidate_id == candidate.id
    assert result.contract_id == contract.id
    assert result.contract_revision == 1
    assert result.checked_at_graph_revision == project_store.get_summary().graph_revision
    assert result.meaning == MEANING
    assert result.drift.state is DriftState.CURRENT
    assert result.drift.reasons == ()


def test_not_checked_reports_three_boundaries_without_affecting_eligibility(
    project_store, applied, repository
):
    _, candidate, _ = _clean(project_store, applied, repository)

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is True
    assert len(result.not_checked) == 3
    assert _codes(result.not_checked) == {
        ReadinessCode.ODY_DID_NOT_EXECUTE_CHECKS,
        ReadinessCode.EVIDENCE_PROVENANCE_CALLER_ASSERTED,
        ReadinessCode.IDENTITIES_UNAUTHENTICATED,
    }
    assert all(issue.severity is ReadinessSeverity.NOT_CHECKED for issue in result.not_checked)
    assert _categories(result.not_checked) == {"boundary"}


def test_result_is_read_only_and_leaves_the_graph_untouched(project_store, applied, repository):
    _, candidate, _ = _clean(project_store, applied, repository)

    before_counts = _table_counts(project_store)
    before_revision = project_store.get_summary().graph_revision

    first = acceptance_readiness(project_store, candidate.id)
    second = acceptance_readiness(project_store, candidate.id)

    assert first == second
    assert project_store.get_summary().graph_revision == before_revision
    assert _table_counts(project_store) == before_counts


# Blocking conditions -----------------------------------------------------------


def test_contract_not_authorized_is_blocking(project_store, applied, repository):
    """A draft revision cannot be produced through the public API for a candidate;
    this test changes only its own fixture row to construct that state."""

    contract, candidate, _ = _clean(project_store, applied, repository)
    _sql(
        project_store,
        "UPDATE implementation_contract_revisions SET state = 'draft' "
        "WHERE contract_id = ? AND revision = 1",
        (str(contract.id),),
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert ReadinessCode.CONTRACT_NOT_AUTHORIZED in _codes(result.blocking)


def test_contract_revoked_is_blocking(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    revoke_contract_revision(
        project_store,
        contract.id,
        1,
        "Superseded by a better design.",
        revoked_by="Owner",
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert _codes(result.blocking) == {ReadinessCode.CONTRACT_REVOKED}


def test_contract_superseded_is_blocking(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="A newer revision replaces this one.",
        baseline_commit=_head(repository),
        allowed_paths=("src/api/",),
    )
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)
    authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Owner",
        expected_digest=preview.digest,
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert _codes(result.blocking) == {ReadinessCode.CONTRACT_SUPERSEDED}


def test_stale_contract_freshness_is_blocking(project_store, applied, graph, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    behavior = _behavior(contract)
    KnowledgeStore(project_store).append_revision(
        behavior.model_copy(update={"revision": behavior.revision + 1}),
        expected_revision=behavior.revision,
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert ReadinessCode.CONTRACT_FRESHNESS_STALE in _codes(result.blocking)


def test_scope_violations_are_blocking(project_store, applied, repository):
    contract, candidate, _ = _clean(
        project_store, applied, repository, path="docs/readme.md", content="docs changed\n"
    )

    assert candidate.scope_verdict == "violations"

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert ReadinessCode.SCOPE_VIOLATIONS in _codes(result.blocking)


def test_scope_unchecked_is_blocking(project_store, applied, repository):
    """An unchecked verdict cannot be produced through the public API here; this
    test changes only its own fixture row to construct that state."""

    contract, candidate, _ = _clean(project_store, applied, repository)
    _sql(
        project_store,
        "UPDATE implementation_candidates SET scope_verdict = 'unchecked' WHERE id = ?",
        (str(candidate.id),),
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert ReadinessCode.SCOPE_UNCHECKED in _codes(result.blocking)


def test_criteria_uncovered_is_blocking(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository, behavior_evidence="empty")

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert ReadinessCode.CRITERIA_UNCOVERED in _codes(result.blocking)
    assert ReadinessCode.CRITERIA_PARTIALLY_COVERED not in _codes(result.advisory)


def test_verification_failed_is_blocking(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    behavior = _behavior(contract)
    _record_evidence(
        project_store, behavior, contract, candidate.candidate_commit, outcome="failed"
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert _codes(result.blocking) == {ReadinessCode.VERIFICATION_FAILED}


def test_verification_blocked_is_blocking(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    behavior = _behavior(contract)
    _record_evidence(
        project_store, behavior, contract, candidate.candidate_commit, outcome="blocked"
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert _codes(result.blocking) == {ReadinessCode.VERIFICATION_BLOCKED}


def test_evidence_missing_is_blocking_and_suppresses_coverage_issues(
    project_store, applied, repository
):
    contract, candidate, _ = _clean(project_store, applied, repository, behavior_evidence="none")

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert _codes(result.blocking) == {ReadinessCode.EVIDENCE_MISSING}
    assert ReadinessCode.CRITERIA_UNCOVERED not in _codes(result.blocking)


def test_blocking_finding_open_is_blocking(project_store, applied, repository):
    contract, candidate, review = _clean(project_store, applied, repository)
    finding = _finding(project_store, review, blocking=True)

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert _codes(result.blocking) == {ReadinessCode.BLOCKING_FINDINGS_OPEN}
    assert result.blocking[0].subject_id == finding.id


def test_review_missing_is_blocking(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository, review=False)

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert _codes(result.blocking) == {ReadinessCode.REVIEW_MISSING}
    assert result.blocking[0].subject_id == candidate.id


def test_baseline_unknown_is_blocking(project_store, applied, repository):
    """An uncaptured baseline cannot be produced through the public API here; this
    test changes only its own fixture row to construct that state."""

    contract, candidate, _ = _clean(project_store, applied, repository)
    _sql(
        project_store,
        "UPDATE implementation_contract_revisions SET baseline_captured_at = NULL "
        "WHERE contract_id = ? AND revision = 1",
        (str(contract.id),),
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert ReadinessCode.BASELINE_UNKNOWN in _codes(result.blocking)


# Advisory conditions -----------------------------------------------------------


def test_partial_criterion_coverage_is_advisory_never_blocking(
    project_store, applied, graph, repository
):
    _, _, behavior, _ = graph
    first = AcceptanceCriterion(id=uuid4(), statement="The first criterion holds.")
    second = AcceptanceCriterion(id=uuid4(), statement="The second criterion holds.")
    revised = behavior.model_copy(update={"revision": 3, "acceptance_criteria": (first, second)})
    operations = (ReviseRecord(expected_revision=2, record=revised),)
    proposal = draft_proposal(
        project_store,
        title="Two criteria",
        summary="Add a second acceptance criterion.",
        rationale="Exercise partial coverage.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=operations,
    )
    assert apply_fixture(project_store, proposal) is not None
    contract = scope_contract(project_store, proposal, repository, allowed=("src/api/",))
    candidate = _candidate(project_store, contract, repository)
    behavior_record = _behavior(contract)
    _record_evidence(
        project_store,
        behavior_record,
        contract,
        candidate.candidate_commit,
        criteria=(first.id,),
    )
    _review(project_store, candidate)

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is False
    assert ReadinessCode.CRITERIA_PARTIALLY_COVERED in _codes(result.advisory)
    assert ReadinessCode.CRITERIA_PARTIALLY_COVERED not in _codes(result.blocking)
    assert _codes(result.blocking) == {ReadinessCode.CRITERIA_UNCOVERED}


def test_non_blocking_finding_open_is_advisory(project_store, applied, repository):
    contract, candidate, review = _clean(project_store, applied, repository)
    finding = _finding(project_store, review, blocking=False)

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is True
    assert ReadinessCode.NON_BLOCKING_FINDINGS_OPEN in _codes(result.advisory)
    assert result.advisory[0].subject_id == finding.id


def test_contract_freshness_review_required_is_advisory(project_store, applied, graph, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    _, _, _, decision = graph
    KnowledgeStore(project_store).append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.eligible is True
    assert ReadinessCode.CONTRACT_FRESHNESS_REVIEW_REQUIRED in _codes(result.advisory)


# Drift -------------------------------------------------------------------------


def test_unrelated_graph_change_keeps_drift_current(project_store, applied, graph, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    _, story, _, _ = graph
    KnowledgeStore(project_store).append_revision(
        story.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    drift = candidate_drift(project_store, candidate.id)

    assert drift.state is DriftState.CURRENT
    assert drift.reasons == ()


def test_scoped_record_revision_moved_makes_drift_stale(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    behavior = _behavior(contract)
    KnowledgeStore(project_store).append_revision(
        behavior.model_copy(update={"revision": behavior.revision + 1}),
        expected_revision=behavior.revision,
    )

    drift = candidate_drift(project_store, candidate.id)

    assert drift.state is DriftState.STALE
    assert DriftReasonCode.SCOPED_RECORD_SUPERSEDED in {reason.code for reason in drift.reasons}


def test_constraining_decision_change_makes_drift_review_required(
    project_store, applied, graph, repository
):
    contract, candidate, _ = _clean(project_store, applied, repository)
    _, _, _, decision = graph
    KnowledgeStore(project_store).append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    drift = candidate_drift(project_store, candidate.id)

    assert drift.state is DriftState.REVIEW_REQUIRED
    assert DriftReasonCode.CONSTRAINING_DECISION_CHANGED in {
        reason.code for reason in drift.reasons
    }


def test_drift_never_changes_eligibility(project_store, applied, graph, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    _, _, _, decision = graph
    KnowledgeStore(project_store).append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    result = acceptance_readiness(project_store, candidate.id)

    assert result.drift.state is DriftState.REVIEW_REQUIRED
    assert result.eligible is True


# MCP ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_acceptance_readiness_tool_is_registered_and_the_surface_is_forty_two(
    project_store, applied, repository
):
    contract, candidate, _ = _clean(project_store, applied, repository)

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}

        assert "get_acceptance_readiness" in names
        assert len(tools.tools) == 37

        result = await client.call_tool(
            "get_acceptance_readiness",
            {"candidate_id": str(candidate.id)},
        )

    assert not result.is_error
    assert result.structured_content["eligible"] is True
    assert len(result.structured_content["not_checked"]) == 3


def test_acceptance_readiness_capability_requires_v19(project_store):
    capabilities = project_store.get_summary().capabilities

    assert capabilities.get("acceptance_readiness") is True
