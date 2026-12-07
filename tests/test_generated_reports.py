"""The three generated documents: checkpoint report, project status, traceability.

Every document is rendered from state that already exists, is deterministic
apart from its ``generated`` timestamp, writes atomically, and states plainly
what it does not prove. None of them claims acceptance or approval.
"""

# ruff: noqa: F811 - the imported fixtures are parameters of the tests below.

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_acceptance_readiness import _clean
from test_implementation_checkpoints import (  # noqa: F401 - fixtures
    _approve,
    _contract,
    _start,
    applied,
    project_store,
    repository,
)
from test_scope_check import _commit, _write
from test_traceability import build_complete_graph

import ody_mcp.cli as cli
from ody_mcp.application.checkpoint_report import (
    CheckpointReportError,
    render_checkpoint_report_for,
)
from ody_mcp.application.implementation_acceptance import (
    preview_implementation_acceptance,
    record_implementation_acceptance,
)
from ody_mcp.application.implementation_candidates import (
    register_implementation_candidate,
)
from ody_mcp.application.implementation_checkpoints import (
    attach_implementation_candidate,
    record_implementation_checkpoint_update,
)
from ody_mcp.application.implementation_reviews import (
    record_implementation_review,
    record_review_finding,
)
from ody_mcp.application.project_status import (
    ProjectStatusError,
    render_project_status,
    render_project_status_for,
)
from ody_mcp.application.traceability import (
    TraceabilityCategory,
    get_traceability_report,
)
from ody_mcp.application.traceability_document import (
    render_traceability_document,
    render_traceability_document_for,
)
from ody_mcp.cli import main
from ody_mcp.domain.evidence import ImplementationEvidence, VerificationEvidence
from ody_mcp.domain.knowledge import Behavior, Requirement
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.knowledge_store import KnowledgeStore

_FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
_LATER = datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC)

_CHECKPOINT_HEADINGS = [
    "## What was built",
    "## What ran",
    "## Results against the plan",
    "## Scope",
    "## What is still open",
    "## Review",
    "## Acceptance",
    "## What this does not prove",
]
_STATUS_HEADINGS = [
    "## Where the work stands",
    "## What is blocking",
    "## What you can do next",
    "## Not yet implemented",
]
_TRACEABILITY_HEADINGS = [
    "## Broken references",
    "## Incomplete knowledge",
    "## How to read this",
]


def _body(document: str) -> str:
    match = re.match(r"\A---\n.*?\n---\n", document, re.DOTALL)
    return document[match.end() :] if match is not None else document


def _body_lines(document: str) -> list[str]:
    return _body(document).splitlines()


def _section(document: str, heading: str) -> str:
    lines = _body(document).splitlines()
    collected: list[str] = []
    inside = False
    for line in lines:
        if line == heading:
            inside = True
            continue
        if inside and line.startswith("## "):
            break
        if inside:
            collected.append(line)
    return "\n".join(collected)


def _headings(document: str) -> list[str]:
    return [line for line in _body(document).splitlines() if line.startswith("## ")]


def _normalise_generated(document: str) -> str:
    return re.sub(r"(?m)^generated: .*$", "generated: <iso>", document)


def _evidence(store, record, commit, *, method, summary, paths=("src/api/x.py",), criteria=()):
    return EvidenceStore(store).record(
        ImplementationEvidence(
            id=uuid4(),
            record_id=record.id,
            record_revision=record.revision,
            source_commit=commit,
            implementation_paths=paths,
            verification=VerificationEvidence(
                method=method,
                outcome="passed",
                summary=summary,
                references=("ci://runs/1",),
                acceptance_criterion_ids=criteria,
            ),
            contract_id=None,
        )
    )


@pytest.fixture
def reported(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    _write(repository, "src/api/x.py", "X = 2\n")
    commit = _commit(repository, "implemented the unit")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, commit, "Implementer"
    )
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
    behavior = next(record for record in contract.scope.records if isinstance(record, Behavior))
    first = _evidence(
        project_store,
        behavior,
        candidate.candidate_commit,
        method="unit tests",
        summary="Observed the correction.",
    )
    second = _evidence(
        project_store,
        behavior,
        candidate.candidate_commit,
        method="integration tests",
        summary="Observed integration.",
    )
    return SimpleNamespace(
        contract=contract,
        checkpoint=checkpoint,
        candidate=candidate,
        behavior=behavior,
        evidence=(first, second),
        commit=candidate.candidate_commit,
    )


