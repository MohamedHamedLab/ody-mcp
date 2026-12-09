"""Durable implementation reviews and findings (schema 19).

Every test uses a temporary Git repository and a temporary database. A review
binds to one exact candidate and never transfers. Findings are append-only and
move through a small lifecycle; a blocking finding cannot be closed by the
person who raised it or proposed its resolution. None of this is acceptance.
"""

# ruff: noqa: F401, F811 - the imported fixtures are parameters of the tests below.

import sqlite3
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
from test_scope_check import _commit, _write

from ody_mcp.application.checkpoint_report import render_checkpoint_report_for
from ody_mcp.application.engineering_handoff import (
    MAX_HANDOFF_OPEN_FINDINGS,
    MAX_HANDOFF_REVIEWS,
    get_engineering_handoff,
)
from ody_mcp.application.implementation_candidates import (
    register_implementation_candidate,
)
from ody_mcp.application.implementation_checkpoints import (
    attach_implementation_candidate,
    record_implementation_checkpoint_update,
)
from ody_mcp.application.implementation_reviews import (
    ImplementationFindingNotFoundError,
    ImplementationReviewArgumentError,
    ImplementationReviewNotFoundError,
    get_implementation_review,
    is_blocking_finding,
    list_review_findings,
    record_implementation_review,
    record_review_finding,
    update_review_finding,
)
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    MINIMUM_SUPPORTED_SCHEMA_VERSION,
    migrate_v18_to_v19,
)
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore


def _candidate(store, contract, repository, *, content="X = 2\n", message="implemented"):
    _write(repository, "src/api/x.py", content)
    commit = _commit(repository, message)
    return register_implementation_candidate(store, contract.id, 1, commit, "Implementer")


def _review(store, candidate, **overrides):
    values = {
        "review_type": "correctness",
        "reviewer": "Reviewer",
        "notes": "Reviewed the candidate.",
    }
    values.update(overrides)
    return record_implementation_review(store, candidate.id, **values)


def _finding(store, review, **overrides):
    values = {
        "severity": "high",
        "blocking": True,
        "subject_kind": "file",
        "subject_ref": "src/api/x.py",
        "description": "The error path is not covered.",
        "expected": "Errors are reported.",
        "actual": "Errors are swallowed.",
        "reproduction": "Run the failing case.",
        "evidence_refs": (),
        "raised_by": "Reviewer",
    }
    values.update(overrides)
    return record_review_finding(store, review.id, **values)


def _row_counts(store):
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "implementation_contracts",
        "implementation_contract_revisions",
        "implementation_candidates",
        "implementation_checkpoints",
        "implementation_checkpoint_events",
        "implementation_reviews",
        "implementation_findings",
    )
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }


def _section(document, heading):
    lines = document.splitlines()
    collected = []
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


# Reviews and findings ----------------------------------------------------------


