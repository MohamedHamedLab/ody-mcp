"""Owner acceptance of one exact implementation candidate (Phase 7, commit 2).

Acceptance is recorded only through the interactive owner CLI. The module
recomputes readiness inside the inserting transaction, pins the facts it was
given, binds them to a digest and is append-only. These tests use temporary Git
repositories and temporary databases; the migration test builds a genuine
schema-19 database and compares every pre-existing table after migration.
"""

# ruff: noqa: F401, F811 - the imported fixtures are parameters of the tests below.

import sqlite3
from uuid import UUID, uuid4

import pytest
from test_acceptance_readiness import (  # noqa: F401 - fixtures and helpers
    _behavior,
    _candidate,
    _clean,
    _finding,
    _record_evidence,
    _review,
    _sql,
)
from test_implementation_checkpoints import (  # noqa: F401 - fixtures
    _contract,
    applied,
    project_store,
    repository,
)
from test_scope_check import _head, _write

import ody_mcp.application.implementation_acceptance as acceptance_module
from ody_mcp.application.acceptance import (
    DriftReasonCode,
    DriftState,
    ReadinessCode,
    acceptance_readiness,
)
from ody_mcp.application.acceptance_brief import (
    AcceptanceBriefStaleError,
    read_acceptance_brief_header,
    render_acceptance_brief_for,
    verify_acceptance_brief,
)
from ody_mcp.application.implementation_acceptance import (
    ImplementationAcceptanceArgumentError,
    ImplementationAcceptanceConflictError,
    acceptance_digest,
    acceptance_drift,
    get_implementation_acceptance,
    preview_implementation_acceptance,
    readiness_digest,
    record_implementation_acceptance,
)
from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contract_revocation import revoke_contract_revision
from ody_mcp.application.implementation_reviews import update_review_finding
from ody_mcp.cli import main
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.implementation_store import revise_implementation_contract
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    get_schema_version,
)
from ody_mcp.store import ProjectStore


def _preview(store, candidate, risks=()):
    return preview_implementation_acceptance(store, candidate.id, tuple(risks))


def _record(store, preview, *, risks=(), note=None, checkpoint=None):
    return record_implementation_acceptance(
        store,
        preview.candidate.id,
        "Owner",
        note,
        tuple(risks),
        checkpoint,
        expected_readiness_digest=preview.readiness_digest,
        expected_candidate_commit=preview.candidate.candidate_commit,
        expected_contract_digest=preview.contract.scope.digest,
    )


def _cli_args(store, candidate, *extra):
    return [
        "accept-implementation",
        "--state",
        str(store.database_path),
        "--candidate",
        str(candidate.id),
        *extra,
    ]


def _acceptance_rows(store):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return [
            dict(row)
            for row in connection.execute("SELECT * FROM implementation_acceptances ORDER BY id")
        ]


def _snapshot_without_acceptance(store):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            if row[0] != "implementation_acceptances"
        ]
        snapshot = {}
        for table in tables:
            rows = [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
            snapshot[table] = sorted(rows, key=lambda item: tuple(str(value) for value in item))
        snapshot["graph_revision"] = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]
    return snapshot


# Recording ---------------------------------------------------------------------


def test_record_pins_every_fact_and_binds_to_a_recomputable_digest(
    project_store, applied, repository
):
    contract, candidate, _ = _clean(project_store, applied, repository)
    preview = _preview(project_store, candidate)

    assert preview.eligible is True
    assert preview.readiness_digest == readiness_digest(preview.readiness)

    outcome = _record(project_store, preview)

    assert outcome.newly_recorded is True
    acceptance = outcome.acceptance
    assert acceptance.candidate_id == candidate.id
    assert acceptance.contract_id == contract.id
    assert acceptance.contract_revision == 1
    assert acceptance.accepted_by == "Owner"
    assert acceptance.note == "No note recorded."
    assert acceptance.pinned.candidate_commit == candidate.candidate_commit
    assert acceptance.pinned.baseline_commit == candidate.baseline_commit
    assert acceptance.pinned.contract_revision_digest == contract.scope.digest
    assert [item.id for item in acceptance.pinned.scoped_records] == sorted(
        (record.id for record in contract.scope.records), key=str
    )
    assert acceptance.pinned.blocking_findings == ()
    assert acceptance.readiness_digest == preview.readiness_digest

    fresh = acceptance_readiness(project_store, candidate.id)
    assert fresh.eligible is True
    assert fresh.acceptance_drift is not None
    assert fresh.acceptance_drift.state is DriftState.CURRENT
    assert acceptance.readiness_digest == readiness_digest(fresh)

    recomputed = acceptance_digest(
        acceptance_id=acceptance.id,
        candidate_id=acceptance.candidate_id,
        contract_id=acceptance.contract_id,
        contract_revision=acceptance.contract_revision,
        checkpoint_id=acceptance.checkpoint_id,
        accepted_by=acceptance.accepted_by,
        accepted_at=acceptance.accepted_at.isoformat(),
        note=acceptance.note,
        accepted_risk_finding_ids=acceptance.accepted_risk_finding_ids,
        pinned=acceptance.pinned,
        readiness_digest_value=acceptance.readiness_digest,
    )
    assert recomputed == acceptance.digest
    assert get_implementation_acceptance(project_store, candidate.id) == acceptance