@pytest.fixture
def no_candidate(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    return SimpleNamespace(contract=contract, checkpoint=checkpoint)


# Checkpoint report ------------------------------------------------------------


def test_checkpoint_report_has_every_heading_in_order(reported, project_store):
    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    assert _headings(document) == _CHECKPOINT_HEADINGS
    assert "# Checkpoint 1 — Implement corrections — report" in document
    assert "**Generated file.** This records what happened. It is not acceptance." in document


def test_checkpoint_report_front_matter_has_exact_keys_and_values(reported, project_store):
    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    front = _body(document)
    keys = [
        line.split(":", 1)[0]
        for line in document.split("---\n", 1)[1].split("\n---\n", 1)[0].splitlines()
    ]
    assert keys == [
        "kind",
        "checkpoint",
        "contract",
        "contract_revision",
        "candidate",
        "plan_digest",
        "generated",
        "note",
    ]
    assert "kind: checkpoint-report" in document
    assert f"candidate: {reported.commit}" in document
    assert "note: Generated file. Editing it changes nothing. This is not acceptance." in document
    assert front


def test_checkpoint_report_obeys_the_shared_format(reported, project_store):
    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    body = _body_lines(document)
    assert all(len(line) <= 100 for line in document.splitlines())
    assert all(not line.startswith("|") for line in body)
    assert all(
        not (line.strip() and "|" in line.strip() and set(line.strip()) <= set("-|: "))
        for line in body
    )
    assert 30 <= len(body) <= 90
    assert document.endswith("\n") and not document.endswith("\n\n")


def test_checkpoint_report_reports_every_recorded_observation(reported, project_store):
    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)
    ran = _section(document, "## What ran")

    assert "- Recorded outcomes: passed 2, failed 0, blocked 0." in ran
    for evidence in reported.evidence:
        assert evidence.verification.method in ran
        assert evidence.verification.summary in ran
        assert str(evidence.id) in ran
        assert "passed" in ran
    # Every outcome shown is backed by an evidence record: there is no failure.
    assert "failed 0" in ran
    assert "blocked 0" in ran


def test_checkpoint_report_names_an_uncovered_criterion(reported, project_store):
    criterion = reported.behavior.acceptance_criteria[0]

    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    results = _section(document, "## Results against the plan")
    still_open = _section(document, "## What is still open")
    assert criterion.statement.rstrip(".") in results
    assert f"{criterion.statement}: no observation recorded" not in results
    assert "no observation recorded" in results
    assert str(criterion.id) in still_open


def test_checkpoint_report_never_claims_acceptance_or_approval(reported, project_store):
    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    lowered = document.lower()
    assert "approval granted" not in lowered
    assert "## Acceptance" in document
    assert "Not accepted." in _section(document, "## Acceptance")
    assert "does not mean the code is correct" in lowered


def _clean_checkpoint_candidate(project_store, applied, repository):
    contract, candidate, _review = _clean(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
    return checkpoint, candidate


def test_checkpoint_report_acceptance_section_reports_a_recorded_acceptance(
    project_store, applied, repository
):
    checkpoint, candidate = _clean_checkpoint_candidate(project_store, applied, repository)
    preview = preview_implementation_acceptance(project_store, candidate.id)
    acceptance = record_implementation_acceptance(
        project_store,
        candidate.id,
        "Owner",
        "Accepted after reviewing the evidence.",
        (),
        None,
        expected_readiness_digest=preview.readiness_digest,
        expected_candidate_commit=preview.candidate.candidate_commit,
        expected_contract_digest=preview.contract.scope.digest,
    ).acceptance

    document = render_checkpoint_report_for(project_store, checkpoint.id, generated=_FIXED)
    section = _section(document, "## Acceptance")

    assert f"- Accepted by {acceptance.accepted_by} at " in section
    assert "- Acceptance drift: current." in section


def test_checkpoint_report_acceptance_section_without_a_candidate(no_candidate, project_store):
    document = render_checkpoint_report_for(
        project_store, no_candidate.checkpoint.id, generated=_FIXED
    )

    section = _section(document, "## Acceptance")
    assert "No candidate is attached" in section


def test_checkpoint_report_is_deterministic(reported, project_store):
    first = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)
    second = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_LATER)

    assert _normalise_generated(first) == _normalise_generated(second)


