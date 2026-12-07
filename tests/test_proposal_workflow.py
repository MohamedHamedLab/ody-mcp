from datetime import UTC, datetime
from uuid import uuid4

import pytest
from mcp import Client
from pydantic import ValidationError

from ody_mcp.application.proposal_workflow import (
    IssueCode,
    ProposalExecutionError,
    ProposalValidator,
    apply_change_operations,
)
from ody_mcp.domain.knowledge import (
    Decision,
    DecisionOption,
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
    RetireRelationship,
    ReviseRecord,
)
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.proposal_store import ProposalStore
from ody_mcp.relationship_store import (
    DuplicateRelationshipError,
    RelationshipNotActiveError,
    RelationshipStore,
)
from ody_mcp.relationship_store import (
    retire_relationship as retire_relationship_at_revision,
)
from ody_mcp.server import build_server

CREATED_AT = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)


@pytest.fixture
def proposal_store(project_store):
    return ProposalStore(project_store)


@pytest.fixture
def validator(project_store):
    return ProposalValidator(project_store)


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


def depends_on(source: Requirement, target: Requirement) -> Relationship:
    return Relationship(
        id=uuid4(),
        source=RecordReference(id=source.id, kind=source.kind),
        target=RecordReference(id=target.id, kind=target.kind),
        kind=RelationshipKind.DEPENDS_ON,
    )


def decision() -> Decision:
    first = DecisionOption(id=uuid4(), description="Preserve history.")
    second = DecisionOption(id=uuid4(), description="Replace information.")
    return Decision(
        id=uuid4(),
        revision=1,
        title="Correction policy",
        question="How should corrections be stored?",
        options=(first, second),
        selected_option_id=second.id,
        rationale="Owner requirements.",
    )


def constrains(source: Decision, target: Requirement) -> Relationship:
    return Relationship(
        id=uuid4(),
        source=RecordReference(id=source.id, kind=source.kind),
        target=RecordReference(id=target.id, kind=target.kind),
        kind=RelationshipKind.CONSTRAINS,
    )


def revised(record, **changes):
    return type(record).model_validate(
        {
            **record.model_dump(),
            **changes,
        }
    )


def make_revision(
    project_store,
    operations,
    *,
    base_graph_revision=None,
    open_questions=(),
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


def apply(project_store, revision: ProposalRevision) -> int:
    with project_store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        return apply_change_operations(connection, revision.operations)


def snapshot(project_store) -> dict:
    with project_store.connect() as connection:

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
        }


def latest_record(knowledge, record_id):
    return knowledge.get_record(record_id)


def relationship_row(project_store, relationship_id):
    with project_store.connect() as connection:
        return connection.execute(
            """
            SELECT introduced_at_revision, retired_at_revision
            FROM engineering_relationships
            WHERE id = ?
            """,
            (str(relationship_id),),
        ).fetchone()


def issue_codes(result) -> list[str]:
    return [issue.code.value for issue in result.issues]


def test_valid_proposal_applies_all_operation_kinds(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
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
    added = depends_on(created, base)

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

    before = snapshot(project_store)
    result = validator.validate(revision.proposal_id, 1)

    assert result.structurally_applicable
    assert not result.stale
    assert result.engineering_integrity_ok
    assert result.issues == ()
    assert result.blocking_questions == ()
    assert snapshot(project_store) == before

    assert apply(project_store, revision) == 4

    assert project_store.get_summary().graph_revision == 4
    assert latest_record(knowledge, base.id) == revised
    assert latest_record(knowledge, created.id) == created

    assert tuple(relationship_row(project_store, retired.id)) == (3, 4)
    assert tuple(relationship_row(project_store, added.id)) == (4, None)


def test_relationship_may_reference_records_created_in_same_proposal(
    project_store,
    proposal_store,
    validator,
):
    first = requirement("First")
    second = requirement("Second")

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                CreateRecord(record=first),
                CreateRecord(record=second),
                AddRelationship(relationship=depends_on(second, first)),
            ),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.structurally_applicable
    assert result.issues == ()

    apply(project_store, revision)

    row = relationship_row(project_store, revision.operations[2].relationship.id)

    assert tuple(row) == (1, None)