def test_stored_acceptance_digest_is_verified_on_load(project_store, applied, repository):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    acceptance = _record(project_store, _preview(project_store, candidate)).acceptance

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE implementation_acceptances SET note = ? WHERE id = ?",
            ("Tampered.", str(acceptance.id)),
        )

    with pytest.raises(ImplementationAcceptanceConflictError, match="digest"):
        get_implementation_acceptance(project_store, candidate.id)


def test_checkpoint_must_belong_to_the_same_contract_revision(project_store, applied, repository):
    from test_implementation_checkpoints import _start

    contract = _contract(project_store, applied, repository)
    candidate = _candidate(project_store, contract, repository)
    for record in contract.scope.records:
        _record_evidence(project_store, record, contract, candidate.candidate_commit)
    _review(project_store, candidate)
    checkpoint = _start(project_store, contract)
    other = project_store.connect(require_schema=True)

    with other as connection:
        connection.execute("BEGIN IMMEDIATE")
        other_contract = uuid4()
        proposal_id = connection.execute(
            "SELECT proposal_id FROM implementation_contracts WHERE id = ?",
            (str(contract.id),),
        ).fetchone()[0]
        connection.execute(
            """
            INSERT INTO implementation_contracts (id, proposal_id, scope_digest, payload)
            VALUES (?, ?, ?, '{}')
            """,
            (str(other_contract), proposal_id, "a" * 64),
        )
        connection.execute(
            """
            INSERT INTO implementation_checkpoints (
                id, contract_id, contract_revision, title, objective, status,
                plan, approved_by, approved_at, candidate_id, created_at,
                created_by, updated_at
            )
            SELECT ?, ?, 1, 'Other', 'Other.', 'proposed', plan, NULL, NULL, NULL,
                   created_at, created_by, updated_at
            FROM implementation_checkpoints WHERE id = ?
            """,
            (str(uuid4()), str(other_contract), str(checkpoint.id)),
        )
        foreign_checkpoint = connection.execute(
            "SELECT id FROM implementation_checkpoints WHERE contract_id = ?",
            (str(other_contract),),
        ).fetchone()[0]

    preview = _preview(project_store, candidate)
    with pytest.raises(ImplementationAcceptanceArgumentError, match="another contract"):
        _record(project_store, preview, checkpoint=foreign_checkpoint)

    assert _acceptance_rows(project_store) == []


# CLI refusals ------------------------------------------------------------------


def test_cli_requires_an_interactive_terminal(
    project_store, applied, repository, monkeypatch, capsys
):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: False)

    with pytest.raises(SystemExit) as raised:
        main(_cli_args(project_store, candidate))

    assert raised.value.code == 1
    assert "requires an interactive terminal" in capsys.readouterr().err
    assert _acceptance_rows(project_store) == []


@pytest.mark.parametrize("answer", ["", "n", "no thanks"])
def test_cli_cancellation_records_nothing(
    project_store, applied, repository, monkeypatch, capsys, answer
):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)

    main(_cli_args(project_store, candidate))

    assert "cancelled" in capsys.readouterr().out.lower()
    assert _acceptance_rows(project_store) == []


@pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
def test_cli_eof_and_interrupt_record_nothing(
    project_store, applied, repository, monkeypatch, capsys, error
):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def raise_error(prompt=""):
        raise error()

    monkeypatch.setattr("builtins.input", raise_error)

    main(_cli_args(project_store, candidate))

    assert "cancelled" in capsys.readouterr().out.lower()
    assert _acceptance_rows(project_store) == []