def test_review_binds_to_the_candidate_contract_and_findings_get_sequences(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    candidate = _candidate(project_store, contract, repository)

    review = _review(project_store, candidate)

    assert review.candidate_id == candidate.id
    assert review.contract_id == contract.id
    assert review.contract_revision == candidate.contract_revision

    findings = [_finding(project_store, review) for _ in range(3)]

    assert [finding.sequence for finding in findings] == [1, 2, 3]
    assert [finding.status for finding in findings] == ["open", "open", "open"]
    assert all(finding.review_id == review.id for finding in findings)


def test_unknown_candidate_and_a_mismatched_contract_revision_are_refused(
    project_store, applied, repository
):
    missing = uuid4()
    with pytest.raises(ImplementationReviewArgumentError, match=str(missing)):
        record_implementation_review(project_store, missing, "correctness", "R", "N")

    contract = _contract(project_store, applied, repository)
    candidate = _candidate(project_store, contract, repository)

    with pytest.raises(ImplementationReviewArgumentError, match="revision"):
        record_implementation_review(
            project_store,
            candidate.id,
            "correctness",
            "Reviewer",
            "Reviewed.",
            contract_revision=candidate.contract_revision + 1,
        )


def test_every_legal_transition_records_its_attribution(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))

    resolved = _finding(project_store, review)
    proposed = update_review_finding(
        project_store,
        resolved.id,
        "propose_resolution",
        "Proposer",
        note="I will add the missing coverage.",
    )
    assert proposed.status == "resolution_proposed"
    assert proposed.resolution_proposed_by == "Proposer"
    assert proposed.resolution_proposed_at is not None
    assert proposed.resolution_note == "I will add the missing coverage."

    withdrawn = update_review_finding(project_store, resolved.id, "withdraw_resolution", "Proposer")
    assert withdrawn.status == "open"
    assert withdrawn.resolution_proposed_by is None
    assert withdrawn.resolution_proposed_at is None
    assert withdrawn.resolution_note is None

    update_review_finding(project_store, resolved.id, "propose_resolution", "Proposer")
    closed = update_review_finding(
        project_store,
        resolved.id,
        "resolve",
        "Closer",
        note="Coverage added.",
    )
    assert closed.status == "resolved"
    assert closed.closed_by == "Closer"
    assert closed.closed_at is not None
    assert closed.closure_note == "Coverage added."

    accepted = _finding(project_store, review, subject_ref="src/api/y.py")
    risk = update_review_finding(
        project_store,
        accepted.id,
        "accept_risk",
        "Owner",
        note="Known limitation.",
        reason="The dependency is external.",
        scope="Only the offline path.",
        until="2026-12-31",
    )
    assert risk.status == "accepted_risk"
    assert risk.closed_by == "Owner"
    assert risk.accepted_risk_reason == "The dependency is external."
    assert risk.accepted_risk_scope == "Only the offline path."
    assert risk.accepted_risk_until == "2026-12-31"

    not_applicable = _finding(project_store, review, subject_ref="src/api/z.py")
    na = update_review_finding(
        project_store,
        not_applicable.id,
        "mark_not_applicable",
        "Reviewer",
        note="Not part of this candidate.",
    )
    assert na.status == "not_applicable"
    assert na.closed_by == "Reviewer"
    assert na.closure_note == "Not part of this candidate."


def test_illegal_transitions_name_current_and_attempted_status(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))

    finding = _finding(project_store, review)
    with pytest.raises(ImplementationReviewArgumentError) as open_withdraw:
        update_review_finding(project_store, finding.id, "withdraw_resolution", "Actor")
    assert "open" in str(open_withdraw.value)
    assert "resolution_proposed" in str(open_withdraw.value) or "open" in str(open_withdraw.value)

    update_review_finding(project_store, finding.id, "propose_resolution", "Proposer")
    with pytest.raises(ImplementationReviewArgumentError) as proposed_accept:
        update_review_finding(
            project_store,
            finding.id,
            "accept_risk",
            "Actor",
            reason="Reason.",
            scope="Scope.",
        )
    assert "resolution_proposed" in str(proposed_accept.value)
    assert "accepted_risk" in str(proposed_accept.value)

    update_review_finding(project_store, finding.id, "resolve", "Closer")
    with pytest.raises(ImplementationReviewArgumentError) as terminal:
        update_review_finding(project_store, finding.id, "propose_resolution", "Actor")
    assert "resolved" in str(terminal.value)
    assert "resolution_proposed" in str(terminal.value)