def test_execution_order_is_fixed_not_payload_order(
    project_store,
    proposal_store,
    validator,
):
    source = requirement("Source")
    target = requirement("Target")
    relationship = depends_on(source, target)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                AddRelationship(relationship=relationship),
                CreateRecord(record=source),
                CreateRecord(record=target),
            ),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.structurally_applicable
    assert result.issues == ()

    apply(project_store, revision)

    assert tuple(relationship_row(project_store, relationship.id)) == (1, None)


def test_existing_record_revision_conflict_is_reported(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    record = requirement()
    knowledge.append_revision(record, expected_revision=0)

    revised = Requirement.model_validate({**record.model_dump(), "revision": 2})
    knowledge.append_revision(revised, expected_revision=1)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (ReviseRecord(expected_revision=1, record=revised),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [
        IssueCode.TOUCHED_RECORD_MOVED.value,
        IssueCode.RECORD_REVISION_CONFLICT.value,
    ]


def test_record_kind_change_is_reported(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    record = requirement()
    knowledge.append_revision(record, expected_revision=0)

    replacement = UserStory(
        id=record.id,
        revision=2,
        title="Rewrite as a story",
        actor="Business owner",
        need="Rewrite the record",
        benefit="Show the conflict",
    )

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (ReviseRecord(expected_revision=1, record=replacement),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.RECORD_KIND_CHANGE.value]


def test_duplicate_record_identity_is_reported(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    record = requirement()
    knowledge.append_revision(record, expected_revision=0)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement(record_id=record.id)),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [
        IssueCode.CREATED_RECORD_EXISTS.value,
        IssueCode.DUPLICATE_RECORD_IDENTITY.value,
    ]


def test_missing_relationship_endpoint_is_reported(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    story_record = story()
    knowledge.append_revision(story_record, expected_revision=0)

    relationship = Relationship(
        id=uuid4(),
        source=RecordReference(
            id=story_record.id,
            kind=RecordKind.STORY,
        ),
        target=RecordReference(
            id=uuid4(),
            kind=RecordKind.REQUIREMENT,
        ),
        kind=RelationshipKind.SATISFIES,
    )

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (AddRelationship(relationship=relationship),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.MISSING_RELATIONSHIP_ENDPOINT.value]


def test_endpoint_kind_mismatch_is_reported(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    requirement_record = requirement()
    story_record = story()

    knowledge.append_revision(requirement_record, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)

    relationship = Relationship(
        id=uuid4(),
        source=RecordReference(
            id=requirement_record.id,
            kind=RecordKind.BEHAVIOR,
        ),
        target=RecordReference(
            id=story_record.id,
            kind=RecordKind.STORY,
        ),
        kind=RelationshipKind.BELONGS_TO,
    )

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (AddRelationship(relationship=relationship),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.ENDPOINT_KIND_MISMATCH.value]


def test_duplicate_active_relationship_is_reported(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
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
                AddRelationship(
                    relationship=satisfies(story_record, base),
                ),
            ),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [
        IssueCode.RELATIONSHIP_STATE_CHANGED.value,
        IssueCode.DUPLICATE_ACTIVE_RELATIONSHIP.value,
    ]


def test_dependency_cycle_is_reported(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    first = requirement("First")
    second = requirement("Second")
    knowledge.append_revision(first, expected_revision=0)
    knowledge.append_revision(second, expected_revision=0)
    relationships.add_relationship(depends_on(first, second))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (AddRelationship(relationship=depends_on(second, first)),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.DEPENDENCY_CYCLE.value]


def test_retiring_a_missing_relationship_is_reported(
    project_store,
    proposal_store,
    validator,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (RetireRelationship(relationship_id=uuid4()),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [
        IssueCode.RELATIONSHIP_STATE_CHANGED.value,
        IssueCode.RETIREMENT_MISSING.value,
    ]


def test_retiring_an_inactive_relationship_is_reported(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)

    stored = relationships.add_relationship(satisfies(story_record, base))
    relationships.retire_relationship(stored.id)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (RetireRelationship(relationship_id=stored.id),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [
        IssueCode.RELATIONSHIP_STATE_CHANGED.value,
        IssueCode.RETIREMENT_INACTIVE.value,
    ]


def test_replacing_an_active_relationship_in_one_proposal(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)

    retired = relationships.add_relationship(satisfies(story_record, base))
    replacement = satisfies(story_record, base)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                AddRelationship(relationship=replacement),
                RetireRelationship(relationship_id=retired.id),
            ),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.structurally_applicable
    assert result.issues == ()

    assert apply(project_store, revision) == 4

    assert tuple(relationship_row(project_store, retired.id)) == (3, 4)
    assert tuple(relationship_row(project_store, replacement.id)) == (4, None)


def test_stale_proposal_revision_is_reported(
    project_store,
    proposal_store,
    validator,
):
    first = make_revision(
        project_store,
        (CreateRecord(record=requirement("First")),),
    )
    proposal_store.create_proposal(first)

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

    result = validator.validate(first.proposal_id, 1)

    assert result.stale
    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.REVISION_NOT_CURRENT.value]


def test_stale_revision_is_not_simulated(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    existing = requirement()
    knowledge.append_revision(existing, expected_revision=0)

    first = make_revision(
        project_store,
        (
            CreateRecord(
                record=requirement(record_id=existing.id),
            ),
        ),
    )
    proposal_store.create_proposal(first)

    second = ProposalRevision(
        proposal_id=first.proposal_id,
        revision=2,
        base_graph_revision=first.base_graph_revision,
        title="Second revision",
        summary="Add a distinct record.",
        rationale="Replace the conflicting operation.",
        operations=(CreateRecord(record=requirement("Second")),),
        created_at=CREATED_AT,
    )
    proposal_store.append_revision(
        first.proposal_id,
        second,
        expected_revision=1,
    )

    result = validator.validate(first.proposal_id, 1)

    assert result.stale
    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.REVISION_NOT_CURRENT.value]


def test_executor_rejects_empty_operations(project_store):
    before = project_store.get_summary().graph_revision

    with project_store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        with pytest.raises(ProposalExecutionError):
            apply_change_operations(connection, ())

        connection.rollback()

    assert project_store.get_summary().graph_revision == before


def test_invalid_relationship_pair_cannot_be_constructed():
    first = requirement()
    second = requirement()

    with pytest.raises(ValidationError):
        Relationship(
            id=uuid4(),
            source=RecordReference(
                id=first.id,
                kind=RecordKind.REQUIREMENT,
            ),
            target=RecordReference(
                id=second.id,
                kind=RecordKind.REQUIREMENT,
            ),
            kind=RelationshipKind.SATISFIES,
        )


def test_unrelated_graph_change_does_not_make_a_proposal_stale(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement("Proposed")),),
        ),
    )

    knowledge.append_revision(
        requirement("Concurrent"),
        expected_revision=0,
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.structurally_applicable
    assert not result.stale
    assert result.eligible_for_approval
    assert result.issues == ()


def test_moved_revised_record_is_stale_and_names_the_record(
    project_store,
    knowledge,
    proposal_store,
    validator,
):
    base = requirement()
    knowledge.append_revision(base, expected_revision=0)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                ReviseRecord(
                    expected_revision=1,
                    record=revised(base, revision=2, statement="Proposed correction."),
                ),
            ),
        ),
    )

    knowledge.append_revision(
        revised(base, revision=2, statement="Concurrent correction."),
        expected_revision=1,
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.stale
    assert not result.eligible_for_approval
    assert IssueCode.TOUCHED_RECORD_MOVED.value in issue_codes(result)
    issue = next(issue for issue in result.issues if issue.code is IssueCode.TOUCHED_RECORD_MOVED)
    assert issue.record_id == base.id


def test_changed_constraining_decision_makes_a_touched_record_stale(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement()
    constraining = decision()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(constraining, expected_revision=0)
    relationships.add_relationship(constrains(constraining, base))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                ReviseRecord(
                    expected_revision=1,
                    record=revised(base, revision=2, statement="Proposed correction."),
                ),
            ),
        ),
    )

    knowledge.append_revision(
        revised(constraining, revision=2, rationale="Owner changed the policy."),
        expected_revision=1,
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.stale
    assert IssueCode.CONSTRAINING_DECISION_CHANGED.value in issue_codes(result)
    issue = next(
        issue for issue in result.issues if issue.code is IssueCode.CONSTRAINING_DECISION_CHANGED
    )
    assert issue.decision_id == constraining.id
    assert issue.record_id == base.id


def test_unchanged_constraining_decision_is_not_stale(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement()
    constraining = decision()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(constraining, expected_revision=0)
    relationships.add_relationship(constrains(constraining, base))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                ReviseRecord(
                    expected_revision=1,
                    record=revised(base, revision=2, statement="Proposed correction."),
                ),
            ),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.stale
    assert result.structurally_applicable
    assert result.issues == ()


def test_changed_decision_constraining_an_untouched_record_is_not_stale(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    touched = requirement("Touched")
    untouched = requirement("Untouched")
    constraining = decision()
    knowledge.append_revision(touched, expected_revision=0)
    knowledge.append_revision(untouched, expected_revision=0)
    knowledge.append_revision(constraining, expected_revision=0)
    relationships.add_relationship(constrains(constraining, untouched))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                ReviseRecord(
                    expected_revision=1,
                    record=revised(touched, revision=2, statement="Proposed correction."),
                ),
            ),
        ),
    )

    knowledge.append_revision(
        revised(constraining, revision=2, rationale="Owner changed the policy."),
        expected_revision=1,
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.stale
    assert result.structurally_applicable
    assert result.issues == ()


def test_already_active_added_relationship_is_stale(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)
    relationships.add_relationship(satisfies(story_record, base))

    added = satisfies(story_record, base)
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (AddRelationship(relationship=added),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.stale
    assert IssueCode.RELATIONSHIP_STATE_CHANGED.value in issue_codes(result)
    issue = next(
        issue for issue in result.issues if issue.code is IssueCode.RELATIONSHIP_STATE_CHANGED
    )
    assert issue.relationship_id == added.id


def test_already_retired_relationship_is_stale(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)
    stored = relationships.add_relationship(satisfies(story_record, base))
    relationships.retire_relationship(stored.id)

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (RetireRelationship(relationship_id=stored.id),),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.stale
    assert IssueCode.RELATIONSHIP_STATE_CHANGED.value in issue_codes(result)
    issue = next(
        issue for issue in result.issues if issue.code is IssueCode.RELATIONSHIP_STATE_CHANGED
    )
    assert issue.relationship_id == stored.id


def test_incident_relationship_retired_elsewhere_is_stale(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement("Base")
    other = requirement("Other")
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(other, expected_revision=0)
    incident = relationships.add_relationship(depends_on(base, other))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                ReviseRecord(
                    expected_revision=1,
                    record=revised(base, revision=2, statement="Proposed correction."),
                ),
            ),
        ),
    )

    relationships.retire_relationship(incident.id)

    result = validator.validate(revision.proposal_id, 1)

    assert result.stale
    assert IssueCode.INCIDENT_RELATIONSHIP_RETIRED.value in issue_codes(result)
    issue = next(
        issue for issue in result.issues if issue.code is IssueCode.INCIDENT_RELATIONSHIP_RETIRED
    )
    assert issue.relationship_id == incident.id
    assert issue.record_id == base.id


