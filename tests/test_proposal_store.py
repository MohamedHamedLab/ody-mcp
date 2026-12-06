import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from mcp import Client

from ody_mcp.domain.knowledge import (
    RecordKind,
    Requirement,
    RequirementKind,
    UserStory,
)
from ody_mcp.domain.proposals import (
    CreateRecord,
    ProposalProvenance,
    ProposalRevision,
    ProposalStatus,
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
)
from ody_mcp.proposal_store import (
    DuplicateProposalError,
    ProposalIdentityMismatchError,
    ProposalIntegrityError,
    ProposalNotFoundError,
    ProposalRevisionConflictError,
    ProposalStateError,
    ProposalStore,
    ProposalStoreError,
    canonical_payload,
    proposal_digest,
)
from ody_mcp.relationship_store import RelationshipStore
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore, ProjectStoreError

CREATED_AT = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)
LATER = datetime(2026, 1, 2, 12, 30, tzinfo=UTC)


@pytest.fixture
def proposal_store(project_store):
    return ProposalStore(project_store)


def requirement(record_id: UUID | None = None, revision: int = 1) -> Requirement:
    return Requirement(
        id=record_id or uuid4(),
        revision=revision,
        title="Corrections preserve provenance",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Owners can correct business information.",
    )


def proposal_revision(
    proposal_id: UUID | None = None,
    revision: int = 1,
    created_at: datetime = CREATED_AT,
    **overrides,
) -> ProposalRevision:
    values = {
        "proposal_id": proposal_id or uuid4(),
        "revision": revision,
        "base_graph_revision": 0,
        "title": "Clarify provenance",
        "summary": "Add a provenance requirement.",
        "rationale": "Corrections must remain traceable.",
        "operations": (CreateRecord(record=requirement()),),
        "created_at": created_at,
    }
    values.update(overrides)

    return ProposalRevision(**values)


def build_v3_database(database) -> None:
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

        connection.execute("UPDATE metadata SET value = 3 WHERE key = 'schema_version'")


def snapshot(database) -> dict:
    with sqlite3.connect(database) as connection:
        graph_revision = connection.execute(
            "SELECT value FROM metadata WHERE key = 'graph_revision'"
        ).fetchone()[0]

        return {
            "schema_version": get_schema_version(connection),
            "graph_revision": graph_revision,
            "records": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM engineering_records ORDER BY id"
                )
            ],
            "revisions": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM engineering_record_revisions "
                    "ORDER BY record_id, revision"
                )
            ],
            "relationships": [
                tuple(row)
                for row in connection.execute(
                    "SELECT * FROM engineering_relationships ORDER BY id"
                )
            ],
        }


def test_migrate_v3_to_current_preserves_engineering_knowledge(tmp_path):
    database = tmp_path / "v3.sqlite3"

    build_v3_database(database)

    store = ProjectStore(database)

    requirement_record = requirement()
    story = UserStory(
        id=uuid4(),
        revision=1,
        title="Review business information",
        actor="Business owner",
        need="Review discovered information",
        benefit="Ensure information is accurate",
    )

    KnowledgeStore(store).append_revision(
        requirement_record,
        expected_revision=0,
    )
    KnowledgeStore(store).append_revision(
        story,
        expected_revision=0,
    )
    RelationshipStore(store).add_relationship(
        Relationship(
            id=uuid4(),
            source=RecordReference(id=story.id, kind=RecordKind.STORY),
            target=RecordReference(
                id=requirement_record.id,
                kind=RecordKind.REQUIREMENT,
            ),
            kind=RelationshipKind.SATISFIES,
        )
    )

    before = snapshot(database)

    assert before["schema_version"] == 3
    assert before["graph_revision"] == 3
    assert len(before["relationships"]) == 1

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION

    after = snapshot(database)

    assert after["schema_version"] == CURRENT_SCHEMA_VERSION

    for key in ("graph_revision", "records", "revisions", "relationships"):
        assert after[key] == before[key]

    with sqlite3.connect(database) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert "change_proposals" in tables
    assert "change_proposal_revisions" in tables

    summary = store.get_summary()

    assert summary.schema_version == CURRENT_SCHEMA_VERSION
    assert summary.graph_revision == 3