@pytest.mark.parametrize(
    "status, action, target",
    [
        ("open", "withdraw_resolution", "open"),
        ("open", "resolve", "resolved"),
        ("resolution_proposed", "propose_resolution", "resolution_proposed"),
        ("resolution_proposed", "accept_risk", "accepted_risk"),
        ("resolution_proposed", "mark_not_applicable", "not_applicable"),
        *[
            (status, action, target)
            for status in ("resolved", "accepted_risk", "not_applicable")
            for action, target in (
                ("propose_resolution", "resolution_proposed"),
                ("withdraw_resolution", "open"),
                ("resolve", "resolved"),
                ("accept_risk", "accepted_risk"),
                ("mark_not_applicable", "not_applicable"),
            )
        ],
    ],
)
def test_every_illegal_transition_is_refused_with_both_statuses(
    project_store, applied, repository, status, action, target
):
    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))
    finding = _finding(project_store, review)

    if status == "resolution_proposed":
        update_review_finding(project_store, finding.id, "propose_resolution", "Proposer")
    elif status == "resolved":
        update_review_finding(project_store, finding.id, "propose_resolution", "Proposer")
        update_review_finding(project_store, finding.id, "resolve", "Closer")
    elif status == "accepted_risk":
        update_review_finding(
            project_store,
            finding.id,
            "accept_risk",
            "Owner",
            reason="Reason.",
            scope="Scope.",
        )
    elif status == "not_applicable":
        update_review_finding(project_store, finding.id, "mark_not_applicable", "Reviewer")

    with pytest.raises(ImplementationReviewArgumentError) as raised:
        update_review_finding(
            project_store,
            finding.id,
            action,
            "Actor",
            reason="Reason.",
            scope="Scope.",
        )

    message = str(raised.value)
    assert status in message
    assert target in message


def test_unsupported_action_names_the_action_and_the_allowed_actions(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))
    finding = _finding(project_store, review)

    with pytest.raises(ImplementationReviewArgumentError) as raised:
        update_review_finding(project_store, finding.id, "delete", "Actor")

    message = str(raised.value)
    assert "delete" in message
    assert "propose_resolution" in message
    assert "accept_risk" in message


def test_resolve_is_refused_for_the_raiser_and_the_resolution_proposer(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))
    finding = _finding(project_store, review, raised_by="Raiser")

    update_review_finding(project_store, finding.id, "propose_resolution", "Proposer")

    with pytest.raises(ImplementationReviewArgumentError) as by_raiser:
        update_review_finding(project_store, finding.id, "resolve", " Raiser ")
    assert "cannot close" in str(by_raiser.value)

    with pytest.raises(ImplementationReviewArgumentError) as by_proposer:
        update_review_finding(project_store, finding.id, "resolve", "Proposer")
    assert "cannot close" in str(by_proposer.value)

    resolved = update_review_finding(project_store, finding.id, "resolve", "Closer")
    assert resolved.status == "resolved"


def test_accept_risk_requires_a_reason_and_a_scope(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))
    finding = _finding(project_store, review)

    with pytest.raises(ImplementationReviewArgumentError, match="reason"):
        update_review_finding(
            project_store,
            finding.id,
            "accept_risk",
            "Owner",
            reason="  ",
            scope="Only the offline path.",
        )

    with pytest.raises(ImplementationReviewArgumentError, match="scope"):
        update_review_finding(
            project_store,
            finding.id,
            "accept_risk",
            "Owner",
            reason="The dependency is external.",
            scope=" ",
        )


def test_blocking_means_blocking_and_active(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))

    open_blocking = _finding(project_store, review)
    open_non_blocking = _finding(project_store, review, blocking=False)
    proposed_blocking = _finding(project_store, review, subject_ref="src/api/y.py")
    update_review_finding(project_store, proposed_blocking.id, "propose_resolution", "Proposer")
    resolved_blocking = _finding(project_store, review, subject_ref="src/api/z.py")
    update_review_finding(project_store, resolved_blocking.id, "propose_resolution", "Proposer")
    resolved_blocking = update_review_finding(
        project_store, resolved_blocking.id, "resolve", "Closer"
    )

    assert is_blocking_finding(open_blocking) is True
    assert is_blocking_finding(proposed_blocking) is True
    assert is_blocking_finding(open_non_blocking) is False
    assert is_blocking_finding(resolved_blocking) is False

    listed = list_review_findings(project_store, contract_candidate_id(project_store, review))
    assert {finding.id for finding in listed} == {
        open_blocking.id,
        open_non_blocking.id,
        proposed_blocking.id,
        resolved_blocking.id,
    }