def test_proposal_retiring_its_own_incident_relationship_is_not_flagged_by_rule_five(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement("Base")
    other = requirement("Other")
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(other, expected_revision=0)
    incident = relationships.add_relationship(depends_on(base, other))

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                ReviseRecord(
                    expected_revision=1,
                    record=revised(base, revision=2, statement="Proposed correction."),
                ),
                RetireRelationship(relationship_id=incident.id),
            ),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.stale
    assert result.structurally_applicable
    assert result.issues == ()


def test_invalid_stored_digest_is_reported(
    project_store,
    proposal_store,
    validator,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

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

    result = validator.validate(revision.proposal_id, 1)

    assert not result.engineering_integrity_ok
    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.PAYLOAD_INTEGRITY.value]


def test_blocking_questions_are_reported_without_blocking_applicability(
    project_store,
    proposal_store,
    validator,
):
    blocking = OpenQuestion(
        id=uuid4(),
        question="Which owner approves corrections?",
    )
    non_blocking = OpenQuestion(
        id=uuid4(),
        question="Should provenance be retained indefinitely?",
        blocking=False,
    )

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
            open_questions=(blocking, non_blocking),
        ),
    )

    result = validator.validate(revision.proposal_id, 1)

    assert result.structurally_applicable
    assert not result.stale
    assert result.issues == ()
    assert result.blocking_questions == (blocking,)