def test_checkpoint_report_refuses_a_multiline_title(reported, project_store):
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE implementation_checkpoints SET title = ? WHERE id = ?",
            ("Bad\n## Injected", str(reported.checkpoint.id)),
        )

    with pytest.raises(CheckpointReportError) as raised:
        render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    assert "checkpoint.title" in str(raised.value)


def test_checkpoint_report_refuses_a_multiline_unchecked_reason(reported, project_store):
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT scope_summary FROM implementation_candidates WHERE id = ?",
            (str(reported.candidate.id),),
        ).fetchone()
        summary = json.loads(row["scope_summary"])
        summary["unchecked_reason"] = "bad\n## Injected"
        connection.execute(
            "UPDATE implementation_candidates SET scope_summary = ? WHERE id = ?",
            (json.dumps(summary), str(reported.candidate.id)),
        )

    with pytest.raises(CheckpointReportError) as raised:
        render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    assert "unchecked_reason" in str(raised.value)
    assert "## Injected" not in str(raised.value)


def test_checkpoint_report_without_a_candidate_says_so_everywhere(no_candidate, project_store):
    document = render_checkpoint_report_for(
        project_store, no_candidate.checkpoint.id, generated=_FIXED
    )

    assert "no candidate" in _section(document, "## What ran").lower()
    assert "no candidate" in _section(document, "## Scope").lower()
    assert "no candidate" in _section(document, "## What is still open").lower()
    assert _headings(document) == _CHECKPOINT_HEADINGS


def test_checkpoint_report_review_section_without_a_candidate(no_candidate, project_store):
    document = render_checkpoint_report_for(
        project_store, no_candidate.checkpoint.id, generated=_FIXED
    )

    review = _section(document, "## Review")
    assert review.strip() == "- No candidate is attached, so no review can be reported."


def test_checkpoint_report_review_section_without_a_review(reported, project_store):
    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    review = _section(document, "## Review")
    assert f"- No review is recorded for candidate {reported.commit}." in review


def test_checkpoint_report_review_section_lists_findings(reported, project_store):
    review = record_implementation_review(
        project_store,
        reported.candidate.id,
        "correctness",
        "Reviewer",
        "Reviewed the candidate.",
    )
    record_review_finding(
        project_store,
        review.id,
        "critical",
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

    document = render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)
    section = _section(document, "## Review")

    assert "- critical, blocking, open: The error path is not covered." in section


def test_checkpoint_report_status_and_scope_are_derived_without_writes(reported, project_store):
    before = project_store.get_summary().graph_revision

    render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)

    assert project_store.get_summary().graph_revision == before


# Project status ---------------------------------------------------------------


def test_project_status_has_every_heading_in_order(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)

    document = render_project_status_for(project_store, generated=_FIXED)

    assert _headings(document) == _STATUS_HEADINGS
    assert document.startswith("# ")
    assert "**Generated file.** Editing it changes nothing." in document
    assert "generated: 2026-01-02T03:04:05+00:00" in document
    assert contract.id is not None


def test_project_status_obeys_the_shared_format(project_store, applied, repository):
    _contract(project_store, applied, repository)

    document = render_project_status_for(project_store, generated=_FIXED)

    body = _body_lines(document)
    assert all(len(line) <= 100 for line in document.splitlines())
    assert all(not line.startswith("|") for line in body)
    assert 30 <= len(body) <= 90


def test_clean_project_status_names_the_clean_blocking_line(project_store, applied, repository):
    _contract(project_store, applied, repository)

    document = render_project_status_for(project_store, generated=_FIXED)

    assert _section(document, "## What is blocking").strip() == (
        "- Nothing is blocking recorded work."
    )
    assert document.count("- Nothing is blocking recorded work.") == 1


