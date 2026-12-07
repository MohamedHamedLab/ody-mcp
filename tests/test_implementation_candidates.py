"""Immutable implementation candidates bound to one contract revision.

Every test uses a temporary Git repository and a temporary database. A
candidate records one immutable commit and the scope verdict computed when it
was registered; it never mutates the repository, the graph or another row.
"""

import hashlib
import json
import sqlite3

import pytest
from mcp import Client
from test_implementation_contracts import apply_fixture
from test_scope_check import (
    _commit,
    _git,
    _head,
    _set_revision_columns,
    _unrelated_commit,
    _write,
    scope_contract,
)

from ody_mcp.application.implementation_candidates import (
    ImplementationCandidateArgumentError,
    ImplementationCandidateConflictError,
    get_implementation_candidate,
    register_implementation_candidate,
)
from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contract_revocation import revoke_contract_revision
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain.candidates import MAX_CANDIDATE_UNAUTHORIZED_PATHS
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode
from ody_mcp.implementation_store import (
    ImplementationContractError,
    revise_implementation_contract,
)
from ody_mcp.integrations.git import GitObjectNotFoundError
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repository"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "owner@example.com")
    _git(root, "config", "user.name", "Fixture Owner")
    _write(root, "tracked.txt", "original\n")
    _write(root, "src/api/x.py", "X = 1\n")
    _write(root, "docs/readme.md", "docs\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def project_store(tmp_path, repository):
    store = ProjectStore(tmp_path / "engineering.sqlite3")
    store.initialize(repository, "Candidate Project")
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


def _candidate_rows(store):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return connection.execute("SELECT * FROM implementation_candidates ORDER BY id").fetchall()


def _independent_digest(row):
    document = {
        "id": row["id"],
        "contract_id": row["contract_id"],
        "contract_revision": row["contract_revision"],
        "baseline_commit": row["baseline_commit"],
        "candidate_commit": row["candidate_commit"],
        "scope_verdict": row["scope_verdict"],
        "scope_summary": json.loads(row["scope_summary"]),
        "created_at": row["created_at"],
        "created_by": row["created_by"],
    }
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()


def _contract(store, applied, repository, allowed=("src/api/",), prohibited=()):
    return scope_contract(
        store,
        applied,
        repository,
        allowed=allowed,
        prohibited=prohibited,
    )


# Registration semantics -------------------------------------------------------


def test_clean_candidate_records_a_verifiable_digest(project_store, applied, repository):
    baseline = _head(repository)
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate_commit = _commit(repository, "implement the feature")

    candidate = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit, "Implementer"
    )

    assert candidate.contract_id == contract.id
    assert candidate.contract_revision == 1
    assert candidate.baseline_commit == baseline
    assert candidate.candidate_commit == candidate_commit
    assert candidate.scope_verdict == "clean"
    assert candidate.scope_summary.changed_path_count == 1
    assert candidate.scope_summary.authorized_path_count == 1
    assert candidate.scope_summary.unauthorized_path_count == 0

    rows = _candidate_rows(project_store)
    assert len(rows) == 1
    assert rows[0]["digest"] == candidate.digest
    assert rows[0]["digest"] == _independent_digest(rows[0])


def test_out_of_scope_commit_is_recorded_as_violations(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "docs/readme.md", "out of scope\n")
    candidate_commit = _commit(repository, "change docs")

    candidate = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit, "Implementer"
    )

    assert candidate.scope_verdict == "violations"
    assert candidate.scope_summary.unauthorized_path_count == 1
    assert candidate.scope_summary.unauthorized_paths == ("docs/readme.md",)
    assert [
        (item.reason, item.count) for item in candidate.scope_summary.unauthorized_by_reason
    ] == [("not_allowed", 1)]
    assert len(_candidate_rows(project_store)) == 1


# Mutable references -----------------------------------------------------------


