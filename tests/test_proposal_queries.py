"""Snapshot consistency tests for composite proposal reads."""

from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import revise_proposal
from ody_mcp.application.proposal_queries import (
    compare_proposal_revisions,
    get_proposal_detail,
    get_proposal_history_entries,
    list_proposal_page,
)
from ody_mcp.application.record_provenance import get_record_provenance
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.domain.proposals import CreateRecord, ProposalRevision, ProposalStatus
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.proposal_store import ProposalStore, proposal_digest
from ody_mcp.store import ProjectStore


class ConnectionProbe:
    def __init__(self) -> None:
        self.count = 0
        self.statements: list[str] = []
        self.fired: list[str] = []


def instrument(
    monkeypatch,
    store: ProjectStore,
    *,
    trigger: str | None = None,
    action=None,
) -> ConnectionProbe:
    probe = ConnectionProbe()
    original_connect = store.connect

    @contextmanager
    def traced_connect(*args, **kwargs):
        probe.count += 1

        with original_connect(*args, **kwargs) as connection:

            def trace(statement: str) -> None:
                probe.statements.append(statement)

                if trigger and not probe.fired and trigger in statement:
                    probe.fired.append(statement)

                    if action is not None:
                        action()

            connection.set_trace_callback(trace)
            yield connection

    monkeypatch.setattr(store, "connect", traced_connect)
    return probe


