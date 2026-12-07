"""Transactional validation tests for ``ProposalValidator`` (spec 1.2, audit F-02).

The eligibility decision must read the proposal, its requested revision and
the current graph revision, then simulate the operations, all inside one
``BEGIN IMMEDIATE`` transaction. These tests are adversarial: they interleave
a competing writer at a deterministic point in the decision and assert that
the reported result is consistent with exactly one database state.
"""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from ody_mcp.application.proposal_drafting import draft_proposal, revise_proposal
from ody_mcp.application.proposal_workflow import ProposalValidator
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import CreateRecord
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.proposal_store import ProposalStore
from ody_mcp.store import ProjectStore

CREATED_AT = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class ConnectionProbe:
    def __init__(self) -> None:
        self.count = 0
        self.fired: list[str] = []


def instrument(
    monkeypatch,
    store: ProjectStore,
    *,
    trigger: str | None = None,
    action=None,
) -> ConnectionProbe:
    """Count connections and run ``action`` once when ``trigger`` is traced."""

    probe = ConnectionProbe()
    original_connect = store.connect

    @contextmanager
    def traced_connect(*args, **kwargs):
        probe.count += 1

        with original_connect(*args, **kwargs) as connection:

            def trace(statement: str) -> None:
                if trigger and not probe.fired and trigger in statement:
                    probe.fired.append(statement)

                    if action is not None:
                        action()

            connection.set_trace_callback(trace)
            yield connection

    monkeypatch.setattr(store, "connect", traced_connect)
    return probe


def short_busy_timeout(monkeypatch, store: ProjectStore, milliseconds: int = 50) -> None:
    """Give ``store`` a short lock wait so contention surfaces quickly."""

    original_connect = store.connect

    @contextmanager
    def quick_connect(*args, **kwargs):
        with original_connect(*args, **kwargs) as connection:
            connection.execute(f"PRAGMA busy_timeout = {milliseconds}")
            yield connection

    monkeypatch.setattr(store, "connect", quick_connect)


