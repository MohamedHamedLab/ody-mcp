"""Baseline capture at implementation authorization (schema 15).

Every authorization path records the project repository, the resolved baseline
commit and the working-tree dirty state on the revision row. A dirty tree is
refused unless explicitly allowed; drafting and revising never capture.
"""

import json
import subprocess
from uuid import uuid4

import pytest
from test_implementation_contracts import apply_fixture

from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contract_validation import (
    ContractIssueCode,
    validate_implementation_contract,
)
from ody_mcp.application.implementation_contracts import (
    get_implementation_contract,
    get_implementation_contract_history,
)
from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain.implementation import ImplementationScopeArgumentError
from ody_mcp.domain.knowledge import AcceptanceCriterion, Behavior
from ody_mcp.domain.proposals import CreateRecord, ReviseRecord
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode, PublicFailure
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.integrations.git import GitObjectNotFoundError
from ody_mcp.proposal_store import proposal_digest
from ody_mcp.store import ProjectStore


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
    (root / "tracked.txt").write_text("original\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def project_store(tmp_path, repository):
    store = ProjectStore(tmp_path / "engineering.sqlite3")
    store.initialize(repository, "Git Project")
    return store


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


def _head(repository):
    return _git(repository, "rev-parse", "HEAD")


def _blob(repository, relative_path):
    return _git(repository, "hash-object", "--no-filters", "--", relative_path)


def _repository_state(repository):
    return (_git(repository, "status", "--porcelain"), _head(repository))


def _baseline_row(store, contract_id, revision=1):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return connection.execute(
            """
            SELECT repository_root, baseline_commit, baseline_dirty,
                   baseline_dirty_paths, baseline_captured_at, state
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = ?
            """,
            (str(contract_id), revision),
        ).fetchone()


def _row_counts(store):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        contracts = connection.execute("SELECT COUNT(*) FROM implementation_contracts").fetchone()[
            0
        ]
        revisions = connection.execute(
            "SELECT COUNT(*) FROM implementation_contract_revisions"
        ).fetchone()[0]
    return contracts, revisions


def _proposal_scope(store, pending, baseline_commit, *, allowed=("src/feature.py",)):
    return preview_implementation_scope(
        store,
        pending.proposal_id,
        pending.revision,
        baseline_commit=baseline_commit,
        allowed_paths=allowed,
    )


def _make_dirty(repository):
    (repository / "staged.txt").write_text("staged\n", encoding="utf-8")
    _git(repository, "add", "staged.txt")
    (repository / "tracked.txt").write_text("modified\n", encoding="utf-8")
    (repository / "untracked.txt").write_text("untracked\n", encoding="utf-8")


def _recorded_paths(row):
    return json.loads(row["baseline_dirty_paths"])


def test_proposal_authorization_records_clean_baseline(project_store, pending, repository):
    apply_fixture(project_store, pending)
    head = _head(repository)
    before = _repository_state(repository)

    scope = _proposal_scope(project_store, pending, head)
    contract = authorize_implementation(project_store, scope, "Owner")

    row = _baseline_row(project_store, contract.id)
    assert row["repository_root"] == str(repository.resolve())
    assert row["baseline_commit"] == head
    assert row["baseline_dirty"] == 0
    assert _recorded_paths(row) == []
    assert row["baseline_captured_at"] is not None
    assert _repository_state(repository) == before

    report = get_implementation_contract(project_store, contract.id)
    assert report.baseline is not None
    assert report.baseline.captured is True
    assert report.baseline.dirty is False


def test_proposal_authorization_refuses_dirty_tree_and_writes_nothing(
    project_store, pending, repository
):
    apply_fixture(project_store, pending)
    head = _head(repository)
    _make_dirty(repository)
    before = _repository_state(repository)
    graph_revision = project_store.get_summary().graph_revision
    scope = _proposal_scope(project_store, pending, head)

    with pytest.raises(ImplementationScopeArgumentError) as refused:
        authorize_implementation(project_store, scope, "Owner")

    message = str(refused.value)
    assert "staged.txt" in message
    assert "tracked.txt" in message
    assert "untracked.txt" in message
    assert _row_counts(project_store) == (0, 0)
    assert project_store.get_summary().graph_revision == graph_revision
    assert _repository_state(repository) == before


def test_allow_dirty_records_exactly_the_preexisting_paths(project_store, pending, repository):
    apply_fixture(project_store, pending)
    head = _head(repository)
    _make_dirty(repository)
    before = _repository_state(repository)
    scope = _proposal_scope(project_store, pending, head)

    contract = authorize_implementation(project_store, scope, "Owner", allow_dirty=True)
    assert _repository_state(repository) == before

    row = _baseline_row(project_store, contract.id)
    assert row["repository_root"] == str(repository.resolve())
    assert row["baseline_commit"] == head
    assert row["baseline_dirty"] == 1
    assert _recorded_paths(row) == [
        {
            "category": "staged",
            "path": "staged.txt",
            "blob_id": _blob(repository, "staged.txt"),
        },
        {
            "category": "unstaged",
            "path": "tracked.txt",
            "blob_id": _blob(repository, "tracked.txt"),
        },
        {
            "category": "untracked",
            "path": "untracked.txt",
            "blob_id": _blob(repository, "untracked.txt"),
        },
    ]
    assert row["baseline_captured_at"] is not None

    # Edits made after authorization are not part of the recorded snapshot.
    (repository / "after.txt").write_text("later work\n", encoding="utf-8")
    assert "after.txt" not in json.dumps(_recorded_paths(row))


def test_fabricated_baseline_is_refused_with_commit_not_found(project_store, pending, repository):
    apply_fixture(project_store, pending)
    missing = "f" * 40
    scope = _proposal_scope(project_store, pending, missing)

    with pytest.raises(GitObjectNotFoundError) as refused:
        authorize_implementation(project_store, scope, "Owner")

    failure = public_failure(refused.value)
    assert isinstance(failure, PublicFailure)
    assert failure.code is ErrorCode.COMMIT_NOT_FOUND
    assert _row_counts(project_store) == (0, 0)


def test_validation_reads_the_captured_column_before_the_payload(
    project_store, pending, repository
):
    apply_fixture(project_store, pending)
    head = _head(repository)
    scope = _proposal_scope(project_store, pending, head)
    contract = authorize_implementation(project_store, scope, "Owner")

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            UPDATE implementation_contract_revisions
            SET baseline_commit = 'not-a-commit'
            WHERE contract_id = ? AND revision = 1
            """,
            (str(contract.id),),
        )

    validation = validate_implementation_contract(project_store, contract.id)
    codes = {issue.code for issue in validation.issues}
    assert ContractIssueCode.BASELINE_COMMIT_INVALID in codes


def test_non_git_project_authorizes_and_records_an_unverified_baseline(tmp_path):
    plain_root = tmp_path / "plain"
    plain_root.mkdir()
    store = ProjectStore(tmp_path / "plain.sqlite3")
    store.initialize(plain_root, "Plain Project")

    behavior = Behavior(
        id=uuid4(),
        revision=1,
        title="Plain behavior",
        statement="The plain project implements one behavior.",
        acceptance_criteria=(
            AcceptanceCriterion(id=uuid4(), statement="The behavior is observable."),
        ),
    )
    draft = draft_proposal(
        store,
        title="Plain project work",
        summary="Authorize work outside Git.",
        rationale="The registered project root is not a Git worktree.",
        expected_graph_revision=store.get_summary().graph_revision,
        operations=(CreateRecord(record=behavior),),
    )
    approve_proposal(
        store,
        draft.proposal_id,
        draft.revision,
        approver="Owner",
        expected_digest=proposal_digest(draft),
    )
    scope = preview_implementation_scope(
        store,
        draft.proposal_id,
        draft.revision,
        baseline_commit="a" * 40,
        allowed_paths=("src/feature.py",),
    )
    contract = authorize_implementation(store, scope, "Owner")

    row = _baseline_row(store, contract.id)
    assert row["repository_root"] is None
    assert row["baseline_dirty"] is None
    assert row["baseline_commit"] is None
    assert row["baseline_captured_at"] is not None

    validation = validate_implementation_contract(store, contract.id)
    codes = {issue.code for issue in validation.issues}
    assert ContractIssueCode.BASELINE_COMMIT_MISSING not in codes
    assert ContractIssueCode.BASELINE_COMMIT_INVALID not in codes


def _authorize_contract(project_store, pending, baseline, repository):
    apply_fixture(project_store, pending)
    scope = _proposal_scope(project_store, pending, baseline)
    return authorize_implementation(project_store, scope, "Owner")


def _stage_revision_two(project_store, contract, repository, baseline):
    return revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        baseline_commit=baseline,
        allowed_paths=("src/feature.py",),
    )


def test_contract_authorization_records_clean_baseline(project_store, pending, repository):
    head = _head(repository)
    contract = _authorize_contract(project_store, pending, head, repository)
    revised = _stage_revision_two(project_store, contract, repository, head)
    before = _repository_state(repository)

    preview = preview_contract_revision_authorization(project_store, contract.id, 2)
    assert preview.baseline_capture_supported is True
    assert preview.baseline_inspection is not None
    assert preview.baseline_inspection.dirty is False
    assert preview.recorded_baseline is not None
    assert preview.recorded_baseline.captured is False

    outcome = authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=revised.digest,
    )
    assert outcome.newly_authorized is True

    row = _baseline_row(project_store, contract.id, 2)
    assert row["state"] == "authorized"
    assert row["repository_root"] == str(repository.resolve())
    assert row["baseline_commit"] == head
    assert row["baseline_dirty"] == 0
    assert _recorded_paths(row) == []
    assert row["baseline_captured_at"] is not None
    assert _repository_state(repository) == before

    history = get_implementation_contract_history(project_store, contract.id)
    revision_two = next(item for item in history.revisions if item.revision == 2)
    assert revision_two.baseline is not None
    assert revision_two.baseline.baseline_commit == head
    assert revision_two.baseline.dirty is False


def test_contract_authorization_refuses_dirty_tree_and_keeps_draft(
    project_store, pending, repository
):
    head = _head(repository)
    contract = _authorize_contract(project_store, pending, head, repository)

    _make_dirty(repository)
    revised = _stage_revision_two(project_store, contract, repository, head)
    assert revised.state == "draft"

    before = _repository_state(repository)
    graph_revision = project_store.get_summary().graph_revision
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)

    with pytest.raises(ImplementationScopeArgumentError) as refused:
        authorize_contract_revision(
            project_store,
            contract.id,
            2,
            "Second Owner",
            expected_digest=revised.digest,
        )

    message = str(refused.value)
    assert "staged.txt" in message
    assert "tracked.txt" in message
    assert "untracked.txt" in message

    row = _baseline_row(project_store, contract.id, 2)
    assert row["state"] == "draft"
    assert row["repository_root"] is None
    assert row["baseline_dirty"] is None
    assert row["baseline_captured_at"] is None
    assert project_store.get_summary().graph_revision == graph_revision
    assert _repository_state(repository) == before

    authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Second Owner",
        expected_digest=preview.digest,
        allow_dirty=True,
    )

    row = _baseline_row(project_store, contract.id, 2)
    assert row["state"] == "authorized"
    assert row["baseline_dirty"] == 1
    assert _recorded_paths(row) == [
        {
            "category": "staged",
            "path": "staged.txt",
            "blob_id": _blob(repository, "staged.txt"),
        },
        {
            "category": "unstaged",
            "path": "tracked.txt",
            "blob_id": _blob(repository, "tracked.txt"),
        },
        {
            "category": "untracked",
            "path": "untracked.txt",
            "blob_id": _blob(repository, "untracked.txt"),
        },
    ]

    (repository / "after.txt").write_text("later work\n", encoding="utf-8")
    assert "after.txt" not in json.dumps(_recorded_paths(row))


def test_contract_authorization_refuses_fabricated_baseline(project_store, pending, repository):
    head = _head(repository)
    contract = _authorize_contract(project_store, pending, head, repository)
    revised = _stage_revision_two(project_store, contract, repository, "e" * 40)

    with pytest.raises(GitObjectNotFoundError) as refused:
        authorize_contract_revision(
            project_store,
            contract.id,
            2,
            "Second Owner",
            expected_digest=revised.digest,
        )

    failure = public_failure(refused.value)
    assert failure is not None
    assert failure.code is ErrorCode.COMMIT_NOT_FOUND
    assert _baseline_row(project_store, contract.id, 2)["state"] == "draft"


def test_contract_authorization_on_non_git_project_records_unverified_baseline(tmp_path):
    plain_root = tmp_path / "plain"
    plain_root.mkdir()
    store = ProjectStore(tmp_path / "plain.sqlite3")
    store.initialize(plain_root, "Plain Project")

    behavior = Behavior(
        id=uuid4(),
        revision=1,
        title="Plain behavior",
        statement="The plain project implements one behavior.",
        acceptance_criteria=(
            AcceptanceCriterion(id=uuid4(), statement="The behavior is observable."),
        ),
    )
    draft = draft_proposal(
        store,
        title="Plain project work",
        summary="Authorize work outside Git.",
        rationale="The registered project root is not a Git worktree.",
        expected_graph_revision=store.get_summary().graph_revision,
        operations=(CreateRecord(record=behavior),),
    )
    approve_proposal(
        store,
        draft.proposal_id,
        draft.revision,
        approver="Owner",
        expected_digest=proposal_digest(draft),
    )
    scope = preview_implementation_scope(
        store,
        draft.proposal_id,
        draft.revision,
        baseline_commit="a" * 40,
        allowed_paths=("src/feature.py",),
    )
    contract = authorize_implementation(store, scope, "Owner")
    revised = revise_implementation_contract(
        store,
        contract.id,
        expected_revision=1,
        rationale="Revise outside Git.",
        baseline_commit="a" * 40,
        allowed_paths=("src/feature.py",),
    )
    authorize_contract_revision(
        store,
        contract.id,
        2,
        "Owner",
        expected_digest=revised.digest,
    )

    row = _baseline_row(store, contract.id, 2)
    assert row["repository_root"] is None
    assert row["baseline_commit"] is None
    assert row["baseline_dirty"] is None
    assert row["baseline_captured_at"] is not None
