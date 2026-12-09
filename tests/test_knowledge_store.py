from uuid import uuid4

import pytest

from ody_mcp.domain.knowledge import (
    RecordKind,
    Requirement,
    RequirementKind,
)
from ody_mcp.knowledge_store import (
    KnowledgeStore,
    KnowledgeStoreError,
    RecordNotFoundError,
    RevisionConflictError,
)
from ody_mcp.store import ProjectStore


@pytest.fixture
def project_store(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()

    store = ProjectStore(tmp_path / "engineering.sqlite3")
    store.initialize(repository, "Test Project")

    return store


@pytest.fixture
def knowledge_store(project_store):
    return KnowledgeStore(project_store)


@pytest.fixture
def requirement():
    return Requirement(
        id=uuid4(),
        revision=1,
        title="Business information accuracy",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Owners must confirm discovered information.",
    )


def test_persist_and_retrieve_record(
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    assert knowledge_store.get_record(requirement.id) == requirement


def test_preserve_revision_history(
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    revised = Requirement.model_validate(
        {
            **requirement.model_dump(),
            "revision": 2,
            "statement": ("Owners and administrators must confirm information."),
        }
    )

    knowledge_store.append_revision(
        revised,
        expected_revision=1,
    )

    assert knowledge_store.get_record(requirement.id) == revised

    assert (
        knowledge_store.get_record(
            requirement.id,
            revision=1,
        )
        == requirement
    )

    assert knowledge_store.get_history(requirement.id) == [requirement, revised]


def test_reject_stale_revision(
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    revised = Requirement.model_validate(
        {
            **requirement.model_dump(),
            "revision": 2,
        }
    )

    knowledge_store.append_revision(
        revised,
        expected_revision=1,
    )

    with pytest.raises(RevisionConflictError):
        knowledge_store.append_revision(
            revised,
            expected_revision=1,
        )

    assert len(knowledge_store.get_history(requirement.id)) == 2


def test_list_records_by_kind(
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    assert knowledge_store.list_records(RecordKind.REQUIREMENT) == [requirement]

    assert knowledge_store.list_records(RecordKind.STORY) == []


def test_missing_record_is_rejected(knowledge_store):
    with pytest.raises(RecordNotFoundError):
        knowledge_store.get_record(uuid4())


def test_successful_write_increments_graph_revision(
    project_store,
    knowledge_store,
    requirement,
):
    assert project_store.get_summary().graph_revision == 0

    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    assert project_store.get_summary().graph_revision == 1


def test_failed_write_does_not_increment_graph_revision(
    project_store,
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    with pytest.raises(RevisionConflictError):
        knowledge_store.append_revision(
            requirement,
            expected_revision=0,
        )

    assert project_store.get_summary().graph_revision == 1


def test_read_does_not_increment_graph_revision(
    project_store,
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    knowledge_store.get_record(requirement.id)
    knowledge_store.get_history(requirement.id)
    knowledge_store.list_records()

    assert project_store.get_summary().graph_revision == 1


def _attributions(project_store, record_id):
    with project_store.connect() as connection:
        return [
            (row["revision"], row["graph_revision"])
            for row in connection.execute(
                """
                SELECT revision, graph_revision
                FROM engineering_record_revisions
                WHERE record_id = ?
                ORDER BY revision ASC
                """,
                (str(record_id),),
            )
        ]


def test_append_revision_records_the_graph_revision_it_produced(
    project_store,
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(
        requirement,
        expected_revision=0,
    )

    revised = requirement.model_copy(
        update={
            "revision": 2,
            "statement": "Owners and administrators must confirm information.",
        }
    )

    knowledge_store.append_revision(
        revised,
        expected_revision=1,
    )

    assert _attributions(project_store, requirement.id) == [(1, 1), (2, 2)]
    assert project_store.get_summary().graph_revision == 2


def test_get_record_at_graph_revision_returns_the_revision_current_then(
    knowledge_store,
    requirement,
):
    second = requirement.model_copy(
        update={
            "revision": 2,
            "statement": "Owners and administrators must confirm information.",
        }
    )
    third = requirement.model_copy(
        update={
            "revision": 3,
            "statement": "Owners, administrators and auditors must confirm information.",
        }
    )

    knowledge_store.append_revision(requirement, expected_revision=0)
    knowledge_store.append_revision(second, expected_revision=1)
    knowledge_store.append_revision(third, expected_revision=2)

    assert knowledge_store.get_record(requirement.id, at_graph_revision=1) == requirement
    assert knowledge_store.get_record(requirement.id, at_graph_revision=2) == second
    assert knowledge_store.get_record(requirement.id, at_graph_revision=3) == third


def test_get_record_at_graph_revision_before_attribution_fails(
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(requirement, expected_revision=0)

    with pytest.raises(
        RecordNotFoundError,
        match="no revision at or before graph revision 0",
    ):
        knowledge_store.get_record(requirement.id, at_graph_revision=0)


def test_legacy_unattributed_revision_is_not_returned_by_an_as_of_query(
    project_store,
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(requirement, expected_revision=0)

    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE engineering_record_revisions
            SET graph_revision = NULL
            WHERE record_id = ?
            """,
            (str(requirement.id),),
        )

    assert knowledge_store.get_record(requirement.id) == requirement

    with pytest.raises(RecordNotFoundError, match="attribution is unknown"):
        knowledge_store.get_record(requirement.id, at_graph_revision=1)


def test_get_record_rejects_revision_and_at_graph_revision_together(
    knowledge_store,
    requirement,
):
    knowledge_store.append_revision(requirement, expected_revision=0)

    with pytest.raises(
        KnowledgeStoreError,
        match="Specify either revision or at_graph_revision, not both",
    ):
        knowledge_store.get_record(
            requirement.id,
            revision=1,
            at_graph_revision=1,
        )


def test_get_record_at_graph_revision_is_idempotent(
    knowledge_store,
    requirement,
):
    revised = requirement.model_copy(
        update={
            "revision": 2,
            "statement": "Owners and administrators must confirm information.",
        }
    )

    knowledge_store.append_revision(requirement, expected_revision=0)
    knowledge_store.append_revision(revised, expected_revision=1)

    first = knowledge_store.get_record(requirement.id, at_graph_revision=1)
    second = knowledge_store.get_record(requirement.id, at_graph_revision=1)

    assert first == second == requirement


def test_get_record_without_as_of_revision_is_unchanged(
    knowledge_store,
    requirement,
):
    revised = requirement.model_copy(
        update={
            "revision": 2,
            "statement": "Owners and administrators must confirm information.",
        }
    )

    knowledge_store.append_revision(requirement, expected_revision=0)
    knowledge_store.append_revision(revised, expected_revision=1)

    assert knowledge_store.get_record(requirement.id) == revised
    assert knowledge_store.get_record(requirement.id, revision=1) == requirement