@pytest.fixture
def stores(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()
    database = tmp_path / "engineering.sqlite3"

    writer = ProjectStore(database)
    writer.initialize(repository, "Snapshot Project")

    reader = ProjectStore(database)

    with reader.connect() as connection:
        connection.execute("PRAGMA journal_mode=WAL")

    return reader, writer


def requirement(title: str = "Snapshot requirement") -> Requirement:
    return Requirement(
        id=uuid4(),
        revision=1,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=f"System must support {title}.",
    )


def make_revision(
    *,
    created_at: datetime = datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    base_graph_revision: int = 0,
    title: str = "Snapshot proposal",
    record: Requirement | None = None,
) -> ProposalRevision:
    return ProposalRevision(
        proposal_id=uuid4(),
        revision=1,
        base_graph_revision=base_graph_revision,
        title=title,
        summary="Snapshot summary",
        rationale="Snapshot rationale",
        operations=(CreateRecord(record=record or requirement(title)),),
        created_at=created_at,
    )


def store_proposal(store: ProjectStore, revision: ProposalRevision) -> None:
    ProposalStore(store).create_proposal(revision)


def digest_of(store: ProjectStore, proposal_id: UUID, revision: int) -> str:
    return proposal_digest(ProposalStore(store).get_revision(proposal_id, revision))


def test_detail_reads_status_revision_approval_and_graph_from_one_snapshot(stores, monkeypatch):
    reader, writer = stores
    revision = make_revision()
    proposal_id = revision.proposal_id
    store_proposal(reader, revision)
    digest = digest_of(reader, proposal_id, 1)

    probe = instrument(
        monkeypatch,
        reader,
        trigger="FROM proposal_approvals",
        action=lambda: approve_proposal(
            writer,
            proposal_id,
            1,
            approver="Snapshot Approver",
            expected_digest=digest,
        ),
    )

    detail = get_proposal_detail(reader, proposal_id)

    assert probe.fired, "the approval read did not trigger the concurrent write"
    assert probe.count == 1
    assert detail.status is ProposalStatus.DRAFT
    assert detail.current_revision == 1
    assert detail.approval is None
    assert detail.graph_revision == 0
    assert detail.graph_revision == detail.base_graph_revision

    assert ProposalStore(writer).get_proposal(proposal_id).status is (ProposalStatus.APPLIED)


def test_history_current_marker_agrees_with_current_revision_in_one_snapshot(stores, monkeypatch):
    reader, writer = stores
    revision = make_revision()
    proposal_id = revision.proposal_id
    store_proposal(reader, revision)

    def append_revision() -> None:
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

    probe = instrument(
        monkeypatch,
        reader,
        trigger="ORDER BY revision ASC",
        action=append_revision,
    )

    entries = get_proposal_history_entries(reader, proposal_id)

    assert probe.fired, "the history read did not trigger the concurrent write"
    assert probe.count == 1
    assert [entry.revision for entry in entries] == [1]
    assert [entry.revision for entry in entries if entry.is_current] == [
        max(entry.revision for entry in entries)
    ]
    assert ProposalStore(writer).get_proposal(proposal_id).current_revision == 2


def test_list_count_page_and_graph_revision_come_from_one_snapshot(stores, monkeypatch):
    reader, writer = stores
    revisions = [
        make_revision(
            created_at=datetime(2026, 1, day, 12, 0, tzinfo=UTC),
            title=f"Proposal {day}",
        )
        for day in (3, 1, 2)
    ]

    for revision in revisions:
        store_proposal(reader, revision)

    probe = instrument(
        monkeypatch,
        reader,
        trigger="FROM metadata",
        action=lambda: KnowledgeStore(writer).append_revision(
            requirement("Concurrent record"),
            expected_revision=0,
        ),
    )

    page = list_proposal_page(reader, limit=2, offset=0)

    assert probe.fired, "the graph revision read did not trigger the concurrent write"
    assert probe.count == 1
    assert page.total == 3
    assert page.graph_revision == 0
    assert [entry.created_at for entry in page.proposals] == [
        datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        datetime(2026, 1, 2, 12, 0, tzinfo=UTC),
    ]
    assert [entry.proposal_id for entry in page.proposals] == [
        revisions[1].proposal_id,
        revisions[2].proposal_id,
    ]

    pagination = [
        statement
        for statement in probe.statements
        if "LIMIT" in statement.upper()
        and "OFFSET" in statement.upper()
        and "change_proposals" in statement
    ]
    count = [
        statement
        for statement in probe.statements
        if "COUNT(*)" in statement.upper() and "change_proposals" in statement
    ]
    assert pagination, "proposal pagination must be issued in SQL"
    assert count, "proposal total must be counted in SQL"
    assert writer.get_summary().graph_revision == 1


def test_compare_reads_both_revisions_on_one_connection(stores, monkeypatch):
    reader, _ = stores
    first = make_revision(title="First version")
    proposal_id = first.proposal_id
    store_proposal(reader, first)

    second = ProposalRevision(
        proposal_id=proposal_id,
        revision=2,
        base_graph_revision=0,
        title="Second version",
        summary="Second summary",
        rationale="Second rationale",
        operations=(CreateRecord(record=requirement("Second version")),),
        created_at=datetime(2026, 1, 2, 12, 0, tzinfo=UTC),
    )
    ProposalStore(reader).append_revision(
        proposal_id,
        second,
        expected_revision=1,
    )

    expected_first = ProposalStore(reader).get_revision(proposal_id, 1)
    expected_second = ProposalStore(reader).get_revision(proposal_id, 2)

    probe = instrument(monkeypatch, reader)

    comparison = compare_proposal_revisions(reader, proposal_id, 1, 2)

    assert probe.count == 1
    assert comparison.from_digest == proposal_digest(expected_first)
    assert comparison.to_digest == proposal_digest(expected_second)
    assert comparison.metadata["title"].after == "Second version"


def test_record_provenance_record_approval_and_revision_agree(stores):
    reader, writer = stores
    revision = make_revision()
    record = revision.operations[0].record
    proposal_id = revision.proposal_id
    store_proposal(reader, revision)

    approve_proposal(
        writer,
        proposal_id,
        1,
        approver="Provenance Approver",
        expected_digest=digest_of(reader, proposal_id, 1),
    )

    provenance = get_record_provenance(reader, record.id, 1)

    assert provenance.record == record
    assert provenance.origin is not None
    assert provenance.origin.approval.proposal_id == proposal_id
    assert provenance.origin.approval.proposal_revision == 1
    assert provenance.origin.approval.proposal_digest == digest_of(reader, proposal_id, 1)
    assert provenance.origin.provenance is None


def test_record_provenance_survives_an_unrelated_change_before_approval(stores):
    reader, writer = stores
    revision = make_revision()
    record = revision.operations[0].record
    proposal_id = revision.proposal_id
    store_proposal(reader, revision)

    KnowledgeStore(writer).append_revision(
        requirement("Unrelated"),
        expected_revision=0,
    )

    approve_proposal(
        writer,
        proposal_id,
        1,
        approver="Provenance Approver",
        expected_digest=digest_of(reader, proposal_id, 1),
    )

    provenance = get_record_provenance(reader, record.id, 1)
    stored = ProposalStore(reader).get_revision(proposal_id, 1)

    assert provenance.origin is not None
    assert provenance.origin.approval.base_graph_revision == 1
    assert stored.base_graph_revision == 0
    assert provenance.origin.approval.base_graph_revision != stored.base_graph_revision