def test_stale_contract_renders_blockers_and_not_the_clean_line(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    requirement = next(
        record for record in contract.scope.records if isinstance(record, Requirement)
    )
    KnowledgeStore(project_store).append_revision(
        requirement.model_copy(update={"revision": 3}), expected_revision=2
    )

    document = render_project_status_for(project_store, generated=_FIXED)
    blocking = _section(document, "## What is blocking")

    assert "- Nothing is blocking recorded work." not in document
    assert "SCOPED_RECORD_SUPERSEDED" in blocking
    assert "stale" in document.lower()


def test_project_status_names_the_unimplemented_capabilities(project_store, applied, repository):
    _contract(project_store, applied, repository)

    document = render_project_status_for(project_store, generated=_FIXED)
    not_implemented = _section(document, "## Not yet implemented")

    assert "Review findings" not in not_implemented
    assert "Owner acceptance" not in not_implemented
    assert "Drift" not in not_implemented
    assert "records no acceptance or approval" in not_implemented


def test_project_status_renders_an_unattached_candidate_within_the_format(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    commit = _commit(repository, "registered but not attached")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, commit, "Implementer"
    )

    document = render_project_status_for(project_store, generated=_FIXED)

    assert candidate.candidate_commit in document
    assert "Unattached candidate" in document
    assert "not attached" in document
    assert all(len(line) <= 100 for line in document.splitlines())
    assert 30 <= len(_body_lines(document)) <= 90


def test_project_status_is_deterministic(project_store, applied, repository):
    _contract(project_store, applied, repository)

    first = render_project_status_for(project_store, generated=_FIXED)
    second = render_project_status_for(project_store, generated=_LATER)

    assert _normalise_generated(first) == _normalise_generated(second)


def test_project_status_renders_the_handoff_bundle(project_store, applied, repository):
    from ody_mcp.application.engineering_handoff import get_engineering_handoff

    _contract(project_store, applied, repository)
    handoff = get_engineering_handoff(project_store)

    document = render_project_status(handoff, generated=_FIXED)

    assert handoff.project.name in document
    assert str(handoff.project.graph_revision) in document


# Traceability -----------------------------------------------------------------


def test_traceability_has_every_heading_in_order(project_store):
    document = render_traceability_document_for(project_store, generated=_FIXED)

    assert _headings(document) == _TRACEABILITY_HEADINGS
    assert document.startswith("# Traceability")
    assert "generated: 2026-01-02T03:04:05+00:00" in document


def test_traceability_obeys_the_shared_format(project_store):
    document = render_traceability_document_for(project_store, generated=_FIXED)

    body = _body_lines(document)
    assert all(len(line) <= 100 for line in document.splitlines())
    assert all(not line.startswith("|") for line in body)
    assert 30 <= len(body) <= 90


def test_traceability_empty_scope_statement_is_always_present(project_store):
    report = get_traceability_report(project_store)
    document = render_traceability_document_for(project_store, generated=_FIXED)

    assert report.errors == []
    assert report.advisories == []
    assert "an empty result does not prove completeness" in document.lower()
    assert _section(document, "## Broken references").strip() == "- None found."


def test_traceability_separates_structural_errors_from_advisories(project_store):
    graph = build_complete_graph(project_store, observe=False)
    missing_id = uuid4()
    relationship_id = uuid4()
    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            """
            INSERT INTO engineering_relationships (
                id, source_id, target_id, kind, created_at,
                introduced_at_revision, retired_at_revision
            )
            VALUES (?, ?, ?, 'satisfies', ?, 1, NULL)
            """,
            (
                str(relationship_id),
                str(graph["story"].id),
                str(missing_id),
                "2026-01-01T00:00:00+00:00",
            ),
        )

    report = get_traceability_report(project_store)
    document = render_traceability_document_for(project_store, generated=_FIXED)
    broken = _section(document, "## Broken references")
    incomplete = _section(document, "## Incomplete knowledge")

    assert str(relationship_id) in broken
    assert TraceabilityCategory.DANGLING_RELATIONSHIP.value in broken
    assert TraceabilityCategory.DANGLING_RELATIONSHIP.value not in incomplete
    assert TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION.value in incomplete
    assert any(
        finding.category == TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION
        for finding in report.advisories
    )


def test_traceability_groups_advisories_by_category(project_store):
    build_complete_graph(project_store, observe=False)

    document = render_traceability_document_for(project_store, generated=_FIXED)
    incomplete = _section(document, "## Incomplete knowledge")

    assert "### criterion_without_observation" in incomplete
    assert "no advisory" in incomplete


def test_traceability_is_deterministic(project_store):
    build_complete_graph(project_store)

    first = render_traceability_document_for(project_store, generated=_FIXED)
    second = render_traceability_document_for(project_store, generated=_LATER)

    assert _normalise_generated(first) == _normalise_generated(second)


