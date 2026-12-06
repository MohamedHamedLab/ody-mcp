import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from mcp import Client

from ody_mcp.application.proposal_approval import (
    ProposalBlockingQuestionsError,
    ProposalDigestMismatchError,
    ProposalGraphStaleError,
    ProposalNotDraftError,
    ProposalRevisionStaleError,
    approve_proposal,
    preview_proposal,
)
from ody_mcp.application.proposal_workflow import ProposalValidator
from ody_mcp.cli import main
from ody_mcp.domain.knowledge import (
    RecordKind,
    Requirement,
    RequirementKind,
    UserStory,
)
from ody_mcp.domain.proposals import (
    AddRelationship,
    CreateRecord,
    OpenQuestion,
    ProposalRevision,
    ProposalStatus,
    RetireRelationship,
    ReviseRecord,
)
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import (
    CURRENT_SCHEMA_VERSION,
    get_schema_version,
    migrate_v1_to_v2,
    migrate_v2_to_v3,
    migrate_v3_to_v4,
)
from ody_mcp.proposal_store import (
    ProposalStore,
    canonical_payload,
    get_approval,
    proposal_digest,
)
from ody_mcp.relationship_store import (
    DuplicateRelationshipError,
    RelationshipStore,
)
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore

CREATED_AT = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)


@pytest.fixture
def proposal_store(project_store):
    return ProposalStore(project_store)


@pytest.fixture
def knowledge(project_store):
    return KnowledgeStore(project_store)


@pytest.fixture
def relationships(project_store):
    return RelationshipStore(project_store)


def requirement(
    title: str = "Base requirement",
    revision: int = 1,
    record_id=None,
) -> Requirement:
    return Requirement(
        id=record_id or uuid4(),
        revision=revision,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=f"System must support {title}.",
    )


def story() -> UserStory:
    return UserStory(
        id=uuid4(),
        revision=1,
        title="Review business information",
        actor="Business owner",
        need="Review discovered information",
        benefit="Ensure information is accurate",
    )


def satisfies(source: UserStory, target: Requirement) -> Relationship:
    return Relationship(
        id=uuid4(),
        source=RecordReference(id=source.id, kind=source.kind),
        target=RecordReference(id=target.id, kind=target.kind),
        kind=RelationshipKind.SATISFIES,
    )


def make_revision(
    project_store,
    operations,
    *,
    open_questions=(),
    base_graph_revision=None,
    revision: int = 1,
) -> ProposalRevision:
    if base_graph_revision is None:
        base_graph_revision = project_store.get_summary().graph_revision

    return ProposalRevision(
        proposal_id=uuid4(),
        revision=revision,
        base_graph_revision=base_graph_revision,
        title="Clarify provenance",
        summary="Add and link provenance records.",
        rationale="Corrections must remain traceable.",
        operations=tuple(operations),
        open_questions=tuple(open_questions),
        created_at=CREATED_AT,
    )


def store_proposal(proposal_store, revision: ProposalRevision) -> ProposalRevision:
    proposal_store.create_proposal(revision)
    return revision


def digest_of(proposal_store, proposal_id, revision: int) -> str:
    return proposal_digest(proposal_store.get_revision(proposal_id, revision))


def snapshot(project_store) -> dict:
    with project_store.connect() as connection:

        def rows(table: str, order: str):
            return [
                tuple(row)
                for row in connection.execute(f"SELECT * FROM {table} ORDER BY {order}")
            ]

        graph_revision = connection.execute(
            """
            SELECT value
            FROM metadata
            WHERE key = 'graph_revision'
            """
        ).fetchone()[0]

        return {
            "graph_revision": graph_revision,
            "records": rows("engineering_records", "id"),
            "record_revisions": rows(
                "engineering_record_revisions",
                "record_id, revision",
            ),
            "relationships": rows("engineering_relationships", "id"),
            "proposals": rows("change_proposals", "id"),
            "proposal_revisions": rows(
                "change_proposal_revisions",
                "proposal_id, revision",
            ),
            "approvals": rows("proposal_approvals", "id"),
        }