def test_branch_name_is_refused_as_mutable(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _git(repository, "branch", "feature-x")

    with pytest.raises(ImplementationCandidateArgumentError) as raised:
        register_implementation_candidate(project_store, contract.id, 1, "feature-x", "Impl")

    message = str(raised.value)
    assert "mutable" in message
    assert "immutable" in message
    assert _candidate_rows(project_store) == []


def test_tag_is_refused_as_mutable(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _git(repository, "tag", "v1")

    with pytest.raises(ImplementationCandidateArgumentError, match="mutable"):
        register_implementation_candidate(project_store, contract.id, 1, "v1", "Impl")


def test_working_tree_tokens_are_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)

    for token in ("worktree", "working-tree", "working_tree", "HEAD", "@", "refs/heads/main"):
        with pytest.raises(ImplementationCandidateArgumentError, match="mutable"):
            register_implementation_candidate(project_store, contract.id, 1, token, "Impl")

    assert _candidate_rows(project_store) == []


def test_short_hash_is_resolved_and_stored_as_the_full_commit(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 3\n")
    candidate_commit = _commit(repository, "short hash target")

    candidate = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit[:8], "Impl"
    )

    assert candidate.candidate_commit == candidate_commit
    assert _candidate_rows(project_store)[0]["candidate_commit"] == candidate_commit


def test_unknown_commit_raises_git_object_not_found(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    missing = "f" * 40

    with pytest.raises(GitObjectNotFoundError):
        register_implementation_candidate(project_store, contract.id, 1, missing, "Impl")

    failure = public_failure(GitObjectNotFoundError("Revision does not resolve to a commit."))
    assert failure is not None
    assert failure.code is ErrorCode.COMMIT_NOT_FOUND


def test_candidate_must_descend_from_the_baseline(project_store, applied, repository):
    baseline = _head(repository)
    contract = _contract(project_store, applied, repository)
    unrelated = _unrelated_commit(repository)

    with pytest.raises(ImplementationCandidateArgumentError) as raised:
        register_implementation_candidate(project_store, contract.id, 1, unrelated, "Impl")

    message = str(raised.value)
    assert baseline in message
    assert unrelated in message


# Contract lifecycle -----------------------------------------------------------


def test_draft_revision_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Stage a wider scope.",
        baseline_commit=_head(repository),
        allowed_paths=("src/api/",),
    )

    with pytest.raises(ImplementationContractError, match="draft"):
        register_implementation_candidate(project_store, contract.id, 2, _head(repository), "Impl")


def test_revoked_revision_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    revoke_contract_revision(project_store, contract.id, 1, "Replaced.", revoked_by="Owner")

    with pytest.raises(ImplementationContractError, match="revoked"):
        register_implementation_candidate(project_store, contract.id, 1, _head(repository), "Impl")


def test_superseded_revision_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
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
        project_store, contract.id, 2, "Owner", expected_digest=preview.digest
    )

    with pytest.raises(ImplementationContractError, match="superseded"):
        register_implementation_candidate(project_store, contract.id, 1, _head(repository), "Impl")


def test_missing_baseline_commit_is_named(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _set_revision_columns(project_store, contract.id, baseline_commit=None)

    with pytest.raises(ImplementationCandidateArgumentError, match="baseline commit"):
        register_implementation_candidate(project_store, contract.id, 1, _head(repository), "Impl")


def test_missing_repository_root_is_named(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _set_revision_columns(project_store, contract.id, repository_root=None)

    with pytest.raises(ImplementationCandidateArgumentError, match="repository root"):
        register_implementation_candidate(project_store, contract.id, 1, _head(repository), "Impl")


def test_blank_created_by_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)

    with pytest.raises(ImplementationCandidateArgumentError):
        register_implementation_candidate(project_store, contract.id, 1, _head(repository), "   ")


# Duplicate identity and immutability -----------------------------------------


def test_duplicate_registration_returns_the_same_candidate(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate_commit = _commit(repository, "once")

    first = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit, "Impl"
    )
    second = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit, "Impl"
    )

    assert second == first
    assert len(_candidate_rows(project_store)) == 1


def test_duplicate_with_a_corrupted_digest_is_a_conflict(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate_commit = _commit(repository, "once")
    first = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit, "Impl"
    )

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE implementation_candidates SET digest = ? WHERE id = ?",
            ("0" * 64, str(first.id)),
        )

    with pytest.raises(ImplementationCandidateConflictError):
        register_implementation_candidate(project_store, contract.id, 1, candidate_commit, "Impl")

    assert len(_candidate_rows(project_store)) == 1


def test_no_public_operation_updates_or_deletes_candidates(project_store, applied, repository):
    import ody_mcp.application.implementation_candidates as module

    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate_commit = _commit(repository, "stored")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit, "Impl"
    )

    before = (dict(_candidate_rows(project_store)[0]),)
    get_implementation_candidate(project_store, candidate.id)
    register_implementation_candidate(project_store, contract.id, 1, candidate_commit, "Impl")
    after = (dict(_candidate_rows(project_store)[0]),)

    assert after == before

    public = {
        name for name in dir(module) if not name.startswith("_") and callable(getattr(module, name))
    }
    assert not {name for name in public if "update" in name or "delete" in name}