def test_proposal_store_requires_the_current_schema(tmp_path):
    database = tmp_path / "v3.sqlite3"

    build_v3_database(database)

    store = ProjectStore(database)
    proposals = ProposalStore(store)

    revision = proposal_revision()

    with pytest.raises(ProjectStoreError, match="older than the minimum supported"):
        proposals.get_proposal(uuid4())

    with pytest.raises(ProjectStoreError, match="older than the minimum supported"):
        proposals.create_proposal(revision)

    with pytest.raises(ProjectStoreError, match="older than the minimum supported"):
        proposals.append_revision(
            revision.proposal_id,
            revision,
            expected_revision=0,
        )

    assert store.migrate_schema() == CURRENT_SCHEMA_VERSION
    assert proposals.list_proposals() == []

    proposals.create_proposal(revision)

    assert proposals.get_revision(revision.proposal_id, 1) == revision

    second = proposal_revision(proposal_id=revision.proposal_id, revision=2)
    proposals.append_revision(revision.proposal_id, second, expected_revision=1)

    assert proposals.get_proposal(revision.proposal_id).current_revision == 2


def test_create_and_retrieve_proposal_and_revision(proposal_store):
    revision = proposal_revision()

    created = proposal_store.create_proposal(revision)

    assert created == revision

    proposal = proposal_store.get_proposal(revision.proposal_id)

    assert proposal.id == revision.proposal_id
    assert proposal.status == ProposalStatus.DRAFT
    assert proposal.current_revision == 1
    assert proposal.created_at == revision.created_at

    assert proposal_store.get_revision(revision.proposal_id, 1) == revision


def test_proposal_survives_a_new_store_instance(project_store, proposal_store):
    revision = proposal_revision()

    proposal_store.create_proposal(revision)

    reopened = ProposalStore(ProjectStore(project_store.database_path))

    assert reopened.get_proposal(revision.proposal_id).current_revision == 1
    assert reopened.get_revision(revision.proposal_id, 1) == revision


def test_revision_history_is_ascending(proposal_store):
    first = proposal_revision()
    proposal_store.create_proposal(first)

    second = proposal_revision(
        proposal_id=first.proposal_id,
        revision=2,
        created_at=LATER,
    )
    proposal_store.append_revision(first.proposal_id, second, expected_revision=1)

    assert proposal_store.get_history(first.proposal_id) == [first, second]


def test_stale_expected_revision_is_rejected(proposal_store):
    first = proposal_revision()
    proposal_store.create_proposal(first)

    second = proposal_revision(proposal_id=first.proposal_id, revision=2)
    proposal_store.append_revision(first.proposal_id, second, expected_revision=1)

    stale = proposal_revision(proposal_id=first.proposal_id, revision=3)

    with pytest.raises(ProposalRevisionConflictError):
        proposal_store.append_revision(first.proposal_id, stale, expected_revision=1)

    assert proposal_store.get_proposal(first.proposal_id).current_revision == 2
    assert len(proposal_store.get_history(first.proposal_id)) == 2


def test_duplicate_proposal_identity_is_rejected(proposal_store, project_store):
    revision = proposal_revision()
    proposal_store.create_proposal(revision)

    with pytest.raises(DuplicateProposalError):
        proposal_store.create_proposal(revision)

    assert proposal_store.get_proposal(revision.proposal_id).current_revision == 1
    assert len(proposal_store.get_history(revision.proposal_id)) == 1

    with project_store.connect() as connection:
        count = connection.execute(
            """
            SELECT COUNT(*)
            FROM change_proposal_revisions
            WHERE proposal_id = ?
            """,
            (str(revision.proposal_id),),
        ).fetchone()[0]

    assert count == 1


