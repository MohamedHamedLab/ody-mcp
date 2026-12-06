import unicodedata
from uuid import uuid4

import pytest

from ody_mcp.application.queries import (
    EngineeringQueries,
    QueryError,
)
from ody_mcp.domain.knowledge import (
    RecordKind,
    Requirement,
    RequirementKind,
)
from ody_mcp.knowledge_store import KnowledgeStore

UNICODE_SEARCH_QUERIES = [
    "étagère",
    "ÉTAGÈRE",
    unicodedata.normalize("NFD", "Étagère"),
]


def test_list_empty_graph(project_store):
    queries = EngineeringQueries(project_store)

    result = queries.list_records()

    assert result.records == []
    assert result.total == 0
    assert result.graph_revision == 0


def test_list_records_by_kind(project_store, graph):
    queries = EngineeringQueries(project_store)

    result = queries.list_records(RecordKind.REQUIREMENT)

    assert result.total == 1
    assert result.records == [graph[0]]


def test_pagination(project_store, graph):
    queries = EngineeringQueries(project_store)

    first = queries.list_records(
        limit=2,
        offset=0,
    )

    second = queries.list_records(
        limit=2,
        offset=2,
    )

    assert first.total == 4
    assert second.total == 4

    assert len(first.records) == 2
    assert len(second.records) == 2

    first_ids = {record.id for record in first.records}
    second_ids = {record.id for record in second.records}

    assert first_ids.isdisjoint(second_ids)


def test_search_nested_acceptance_criteria(
    project_store,
    graph,
):
    queries = EngineeringQueries(project_store)

    result = queries.search_records(
        "original provenance",
        kind=RecordKind.BEHAVIOR,
    )

    assert result.records == [graph[2]]


def test_search_is_case_insensitive(
    project_store,
    graph,
):
    queries = EngineeringQueries(project_store)

    result = queries.search_records("OWNERS MUST CONFIRM")

    assert result.records == [graph[0]]


@pytest.mark.parametrize("query", UNICODE_SEARCH_QUERIES)
def test_search_is_unicode_case_insensitive_and_normalized(project_store, query):
    record = Requirement(
        id=uuid4(),
        revision=1,
        title="Étagère booking",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Accented titles remain searchable.",
    )
    KnowledgeStore(project_store).append_revision(record, expected_revision=0)

    queries = EngineeringQueries(project_store)

    result = queries.search_records(query)

    assert [item.id for item in result.records] == [record.id]


def test_ody_casefold_udf_is_deterministic_and_registered(project_store):
    nfc = unicodedata.normalize("NFC", "Étagère")
    nfd = unicodedata.normalize("NFD", "Étagère")

    with project_store.connect() as connection:
        assert (
            connection.execute("SELECT ody_casefold(?)", (nfc,)).fetchone()[0]
            == "étagère"
        )
        assert (
            connection.execute("SELECT ody_casefold(?)", (nfd,)).fetchone()[0]
            == "étagère"
        )

        connection.execute(
            "CREATE TEMP TABLE ody_casefold_probe ("
            " value TEXT,"
            " folded TEXT GENERATED ALWAYS AS (ody_casefold(value)) STORED"
            ")"
        )
        connection.execute(
            "INSERT INTO ody_casefold_probe (value) VALUES (?)",
            ("ÉTAGÈRE",),
        )
        assert (
            connection.execute("SELECT folded FROM ody_casefold_probe").fetchone()[0]
            == "étagère"
        )

    with project_store.connect(create=True) as connection:
        assert (
            connection.execute("SELECT ody_casefold(?)", ("ÉTAGÈRE",)).fetchone()[0]
            == "étagère"
        )


def test_story_context(project_store, graph):
    requirement, story, behavior, decision = graph

    queries = EngineeringQueries(project_store)

    context = queries.get_story(story.id)

    assert context.story == story
    assert context.requirements == [requirement]
    assert context.behaviors == [behavior]
    assert context.decisions == [decision]

    assert len(context.relationships) == 4
    assert context.graph_revision == 8


def test_get_story_rejects_other_record_types(
    project_store,
    graph,
):
    queries = EngineeringQueries(project_store)

    with pytest.raises(QueryError):
        queries.get_story(graph[0].id)


def test_invalid_pagination_is_rejected(
    project_store,
):
    queries = EngineeringQueries(project_store)

    with pytest.raises(QueryError):
        queries.list_records(limit=101)


def test_empty_search_is_rejected(project_store):
    queries = EngineeringQueries(project_store)

    with pytest.raises(QueryError):
        queries.search_records(" ")


def test_queries_do_not_modify_graph(
    project_store,
    graph,
):
    queries = EngineeringQueries(project_store)

    revision = project_store.get_summary().graph_revision

    queries.list_records()
    queries.search_records("information")
    queries.get_story(graph[1].id)
    queries.get_record(graph[0].id)
    queries.get_record_history(graph[0].id)
    queries.get_relationships(graph[0].id)

    assert project_store.get_summary().graph_revision == revision
