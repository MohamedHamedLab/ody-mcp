from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    RecordKind,
    Requirement,
    RequirementKind,
)
from ody_mcp.domain.proposals import (
    AddRelationship,
    Approval,
    ChangeOperation,
    ChangeProposal,
    CreateRecord,
    OpenQuestion,
    OperationKind,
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

CREATED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def requirement(record_id: UUID | None = None, revision: int = 1) -> Requirement:
    return Requirement(
        id=record_id or uuid4(),
        revision=revision,
        title="Corrections preserve provenance",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Owners can correct business information.",
    )


def behavior(record_id: UUID | None = None) -> Behavior:
    return Behavior(
        id=record_id or uuid4(),
        revision=1,
        title="Correction audit trail",
        statement="Corrected values record their predecessor.",
        acceptance_criteria=(
            AcceptanceCriterion(
                id=uuid4(),
                statement="The previous value is retained.",
            ),
        ),
    )


def relationship(
    relationship_id: UUID | None = None,
    source_id: UUID | None = None,
    target_id: UUID | None = None,
) -> Relationship:
    return Relationship(
        id=relationship_id or uuid4(),
        source=RecordReference(
            id=source_id or uuid4(),
            kind=RecordKind.REQUIREMENT,
        ),
        target=RecordReference(
            id=target_id or uuid4(),
            kind=RecordKind.REQUIREMENT,
        ),
        kind=RelationshipKind.DEPENDS_ON,
    )


def proposal_payload(operations, **overrides):
    payload = {
        "proposal_id": uuid4(),
        "revision": 1,
        "base_graph_revision": 3,
        "title": "Clarify provenance",
        "summary": "Add a provenance requirement.",
        "rationale": "Corrections must remain traceable.",
        "operations": operations,
        "created_at": CREATED_AT,
    }
    payload.update(overrides)

    return payload


def raw_requirement(record_id: UUID, revision: int = 1) -> dict:
    return {
        "id": record_id,
        "revision": revision,
        "title": "Corrections preserve provenance",
        "kind": "requirement",
        "requirement_kind": "functional",
        "statement": "Owners can correct business information.",
    }


def raw_behavior(record_id: UUID, revision: int = 2) -> dict:
    return {
        "id": record_id,
        "revision": revision,
        "title": "Correction audit trail",
        "kind": "behavior",
        "statement": "Corrected values record their predecessor.",
        "acceptance_criteria": [
            {
                "id": uuid4(),
                "statement": "The previous value is retained.",
            },
        ],
    }


def raw_add_relationship(relationship_id: UUID) -> dict:
    return {
        "operation": "add_relationship",
        "relationship": {
            "id": relationship_id,
            "source": {
                "id": uuid4(),
                "kind": "requirement",
            },
            "target": {
                "id": uuid4(),
                "kind": "requirement",
            },
            "kind": "depends_on",
        },
    }


def raw_create_record(record_id: UUID | None = None) -> dict:
    return {
        "operation": "create_record",
        "record": raw_requirement(record_id or uuid4()),
    }


def raw_revise_record(record_id: UUID | None = None) -> dict:
    return {
        "operation": "revise_record",
        "expected_revision": 1,
        "record": raw_behavior(record_id or uuid4(), revision=2),
    }


def raw_retire_relationship(relationship_id: UUID | None = None) -> dict:
    return {
        "operation": "retire_relationship",
        "relationship_id": relationship_id or uuid4(),
    }


def test_proposal_status_covers_the_lifecycle():
    assert {status.value for status in ProposalStatus} == {
        "draft",
        "applied",
        "withdrawn",
    }


def test_operation_kinds_name_every_change():
    assert {kind.value for kind in OperationKind} == {
        "create_record",
        "revise_record",
        "add_relationship",
        "retire_relationship",
    }


def test_create_record_accepts_a_first_revision():
    record = requirement()

    operation = CreateRecord(record=record)

    assert operation.operation == OperationKind.CREATE_RECORD
    assert operation.record.id == record.id


def test_create_record_rejects_a_later_revision():
    with pytest.raises(ValidationError, match="must start at revision 1"):
        CreateRecord(record=requirement(revision=2))


def test_revise_record_accepts_the_expected_revision():
    record_id = uuid4()

    operation = ReviseRecord(
        expected_revision=1,
        record=requirement(record_id=record_id, revision=2),
    )

    assert operation.operation == OperationKind.REVISE_RECORD
    assert operation.record.revision == operation.expected_revision + 1


def test_revise_record_rejects_a_mismatched_revision():
    with pytest.raises(ValidationError, match="increment the expected revision"):
        ReviseRecord(
            expected_revision=1,
            record=requirement(revision=3),
        )


def test_add_relationship_accepts_a_relationship():
    edge = relationship()

    operation = AddRelationship(relationship=edge)

    assert operation.operation == OperationKind.ADD_RELATIONSHIP
    assert operation.relationship.id == edge.id


def test_add_relationship_rejects_an_invalid_relationship():
    reference = RecordReference(id=uuid4(), kind=RecordKind.BEHAVIOR)

    with pytest.raises(ValidationError):
        AddRelationship(
            relationship=Relationship(
                id=uuid4(),
                source=reference,
                target=reference,
                kind=RelationshipKind.DEPENDS_ON,
            )
        )


def test_retire_relationship_carries_the_relationship_identity():
    relationship_id = uuid4()

    operation = RetireRelationship(relationship_id=relationship_id)

    assert operation.operation == OperationKind.RETIRE_RELATIONSHIP
    assert operation.relationship_id == relationship_id


def test_retire_relationship_rejects_a_non_uuid_identity():
    with pytest.raises(ValidationError):
        RetireRelationship(relationship_id="not-a-uuid")


def test_operation_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        CreateRecord(record=requirement(), target="unexpected")


def test_proposal_revision_parses_mixed_operations_from_raw_data():
    created_id = uuid4()
    revised_id = uuid4()
    added_id = uuid4()
    retired_id = uuid4()

    revision = ProposalRevision.model_validate(
        proposal_payload(
            operations=[
                {
                    "operation": "create_record",
                    "record": raw_requirement(created_id),
                },
                {
                    "operation": "revise_record",
                    "expected_revision": 1,
                    "record": raw_behavior(revised_id, revision=2),
                },
                raw_add_relationship(added_id),
                {
                    "operation": "retire_relationship",
                    "relationship_id": retired_id,
                },
            ],
        )
    )

    assert [type(operation) for operation in revision.operations] == [
        CreateRecord,
        ReviseRecord,
        AddRelationship,
        RetireRelationship,
    ]
    assert revision.operations[0].record.id == created_id
    assert revision.operations[1].operation == OperationKind.REVISE_RECORD
    assert revision.operations[2].relationship.id == added_id
    assert revision.operations[3].relationship_id == retired_id


def test_change_operation_discriminator_round_trips():
    adapter = TypeAdapter(ChangeOperation)
    payload = {
        "operation": "add_relationship",
        "relationship": {
            "id": uuid4(),
            "source": {
                "id": uuid4(),
                "kind": "requirement",
            },
            "target": {
                "id": uuid4(),
                "kind": "requirement",
            },
            "kind": "depends_on",
        },
    }

    operation = adapter.validate_python(payload)

    assert isinstance(operation, AddRelationship)

    round_tripped = adapter.validate_python(adapter.dump_python(operation))

    assert type(round_tripped) is AddRelationship


@pytest.mark.parametrize(
    ("payload", "operation", "expected_type"),
    [
        (raw_create_record(), "create_record", CreateRecord),
        (raw_revise_record(), "revise_record", ReviseRecord),
        (raw_add_relationship(uuid4()), "add_relationship", AddRelationship),
        (raw_retire_relationship(), "retire_relationship", RetireRelationship),
    ],
)
def test_change_operation_serialises_the_discriminator_to_json(
    payload,
    operation,
    expected_type,
):
    adapter = TypeAdapter(ChangeOperation)

    validated = adapter.validate_python(payload)
    dumped = adapter.dump_json(validated)

    assert f'"operation":"{operation}"'.encode() in dumped

    restored = adapter.validate_json(dumped)

    assert type(restored) is expected_type
    assert restored == validated


def test_proposal_revision_round_trips_through_json():
    revision = ProposalRevision.model_validate(
        proposal_payload(
            operations=[
                raw_create_record(),
                raw_revise_record(),
                raw_add_relationship(uuid4()),
                raw_retire_relationship(),
            ],
        )
    )

    restored = ProposalRevision.model_validate_json(revision.model_dump_json())

    assert restored == revision
    assert [type(operation) for operation in restored.operations] == [
        CreateRecord,
        ReviseRecord,
        AddRelationship,
        RetireRelationship,
    ]


def test_proposal_revision_rejects_the_same_record_in_two_operations():
    record_id = uuid4()

    with pytest.raises(ValidationError, match="may only be changed once"):
        ProposalRevision.model_validate(
            proposal_payload(
                operations=[
                    {
                        "operation": "create_record",
                        "record": raw_requirement(record_id),
                    },
                    {
                        "operation": "revise_record",
                        "expected_revision": 1,
                        "record": raw_behavior(record_id, revision=2),
                    },
                ],
            )
        )


def test_proposal_revision_rejects_a_duplicate_relationship_identity():
    relationship_id = uuid4()

    with pytest.raises(ValidationError, match="may only change once"):
        ProposalRevision.model_validate(
            proposal_payload(
                operations=[
                    raw_add_relationship(relationship_id),
                    {
                        "operation": "retire_relationship",
                        "relationship_id": relationship_id,
                    },
                ],
            )
        )


def test_proposal_revision_rejects_duplicate_relationship_additions():
    relationship_id = uuid4()

    with pytest.raises(ValidationError, match="may only change once"):
        ProposalRevision.model_validate(
            proposal_payload(
                operations=[
                    raw_add_relationship(relationship_id),
                    raw_add_relationship(relationship_id),
                ],
            )
        )


def test_proposal_revision_rejects_duplicate_open_question_identities():
    question_id = uuid4()

    with pytest.raises(ValidationError, match="Open question IDs must be unique"):
        ProposalRevision.model_validate(
            proposal_payload(
                operations=[
                    {
                        "operation": "create_record",
                        "record": raw_requirement(uuid4()),
                    },
                ],
                open_questions=[
                    {
                        "id": question_id,
                        "question": "Which owner approves corrections?",
                    },
                    {
                        "id": question_id,
                        "question": "Is provenance retained indefinitely?",
                    },
                ],
            )
        )


def test_proposal_revision_accepts_unique_open_questions():
    revision = ProposalRevision.model_validate(
        proposal_payload(
            operations=[
                {
                    "operation": "create_record",
                    "record": raw_requirement(uuid4()),
                },
            ],
            open_questions=[
                {
                    "id": uuid4(),
                    "question": "Which owner approves corrections?",
                    "blocking": False,
                },
                {
                    "id": uuid4(),
                    "question": "Is provenance retained indefinitely?",
                },
            ],
        )
    )

    assert len(revision.open_questions) == 2
    assert revision.has_blocking_questions is True


def test_proposal_revision_without_blocking_questions():
    revision = ProposalRevision.model_validate(
        proposal_payload(
            operations=[
                {
                    "operation": "create_record",
                    "record": raw_requirement(uuid4()),
                },
            ],
            open_questions=[
                OpenQuestion(
                    id=uuid4(),
                    question="Which owner approves corrections?",
                    blocking=False,
                ),
            ],
        )
    )

    assert revision.has_blocking_questions is False


def test_proposal_revision_requires_at_least_one_operation():
    with pytest.raises(ValidationError):
        ProposalRevision.model_validate(proposal_payload(operations=[]))


def test_open_question_defaults_to_blocking():
    question = OpenQuestion(id=uuid4(), question="Who accepts this change?")

    assert question.blocking is True


def test_change_proposal_holds_its_current_revision():
    proposal = ChangeProposal(
        id=uuid4(),
        status=ProposalStatus.DRAFT,
        current_revision=2,
        created_at=CREATED_AT,
    )

    assert proposal.status == ProposalStatus.DRAFT
    assert proposal.current_revision == 2


def test_approval_accepts_a_sha256_digest():
    approval = Approval(
        id=uuid4(),
        proposal_id=uuid4(),
        proposal_revision=2,
        proposal_digest="a" * 64,
        approved_by="Engineering Lead",
        approved_at=CREATED_AT,
        base_graph_revision=3,
        applied_graph_revision=4,
    )

    assert approval.proposal_digest == "a" * 64


@pytest.mark.parametrize(
    "digest",
    [
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "g" * 64,
        "not-a-digest",
    ],
)
def test_approval_rejects_a_malformed_digest(digest):
    with pytest.raises(ValidationError):
        Approval(
            id=uuid4(),
            proposal_id=uuid4(),
            proposal_revision=1,
            proposal_digest=digest,
            approved_by="Engineering Lead",
            approved_at=CREATED_AT,
            base_graph_revision=0,
            applied_graph_revision=1,
        )


def test_approval_rejects_a_graph_revision_gap():
    with pytest.raises(ValidationError, match="advances the graph by one revision"):
        Approval(
            id=uuid4(),
            proposal_id=uuid4(),
            proposal_revision=1,
            proposal_digest="b" * 64,
            approved_by="Engineering Lead",
            approved_at=CREATED_AT,
            base_graph_revision=3,
            applied_graph_revision=5,
        )


def test_frozen_models_reject_mutation():
    question = OpenQuestion(id=uuid4(), question="Who accepts this change?")

    with pytest.raises(ValidationError):
        question.blocking = False