def build_v4_database(database) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TABLE project (
                singleton INTEGER PRIMARY KEY,
                id TEXT NOT NULL,
                name TEXT NOT NULL,
                repository_root TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

        connection.execute("""
            CREATE TABLE metadata (
                key TEXT PRIMARY KEY,
                value INTEGER NOT NULL
            )
        """)

        connection.execute(
            "INSERT INTO project VALUES (1, ?, ?, ?, ?)",
            (
                str(uuid4()),
                "Existing Project",
                str(database.parent),
                "2026-12-01T00:00:00+00:00",
            ),
        )

        connection.executemany(
            "INSERT INTO metadata VALUES (?, ?)",
            [
                ("schema_version", 1),
                ("graph_revision", 0),
            ],
        )

        migrate_v1_to_v2(connection)
        migrate_v2_to_v3(connection)
        migrate_v3_to_v4(connection)

        connection.execute("UPDATE metadata SET value = 4 WHERE key = 'schema_version'")


def raw_snapshot(database) -> dict:
    with sqlite3.connect(database) as connection:

        def rows(table: str, order: str):
            return [
                tuple(row)
                for row in connection.execute(f"SELECT * FROM {table} ORDER BY {order}")
            ]

        return {
            "schema_version": get_schema_version(connection),
            "graph_revision": connection.execute(
                "SELECT value FROM metadata WHERE key = 'graph_revision'"
            ).fetchone()[0],
            "records": rows("engineering_records", "id"),
            "record_revisions": rows(
                "engineering_record_revisions",
                "record_id, revision",
            ),
            "relationships": rows("engineering_relationships", "id"),
            "proposals": rows("change_proposals", "id"),
            "proposal_revisions": rows(
                "change_proposal_revisions",
                "proposal_id, revision",
            ),
        }


def test_migrate_v4_to_current_preserves_knowledge_and_proposals(tmp_path):
    database = tmp_path / "v4.sqlite3"

    build_v4_database(database)

    store = ProjectStore(database)
    knowledge = KnowledgeStore(store)

    requirement_record = requirement()
    knowledge.append_revision(requirement_record, expected_revision=0)

    pending = ProposalRevision(
        proposal_id=uuid4(),
        revision=1,
        base_graph_revision=1,
        title="Pending proposal",
        summary="Add a record later.",
        rationale="Preserve proposal history.",
        operations=(CreateRecord(record=requirement("Later")),),
        created_at=CREATED_AT,
    )

    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO change_proposals (
                id, status, current_revision, created_at
            )
            VALUES (?, 'draft', 1, ?)
            """,
            (str(pending.proposal_id), CREATED_AT.isoformat()),
        )

        connection.execute(
            """
            INSERT INTO change_proposal_revisions (
                proposal_id,
                revision,
                base_graph_revision,
                payload,
                digest,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(pending.proposal_id),
                pending.revision,
                pending.base_graph_revision,
                canonical_payload(pending),
                proposal_digest(pending),
                CREATED_AT.isoformat(),
            ),
        )

    before = raw_snapshot(database)

    assert before["schema_version"] == 4
    assert before["graph_revision"] == 1

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION

    after = raw_snapshot(database)

    assert after["schema_version"] == CURRENT_SCHEMA_VERSION

    for key in (
        "graph_revision",
        "records",
        "record_revisions",
        "relationships",
        "proposals",
        "proposal_revisions",
    ):
        assert after[key] == before[key]

    with sqlite3.connect(database) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert "proposal_approvals" in tables
    assert "implementation_evidence" in tables


def test_preview_reports_creations_revisions_and_relationships(
    project_store,
    knowledge,
    relationships,
    proposal_store,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)
    retired = relationships.add_relationship(satisfies(story_record, base))

    revised = Requirement.model_validate(
        {
            **base.model_dump(),
            "revision": 2,
            "statement": "System must correct business information.",
        }
    )
    created = requirement("Provenance requirement")
    added = satisfies(story_record, created)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                CreateRecord(record=created),
                ReviseRecord(expected_revision=1, record=revised),
                RetireRelationship(relationship_id=retired.id),
                AddRelationship(relationship=added),
            ),
        ),
    )

    preview = preview_proposal(
        project_store,
        revision.proposal_id,
        revision.revision,
    )

    assert preview.title == revision.title
    assert preview.summary == revision.summary
    assert preview.rationale == revision.rationale
    assert preview.status is ProposalStatus.DRAFT
    assert preview.approval is None
    assert preview.digest == digest_of(
        proposal_store,
        revision.proposal_id,
        revision.revision,
    )
    assert preview.base_graph_revision == 3
    assert preview.current_graph_revision == 3

    assert len(preview.record_creations) == 1
    assert preview.record_creations[0].record_id == created.id
    assert preview.record_creations[0].kind == RecordKind.REQUIREMENT
    assert preview.record_creations[0].title == created.title

    assert len(preview.record_revisions) == 1
    assert preview.record_revisions[0].current == base
    assert preview.record_revisions[0].proposed == revised
    assert preview.record_revisions[0].problem is None

    assert len(preview.relationship_additions) == 1
    assert preview.relationship_additions[0].relationship_id == added.id
    assert preview.relationship_additions[0].source.kind == RecordKind.STORY
    assert preview.relationship_additions[0].kind == RelationshipKind.SATISFIES

    assert len(preview.relationship_retirements) == 1
    assert preview.relationship_retirements[0].relationship_id == retired.id

    assert preview.eligible_for_approval


