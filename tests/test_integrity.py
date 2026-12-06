"""Row and payload consistency checks for canonical reads."""

import json
from uuid import UUID, uuid4

import pytest

from ody_mcp.application.impact import ImpactAnalyzer
from ody_mcp.application.queries import EngineeringQueries
from ody_mcp.application.record_provenance import get_record_provenance
from ody_mcp.application.verification_status import record_progress
from ody_mcp.domain.evidence import ImplementationEvidence
from ody_mcp.domain.knowledge import RecordKind, Requirement, RequirementKind
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode
from ody_mcp.evidence_store import EvidenceIntegrityError, EvidenceStore
from ody_mcp.knowledge_store import (
    KnowledgeStore,
    RecordIntegrityError,
    decode_record,
)


def load_payload(store, record_id: UUID, revision: int) -> str:
    with store.connect() as connection:
        row = connection.execute(
            """
            SELECT payload
            FROM engineering_record_revisions
            WHERE record_id = ? AND revision = ?
            """,
            (str(record_id), revision),
        ).fetchone()

    return row["payload"]


def rewrite_record_payload(
    store, record_id: UUID, stored_revision: int, **changes
) -> None:
    with store.connect() as connection:
        row = connection.execute(
            """
            SELECT payload
            FROM engineering_record_revisions
            WHERE record_id = ? AND revision = ?
            """,
            (str(record_id), stored_revision),
        ).fetchone()
        payload = json.loads(row["payload"])
        payload.update(changes)
        connection.execute(
            """
            UPDATE engineering_record_revisions
            SET payload = ?
            WHERE record_id = ? AND revision = ?
            """,
            (json.dumps(payload), str(record_id), stored_revision),
        )


def read_get_record(store, record):
    return EngineeringQueries(store).get_record(record.id)


def read_list_records(store, record):
    return EngineeringQueries(store).list_records()


def read_search_records(store, record):
    return EngineeringQueries(store).search_records("Business")


def read_history(store, record):
    return EngineeringQueries(store).get_record_history(record.id)


def read_story(store, record):
    return EngineeringQueries(store).get_story(record.id)


def read_impact(store, record):
    return ImpactAnalyzer(store).analyze(record.id)


def read_provenance(store, record):
    return get_record_provenance(store, record.id)


# graph positions: 0 requirement, 1 story, 2 behavior, 3 decision.
READ_PATHS = [
    pytest.param(read_get_record, 0, id="get_record"),
    pytest.param(read_list_records, 0, id="list_records"),
    pytest.param(read_search_records, 0, id="search_records"),
    pytest.param(read_history, 0, id="get_record_history"),
    pytest.param(read_story, 1, id="get_story"),
    pytest.param(read_impact, 0, id="analyze_impact"),
    pytest.param(read_provenance, 0, id="get_record_provenance"),
]


@pytest.mark.parametrize(("reader", "position"), READ_PATHS)
def test_record_read_rejects_embedded_identifier_mismatch(
    project_store, graph, reader, position
):
    target = graph[position]
    rewrite_record_payload(project_store, target.id, target.revision, id=str(uuid4()))

    with pytest.raises(RecordIntegrityError) as caught:
        reader(project_store, target)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.RECORD_INTEGRITY_ERROR


@pytest.mark.parametrize(("reader", "position"), READ_PATHS)
def test_record_read_rejects_embedded_kind_mismatch(
    project_store, graph, reader, position
):
    target = graph[position]
    other_kind = "story" if target.kind.value == "requirement" else "requirement"
    rewrite_record_payload(project_store, target.id, target.revision, kind=other_kind)

    with pytest.raises(RecordIntegrityError) as caught:
        reader(project_store, target)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.RECORD_INTEGRITY_ERROR


@pytest.mark.parametrize(("reader", "position"), READ_PATHS)
def test_record_read_rejects_embedded_revision_mismatch(
    project_store, graph, reader, position
):
    target = graph[position]
    rewrite_record_payload(
        project_store,
        target.id,
        target.revision,
        revision=target.revision + 1,
    )

    with pytest.raises(RecordIntegrityError) as caught:
        reader(project_store, target)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.RECORD_INTEGRITY_ERROR


def test_decode_record_rejects_each_identity_field_without_echoing_payload():
    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Business information accuracy",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Owners must confirm discovered information.",
    )
    payload = requirement.model_dump_json()

    cases = [
        (uuid4(), requirement.revision, requirement.kind.value, "id"),
        (requirement.id, requirement.revision + 1, requirement.kind.value, "revision"),
        (requirement.id, requirement.revision, "story", "kind"),
    ]

    for record_id, revision, kind, field in cases:
        with pytest.raises(RecordIntegrityError, match=field) as caught:
            decode_record(
                payload,
                record_id=record_id,
                revision=revision,
                kind=kind,
            )

        assert "Owners must confirm" not in str(caught.value)