def test_ineligible_readiness_refuses_and_names_the_blocking_code(
    project_store, applied, repository, monkeypatch, capsys
):
    _contract_value, candidate, _ = _clean(
        project_store, applied, repository, behavior_evidence="none"
    )
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def _fail(prompt=""):
        raise AssertionError("input must not be called for an ineligible candidate")

    monkeypatch.setattr("builtins.input", _fail)

    with pytest.raises(SystemExit) as raised:
        main(_cli_args(project_store, candidate))

    assert raised.value.code == 1
    error = capsys.readouterr().err
    assert ReadinessCode.EVIDENCE_MISSING.value in error
    assert "Nothing was changed" in error
    assert _acceptance_rows(project_store) == []


def test_readiness_changing_between_preview_and_confirmation_refuses_inside_the_transaction(
    project_store, applied, repository, monkeypatch, capsys
):
    contract, candidate, _ = _clean(project_store, applied, repository)
    behavior = _behavior(contract)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def change_a_scoped_record(prompt=""):
        KnowledgeStore(project_store).append_revision(
            behavior.model_copy(update={"revision": behavior.revision + 1}),
            expected_revision=behavior.revision,
        )
        return "y"

    monkeypatch.setattr("builtins.input", change_a_scoped_record)

    with pytest.raises(SystemExit) as raised:
        main(_cli_args(project_store, candidate))

    assert raised.value.code == 1
    error = capsys.readouterr().err
    assert "changed after the preview" in error
    assert "Nothing was changed" in error
    assert _acceptance_rows(project_store) == []


# Re-acceptance and conflict ----------------------------------------------------


def test_reaccepting_the_same_facts_is_a_noop_with_an_identical_row(
    project_store, applied, repository
):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    first = _record(project_store, _preview(project_store, candidate))
    before = _acceptance_rows(project_store)
    assert first.newly_recorded is True
    assert len(before) == 1
    accepted_at = first.acceptance.accepted_at

    second = _record(project_store, _preview(project_store, candidate))

    assert second.newly_recorded is False
    assert second.acceptance.id == first.acceptance.id
    assert second.acceptance.accepted_at == accepted_at
    assert _acceptance_rows(project_store) == before


def test_changed_pinned_facts_conflict_and_insert_nothing(project_store, applied, repository):
    contract, candidate, review = _clean(project_store, applied, repository)
    first = _record(project_store, _preview(project_store, candidate)).acceptance
    before = _acceptance_rows(project_store)

    finding = _finding(project_store, review, blocking=True)
    update_review_finding(
        project_store,
        finding.id,
        "propose_resolution",
        "Other Reviewer",
        note="Propose the fix.",
    )
    update_review_finding(
        project_store,
        finding.id,
        "resolve",
        "Closer",
        note="Resolved without touching readiness.",
    )

    preview = _preview(project_store, candidate)
    assert preview.eligible is True
    assert preview.pinned != first.pinned

    with pytest.raises(ImplementationAcceptanceConflictError, match="different pinned facts"):
        _record(project_store, preview)

    assert _acceptance_rows(project_store) == before


# Risk waiver -------------------------------------------------------------------


def test_accepting_a_risk_waives_only_that_finding(
    project_store, applied, repository, monkeypatch, capsys
):
    _contract_value, candidate, review = _clean(project_store, applied, repository)
    first = _finding(project_store, review, blocking=True)
    second = _finding(project_store, review, blocking=True)

    preview_one = _preview(project_store, candidate, (first.id,))
    assert preview_one.eligible is False
    assert preview_one.blocking_codes == (ReadinessCode.BLOCKING_FINDINGS_OPEN,)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    with pytest.raises(SystemExit) as raised:
        main(_cli_args(project_store, candidate, "--accept-risk", str(first.id)))
    assert raised.value.code == 1
    assert "BLOCKING_FINDINGS_OPEN" in capsys.readouterr().err
    assert _acceptance_rows(project_store) == []

    preview_both = _preview(project_store, candidate, (first.id, second.id))
    assert preview_both.eligible is True
    outcome = _record(
        project_store,
        preview_both,
        risks=(first.id, second.id),
    )

    assert sorted(outcome.acceptance.accepted_risk_finding_ids, key=str) == sorted(
        (first.id, second.id), key=str
    )
    assert [item.id for item in outcome.acceptance.pinned.blocking_findings] == sorted(
        (first.id, second.id), key=str
    )


# Drift over an acceptance ------------------------------------------------------


def test_drift_is_current_when_nothing_over_an_acceptance_changed(
    project_store, applied, repository
):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    acceptance = _record(project_store, _preview(project_store, candidate)).acceptance

    assert acceptance_drift(project_store, acceptance.id).state is DriftState.CURRENT
    assert acceptance_readiness(project_store, candidate.id).acceptance_drift.state is (
        DriftState.CURRENT
    )