def test_preview_marks_a_missing_revision_target(
    project_store,
    proposal_store,
):
    missing_id = uuid4()
    proposed = requirement(revision=2, record_id=missing_id)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (ReviseRecord(expected_revision=1, record=proposed),),
        ),
    )

    preview = preview_proposal(
        project_store,
        revision.proposal_id,
        1,
    )

    assert preview.record_revisions[0].current is None
    assert preview.record_revisions[0].proposed == proposed
    assert preview.record_revisions[0].problem is not None
    assert not preview.eligible_for_approval


def test_preview_leaves_everything_unchanged(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                CreateRecord(record=requirement("Previewed")),
                ReviseRecord(
                    expected_revision=1,
                    record=requirement(revision=2, record_id=uuid4()),
                ),
            ),
        ),
    )

    before = snapshot(project_store)

    preview_proposal(project_store, revision.proposal_id, 1)

    assert snapshot(project_store) == before


def test_preview_reports_stale_graph_and_blocking_questions(
    project_store,
    knowledge,
    proposal_store,
):
    blocking = OpenQuestion(
        id=uuid4(),
        question="Which owner approves corrections?",
    )

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
            open_questions=(blocking,),
        ),
    )

    knowledge.append_revision(requirement("Concurrent"), expected_revision=0)

    preview = preview_proposal(project_store, revision.proposal_id, 1)

    assert preview.validation.stale
    assert not preview.eligible_for_approval
    assert preview.blocking_questions == (blocking,)
    assert preview.non_blocking_questions == ()


def test_approve_applies_and_records_the_approval(
    project_store,
    knowledge,
    proposal_store,
):
    created = requirement("Approved record")

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=created),),
        ),
    )

    digest = digest_of(proposal_store, revision.proposal_id, 1)

    outcome = approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Engineering Lead",
        expected_digest=digest,
    )

    assert outcome.newly_applied
    assert outcome.approval.proposal_id == revision.proposal_id
    assert outcome.approval.proposal_revision == 1
    assert outcome.approval.proposal_digest == digest
    assert outcome.approval.approved_by == "Engineering Lead"
    assert outcome.approval.base_graph_revision == 0
    assert outcome.approval.applied_graph_revision == 1

    assert knowledge.get_record(created.id) == created
    assert project_store.get_summary().graph_revision == 1

    proposal = proposal_store.get_proposal(revision.proposal_id)

    assert proposal.status == ProposalStatus.APPLIED
    assert proposal.current_revision == 1

    with project_store.connect() as connection:
        stored = get_approval(connection, revision.proposal_id)

    assert stored == outcome.approval


def test_approve_rejects_a_digest_mismatch(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    before = snapshot(project_store)

    with pytest.raises(ProposalDigestMismatchError):
        approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest="0" * 64,
        )

    assert snapshot(project_store) == before


def test_approve_rejects_a_stale_revision(
    project_store,
    proposal_store,
):
    first = make_revision(
        project_store,
        (CreateRecord(record=requirement("First")),),
    )
    proposal_store.create_proposal(first)

    preview = preview_proposal(project_store, first.proposal_id, 1)

    assert preview.eligible_for_approval

    second = ProposalRevision(
        proposal_id=first.proposal_id,
        revision=2,
        base_graph_revision=first.base_graph_revision,
        title="Second revision",
        summary="Add another record.",
        rationale="Broaden the proposal.",
        operations=(CreateRecord(record=requirement("Second")),),
        created_at=CREATED_AT,
    )
    proposal_store.append_revision(
        first.proposal_id,
        second,
        expected_revision=1,
    )

    digest = preview.digest
    before = snapshot(project_store)

    with pytest.raises(ProposalRevisionStaleError):
        approve_proposal(
            project_store,
            first.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest,
        )

    assert snapshot(project_store) == before


