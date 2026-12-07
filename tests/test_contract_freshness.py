import subprocess
from uuid import uuid4

import pytest
from test_implementation_contracts import apply_fixture

from ody_mcp.application.implementation_contract_freshness import (
    FreshnessReasonCode,
    FreshnessSeverity,
    FreshnessState,
)
from ody_mcp.application.implementation_contract_validation import (
    ContractIssueCode,
    validate_implementation_contract,
)
from ody_mcp.application.implementation_contracts import get_implementation_contract
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.cli import main
from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Requirement,
    RequirementKind,
)
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.domain.relationships import RelationshipKind
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.relationship_store import RelationshipStore

ALLOWED_PATH = "src/corrections.py"
NOT_CHECKED_CODES = {
    FreshnessReasonCode.VERIFICATION_COVERAGE_UNCHECKED,
}
SEVERITY_RANK = {
    FreshnessSeverity.STALE: 0,
    FreshnessSeverity.REVIEW_REQUIRED: 1,
    FreshnessSeverity.NOT_CHECKED: 2,
}


def _git(root, *arguments):
    completed = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repository"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "owner@example.com")
    _git(root, "config", "user.name", "Fixture Owner")
    (root / "src").mkdir()
    (root / "src" / "corrections.py").write_text("CORRECTIONS = 1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def project_store(tmp_path, repository):
    from ody_mcp.store import ProjectStore

    store = ProjectStore(tmp_path / "engineering.sqlite3")
    store.initialize(repository, "Freshness Project")
    return store


def _head(store):
    return _git(store.get_summary().repository_root, "rev-parse", "HEAD")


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


def make_contract(project_store, pending, *, record_ids=()):
    apply_fixture(project_store, pending)
    scope = preview_implementation_scope(
        project_store,
        pending.proposal_id,
        pending.revision,
        record_ids,
        baseline_commit=_head(project_store),
        allowed_paths=(ALLOWED_PATH,),
    )
    return authorize_implementation(project_store, scope, "Fixture authorizer")


def scoped_record(contract, record_id):
    return next(record for record in contract.scope.records if record.id == record_id)


def codes(freshness):
    return {reason.code for reason in freshness.reasons}


def reason(freshness, code):
    return next(reason for reason in freshness.reasons if reason.code is code)


def incident_relationship(project_store, record_id, kind):
    relationships = RelationshipStore(project_store)
    return next(
        relationship
        for relationship in relationships.list_relationships(record_id)
        if relationship.kind is kind
    )


def sort_key(reason):
    return (
        SEVERITY_RANK[reason.severity],
        reason.code.value,
        str(reason.subject_id or ""),
        reason.message,
    )


def test_fresh_contract_reports_only_not_checked_reasons(project_store, pending, graph):
    contract = make_contract(project_store, pending)

    report = get_implementation_contract(project_store, contract.id)

    assert report.freshness.state is FreshnessState.FRESH
    assert codes(report.freshness) == NOT_CHECKED_CODES
    assert all(
        reason.severity is FreshnessSeverity.NOT_CHECKED for reason in report.freshness.reasons
    )
    assert report.state == "authorized"
    assert report.superseded_record_ids == []


def test_scoped_record_revised_after_authorization_is_stale(project_store, pending, graph):
    contract = make_contract(project_store, pending)
    requirement = graph[0]
    pinned = scoped_record(contract, requirement.id)
    KnowledgeStore(project_store).append_revision(
        pinned.model_copy(update={"revision": 3}),
        expected_revision=2,
    )

    report = get_implementation_contract(project_store, contract.id)

    superseded = reason(report.freshness, FreshnessReasonCode.SCOPED_RECORD_SUPERSEDED)
    assert report.freshness.state is FreshnessState.STALE
    assert report.state == "stale"
    assert superseded.severity is FreshnessSeverity.STALE
    assert superseded.subject_id == requirement.id
    assert str(requirement.id) in superseded.message
    assert requirement.id in report.superseded_record_ids


def test_unrelated_record_change_does_not_affect_freshness(project_store, pending, graph):
    contract = make_contract(project_store, pending)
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

    report = get_implementation_contract(project_store, contract.id)

    assert report.freshness.state is FreshnessState.FRESH
    assert codes(report.freshness) == NOT_CHECKED_CODES


def test_constraining_decision_change_requires_review(project_store, pending, graph):
    contract = make_contract(project_store, pending)
    decision = graph[3]
    KnowledgeStore(project_store).append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    report = get_implementation_contract(project_store, contract.id)

    changed = reason(report.freshness, FreshnessReasonCode.CONSTRAINING_DECISION_CHANGED)
    assert report.freshness.state is FreshnessState.REVIEW_REQUIRED
    assert report.state == "authorized"
    assert changed.severity is FreshnessSeverity.REVIEW_REQUIRED
    assert changed.subject_id == decision.id


def test_decision_constraining_unscoped_record_is_ignored(project_store, pending, graph):
    behavior = graph[2]
    contract = make_contract(project_store, pending, record_ids=(behavior.id,))
    decision = graph[3]
    KnowledgeStore(project_store).append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    report = get_implementation_contract(project_store, contract.id)

    assert report.freshness.state is FreshnessState.FRESH
    assert codes(report.freshness) == NOT_CHECKED_CODES


def test_incident_relationship_retired_after_authorization_requires_review(
    project_store, pending, graph
):
    contract = make_contract(project_store, pending)
    behavior = graph[2]
    relationship = incident_relationship(project_store, behavior.id, RelationshipKind.BELONGS_TO)
    RelationshipStore(project_store).retire_relationship(relationship.id)

    report = get_implementation_contract(project_store, contract.id)

    retired = reason(report.freshness, FreshnessReasonCode.INCIDENT_RELATIONSHIP_RETIRED)
    assert report.freshness.state is FreshnessState.REVIEW_REQUIRED
    assert retired.severity is FreshnessSeverity.REVIEW_REQUIRED
    assert retired.subject_id == relationship.id


def test_behavior_criterion_change_alongside_revision_is_stale(project_store, pending, graph):
    contract = make_contract(project_store, pending)
    behavior = graph[2]
    pinned = scoped_record(contract, behavior.id)
    KnowledgeStore(project_store).append_revision(
        pinned.model_copy(
            update={
                "revision": 3,
                "acceptance_criteria": (
                    AcceptanceCriterion(id=uuid4(), statement="A different criterion."),
                ),
            }
        ),
        expected_revision=2,
    )

    report = get_implementation_contract(project_store, contract.id)

    assert report.freshness.state is FreshnessState.STALE
    assert report.freshness.reasons
    assert FreshnessReasonCode.SCOPED_RECORD_SUPERSEDED in codes(report.freshness)
    assert FreshnessReasonCode.SCOPE_ACCEPTANCE_CRITERIA_CHANGED in codes(report.freshness)
    changed = reason(report.freshness, FreshnessReasonCode.SCOPE_ACCEPTANCE_CRITERIA_CHANGED)
    assert changed.severity is FreshnessSeverity.REVIEW_REQUIRED
    assert changed.subject_id == behavior.id


def test_legacy_scoped_revision_without_graph_attribution_requires_review(
    project_store, pending, graph
):
    contract = make_contract(project_store, pending)
    requirement = graph[0]
    pinned = scoped_record(contract, requirement.id)
    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE engineering_record_revisions
            SET graph_revision = NULL
            WHERE record_id = ? AND revision = ?
            """,
            (str(requirement.id), pinned.revision),
        )

    report = get_implementation_contract(project_store, contract.id)

    legacy = reason(report.freshness, FreshnessReasonCode.LEGACY_GRAPH_ATTRIBUTION)
    assert report.freshness.state is FreshnessState.REVIEW_REQUIRED
    assert legacy.severity is FreshnessSeverity.REVIEW_REQUIRED
    assert legacy.subject_id == requirement.id
    assert "attribution" in legacy.message


def test_not_checked_reasons_are_always_present_and_never_change_state(
    project_store, pending, graph
):
    contract = make_contract(project_store, pending)

    fresh = get_implementation_contract(project_store, contract.id)
    assert {item.code for item in fresh.freshness.reasons} == NOT_CHECKED_CODES
    assert fresh.freshness.state is FreshnessState.FRESH

    requirement = graph[0]
    pinned = scoped_record(contract, requirement.id)
    KnowledgeStore(project_store).append_revision(
        pinned.model_copy(update={"revision": 3}),
        expected_revision=2,
    )

    stale = get_implementation_contract(project_store, contract.id)
    not_checked = {
        item.code
        for item in stale.freshness.reasons
        if item.severity is FreshnessSeverity.NOT_CHECKED
    }
    assert not_checked == NOT_CHECKED_CODES
    assert stale.freshness.state is FreshnessState.STALE


def test_freshness_evaluation_is_read_only(project_store, pending, graph):
    contract = make_contract(project_store, pending)
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "implementation_evidence",
        "change_proposals",
        "implementation_contracts",
        "implementation_contract_revisions",
    )

    def snapshot():
        with project_store.connect() as connection:
            counts = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables
            }
        return project_store.get_summary().graph_revision, counts

    before = snapshot()
    get_implementation_contract(project_store, contract.id)
    after = snapshot()

    assert after == before


def test_freshness_reasons_are_deterministically_ordered(project_store, pending, graph):
    contract = make_contract(project_store, pending)
    knowledge = KnowledgeStore(project_store)
    requirement = graph[0]
    decision = graph[3]
    pinned = scoped_record(contract, requirement.id)
    knowledge.append_revision(
        pinned.model_copy(update={"revision": 3}),
        expected_revision=2,
    )
    knowledge.append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )
    behavior = graph[2]
    relationship = incident_relationship(project_store, behavior.id, RelationshipKind.BELONGS_TO)
    RelationshipStore(project_store).retire_relationship(relationship.id)

    first = get_implementation_contract(project_store, contract.id)
    second = get_implementation_contract(project_store, contract.id)

    assert first.freshness.model_dump_json() == second.freshness.model_dump_json()
    assert list(first.freshness.reasons) == sorted(first.freshness.reasons, key=sort_key)
    assert first.freshness.state is FreshnessState.STALE
    assert first.freshness.reasons[0].severity is FreshnessSeverity.STALE
    assert first.freshness.reasons[0].code is FreshnessReasonCode.SCOPED_RECORD_SUPERSEDED
    assert [item.severity for item in first.freshness.reasons[-1:]] == [
        FreshnessSeverity.NOT_CHECKED
    ]


def test_get_and_validate_report_identical_freshness(project_store, pending, graph):
    contract = make_contract(project_store, pending)
    knowledge = KnowledgeStore(project_store)
    requirement = graph[0]
    decision = graph[3]
    pinned = scoped_record(contract, requirement.id)
    knowledge.append_revision(
        pinned.model_copy(update={"revision": 3}),
        expected_revision=2,
    )
    knowledge.append_revision(
        decision.model_copy(update={"revision": 2}),
        expected_revision=1,
    )

    report = get_implementation_contract(project_store, contract.id)
    validation = validate_implementation_contract(project_store, contract.id)

    assert validation.freshness is not None
    assert validation.freshness == report.freshness
    assert validation.freshness.model_dump_json() == report.freshness.model_dump_json()
    assert report.freshness.state is FreshnessState.STALE

    issue_codes = {issue.code for issue in validation.issues}
    assert ContractIssueCode.SCOPED_RECORD_SUPERSEDED in issue_codes
    assert ContractIssueCode.CONSTRAINING_DECISION_CHANGED in issue_codes


def test_contract_mode_rejects_proposal_only_flags(project_store, capsys):
    base = [
        "authorize-implementation",
        "--state",
        str(project_store.database_path),
        "--contract",
        str(uuid4()),
        "--revision",
        "1",
    ]

    for flag, value in (("--work-type", "refactor"), ("--allow", "src/x.py")):
        with pytest.raises(SystemExit) as exit_info:
            main([*base, flag, value])

        assert exit_info.value.code == 1
        stderr = capsys.readouterr().err
        assert "[INVALID_ARGUMENT]" in stderr
        assert flag in stderr
        assert "not --contract" in stderr


def _set_baseline_columns(store, contract_id, **columns):
    assignments = ", ".join(f"{name} = ?" for name in columns)
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            f"""
            UPDATE implementation_contract_revisions
            SET {assignments}
            WHERE contract_id = ? AND revision = 1
            """,
            (*columns.values(), str(contract_id)),
        )


def test_unresolvable_repository_requires_review(project_store, pending, tmp_path):
    contract = make_contract(project_store, pending)
    gone = tmp_path / "gone"
    _set_baseline_columns(project_store, contract.id, repository_root=str(gone))

    report = get_implementation_contract(project_store, contract.id)

    baseline = reason(report.freshness, FreshnessReasonCode.REPOSITORY_BASELINE_UNCHECKED)
    assert report.freshness.state is FreshnessState.REVIEW_REQUIRED
    assert baseline.severity is FreshnessSeverity.REVIEW_REQUIRED
    assert "no longer resolves" in baseline.message
    assert FreshnessReasonCode.BASELINE_COMMIT_EXISTENCE_UNCHECKED not in codes(report.freshness)


def test_missing_baseline_commit_requires_review(project_store, pending):
    contract = make_contract(project_store, pending)
    _set_baseline_columns(project_store, contract.id, baseline_commit="f" * 40)

    report = get_implementation_contract(project_store, contract.id)

    missing = reason(report.freshness, FreshnessReasonCode.BASELINE_COMMIT_EXISTENCE_UNCHECKED)
    assert report.freshness.state is FreshnessState.REVIEW_REQUIRED
    assert missing.severity is FreshnessSeverity.REVIEW_REQUIRED
    assert "no longer exists" in missing.message
    assert FreshnessReasonCode.REPOSITORY_BASELINE_UNCHECKED not in codes(report.freshness)


def test_null_baseline_dirty_is_unknown_never_clean(project_store, pending):
    contract = make_contract(project_store, pending)
    _set_baseline_columns(project_store, contract.id, baseline_dirty=None)

    report = get_implementation_contract(project_store, contract.id)

    assert report.freshness.state is FreshnessState.REVIEW_REQUIRED
    assert FreshnessReasonCode.REPOSITORY_BASELINE_UNCHECKED in codes(report.freshness)