def test_create_requires_revision_one(proposal_store):
    with pytest.raises(ProposalRevisionConflictError):
        proposal_store.create_proposal(proposal_revision(revision=2))


def test_create_proposal_reports_non_duplicate_constraint_failures(
    project_store,
    proposal_store,
):
    with project_store.connect() as connection:
        connection.execute("""
            CREATE TRIGGER fail_proposal_insert
            BEFORE INSERT ON change_proposals
            BEGIN
                SELECT RAISE(ABORT, 'forced proposal failure');
            END
        """)

    with pytest.raises(ProposalStoreError) as error:
        proposal_store.create_proposal(proposal_revision())

    assert not isinstance(error.value, DuplicateProposalError)
    assert "SQLITE_CONSTRAINT_TRIGGER" in str(error.value)

    with project_store.connect() as connection:
        count = connection.execute("SELECT COUNT(*) FROM change_proposals").fetchone()[
            0
        ]

    assert count == 0


def test_append_reports_non_duplicate_constraint_failures(
    project_store,
    proposal_store,
):
    first = proposal_revision()
    proposal_store.create_proposal(first)

    with project_store.connect() as connection:
        connection.execute("""
            CREATE TRIGGER fail_revision_insert
            BEFORE INSERT ON change_proposal_revisions
            BEGIN
                SELECT RAISE(ABORT, 'forced revision failure');
            END
        """)

    second = proposal_revision(proposal_id=first.proposal_id, revision=2)

    with pytest.raises(ProposalStoreError) as error:
        proposal_store.append_revision(
            first.proposal_id,
            second,
            expected_revision=1,
        )

    assert not isinstance(error.value, ProposalRevisionConflictError)
    assert "SQLITE_CONSTRAINT_TRIGGER" in str(error.value)
    assert proposal_store.get_proposal(first.proposal_id).current_revision == 1


def test_duplicate_revision_row_is_a_conflict(project_store, proposal_store):
    first = proposal_revision()
    proposal_store.create_proposal(first)

    second = proposal_revision(proposal_id=first.proposal_id, revision=2)
    proposal_store.append_revision(first.proposal_id, second, expected_revision=1)

    # Rewind the proposal to force the next insert to collide on the
    # change_proposal_revisions primary key.
    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE change_proposals
            SET current_revision = 1
            WHERE id = ?
            """,
            (str(first.proposal_id),),
        )

    with pytest.raises(ProposalRevisionConflictError):
        proposal_store.append_revision(
            first.proposal_id,
            second,
            expected_revision=1,
        )


def test_append_rejects_a_payload_for_another_proposal(proposal_store):
    first = proposal_revision()
    second = proposal_revision(created_at=LATER)

    proposal_store.create_proposal(first)
    proposal_store.create_proposal(second)

    payload_for_second = proposal_revision(
        proposal_id=second.proposal_id,
        revision=2,
    )

    with pytest.raises(ProposalIdentityMismatchError):
        proposal_store.append_revision(
            first.proposal_id,
            payload_for_second,
            expected_revision=1,
        )

    assert proposal_store.get_proposal(first.proposal_id).current_revision == 1
    assert proposal_store.get_proposal(second.proposal_id).current_revision == 1
    assert len(proposal_store.get_history(first.proposal_id)) == 1
    assert len(proposal_store.get_history(second.proposal_id)) == 1

    # Identity mismatch is reported before a lookup, even for a missing target.
    with pytest.raises(ProposalIdentityMismatchError):
        proposal_store.append_revision(uuid4(), first, expected_revision=1)

    # Control: the same payload appended to its own proposal succeeds.
    proposal_store.append_revision(
        second.proposal_id,
        payload_for_second,
        expected_revision=1,
    )

    assert proposal_store.get_proposal(second.proposal_id).current_revision == 2
    assert len(proposal_store.get_history(second.proposal_id)) == 2


def test_revision_number_must_follow_expected(proposal_store):
    first = proposal_revision()
    proposal_store.create_proposal(first)

    skipped = proposal_revision(proposal_id=first.proposal_id, revision=3)

    with pytest.raises(ProposalRevisionConflictError):
        proposal_store.append_revision(first.proposal_id, skipped, expected_revision=1)

    assert proposal_store.get_proposal(first.proposal_id).current_revision == 1


def test_append_to_non_draft_is_rejected(project_store, proposal_store):
    first = proposal_revision()
    proposal_store.create_proposal(first)

    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE change_proposals
            SET status = 'applied'
            WHERE id = ?
            """,
            (str(first.proposal_id),),
        )

    second = proposal_revision(proposal_id=first.proposal_id, revision=2)

    with pytest.raises(ProposalStateError):
        proposal_store.append_revision(first.proposal_id, second, expected_revision=1)

    assert proposal_store.get_proposal(first.proposal_id).current_revision == 1