def test_failed_validation_leaves_everything_unchanged(
    project_store,
    knowledge,
    relationships,
    proposal_store,
    validator,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)
    relationships.add_relationship(satisfies(story_record, base))

    created = requirement("Created before failure")

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                CreateRecord(record=created),
                AddRelationship(
                    relationship=satisfies(story_record, base),
                ),
            ),
        ),
    )

    before = snapshot(project_store)
    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [
        IssueCode.RELATIONSHIP_STATE_CHANGED.value,
        IssueCode.DUPLICATE_ACTIVE_RELATIONSHIP.value,
    ]
    assert snapshot(project_store) == before


def test_executor_atomicity_rolls_back_earlier_operations(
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

    created = requirement("Created before failure")

    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (
                CreateRecord(record=created),
                AddRelationship(
                    relationship=satisfies(story_record, base),
                ),
            ),
        ),
    )

    before = snapshot(project_store)

    with project_store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        with pytest.raises(DuplicateRelationshipError):
            apply_change_operations(connection, revision.operations)

        connection.rollback()

    assert snapshot(project_store) == before


def test_standalone_retire_stays_idempotent_while_internal_rejects_it(
    project_store,
    knowledge,
    relationships,
):
    base = requirement()
    story_record = story()
    knowledge.append_revision(base, expected_revision=0)
    knowledge.append_revision(story_record, expected_revision=0)

    stored = relationships.add_relationship(satisfies(story_record, base))

    first = relationships.retire_relationship(stored.id)
    second = relationships.retire_relationship(stored.id)

    assert first == second == 4
    assert project_store.get_summary().graph_revision == 4

    with project_store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")

        with pytest.raises(RelationshipNotActiveError):
            retire_relationship_at_revision(
                connection,
                stored.id,
                graph_revision=99,
            )

        connection.rollback()


def test_missing_proposal_is_reported(validator):
    proposal_id = uuid4()

    result = validator.validate(proposal_id, 1)

    assert not result.structurally_applicable
    assert result.engineering_integrity_ok
    assert issue_codes(result) == [IssueCode.PROPOSAL_MISSING.value]


def test_non_draft_proposal_is_not_structurally_applicable(
    project_store,
    proposal_store,
    validator,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement()),),
        ),
    )

    with project_store.connect() as connection:
        connection.execute(
            """
            UPDATE change_proposals
            SET status = 'withdrawn'
            WHERE id = ?
            """,
            (str(revision.proposal_id),),
        )

    result = validator.validate(revision.proposal_id, 1)

    assert not result.structurally_applicable
    assert issue_codes(result) == [IssueCode.PROPOSAL_NOT_DRAFT.value]


@pytest.mark.anyio
async def test_existing_mcp_tools_still_work_after_proposal_application(
    project_store,
    proposal_store,
    validator,
):
    revision = store_proposal(
        proposal_store,
        make_revision(
            project_store,
            (CreateRecord(record=requirement("Applied")),),
        ),
    )

    assert validator.validate(revision.proposal_id, 1).structurally_applicable
    apply(project_store, revision)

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
