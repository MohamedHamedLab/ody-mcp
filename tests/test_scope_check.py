"""Deterministic path-scope checking against an authorised contract.

Every test uses a temporary Git repository and a temporary database. The
checks are read-only: they detect out-of-scope change, they do not prevent it.
"""

import json
import os
import subprocess

import pytest
from mcp import Client
from test_implementation_contracts import apply_fixture

from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contract_revocation import revoke_contract_revision
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.application.scope_check import (
    ScopeCheckReasonCode,
    ScopeVerdict,
    check_scope,
    classify_path,
    path_matches,
)
from ody_mcp.domain.implementation import ImplementationScopeArgumentError
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.implementation_store import (
    ImplementationContractError,
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore


def _git(root, *arguments):
    completed = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _head(repository):
    return _git(repository, "rev-parse", "HEAD")


def _blob(repository, relative_path):
    return _git(repository, "hash-object", "--no-filters", "--", relative_path)


def _write(repository, relative_path, content):
    path = repository / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _commit(repository, message):
    _git(repository, "add", "-A")
    _git(repository, "commit", "-q", "-m", message)
    return _head(repository)


def _unrelated_commit(repository):
    empty_tree = subprocess.run(
        ["git", "-C", str(repository), "mktree"],
        input="",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return subprocess.run(
        ["git", "-C", str(repository), "commit-tree", empty_tree, "-m", "unrelated"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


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
    store.initialize(repository, "Scope Project")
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
    approve_proposal = apply_fixture(project_store, proposal)
    assert approve_proposal is not None
    return proposal


def scope_contract(
    store,
    proposal,
    repository,
    *,
    allowed,
    prohibited=(),
    baseline=None,
    allow_dirty=False,
):
    scope = preview_implementation_scope(
        store,
        proposal.proposal_id,
        proposal.revision,
        baseline_commit=baseline if baseline is not None else _head(repository),
        allowed_paths=allowed,
        prohibited_paths=prohibited,
    )
    return authorize_implementation(store, scope, "Owner", allow_dirty=allow_dirty)


def _set_revision_columns(store, contract_id, **columns):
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


def _table_counts(store):
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "implementation_contracts",
        "implementation_contract_revisions",
    )
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }


# Match rules -----------------------------------------------------------------


def test_trailing_slash_matches_directory_and_descendants_not_shared_prefix():
    assert path_matches("src/api/", "src/api/x.py")
    assert path_matches("src/api/", "src/api/deep/y.py")
    assert not path_matches("src/api/", "src/apis/sibling.py")


def test_glob_pattern_matches_full_relative_path():
    assert path_matches("docs/*.md", "docs/readme.md")
    assert not path_matches("docs/*.md", "docs/readme.txt")
    assert path_matches("src/*.py", "src/api/x.py")


def test_plain_pattern_is_an_exact_match():
    assert path_matches("src/api/x.py", "src/api/x.py")
    assert not path_matches("src/api/x.py", "src/api/x.py.bak")


def test_prohibited_takes_precedence_over_allowed():
    assert (
        classify_path(
            "src/generated/out.py",
            allowed_paths=("src/",),
            prohibited_paths=("src/generated/",),
        )
        == "prohibited"
    )


def test_empty_allowed_paths_allows_nothing():
    assert classify_path("src/api/x.py", allowed_paths=(), prohibited_paths=()) == "not_allowed"


def test_pattern_rules_are_reasserted_for_stored_values():
    with pytest.raises(ImplementationScopeArgumentError):
        path_matches("../escape.py", "src/api/x.py")


# Working-tree checks ---------------------------------------------------------


def test_allowed_path_modified_is_clean(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "src/api/x.py", "X = 2\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.checked is True
    assert result.verdict is ScopeVerdict.CLEAN
    assert [(item.path, item.change_type, item.side) for item in result.authorized_paths] == [
        ("src/api/x.py", "modified", None)
    ]
    assert result.unauthorized_paths == ()
    assert result.candidate == "worktree"


def test_prohibited_path_modified_is_a_violation(project_store, applied, repository):
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        prohibited=("docs/",),
    )
    _write(repository, "docs/readme.md", "changed docs\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.VIOLATIONS
    assert [(item.path, item.reason, item.side) for item in result.unauthorized_paths] == [
        ("docs/readme.md", "prohibited", None)
    ]


def test_path_matching_allowed_and_prohibited_is_prohibited(project_store, applied, repository):
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/",),
        prohibited=("src/generated/",),
    )
    _write(repository, "src/generated/out.py", "OUT = 1\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.VIOLATIONS
    assert [item.reason for item in result.unauthorized_paths] == ["prohibited"]


def test_untracked_file_outside_allowed_paths_is_unauthorised(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "scratch.txt", "scratch\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.VIOLATIONS
    assert [(item.path, item.change_type, item.reason) for item in result.unauthorized_paths] == [
        ("scratch.txt", "added", "not_allowed")
    ]
    assert "scratch.txt" in {item.path for item in result.changed_paths}


def test_untracked_file_inside_allowed_directory_is_authorised(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "src/api/new.py", "NEW = 1\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.CLEAN
    assert [(item.path, item.change_type) for item in result.authorized_paths] == [
        ("src/api/new.py", "added")
    ]


def test_nested_new_directory_reports_its_files(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "src/api/new/deep/file.py", "DEEP = 1\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.CLEAN
    assert [item.path for item in result.authorized_paths] == ["src/api/new/deep/file.py"]
    assert all(item.path != "src/api/new" for item in result.changed_paths)


def test_deleted_allowed_and_prohibited_paths_are_classified(project_store, applied, repository):
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        prohibited=("docs/",),
    )
    (repository / "src/api/x.py").unlink()
    (repository / "docs/readme.md").unlink()

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.VIOLATIONS
    assert [(item.path, item.change_type) for item in result.authorized_paths] == [
        ("src/api/x.py", "deleted")
    ]
    assert [(item.path, item.change_type, item.reason) for item in result.unauthorized_paths] == [
        ("docs/readme.md", "deleted", "prohibited")
    ]


def test_rename_within_allowed_paths_checks_both_sides(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _git(repository, "mv", "src/api/x.py", "src/api/z.py")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.CLEAN
    assert {(item.path, item.change_type, item.side) for item in result.authorized_paths} == {
        ("src/api/x.py", "renamed", "source"),
        ("src/api/z.py", "renamed", "target"),
    }


def test_rename_from_allowed_into_prohibited_names_the_failing_side(
    project_store, applied, repository
):
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        prohibited=("docs/",),
    )
    _git(repository, "mv", "src/api/x.py", "docs/moved.py")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.VIOLATIONS
    assert ("src/api/x.py", "renamed", "source") in {
        (item.path, item.change_type, item.side) for item in result.authorized_paths
    }
    assert [
        (item.path, item.change_type, item.reason, item.side) for item in result.unauthorized_paths
    ] == [("docs/moved.py", "renamed", "prohibited", "target")]


def test_glob_allowed_pattern_is_honoured(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("docs/*.md",))
    _write(repository, "docs/readme.md", "changed\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.verdict is ScopeVerdict.CLEAN
    assert [item.path for item in result.authorized_paths] == ["docs/readme.md"]


def test_include_untracked_false_excludes_untracked_paths(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "src/api/new.py", "NEW = 1\n")

    excluded = check_scope(project_store, contract.id, 1, include_untracked=False)
    included = check_scope(project_store, contract.id, 1, include_untracked=True)

    assert excluded.changed_paths == ()
    assert excluded.verdict is ScopeVerdict.CLEAN
    assert [item.path for item in included.authorized_paths] == ["src/api/new.py"]


# Pre-existing dirty paths ----------------------------------------------------


def test_pre_existing_dirty_path_unchanged_in_kind_is_excluded(project_store, applied, repository):
    _write(repository, "tracked.txt", "pre-existing edit\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    _write(repository, "src/api/x.py", "X = 2\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ("tracked.txt",)
    assert "tracked.txt" in {item.path for item in result.changed_paths}
    assert "tracked.txt" not in {item.path for item in result.unauthorized_paths}
    assert [item.path for item in result.authorized_paths] == ["src/api/x.py"]
    assert result.verdict is ScopeVerdict.CLEAN


def test_pre_existing_dirty_path_that_gains_a_category_is_reported(
    project_store, applied, repository
):
    _write(repository, "pre.txt", "pre-existing untracked\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    _git(repository, "add", "pre.txt")

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ()
    assert [(item.path, item.reason) for item in result.unauthorized_paths] == [
        ("pre.txt", "pre_existing_modified")
    ]


def test_pre_existing_dirty_path_modified_after_authorisation_is_reported(
    project_store, applied, repository
):
    _write(repository, "tracked.txt", "pre-existing edit\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    _write(repository, "tracked.txt", "changed after authorisation\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ()
    assert [(item.path, item.change_type, item.reason) for item in result.unauthorized_paths] == [
        ("tracked.txt", "modified", "pre_existing_modified")
    ]


def test_pre_existing_untracked_content_change_is_reported(project_store, applied, repository):
    _write(repository, "pre.txt", "original untracked\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    _write(repository, "pre.txt", "changed untracked\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ()
    assert [(item.path, item.change_type, item.reason) for item in result.unauthorized_paths] == [
        ("pre.txt", "added", "pre_existing_modified")
    ]


def test_pre_existing_dirty_file_deleted_is_reported(project_store, applied, repository):
    _write(repository, "tracked.txt", "pre-existing edit\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    (repository / "tracked.txt").unlink()

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ()
    assert [(item.path, item.change_type, item.reason) for item in result.unauthorized_paths] == [
        ("tracked.txt", "deleted", "pre_existing_missing")
    ]


def test_pre_existing_untracked_file_deleted_is_reported_without_adapter_entry(
    project_store, applied, repository
):
    _write(repository, "pre.txt", "pre-existing untracked\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    (repository / "pre.txt").unlink()

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ()
    assert ("pre.txt", "deleted") in {
        (item.path, item.change_type) for item in result.changed_paths
    }
    assert [(item.path, item.change_type, item.reason) for item in result.unauthorized_paths] == [
        ("pre.txt", "deleted", "pre_existing_missing")
    ]


def test_pre_existing_dirty_file_staged_instead_of_unstaged_is_reported(
    project_store, applied, repository
):
    _write(repository, "src/api/x.py", "pre-existing edit\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    _git(repository, "add", "src/api/x.py")

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ()
    assert [(item.path, item.reason) for item in result.unauthorized_paths] == [
        ("src/api/x.py", "pre_existing_modified")
    ]
    assert "src/api/x.py" not in {item.path for item in result.authorized_paths}


def test_pre_existing_allowed_path_content_change_is_not_authorised(
    project_store, applied, repository
):
    _write(repository, "src/api/x.py", "pre-existing edit\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    _write(repository, "src/api/x.py", "changed after authorisation\n")

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ()
    assert [(item.path, item.reason) for item in result.unauthorized_paths] == [
        ("src/api/x.py", "pre_existing_modified")
    ]
    assert "src/api/x.py" not in {item.path for item in result.authorized_paths}


def test_identical_bytes_rewritten_stays_excluded(project_store, applied, repository):
    path = _write(repository, "tracked.txt", "pre-existing edit\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    path.write_text("pre-existing edit\n", encoding="utf-8")
    os.utime(path, (1_700_000_000, 1_700_000_000))

    result = check_scope(project_store, contract.id, 1)

    assert result.ignored_pre_existing == ("tracked.txt",)
    assert result.unauthorized_paths == ()
    assert result.verdict is ScopeVerdict.CLEAN


def test_pre_existing_prohibited_path_content_change_keeps_prohibited_reason(
    project_store, applied, repository
):
    _write(repository, "docs/readme.md", "pre-existing docs edit\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        prohibited=("docs/",),
        allow_dirty=True,
    )
    _write(repository, "docs/readme.md", "changed after authorisation\n")

    result = check_scope(project_store, contract.id, 1)

    assert [(item.path, item.reason) for item in result.unauthorized_paths] == [
        ("docs/readme.md", "prohibited")
    ]


def test_authorisation_records_a_blob_id_for_every_dirty_path(project_store, applied, repository):
    _write(repository, "tracked.txt", "pre-existing edit\n")
    _write(repository, "pre.txt", "pre-existing untracked\n")
    (repository / "src/api/deep/y.py").unlink()
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        row = connection.execute(
            """
            SELECT baseline_dirty_paths
            FROM implementation_contract_revisions
            WHERE contract_id = ? AND revision = 1
            """,
            (str(contract.id),),
        ).fetchone()
    entries = {item["path"]: item for item in json.loads(row["baseline_dirty_paths"])}

    assert all("blob_id" in item for item in entries.values())
    assert entries["tracked.txt"]["blob_id"] == _blob(repository, "tracked.txt")
    assert entries["pre.txt"]["blob_id"] == _blob(repository, "pre.txt")
    assert entries["src/api/deep/y.py"]["blob_id"] is None


def test_candidate_commit_subtracts_no_pre_existing_dirt(project_store, applied, repository):
    _write(repository, "src/api/x.py", "pre-existing edit inside allowed paths\n")
    _write(repository, "tracked.txt", "pre-existing edit outside allowed paths\n")
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        allow_dirty=True,
    )
    candidate = _commit(repository, "commit the pre-existing edits")

    result = check_scope(project_store, contract.id, 1, candidate_commit=candidate)

    assert result.ignored_pre_existing == ()
    assert [(item.path, item.change_type) for item in result.authorized_paths] == [
        ("src/api/x.py", "modified")
    ]
    assert [(item.path, item.reason) for item in result.unauthorized_paths] == [
        ("tracked.txt", "not_allowed")
    ]
    assert all(
        item.reason not in ("pre_existing_modified", "pre_existing_missing")
        for item in result.unauthorized_paths
    )


# Candidate commits -----------------------------------------------------------


def test_candidate_commit_compares_baseline_to_candidate_only(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = _commit(repository, "implement the feature")
    _write(repository, "docs/readme.md", "uncommitted work\n")

    result = check_scope(project_store, contract.id, 1, candidate_commit=candidate)

    assert result.checked is True
    assert result.candidate == _git(repository, "rev-parse", candidate)
    assert [(item.path, item.change_type) for item in result.authorized_paths] == [
        ("src/api/x.py", "modified")
    ]
    assert "docs/readme.md" not in {item.path for item in result.changed_paths}
    assert result.verdict is ScopeVerdict.CLEAN


def test_candidate_that_is_not_a_descendant_is_unchecked(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    unrelated = _unrelated_commit(repository)

    result = check_scope(project_store, contract.id, 1, candidate_commit=unrelated)

    assert result.checked is False
    assert result.verdict is ScopeVerdict.UNCHECKED
    assert [reason.code for reason in result.reasons] == [
        ScopeCheckReasonCode.BASELINE_NOT_ANCESTOR
    ]


def test_missing_candidate_commit_is_unchecked(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))

    result = check_scope(project_store, contract.id, 1, candidate_commit="f" * 40)

    assert result.checked is False
    assert result.verdict is ScopeVerdict.UNCHECKED
    assert [reason.code for reason in result.reasons] == [
        ScopeCheckReasonCode.CANDIDATE_COMMIT_MISSING
    ]


def test_missing_baseline_commit_is_unchecked(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _set_revision_columns(project_store, contract.id, baseline_commit="f" * 40)

    result = check_scope(project_store, contract.id, 1)

    assert result.checked is False
    assert result.verdict is ScopeVerdict.UNCHECKED
    assert [reason.code for reason in result.reasons] == [
        ScopeCheckReasonCode.BASELINE_COMMIT_MISSING
    ]


def test_unknown_repository_is_unchecked(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _set_revision_columns(project_store, contract.id, repository_root=None)

    result = check_scope(project_store, contract.id, 1)

    assert result.checked is False
    assert result.verdict is ScopeVerdict.UNCHECKED
    assert [reason.code for reason in result.reasons] == [ScopeCheckReasonCode.REPOSITORY_UNKNOWN]


def test_unknown_baseline_is_unchecked(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _set_revision_columns(project_store, contract.id, baseline_commit=None)

    result = check_scope(project_store, contract.id, 1)

    assert result.checked is False
    assert result.verdict is ScopeVerdict.UNCHECKED
    assert [reason.code for reason in result.reasons] == [ScopeCheckReasonCode.BASELINE_UNKNOWN]


# Unsupported changes ---------------------------------------------------------


def test_submodule_pointer_change_is_unsupported(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    head = _head(repository)
    (repository / "vendor/lib").mkdir(parents=True)
    _git(repository, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")

    result = check_scope(project_store, contract.id, 1, include_untracked=False)

    assert result.verdict is ScopeVerdict.VIOLATIONS
    assert [(item.path, item.change_type) for item in result.unsupported] == [
        ("vendor/lib", "added")
    ]
    assert "vendor/lib" not in {item.path for item in result.authorized_paths}


# Lifecycle refusals ----------------------------------------------------------


def test_revoked_revision_is_refused(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    revoke_contract_revision(
        project_store,
        contract.id,
        1,
        "Replaced by a new plan.",
        revoked_by="Owner",
    )

    with pytest.raises(ImplementationContractError, match="revoked"):
        check_scope(project_store, contract.id, 1)


def test_superseded_revision_is_refused(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    revised = revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Widen the scope.",
        baseline_commit=_head(repository),
        allowed_paths=("src/api/",),
    )
    preview = preview_contract_revision_authorization(project_store, contract.id, 2)
    assert preview.digest == revised.digest
    authorize_contract_revision(
        project_store,
        contract.id,
        2,
        "Owner",
        expected_digest=preview.digest,
    )

    with pytest.raises(ImplementationContractError, match="superseded"):
        check_scope(project_store, contract.id, 1)


# Read-only and tool registration --------------------------------------------


def test_scope_check_never_mutates(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "src/api/x.py", "X = 2\n")

    def snapshot():
        return (
            _git(repository, "status", "--porcelain"),
            _head(repository),
            project_store.get_summary().graph_revision,
            _table_counts(project_store),
        )

    before = snapshot()
    check_scope(project_store, contract.id, 1)
    after = snapshot()

    assert after == before


@pytest.mark.anyio
async def test_scope_check_tool_is_registered_and_read_only(project_store, applied, repository):
    contract = scope_contract(project_store, applied, repository, allowed=("src/api/",))
    _write(repository, "src/api/x.py", "X = 2\n")
    before = (
        _git(repository, "status", "--porcelain"),
        _head(repository),
        project_store.get_summary().graph_revision,
    )

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        result = await client.call_tool(
            "check_implementation_scope",
            {"contract_id": str(contract.id), "revision": 1},
        )

    names = {tool.name for tool in tools.tools}
    assert len(tools.tools) == 27
    assert "check_implementation_scope" in names
    assert not result.is_error
    assert result.structured_content["verdict"] == "clean"
    assert result.structured_content["contract_id"] == str(contract.id)
    after = (
        _git(repository, "status", "--porcelain"),
        _head(repository),
        project_store.get_summary().graph_revision,
    )
    assert after == before