def test_failed_append_rolls_back_atomically(project_store, proposal_store):
    first = proposal_revision()
    proposal_store.create_proposal(first)

    with project_store.connect() as connection:
        connection.execute("""
            CREATE TRIGGER fail_proposal_update
            BEFORE UPDATE ON change_proposals
            BEGIN
                SELECT RAISE(ABORT, 'forced failure');
            END
        """)

    second = proposal_revision(proposal_id=first.proposal_id, revision=2)

    with pytest.raises(
        ProposalRevisionConflictError,
        match="Optimistic proposal update failed",
    ):
        proposal_store.append_revision(first.proposal_id, second, expected_revision=1)

    assert proposal_store.get_proposal(first.proposal_id).current_revision == 1
    assert proposal_store.get_history(first.proposal_id) == [first]

    with project_store.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM change_proposal_revisions"
        ).fetchone()[0]

    assert count == 1


def test_digest_is_deterministic_for_identical_payloads():
    first = proposal_revision()
    same = ProposalRevision.model_validate(first.model_dump())

    assert proposal_digest(first) == proposal_digest(same)

    changed = ProposalRevision.model_validate(
        {
            **first.model_dump(),
            "title": "Different title",
        }
    )

    assert proposal_digest(first) != proposal_digest(changed)


def test_optional_provenance_preserves_legacy_payload_and_changes_digest_when_present():
    first = proposal_revision()
    original_fields = {
        "proposal_id",
        "revision",
        "base_graph_revision",
        "title",
        "summary",
        "rationale",
        "operations",
        "open_questions",
        "created_at",
    }
    legacy_payload = json.dumps(
        first.model_dump(mode="json", include=original_fields),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    restored = ProposalRevision.model_validate_json(legacy_payload)
    assert restored.provenance is None
    assert canonical_payload(restored) == legacy_payload
    assert (
        proposal_digest(restored) == hashlib.sha256(legacy_payload.encode()).hexdigest()
    )

    traced = restored.model_copy(
        update={"provenance": ProposalProvenance(original_owner_intent="Exact wording")}
    )
    assert proposal_digest(traced) != proposal_digest(restored)


def test_stored_digest_matches_recomputation(project_store, proposal_store):
    revision = proposal_revision()
    proposal_store.create_proposal(revision)

    with project_store.connect() as connection:
        row = connection.execute(
            """
            SELECT payload, digest
            FROM change_proposal_revisions
            WHERE proposal_id = ?
            """,
            (str(revision.proposal_id),),
        ).fetchone()

    assert row["payload"] == canonical_payload(revision)
    assert row["digest"] == proposal_digest(revision)
    assert hashlib.sha256(row["payload"].encode("utf-8")).hexdigest() == row["digest"]


def test_tampered_payload_is_rejected(project_store, proposal_store):
    revision = proposal_revision()
    proposal_store.create_proposal(revision)

    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE change_proposal_revisions
            SET payload = replace(
                payload,
                'Clarify provenance',
                'Tampered provenance'
            )
            WHERE proposal_id = ?
            """,
            (str(revision.proposal_id),),
        )

    with pytest.raises(ProposalIntegrityError):
        proposal_store.get_revision(revision.proposal_id, 1)

    with pytest.raises(ProposalIntegrityError):
        proposal_store.get_history(revision.proposal_id)


def test_missing_proposal_is_reported(proposal_store):
    missing = uuid4()

    with pytest.raises(ProposalNotFoundError):
        proposal_store.get_proposal(missing)

    with pytest.raises(ProposalNotFoundError):
        proposal_store.get_revision(missing, 1)

    with pytest.raises(ProposalNotFoundError):
        proposal_store.get_history(missing)


def test_list_proposals_filters_and_orders_deterministically(
    project_store, proposal_store
):
    first = proposal_revision(created_at=CREATED_AT)
    second = proposal_revision(created_at=LATER)

    proposal_store.create_proposal(first)
    proposal_store.create_proposal(second)

    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE change_proposals
            SET status = 'applied'
            WHERE id = ?
            """,
            (str(second.proposal_id),),
        )

    assert proposal_store.list_proposals() == [
        proposal_store.get_proposal(first.proposal_id),
        proposal_store.get_proposal(second.proposal_id),
    ]

    assert [
        proposal.id for proposal in proposal_store.list_proposals(ProposalStatus.DRAFT)
    ] == [first.proposal_id]

    assert [
        proposal.id
        for proposal in proposal_store.list_proposals(ProposalStatus.APPLIED)
    ] == [second.proposal_id]

    assert proposal_store.list_proposals(ProposalStatus.WITHDRAWN) == []