@pytest.fixture
def stores(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()
    database = tmp_path / "engineering.sqlite3"

    writer = ProjectStore(database)
    writer.initialize(repository, "Validation Project")

    reader = ProjectStore(database)

    with reader.connect() as connection:
        connection.execute("PRAGMA journal_mode=WAL")

    return reader, writer


def requirement(title: str = "Validation requirement") -> Requirement:
    return Requirement(
        id=uuid4(),
        revision=1,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=f"System must support {title}.",
    )


def draft(store: ProjectStore, *, title: str = "Validation proposal"):
    return draft_proposal(
        store,
        title=title,
        summary="Validation summary",
        rationale="Validation rationale",
        operations=(CreateRecord(record=requirement(title)),),
        expected_graph_revision=0,
    )


def codes(result) -> list[str]:
    return [issue.code.value for issue in result.issues]


def test_interleaved_revision_append_cannot_produce_inconsistent_eligibility(stores, monkeypatch):
    """A revision appended mid-decision must never be silently ignored.

    The faithful guarantee is *single-state consistency*: either the
    concurrent append is blocked by validation's write lock and revision 1 is
    still current when eligibility is reported, or revision 2 is visible and
    the result is not eligible. A literal "revision 1 is never eligible"
    assertion would be unsatisfiable after the fix, because ``BEGIN IMMEDIATE``
    blocks the writer for the whole decision.
    """

    reader, writer = stores
    first = draft(reader)
    proposal_id = first.proposal_id
    outcome: dict[str, object] = {}

    def append_revision() -> None:
        try:
            revise_proposal(
                writer,
                proposal_id,
                expected_proposal_revision=1,
                expected_graph_revision=0,
                title="Concurrent revision",
                summary="Concurrent summary",
                rationale="Concurrent rationale",
                operations=(CreateRecord(record=requirement("Concurrent")),),
            )
        except sqlite3.OperationalError as error:
            outcome["error"] = error
        else:
            outcome["appended"] = True

    short_busy_timeout(monkeypatch, writer)
    probe = instrument(
        monkeypatch,
        reader,
        trigger="FROM change_proposal_revisions",
        action=append_revision,
    )

    result = ProposalValidator(reader).validate(proposal_id, 1)
    current = ProposalStore(writer).get_proposal(proposal_id).current_revision

    assert probe.fired, "validation did not read the requested revision"
    assert not (result.eligible_for_approval and current == 2), (
        "revision 1 was reported eligible while revision 2 is current"
    )

    if outcome.get("appended"):
        assert current == 2
        assert not result.eligible_for_approval
        assert "revision_not_current" in codes(result)
    else:
        error = outcome["error"]
        assert isinstance(error, sqlite3.OperationalError)
        assert "locked" in str(error).lower()
        assert current == 1
        assert result.eligible_for_approval
        assert codes(result) == []


def test_validation_holds_write_lock_for_the_entire_decision(stores, monkeypatch):
    """A competing writer must observe lock contention during the reads."""

    reader, writer = stores
    first = draft(reader)
    outcome: dict[str, object] = {}

    def attempt_write() -> None:
        try:
            with writer.connect(require_schema=True) as connection:
                connection.execute("PRAGMA busy_timeout = 50")
                connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            outcome["error"] = error
        else:
            outcome["error"] = None

    probe = instrument(
        monkeypatch,
        reader,
        trigger="FROM change_proposal_revisions",
        action=attempt_write,
    )

    result = ProposalValidator(reader).validate(first.proposal_id, 1)

    assert probe.fired, "validation did not read the requested revision"
    assert result.eligible_for_approval
    assert outcome.get("error") is not None, (
        "validation did not hold its write lock while reading the revision"
    )
    assert "locked" in str(outcome["error"]).lower()


def test_graph_change_during_validation_is_blocked_and_later_ignored_when_unrelated(
    stores, monkeypatch
):
    """A graph write cannot commit mid-decision; unrelated later work is ignored."""

    reader, writer = stores
    first = draft(reader)
    outcome: dict[str, object] = {}

    def append_knowledge() -> None:
        try:
            KnowledgeStore(writer).append_revision(
                requirement("Concurrent"),
                expected_revision=0,
            )
        except sqlite3.OperationalError as error:
            outcome["error"] = error
        else:
            outcome["applied"] = True

    short_busy_timeout(monkeypatch, writer)
    probe = instrument(
        monkeypatch,
        reader,
        trigger="FROM change_proposal_revisions",
        action=append_knowledge,
    )

    result = ProposalValidator(reader).validate(first.proposal_id, 1)

    assert probe.fired, "validation did not read the requested revision"
    assert outcome.get("error") is not None, (
        "a graph change committed while validation held its decision"
    )
    assert "locked" in str(outcome["error"]).lower()
    assert result.eligible_for_approval

    KnowledgeStore(writer).append_revision(
        requirement("After validation"),
        expected_revision=0,
    )
    assert writer.get_summary().graph_revision == 1

    followup = ProposalValidator(reader).validate(first.proposal_id, 1)

    assert not followup.stale
    assert followup.eligible_for_approval
    assert codes(followup) == []


def snapshot(store: ProjectStore) -> dict:
    with store.connect() as connection:

        def rows(table: str, order: str):
            return [
                tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY {order}")
            ]

        graph_revision = connection.execute(
            """
            SELECT value
            FROM metadata
            WHERE key = 'graph_revision'
            """
        ).fetchone()[0]

        return {
            "change_proposals": rows("change_proposals", "id"),
            "change_proposal_revisions": rows(
                "change_proposal_revisions",
                "proposal_id, revision",
            ),
            "proposal_approvals": rows("proposal_approvals", "id"),
            "engineering_records": rows("engineering_records", "id"),
            "engineering_record_revisions": rows(
                "engineering_record_revisions",
                "record_id, revision",
            ),
            "engineering_relationships": rows("engineering_relationships", "id"),
            "graph_revision": graph_revision,
        }


def test_validation_is_rollback_only(project_store):
    first = draft(project_store)
    before = snapshot(project_store)

    result = ProposalValidator(project_store).validate(first.proposal_id, 1)

    assert result.eligible_for_approval
    assert result.issues == ()
    assert snapshot(project_store) == before


def test_validation_uses_one_connection_for_reads_and_simulation(project_store, monkeypatch):
    first = draft(project_store)
    probe = instrument(monkeypatch, project_store)

    result = ProposalValidator(project_store).validate(first.proposal_id, 1)

    assert result.eligible_for_approval
    assert probe.count == 1