def test_approve_rejects_a_stale_graph(
    project_store,
    knowledge,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    preview = preview_proposal(project_store, revision.proposal_id, 1)

    assert preview.eligible_for_approval

    digest = preview.digest

    knowledge.append_revision(requirement("Concurrent"), expected_revision=0)

    before = snapshot(project_store)

    with pytest.raises(ProposalGraphStaleError):
        approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest,
        )

    assert snapshot(project_store) == before


def test_approve_rejects_a_withdrawn_proposal(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    digest = digest_of(proposal_store, revision.proposal_id, 1)

    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE change_proposals
            SET status = 'withdrawn'
            WHERE id = ?
            """,
            (str(revision.proposal_id),),
        )

    before = snapshot(project_store)

    with pytest.raises(ProposalNotDraftError):
        approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest,
        )

    assert snapshot(project_store) == before


def test_blocking_questions_prevent_approval_but_non_blocking_do_not(
    project_store,
    proposal_store,
):
    blocking = OpenQuestion(
        id=uuid4(),
        question="Who accepts this change?",
    )
    blocking_revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement("Blocked")),),
            open_questions=(blocking,),
        ),
    )

    blocked_validation = ProposalValidator(project_store).validate(
        blocking_revision.proposal_id,
        1,
    )

    assert blocked_validation.structurally_applicable
    assert blocked_validation.blocking_questions == (blocking,)
    assert not blocked_validation.eligible_for_approval

    with pytest.raises(ProposalBlockingQuestionsError):
        approve_proposal(
            project_store,
            blocking_revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest_of(
                proposal_store,
                blocking_revision.proposal_id,
                1,
            ),
        )

    guide = OpenQuestion(
        id=uuid4(),
        question="Should provenance be retained indefinitely?",
        blocking=False,
    )
    allowed_revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement("Allowed")),),
            open_questions=(guide,),
        ),
    )

    preview = preview_proposal(
        project_store,
        allowed_revision.proposal_id,
        1,
    )

    assert preview.blocking_questions == ()
    assert preview.non_blocking_questions == (guide,)
    assert preview.eligible_for_approval

    outcome = approve_proposal(
        project_store,
        allowed_revision.proposal_id,
        1,
        approver="Engineering Lead",
        expected_digest=preview.digest,
    )

    assert outcome.newly_applied


def test_approval_is_not_repeated(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    digest = digest_of(proposal_store, revision.proposal_id, 1)

    first = approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Engineering Lead",
        expected_digest=digest,
    )

    applied = snapshot(project_store)

    second = approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Engineering Lead",
        expected_digest=digest,
    )

    assert first.newly_applied
    assert not second.newly_applied
    assert second.approval == first.approval
    assert snapshot(project_store) == applied


def test_concurrent_approvals_apply_at_most_once(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    digest = digest_of(proposal_store, revision.proposal_id, 1)

    def attempt():
        return approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: attempt(), range(2)))

    assert sorted(outcome.newly_applied for outcome in outcomes) == [False, True]
    assert outcomes[0].approval == outcomes[1].approval
    assert project_store.get_summary().graph_revision == 1

    with project_store.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM proposal_approvals"
        ).fetchone()[0]

    assert count == 1


def test_execution_failure_rolls_back_everything(
    project_store,
    knowledge,
    relationships,
    proposal_store,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)
    relationships.add_relationship(satisfies(story_record, base))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                CreateRecord(record=requirement("Never created")),
                AddRelationship(
                    relationship=satisfies(story_record, base),
                ),
            ),
        ),
    )

    digest = digest_of(proposal_store, revision.proposal_id, 1)
    before = snapshot(project_store)

    with pytest.raises(DuplicateRelationshipError):
        approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest,
        )

    assert snapshot(project_store) == before


def test_approval_insert_failure_rolls_back_everything(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    digest = digest_of(proposal_store, revision.proposal_id, 1)

    with project_store.connect() as connection:
        connection.execute("""
            CREATE TRIGGER fail_approval_insert
            BEFORE INSERT ON proposal_approvals
            BEGIN
                SELECT RAISE(ABORT, 'forced approval failure');
            END
        """)

    before = snapshot(project_store)

    with pytest.raises(sqlite3.IntegrityError):
        approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest,
        )

    assert snapshot(project_store) == before


def test_status_update_failure_rolls_back_everything(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    digest = digest_of(proposal_store, revision.proposal_id, 1)

    with project_store.connect() as connection:
        connection.execute("""
            CREATE TRIGGER fail_status_update
            BEFORE UPDATE ON change_proposals
            BEGIN
                SELECT RAISE(ABORT, 'forced status failure');
            END
        """)

    before = snapshot(project_store)

    with pytest.raises(sqlite3.IntegrityError):
        approve_proposal(
            project_store,
            revision.proposal_id,
            1,
            approver="Engineering Lead",
            expected_digest=digest,
        )

    assert snapshot(project_store) == before


def test_preview_reports_retirement_endpoints(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    monkeypatch,
    capsys,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)
    stored = relationships.add_relationship(satisfies(story_record, base))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (RetireRelationship(relationship_id=stored.id),),
        ),
    )

    preview = preview_proposal(project_store, revision.proposal_id, 1)

    retirement = preview.relationship_retirements[0]

    assert retirement.relationship_id == stored.id
    assert retirement.source == RecordReference(
        id=story_record.id,
        kind=RecordKind.STORY,
    )
    assert retirement.target == RecordReference(
        id=base.id,
        kind=RecordKind.REQUIREMENT,
    )
    assert retirement.kind == RelationshipKind.SATISFIES
    assert retirement.problem is None

    monkeypatch.setattr("builtins.input", lambda prompt: "")
    before = snapshot(project_store)

    main(_approval_argv(project_store, revision.proposal_id, 1))

    output = capsys.readouterr().out

    assert str(story_record.id) in output
    assert str(base.id) in output
    assert "satisfies" in output
    assert snapshot(project_store) == before


def test_preview_reports_a_missing_retirement(
    project_store,
    proposal_store,
    monkeypatch,
    capsys,
):
    missing_id = uuid4()

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (RetireRelationship(relationship_id=missing_id),),
        ),
    )

    preview = preview_proposal(project_store, revision.proposal_id, 1)

    retirement = preview.relationship_retirements[0]

    assert retirement.relationship_id == missing_id
    assert retirement.source is None
    assert retirement.target is None
    assert retirement.kind is None
    assert retirement.problem is not None

    def refuse_input(prompt):
        raise AssertionError("input must not be requested")

    monkeypatch.setattr("builtins.input", refuse_input)

    before = snapshot(project_store)

    with pytest.raises(SystemExit) as exit_info:
        main(_approval_argv(project_store, revision.proposal_id, 1))

    assert exit_info.value.code == 1

    output = capsys.readouterr().out

    assert str(missing_id) in output
    assert "does not exist" in output
    assert snapshot(project_store) == before


def test_cli_reports_an_existing_approval_without_prompting(
    project_store,
    proposal_store,
    monkeypatch,
    capsys,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    first = approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Original Approver",
        expected_digest=digest_of(
            proposal_store,
            revision.proposal_id,
            1,
        ),
    )

    before = snapshot(project_store)

    def refuse_input(prompt):
        raise AssertionError("input must not be requested")

    monkeypatch.setattr("builtins.input", refuse_input)

    main(_approval_argv(project_store, revision.proposal_id, 1))

    output = capsys.readouterr().out

    assert "already applied" in output.lower()
    assert "nothing was changed" in output.lower()
    assert "Original Approver" in output
    assert first.approval.proposal_digest in output
    assert snapshot(project_store) == before


def test_cli_fails_loudly_when_an_applied_proposal_has_no_approval(
    project_store,
    proposal_store,
    monkeypatch,
    capsys,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Original Approver",
        expected_digest=digest_of(
            proposal_store,
            revision.proposal_id,
            1,
        ),
    )

    with project_store.connect() as connection:
        connection.execute("DELETE FROM proposal_approvals")

    before = snapshot(project_store)

    def refuse_input(prompt):
        raise AssertionError("input must not be requested")

    monkeypatch.setattr("builtins.input", refuse_input)

    with pytest.raises(SystemExit) as exit_info:
        main(_approval_argv(project_store, revision.proposal_id, 1))

    assert exit_info.value.code == 1
    assert "without an approval record" in capsys.readouterr().err.lower()
    assert snapshot(project_store) == before


def _approval_argv(project_store, proposal_id, revision, *extra) -> list[str]:
    return [
        "approve",
        "--state",
        str(project_store.database_path),
        "--proposal",
        str(proposal_id),
        "--revision",
        str(revision),
        *extra,
    ]


@pytest.mark.parametrize("failure", ["empty", "eof", "keyboard"])
def test_cli_cancellation_changes_nothing(
    project_store,
    proposal_store,
    monkeypatch,
    capsys,
    failure,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    before = snapshot(project_store)

    def fake_input(prompt):
        if failure == "empty":
            return ""

        if failure == "eof":
            raise EOFError

        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", fake_input)

    main(
        _approval_argv(
            project_store,
            revision.proposal_id,
            1,
            "--approver",
            "CLI Approver",
        )
    )

    assert "cancelled" in capsys.readouterr().out.lower()
    assert snapshot(project_store) == before


def test_cli_confirmation_applies_the_previewed_revision(
    project_store,
    knowledge,
    proposal_store,
    monkeypatch,
):
    created = requirement("CLI approved")
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=created),),
        ),
    )

    monkeypatch.setattr("builtins.input", lambda prompt: "y")

    main(
        _approval_argv(
            project_store,
            revision.proposal_id,
            1,
            "--approver",
            "CLI Approver",
        )
    )

    assert (
        proposal_store.get_proposal(revision.proposal_id).status
        == ProposalStatus.APPLIED
    )
    assert knowledge.get_record(created.id) == created
    assert project_store.get_summary().graph_revision == 1

    with project_store.connect() as connection:
        approval = get_approval(connection, revision.proposal_id)

    assert approval is not None
    assert approval.approved_by == "CLI Approver"
    assert approval.proposal_revision == 1


def test_cli_uses_the_environment_approver(
    project_store,
    proposal_store,
    monkeypatch,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    monkeypatch.setenv("ODY_APPROVER", "Environment Approver")

    main(_approval_argv(project_store, revision.proposal_id, 1))

    with project_store.connect() as connection:
        approval = get_approval(connection, revision.proposal_id)

    assert approval is not None
    assert approval.approved_by == "Environment Approver"


def test_cli_falls_back_to_the_local_account_name(
    project_store,
    proposal_store,
    monkeypatch,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    monkeypatch.delenv("ODY_APPROVER", raising=False)
    monkeypatch.setattr(
        "ody_mcp.cli.getpass.getuser",
        lambda: "Local Account",
    )

    main(_approval_argv(project_store, revision.proposal_id, 1))

    with project_store.connect() as connection:
        approval = get_approval(connection, revision.proposal_id)

    assert approval is not None
    assert approval.approved_by == "Local Account"


def test_cli_does_not_prompt_for_an_ineligible_proposal(
    project_store,
    knowledge,
    proposal_store,
    monkeypatch,
    capsys,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    knowledge.append_revision(requirement("Concurrent"), expected_revision=0)
    before = snapshot(project_store)

    def refuse_input(prompt):
        raise AssertionError("input must not be requested")

    monkeypatch.setattr("builtins.input", refuse_input)

    with pytest.raises(SystemExit) as exit_info:
        main(_approval_argv(project_store, revision.proposal_id, 1))

    assert exit_info.value.code == 1
    assert "not eligible" in capsys.readouterr().out.lower()
    assert snapshot(project_store) == before


@pytest.mark.anyio
async def test_existing_mcp_tools_still_work_after_approval(
    project_store,
    proposal_store,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement("MCP visible")),),
        ),
    )

    approve_proposal(
        project_store,
        revision.proposal_id,
        1,
        approver="Engineering Lead",
        expected_digest=digest_of(proposal_store, revision.proposal_id, 1),
    )

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}

        result = await client.call_tool("get_project_summary", {})

    assert {
        "get_project_summary",
        "get_record",
        "list_records",
        "search_records",
        "get_record_history",
        "get_relationships",
        "get_story",
        "analyze_impact",
    } <= names

    assert not result.is_error
    assert result.structured_content["graph_revision"] == 1