def test_registration_touches_only_the_candidate_table(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate_commit = _commit(repository, "stored")

    def snapshot():
        with project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN")
            tables = [
                row[0]
                for row in connection.execute(
                    """
                    SELECT name FROM sqlite_master
                    WHERE type = 'table' AND name <> 'implementation_candidates'
                    ORDER BY name
                    """
                )
            ]
            counts = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables
            }
        return (
            counts,
            _git(repository, "status", "--porcelain"),
            _head(repository),
            project_store.get_summary().graph_revision,
        )

    before = snapshot()
    register_implementation_candidate(project_store, contract.id, 1, candidate_commit, "Impl")
    after = snapshot()

    assert after == before


# Summary bounding -------------------------------------------------------------


def test_summary_is_bounded_to_two_hundred_paths(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    for index in range(205):
        _write(repository, f"out/file-{index:03d}.txt", f"{index}\n")
    candidate_commit = _commit(repository, "205 out-of-scope files")

    candidate = register_implementation_candidate(
        project_store, contract.id, 1, candidate_commit, "Impl"
    )

    summary = candidate.scope_summary
    assert summary.verdict == "violations"
    assert len(summary.unauthorized_paths) == MAX_CANDIDATE_UNAUTHORIZED_PATHS
    assert summary.omitted_unauthorized_path_count == 5
    assert summary.unauthorized_path_count == 205
    assert [(item.reason, item.count) for item in summary.unauthorized_by_reason] == [
        ("not_allowed", 205)
    ]


# Schema -----------------------------------------------------------------------


def test_fresh_database_uses_current_schema_with_the_candidate_table(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    store = ProjectStore(tmp_path / "fresh.sqlite3")
    store.initialize(repository, "Fresh Project")

    with sqlite3.connect(store.database_path) as connection:
        assert CURRENT_SCHEMA_VERSION == 21
        version = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()[0]
        assert version == CURRENT_SCHEMA_VERSION
        columns = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(implementation_candidates)")
        }
        assert set(columns) == {
            "id",
            "contract_id",
            "contract_revision",
            "baseline_commit",
            "candidate_commit",
            "scope_verdict",
            "scope_summary",
            "created_at",
            "created_by",
            "digest",
        }
        foreign_keys = list(
            connection.execute("PRAGMA foreign_key_list(implementation_candidates)")
        )
        assert len(foreign_keys) == 1
        assert foreign_keys[0][2] == "implementation_contracts"
        assert foreign_keys[0][3] == "contract_id"
        assert foreign_keys[0][6] == "RESTRICT"
        table_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'implementation_candidates'"
        ).fetchone()[0]

    assert "UNIQUE (contract_id, contract_revision, candidate_commit)" in table_sql
    assert "scope_verdict IN ('clean','violations','unchecked')" in table_sql
    assert "json_valid(scope_summary)" in table_sql
    assert "length(digest) = 64" in table_sql


def test_migration_from_simulated_fifteen_recreates_the_table_without_moving_the_graph(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    store = ProjectStore(tmp_path / "upgrade.sqlite3")
    store.initialize(repository, "Upgrade Project")
    before_graph = store.get_summary().graph_revision

    with sqlite3.connect(store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DROP TABLE implementation_candidates")
        connection.execute("UPDATE metadata SET value = 15 WHERE key = 'schema_version'")

    assert store.migrate_schema() == 21

    with sqlite3.connect(store.database_path) as connection:
        assert (
            connection.execute(
                "SELECT value FROM metadata WHERE key = 'schema_version'"
            ).fetchone()[0]
            == CURRENT_SCHEMA_VERSION
        )
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert "implementation_candidates" in tables

    assert store.get_summary().graph_revision == before_graph


# MCP registration -------------------------------------------------------------


@pytest.mark.anyio
async def test_candidate_tools_are_registered_and_read_only(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate_commit = _commit(repository, "via tool")
    before = (
        _git(repository, "status", "--porcelain"),
        _head(repository),
        project_store.get_summary().graph_revision,
    )

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        registered = await client.call_tool(
            "register_implementation_candidate",
            {
                "contract_id": str(contract.id),
                "revision": 1,
                "candidate_commit": candidate_commit,
                "created_by": "Tool Owner",
            },
        )
        assert not registered.is_error
        fetched = await client.call_tool(
            "get_implementation_candidate",
            {"candidate_id": registered.structured_content["id"]},
        )

    names = {tool.name for tool in tools.tools}
    assert len(tools.tools) == 42
    assert {"register_implementation_candidate", "get_implementation_candidate"} <= names
    assert not fetched.is_error
    assert fetched.structured_content["candidate_commit"] == candidate_commit
    assert fetched.structured_content["scope_verdict"] == "clean"

    after = (
        _git(repository, "status", "--porcelain"),
        _head(repository),
        project_store.get_summary().graph_revision,
    )
    assert after == before