def test_proposal_writes_do_not_touch_engineering_graph(
    project_store,
    proposal_store,
):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)

    requirement_record = requirement()
    story = UserStory(
        id=uuid4(),
        revision=1,
        title="Review business information",
        actor="Business owner",
        need="Review discovered information",
        benefit="Ensure information is accurate",
    )

    knowledge.append_revision(requirement_record, expected_revision=0)
    knowledge.append_revision(story, expected_revision=0)
    relationships.add_relationship(
        Relationship(
            id=uuid4(),
            source=RecordReference(id=story.id, kind=RecordKind.STORY),
            target=RecordReference(
                id=requirement_record.id,
                kind=RecordKind.REQUIREMENT,
            ),
            kind=RelationshipKind.SATISFIES,
        )
    )

    before = snapshot(project_store.database_path)

    assert before["graph_revision"] == 3

    first = proposal_revision()
    proposal_store.create_proposal(first)

    second = proposal_revision(proposal_id=first.proposal_id, revision=2)
    proposal_store.append_revision(first.proposal_id, second, expected_revision=1)

    after = snapshot(project_store.database_path)

    for key in ("graph_revision", "records", "revisions", "relationships"):
        assert after[key] == before[key]

    assert project_store.get_summary().graph_revision == 3


@pytest.mark.anyio
async def test_existing_tools_still_work_after_proposal_writes(
    project_store,
    proposal_store,
):
    revision = proposal_revision()
    proposal_store.create_proposal(revision)

    second = proposal_revision(proposal_id=revision.proposal_id, revision=2)
    proposal_store.append_revision(revision.proposal_id, second, expected_revision=1)

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        tool_names = {tool.name for tool in tools.tools}

        assert {
            "get_project_summary",
            "get_record",
            "list_records",
            "search_records",
            "get_record_history",
            "get_relationships",
            "get_story",
            "analyze_impact",
        } <= tool_names

        result = await client.call_tool("get_project_summary", {})

        assert not result.is_error
        assert result.structured_content["graph_revision"] == 0