def test_traceability_document_renders_an_existing_report(project_store):
    build_complete_graph(project_store, observe=False)
    report = get_traceability_report(project_store)

    document = render_traceability_document(report, generated=_FIXED)

    assert _headings(document) == _TRACEABILITY_HEADINGS
    assert f"advisories: {len(report.advisories)}" in document


# CLI --------------------------------------------------------------------------


def test_cli_report_writes_the_default_path_under_the_repository(
    reported, project_store, repository, capsys
):
    main(
        [
            "report",
            "--state",
            str(project_store.database_path),
            "--checkpoint",
            str(reported.checkpoint.id),
        ]
    )

    expected_path = (
        repository / ".ody" / "reports" / f"checkpoint-{str(reported.checkpoint.id)[:12]}-report.md"
    ).resolve()
    printed = Path(capsys.readouterr().out.strip())
    assert printed == expected_path
    assert "— report" in expected_path.read_text(encoding="utf-8")


def test_cli_report_render_failure_writes_nothing(reported, project_store, tmp_path, capsys):
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE implementation_checkpoints SET title = ? WHERE id = ?",
            ("Bad\n## Injected", str(reported.checkpoint.id)),
        )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "report.md"

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "report",
                "--state",
                str(project_store.database_path),
                "--checkpoint",
                str(reported.checkpoint.id),
                "--out",
                str(target),
            ]
        )

    assert raised.value.code == 1
    assert not target.exists()
    assert list(out_dir.iterdir()) == []


def test_cli_status_report_writes_the_default_path(project_store, applied, repository, capsys):
    _contract(project_store, applied, repository)

    main(["status-report", "--state", str(project_store.database_path)])

    expected_path = (repository / ".ody" / "status.md").resolve()
    printed = Path(capsys.readouterr().out.strip())
    assert printed == expected_path
    assert expected_path.read_text(encoding="utf-8").startswith("# ")


def test_cli_status_report_render_failure_writes_nothing(
    project_store, applied, repository, tmp_path, monkeypatch
):
    _contract(project_store, applied, repository)

    def _fail(store):
        raise ProjectStatusError("cannot render")

    monkeypatch.setattr(cli, "render_project_status_for", _fail)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "status.md"

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "status-report",
                "--state",
                str(project_store.database_path),
                "--out",
                str(target),
            ]
        )

    assert raised.value.code == 1
    assert not target.exists()
    assert list(out_dir.iterdir()) == []


def test_cli_traceability_report_writes_the_default_path(project_store, capsys):
    main(["traceability-report", "--state", str(project_store.database_path)])

    expected_path = (
        Path(project_store.get_summary().repository_root) / ".ody" / "traceability.md"
    ).resolve()
    printed = Path(capsys.readouterr().out.strip())
    assert printed == expected_path
    assert expected_path.read_text(encoding="utf-8").startswith("# Traceability")


def test_cli_traceability_report_render_failure_writes_nothing(
    project_store, tmp_path, monkeypatch
):
    def _fail(store):
        raise ProjectStatusError("cannot render")

    monkeypatch.setattr(cli, "render_traceability_document_for", _fail)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "traceability.md"

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "traceability-report",
                "--state",
                str(project_store.database_path),
                "--out",
                str(target),
            ]
        )

    assert raised.value.code == 1
    assert not target.exists()
    assert list(out_dir.iterdir()) == []


# Read-only --------------------------------------------------------------------


def test_rendering_all_three_documents_changes_no_state(reported, project_store):
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "implementation_evidence",
        "implementation_contract_revisions",
        "implementation_checkpoints",
        "implementation_checkpoint_events",
        "implementation_candidates",
        "implementation_reviews",
        "implementation_findings",
        "implementation_acceptances",
    )

    def snapshot():
        with project_store.connect(require_schema=True) as connection:
            connection.execute("BEGIN")
            counts = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables
            }
        return {**counts, "graph_revision": project_store.get_summary().graph_revision}

    before = snapshot()

    render_checkpoint_report_for(project_store, reported.checkpoint.id, generated=_FIXED)
    render_project_status_for(project_store, generated=_FIXED)
    render_traceability_document_for(project_store, generated=_FIXED)

    assert snapshot() == before