def test_drift_is_stale_when_a_scoped_record_revision_moved(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    acceptance = _record(project_store, _preview(project_store, candidate)).acceptance
    behavior = _behavior(contract)
    KnowledgeStore(project_store).append_revision(
        behavior.model_copy(update={"revision": behavior.revision + 1}),
        expected_revision=behavior.revision,
    )

    drift = acceptance_drift(project_store, acceptance.id)

    assert drift.state is DriftState.STALE
    assert DriftReasonCode.SCOPED_RECORD_SUPERSEDED in {reason.code for reason in drift.reasons}
    assert acceptance_readiness(project_store, candidate.id).acceptance_drift.state is (
        DriftState.STALE
    )


def test_drift_is_stale_when_the_contract_revision_was_revoked(project_store, applied, repository):
    contract, candidate, _ = _clean(project_store, applied, repository)
    acceptance = _record(project_store, _preview(project_store, candidate)).acceptance
    revoke_contract_revision(
        project_store,
        contract.id,
        1,
        "Replaced by a new design.",
        revoked_by="Owner",
    )

    drift = acceptance_drift(project_store, acceptance.id)

    assert drift.state is DriftState.STALE
    assert DriftReasonCode.AUTHORIZATION_REVOKED in {reason.code for reason in drift.reasons}


# Immutability ------------------------------------------------------------------


def test_acceptance_changes_no_other_table_and_not_the_graph_revision(
    project_store, applied, repository
):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    before = _snapshot_without_acceptance(project_store)

    _record(project_store, _preview(project_store, candidate))

    assert _snapshot_without_acceptance(project_store) == before


def test_acceptance_has_no_update_or_delete_path(project_store, applied, repository):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    _record(project_store, _preview(project_store, candidate))
    before = _acceptance_rows(project_store)

    _record(project_store, _preview(project_store, candidate))

    assert _acceptance_rows(project_store) == before
    assert not hasattr(acceptance_module, "update_implementation_acceptance")
    assert not hasattr(acceptance_module, "delete_implementation_acceptance")


# Brief -------------------------------------------------------------------------


def test_acceptance_brief_renders_the_locked_sections_and_header(
    project_store, applied, repository, tmp_path
):
    _contract_value, candidate, review = _clean(project_store, applied, repository)
    _finding(project_store, review, blocking=True)

    document = render_acceptance_brief_for(project_store, candidate.id)

    headings = [line for line in document.splitlines() if line.startswith("## ")]
    assert headings == [
        "## What is being accepted",
        "## How it behaves and how we prove it",
        "## Results",
        "## Findings and accepted risks",
        "## What is not checked",
        "## What acceptance means and does not mean",
    ]
    assert "kind: acceptance-brief" in document
    assert candidate.candidate_commit in document
    assert "BLOCKING_FINDINGS_OPEN" in document
    assert "does not\nmean the code is correct" not in document
    assert "does not mean the code is correct" in document
    assert all(len(line) <= 100 for line in document.splitlines())

    path = tmp_path / "acceptance.md"
    path.write_text(document, encoding="utf-8")
    header = read_acceptance_brief_header(path)
    assert header.candidate == candidate.id
    assert header.readiness_digest == _preview(project_store, candidate).readiness_digest


def test_cli_accept_implementation_with_a_current_brief_reaches_the_prompt(
    project_store, applied, repository, tmp_path, monkeypatch
):
    _contract_value, candidate, _ = _clean(project_store, applied, repository)
    document = render_acceptance_brief_for(project_store, candidate.id)
    path = tmp_path / "acceptance.md"
    path.write_text(document, encoding="utf-8")
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    main(_cli_args(project_store, candidate, "--file", str(path)))

    acceptance = get_implementation_acceptance(project_store, candidate.id)
    assert acceptance is not None


def test_cli_refuses_a_stale_brief_before_prompting(
    project_store, applied, repository, tmp_path, monkeypatch, capsys
):
    contract, candidate, _ = _clean(project_store, applied, repository)
    document = render_acceptance_brief_for(project_store, candidate.id)
    path = tmp_path / "acceptance.md"
    path.write_text(document, encoding="utf-8")
    behavior = _behavior(contract)
    KnowledgeStore(project_store).append_revision(
        behavior.model_copy(update={"revision": behavior.revision + 1}),
        expected_revision=behavior.revision,
    )
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def _fail(prompt=""):
        raise AssertionError("input must not be called for a stale brief")

    monkeypatch.setattr("builtins.input", _fail)

    with pytest.raises(SystemExit) as raised:
        main(_cli_args(project_store, candidate, "--file", str(path)))

    assert raised.value.code == 1
    error = capsys.readouterr().err
    assert "stale" in error.lower()
    assert "Nothing was changed" in error
    assert _acceptance_rows(project_store) == []


def test_verify_acceptance_brief_refuses_a_different_candidate(tmp_path):
    path = tmp_path / "acceptance.md"
    path.write_text(
        "---\n"
        "kind: acceptance-brief\n"
        f"candidate: {uuid4()}\n"
        f"contract: {uuid4()}\n"
        "contract_revision: 1\n"
        f"candidate_commit: {'a' * 40}\n"
        f"readiness_digest: {'b' * 64}\n"
        "generated: 2026-01-02T03:04:05+00:00\n"
        "note: Generated file.\n"
        "---\n\n# anything\n",
        encoding="utf-8",
    )

    with pytest.raises(AcceptanceBriefStaleError, match="not"):
        verify_acceptance_brief(path, uuid4(), "b" * 64)


# Migration ---------------------------------------------------------------------


def _build_v19_database(database, repository_root):
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE project (
                singleton INTEGER PRIMARY KEY,
                id TEXT NOT NULL,
                name TEXT NOT NULL,
                repository_root TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        connection.execute(
            "INSERT INTO project VALUES "
            "(1, ?, 'Migration Project', ?, '2026-01-01T00:00:00+00:00')",
            (str(uuid4()), str(repository_root)),
        )
        connection.execute(
            "INSERT INTO metadata VALUES ('schema_version', 1), ('graph_revision', 0)"
        )
        for version in range(1, 19):
            MIGRATIONS[version](connection)
            connection.execute(
                "UPDATE metadata SET value = ? WHERE key = 'schema_version'",
                (version + 1,),
            )
        connection.execute("UPDATE metadata SET value = 19 WHERE key = 'schema_version'")

    store = ProjectStore(database)
    KnowledgeStore(store).append_revision(
        Requirement(
            id=uuid4(),
            revision=1,
            title="Existing requirement",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement="A representative row must survive the acceptance migration.",
        ),
        expected_revision=0,
    )
    return store


def test_migration_v19_to_v20_preserves_every_table_and_adds_an_empty_one(tmp_path, repository):
    database = tmp_path / "v19.sqlite3"
    store = _build_v19_database(database, repository)
    assert get_schema_version(sqlite3.connect(database)) == 19

    with sqlite3.connect(database) as connection:
        pre_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        compared_tables = pre_tables - {"metadata"}
        before = {
            table: sorted(
                (tuple(row) for row in connection.execute(f"SELECT * FROM {table}")),
                key=lambda item: tuple(str(value) for value in item),
            )
            for table in compared_tables
        }
        before_graph = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]

    assert MIGRATIONS[19].__name__ == "migrate_v19_to_v20"
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22

    with sqlite3.connect(database) as connection:
        after_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        for table in compared_tables:
            after = sorted(
                (tuple(row) for row in connection.execute(f"SELECT * FROM {table}")),
                key=lambda item: tuple(str(value) for value in item),
            )
            assert after == before[table], table
        assert after_tables - pre_tables == {
        "implementation_acceptances",
        "native_delivery_story_revisions",
        "native_delivery_story_approvals",
        "native_delivery_story_graph_records",
        "implementation_authorities",
    }
        assert (
            connection.execute("SELECT COUNT(*) FROM implementation_acceptances").fetchone()[0] == 0
        )
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(implementation_acceptances)")
        }
        assert {
            "id",
            "candidate_id",
            "contract_id",
            "contract_revision",
            "checkpoint_id",
            "accepted_by",
            "accepted_at",
            "note",
            "accepted_risk_finding_ids",
            "pinned",
            "readiness_digest",
            "digest",
        } == columns
        assert (
            connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0]
            == before_graph
        )
        assert get_schema_version(connection) == 22

    after = {
        table: sorted(
            (tuple(row) for row in sqlite3.connect(database).execute(f"SELECT * FROM {table}")),
            key=lambda item: tuple(str(value) for value in item),
        )
        for table in after_tables
    }
    assert store.migrate_schema() == 22
    with sqlite3.connect(database) as connection:
        for table in after_tables:
            again = sorted(
                (tuple(row) for row in connection.execute(f"SELECT * FROM {table}")),
                key=lambda item: tuple(str(value) for value in item),
            )
            assert again == after[table], table