def test_record_integrity_failure_does_not_rewrite_the_row(project_store, graph):
    requirement = graph[0]
    rewrite_record_payload(
        project_store,
        requirement.id,
        requirement.revision,
        id=str(uuid4()),
    )
    before = load_payload(project_store, requirement.id, requirement.revision)

    with pytest.raises(RecordIntegrityError):
        EngineeringQueries(project_store).get_record(requirement.id)

    after = load_payload(project_store, requirement.id, requirement.revision)
    assert after == before


def test_story_context_rejects_tampered_child_record(project_store, graph):
    behavior = graph[2]
    rewrite_record_payload(
        project_store,
        behavior.id,
        behavior.revision,
        id=str(uuid4()),
    )

    with pytest.raises(RecordIntegrityError) as caught:
        EngineeringQueries(project_store).get_story(graph[1].id)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.RECORD_INTEGRITY_ERROR


def test_impact_rejects_tampered_child_record(project_store, graph):
    behavior = graph[2]
    rewrite_record_payload(
        project_store,
        behavior.id,
        behavior.revision,
        id=str(uuid4()),
    )

    with pytest.raises(RecordIntegrityError) as caught:
        ImpactAnalyzer(project_store).analyze(graph[0].id)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.RECORD_INTEGRITY_ERROR


def add_requirement(store) -> Requirement:
    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Existing requirement",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Expose the observed result.",
    )
    KnowledgeStore(store).append_revision(requirement, expected_revision=0)
    return requirement


def add_evidence(store, requirement: Requirement) -> ImplementationEvidence:
    evidence = ImplementationEvidence(
        id=uuid4(),
        record_id=requirement.id,
        record_revision=requirement.revision,
        source_commit="a" * 40,
        implementation_paths=("src/feature.py",),
    )
    EvidenceStore(store).record(evidence)
    return evidence


def rewrite_evidence_payload(store, evidence_id: UUID, **changes) -> None:
    with store.connect() as connection:
        row = connection.execute(
            "SELECT payload FROM implementation_evidence WHERE id = ?",
            (str(evidence_id),),
        ).fetchone()
        payload = json.loads(row["payload"])
        payload.update(changes)
        connection.execute(
            "UPDATE implementation_evidence SET payload = ? WHERE id = ?",
            (json.dumps(payload), str(evidence_id)),
        )


TAMPERED_EVIDENCE_FIELDS = ["id", "record_id"]


def tampered_evidence(store, field: str) -> ImplementationEvidence:
    requirement = add_requirement(store)
    evidence = add_evidence(store, requirement)
    rewrite_evidence_payload(store, evidence.id, **{field: str(uuid4())})
    return evidence


@pytest.mark.parametrize("field", TAMPERED_EVIDENCE_FIELDS)
def test_evidence_listing_rejects_payload_identity_mismatch(project_store, field):
    evidence = tampered_evidence(project_store, field)

    with pytest.raises(EvidenceIntegrityError) as caught:
        EvidenceStore(project_store).list(evidence.record_id, None, None, 20, 0)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.EVIDENCE_INTEGRITY_ERROR


@pytest.mark.parametrize("field", TAMPERED_EVIDENCE_FIELDS)
def test_verification_status_rejects_payload_identity_mismatch(project_store, field):
    evidence = tampered_evidence(project_store, field)
    requirement = KnowledgeStore(project_store).get_record(evidence.record_id)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")

        with pytest.raises(EvidenceIntegrityError) as caught:
            record_progress(connection, requirement, evidence.source_commit, True)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.EVIDENCE_INTEGRITY_ERROR


@pytest.mark.parametrize("field", TAMPERED_EVIDENCE_FIELDS)
def test_evidence_retry_rejects_payload_identity_mismatch(project_store, field):
    requirement = add_requirement(project_store)
    evidence = add_evidence(project_store, requirement)
    rewrite_evidence_payload(project_store, evidence.id, **{field: str(uuid4())})

    with pytest.raises(EvidenceIntegrityError) as caught:
        EvidenceStore(project_store).record(evidence)

    failure = public_failure(caught.value)
    assert failure is not None
    assert failure.code is ErrorCode.EVIDENCE_INTEGRITY_ERROR


def test_valid_rows_still_read_unchanged(project_store, graph):
    requirement = graph[0]
    queries = EngineeringQueries(project_store)

    assert queries.get_record(requirement.id) == requirement
    assert queries.list_records(RecordKind.REQUIREMENT).records == [requirement]
    assert requirement in queries.search_records("Business").records