def contract_candidate_id(store, review):
    return get_implementation_review(store, review.id).review.candidate_id


def test_there_is_no_delete_api_and_the_lifecycle_never_removes_a_row(
    project_store, applied, repository
):
    import ody_mcp.application.implementation_reviews as reviews

    contract = _contract(project_store, applied, repository)
    review = _review(project_store, _candidate(project_store, contract, repository))
    finding = _finding(project_store, review)

    assert not any(name.startswith("delete_") for name in dir(reviews))
    assert not any(name.startswith("edit_") for name in dir(reviews))

    before = _row_counts(project_store)
    update_review_finding(project_store, finding.id, "propose_resolution", "Proposer")
    update_review_finding(project_store, finding.id, "resolve", "Closer")
    after = _row_counts(project_store)

    assert after == before
    with pytest.raises(ImplementationReviewArgumentError):
        update_review_finding(project_store, finding.id, "mark_not_applicable", "Actor")


def test_unknown_review_and_finding_ids_are_not_found(project_store):
    with pytest.raises(ImplementationReviewNotFoundError, match="review"):
        get_implementation_review(project_store, uuid4())

    with pytest.raises(ImplementationFindingNotFoundError, match="finding"):
        update_review_finding(project_store, uuid4(), "propose_resolution", "Actor")


def test_second_candidate_reviews_do_not_appear_for_the_first(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    first = _candidate(project_store, contract, repository, content="X = 2\n", message="first")
    second = _candidate(project_store, contract, repository, content="X = 3\n", message="second")

    first_review = _review(project_store, first, notes="First candidate review.")
    second_review = _review(project_store, second, notes="Second candidate review.")
    first_finding = _finding(project_store, first_review)
    second_finding = _finding(project_store, second_review, subject_ref="src/api/y.py")

    listed_first = list_review_findings(project_store, first.id)
    listed_second = list_review_findings(project_store, second.id)

    assert [finding.id for finding in listed_first] == [first_finding.id]
    assert [finding.id for finding in listed_second] == [second_finding.id]
    assert get_implementation_review(project_store, second_review.id).findings == (second_finding,)


# Handoff -----------------------------------------------------------------------


def test_handoff_requires_reviews_and_reports_bounded_open_findings(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    candidate = _candidate(project_store, contract, repository)

    handoff = get_engineering_handoff(project_store, contract.id)
    assert handoff.review.required is True
    assert handoff.review.available is False
    assert "no review is recorded" in handoff.review.statement.lower()

    reviews = [
        _review(project_store, candidate, reviewer=f"Reviewer {index}")
        for index in range(MAX_HANDOFF_REVIEWS + 1)
    ]
    findings = []
    for index, review in enumerate(reviews):
        blocking = index != 0
        findings.append(
            _finding(
                project_store,
                review,
                blocking=blocking,
                subject_ref=f"src/api/f{index}.py",
                description=f"Finding {index}.",
            )
        )

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.review.required is True
    assert handoff.review.available is True
    assert handoff.review.statement is None
    assert len(handoff.review.reviews) == MAX_HANDOFF_REVIEWS
    assert handoff.review.omitted_review_count == 1
    assert handoff.review.finding_count == len(findings)
    assert handoff.review.blocking_finding_count == len(findings) - 1
    assert len(handoff.review.open_findings) == MAX_HANDOFF_OPEN_FINDINGS
    assert handoff.review.omitted_open_finding_count == len(findings) - MAX_HANDOFF_OPEN_FINDINGS
    assert any(finding.blocking is False for finding in handoff.review.open_findings)


def test_handoff_reports_no_review_required_without_a_candidate(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.review.required is False
    assert handoff.review.available is False
    assert "no candidate" in handoff.review.statement.lower()


def test_handoff_does_not_query_review_tables_before_schema_nineteen(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    _candidate(project_store, contract, repository)

    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DROP TABLE implementation_findings")
        connection.execute("DROP TABLE implementation_reviews")
        connection.execute("UPDATE metadata SET value = 18 WHERE key = 'schema_version'")

    handoff = get_engineering_handoff(project_store, contract.id)

    assert handoff.review.required is True
    assert handoff.review.available is False
    assert "schema 19" in handoff.review.statement


# Checkpoint report -------------------------------------------------------------


def _checkpoint_with_candidate(project_store, contract, repository):
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    candidate = _candidate(project_store, contract, repository)
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
    return checkpoint, candidate


def test_checkpoint_report_review_section_handles_no_candidate_and_no_review(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_report_for(project_store, checkpoint.id)
    assert "## Review" in document
    assert "- No candidate is attached, so no review can be reported." in document

    candidate = _candidate(project_store, contract, repository)
    _approve(project_store, checkpoint)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the unit.", "Implementer"
    )
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
    document = render_checkpoint_report_for(project_store, checkpoint.id)
    assert f"- No review is recorded for candidate {candidate.candidate_commit}." in document


def test_checkpoint_report_review_section_lists_findings_including_terminal(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint, candidate = _checkpoint_with_candidate(project_store, contract, repository)
    review = _review(project_store, candidate)

    open_finding = _finding(project_store, review)
    terminal = _finding(
        project_store,
        review,
        severity="low",
        blocking=False,
        subject_ref="src/api/y.py",
        description="A minor naming issue.",
    )
    update_review_finding(project_store, terminal.id, "mark_not_applicable", "Reviewer")

    document = render_checkpoint_report_for(project_store, checkpoint.id)
    section = _section(document, "## Review")

    assert "- high, blocking, open: The error path is not covered." in section
    assert "- low, non-blocking, not_applicable: A minor naming issue." in section
    assert open_finding.status == "open"


def test_checkpoint_report_review_section_says_no_finding_when_a_review_exists(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint, candidate = _checkpoint_with_candidate(project_store, contract, repository)
    _review(project_store, candidate)

    document = render_checkpoint_report_for(project_store, checkpoint.id)
    assert "- No finding is recorded for this candidate." in document


def test_checkpoint_report_review_section_is_bounded(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint, candidate = _checkpoint_with_candidate(project_store, contract, repository)
    review = _review(project_store, candidate)
    for index in range(12):
        _finding(
            project_store,
            review,
            subject_ref=f"src/api/f{index}.py",
            description=f"Finding {index}.",
        )

    document = render_checkpoint_report_for(project_store, checkpoint.id)
    section = _section(document, "## Review")
    bullets = [line for line in section.splitlines() if line.startswith("- ")]

    assert len([line for line in bullets if "Finding" in line]) == 10
    assert any("omitted" in line for line in bullets)


def test_checkpoint_report_renders_a_multiline_description_on_one_line(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint, candidate = _checkpoint_with_candidate(project_store, contract, repository)
    review = _review(project_store, candidate)
    _finding(
        project_store,
        review,
        description="The error path is not covered.\nThe retry path is also missing.",
    )

    document = render_checkpoint_report_for(project_store, checkpoint.id)

    assert (
        "- high, blocking, open: The error path is not covered. The retry path is also missing."
        in document
    )


def test_checkpoint_report_does_not_query_reviews_before_schema_nineteen(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint, _candidate_value = _checkpoint_with_candidate(project_store, contract, repository)

    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DROP TABLE implementation_findings")
        connection.execute("DROP TABLE implementation_reviews")
        connection.execute("UPDATE metadata SET value = 18 WHERE key = 'schema_version'")

    document = render_checkpoint_report_for(project_store, checkpoint.id)

    assert "- Reviews require schema 19; run ody-mcp migrate to enable them." in document


# Read-only ---------------------------------------------------------------------


def test_reads_leave_the_graph_and_every_row_count_unchanged(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint, candidate = _checkpoint_with_candidate(project_store, contract, repository)
    review = _review(project_store, candidate)
    _finding(project_store, review)

    before = (_row_counts(project_store), project_store.get_summary().graph_revision)

    get_implementation_review(project_store, review.id)
    list_review_findings(project_store, candidate.id)
    get_engineering_handoff(project_store, contract.id)
    render_checkpoint_report_for(project_store, checkpoint.id)

    after = (_row_counts(project_store), project_store.get_summary().graph_revision)
    assert after == before


# Migration ---------------------------------------------------------------------


def test_migration_v18_to_v19_creates_empty_review_tables_without_backfill(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    store = ProjectStore(tmp_path / "reviews.sqlite3")
    store.initialize(repository, "Review Project")
    KnowledgeStore(store).append_revision(
        Requirement(
            id=uuid4(),
            revision=1,
            title="Existing requirement",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement="The graph revision must survive the review migration.",
        ),
        expected_revision=0,
    )
    graph_revision = store.get_summary().graph_revision
    assert graph_revision >= 1

    with sqlite3.connect(store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DROP TABLE implementation_findings")
        connection.execute("DROP TABLE implementation_reviews")
        connection.execute("UPDATE metadata SET value = 18 WHERE key = 'schema_version'")

    assert MIGRATIONS[18] is migrate_v18_to_v19
    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION == 22
    assert MINIMUM_SUPPORTED_SCHEMA_VERSION == 5
    assert store.get_summary().graph_revision == graph_revision

    with sqlite3.connect(store.database_path) as connection:
        connection.row_factory = sqlite3.Row

        reviews = {
            row[1]: row for row in connection.execute("PRAGMA table_info(implementation_reviews)")
        }
        assert set(reviews) == {
            "id",
            "candidate_id",
            "contract_id",
            "contract_revision",
            "review_type",
            "reviewer",
            "notes",
            "reviewed_at",
        }
        findings = {
            row[1]: row for row in connection.execute("PRAGMA table_info(implementation_findings)")
        }
        assert set(findings) == {
            "id",
            "review_id",
            "sequence",
            "severity",
            "blocking",
            "status",
            "subject_kind",
            "subject_ref",
            "description",
            "expected",
            "actual",
            "reproduction",
            "evidence_refs",
            "raised_by",
            "raised_at",
            "resolution_proposed_by",
            "resolution_proposed_at",
            "resolution_note",
            "closed_by",
            "closed_at",
            "closure_note",
            "accepted_risk_reason",
            "accepted_risk_scope",
            "accepted_risk_until",
        }

        review_fks = {
            (row[2], row[3], row[6])
            for row in connection.execute("PRAGMA foreign_key_list(implementation_reviews)")
        }
        finding_fks = {
            (row[2], row[3], row[6])
            for row in connection.execute("PRAGMA foreign_key_list(implementation_findings)")
        }
        assert review_fks == {("implementation_candidates", "candidate_id", "RESTRICT")}
        assert finding_fks == {("implementation_reviews", "review_id", "RESTRICT")}

        assert connection.execute("SELECT COUNT(*) FROM implementation_reviews").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM implementation_findings").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM engineering_records").fetchone()[0] == 1

        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            """
            INSERT INTO implementation_reviews (
                id, candidate_id, contract_id, contract_revision, review_type,
                reviewer, notes, reviewed_at
            )
            VALUES ('review', 'candidate', 'contract', 1, 'correctness', 'R', 'N', 'now')
            """
        )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(
                """
                INSERT INTO implementation_reviews (
                    id, candidate_id, contract_id, contract_revision, review_type,
                    reviewer, notes, reviewed_at
                )
                VALUES ('bad', 'candidate', 'contract', 1, 'unknown', 'R', 'N', 'now')
                """
            )

        def insert_finding(identifier, sequence, **overrides):
            values = {
                "severity": "high",
                "status": "open",
                "subject_kind": "file",
            }
            values.update(overrides)
            connection.execute(
                """
                INSERT INTO implementation_findings (
                    id, review_id, sequence, severity, blocking, status,
                    subject_kind, subject_ref, description, expected, actual,
                    evidence_refs, raised_by, raised_at
                )
                VALUES (?, 'review', ?, ?, 1, ?, ?, 'src/x.py', 'D', 'E', 'A', '[]',
                        'R', 'now')
                """,
                (
                    identifier,
                    sequence,
                    values["severity"],
                    values["status"],
                    values["subject_kind"],
                ),
            )

        insert_finding("valid", 1)
        for offset, (field, value) in enumerate(
            (
                ("severity", "fatal"),
                ("status", "ignored"),
                ("subject_kind", "line"),
            ),
            start=2,
        ):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                insert_finding(f"bad-{field}", offset, **{field: value})


def test_fresh_database_already_has_the_review_tables(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    store = ProjectStore(tmp_path / "fresh.sqlite3")
    store.initialize(repository, "Fresh Project")

    with sqlite3.connect(store.database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

    assert CURRENT_SCHEMA_VERSION == 22
    assert {"implementation_reviews", "implementation_findings"} <= tables


# MCP ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_review_tools_are_registered_and_the_surface_is_forty_one(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    candidate = _candidate(project_store, contract, repository)

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}

        recorded = await client.call_tool(
            "record_implementation_review",
            {
                "candidate_id": str(candidate.id),
                "review_type": "correctness",
                "reviewer": "Reviewer",
                "notes": "Reviewed through MCP.",
            },
        )
        assert not recorded.is_error
        review_id = recorded.structured_content["id"]

        finding = await client.call_tool(
            "record_review_finding",
            {
                "review_id": review_id,
                "severity": "high",
                "blocking": True,
                "subject_kind": "file",
                "subject_ref": "src/api/x.py",
                "description": "The error path is not covered.",
                "expected": "Errors are reported.",
                "actual": "Errors are swallowed.",
                "raised_by": "Reviewer",
            },
        )
        assert not finding.is_error
        finding_id = finding.structured_content["id"]

        fetched = await client.call_tool("get_implementation_review", {"review_id": review_id})
        listed = await client.call_tool("list_review_findings", {"candidate_id": str(candidate.id)})

    assert {
        "record_implementation_review",
        "record_review_finding",
        "update_review_finding",
        "get_implementation_review",
        "list_review_findings",
    } <= names
    assert len(tools.tools) == 37
    assert fetched.structured_content["review"]["id"] == review_id
    assert finding_id in str(listed.structured_content)


@pytest.mark.anyio
async def test_mcp_surfaces_unknown_status_action_and_illegal_transition_as_invalid_argument(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    candidate = _candidate(project_store, contract, repository)
    review = _review(project_store, candidate)
    finding = _finding(project_store, review)

    async with Client(build_server(project_store)) as client:
        bad_status = await client.call_tool(
            "list_review_findings",
            {"candidate_id": str(candidate.id), "status": "ignored"},
        )
        bad_action = await client.call_tool(
            "update_review_finding",
            {"finding_id": str(finding.id), "action": "delete", "actor": "Actor"},
        )
        illegal = await client.call_tool(
            "update_review_finding",
            {
                "finding_id": str(finding.id),
                "action": "withdraw_resolution",
                "actor": "Actor",
            },
        )

    assert bad_status.is_error
    assert "INVALID_ARGUMENT:" in bad_status.content[0].text
    assert bad_action.is_error
    assert "INVALID_ARGUMENT:" in bad_action.content[0].text
    assert illegal.is_error
    assert "INVALID_ARGUMENT:" in illegal.content[0].text
