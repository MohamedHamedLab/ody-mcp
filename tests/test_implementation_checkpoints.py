"""Durable implementation checkpoints inside one authorised contract revision.

A checkpoint is a coherent unit of authorised work: an objective, a contract
revision, a lifecycle status and appended events. It is not a log of every
code edit and completion is not owner acceptance.

Every test uses a temporary Git repository and a temporary database. Starting,
updating, attaching a candidate and completing never move the graph revision,
rewrite a record, change a contract row or touch the repository.
"""

import sqlite3
from uuid import uuid4

import pytest
from mcp import Client
from pydantic import ValidationError
from test_implementation_contracts import apply_fixture
from test_scope_check import (
    _commit,
    _git,
    _head,
    _set_revision_columns,
    _write,
    scope_contract,
)

from ody_mcp.application.implementation_candidates import (
    register_implementation_candidate,
)
from ody_mcp.application.implementation_checkpoint_approval import (
    CheckpointApprovalMismatchError,
    approve_implementation_checkpoint,
    preview_checkpoint_approval,
)
from ody_mcp.application.implementation_checkpoints import (
    ImplementationCheckpointArgumentError,
    attach_implementation_candidate,
    complete_implementation_checkpoint,
    get_implementation_checkpoint,
    list_implementation_checkpoints,
    record_implementation_checkpoint_update,
    start_implementation_checkpoint,
)
from ody_mcp.application.implementation_contract_authorization import (
    authorize_contract_revision,
    preview_contract_revision_authorization,
)
from ody_mcp.application.implementation_contract_revocation import revoke_contract_revision
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.cli import main
from ody_mcp.domain.checkpoints import (
    ImplementationCheckpoint,
    ImplementationPlan,
    PlanCheck,
    PlanFile,
    PlanFunction,
    PlanResponsibility,
    canonical_plan_json,
)
from ody_mcp.domain.knowledge import Behavior, Requirement, RequirementKind
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.domain.text import SingleLineTextError
from ody_mcp.implementation_store import (
    ImplementationContractError,
    preview_implementation_scope,
    revise_implementation_contract,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.migrations import CURRENT_SCHEMA_VERSION
from ody_mcp.server import build_server
from ody_mcp.store import ProjectStore

CHECKPOINT_TABLES = (
    "implementation_checkpoints",
    "implementation_checkpoint_events",
)


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repository"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "owner@example.com")
    _git(root, "config", "user.name", "Fixture Owner")
    _write(root, "tracked.txt", "original\n")
    _write(root, "src/api/x.py", "X = 1\n")
    _write(root, "docs/readme.md", "docs\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial")
    return root


@pytest.fixture
def project_store(tmp_path, repository):
    store = ProjectStore(tmp_path / "engineering.sqlite3")
    store.initialize(repository, "Checkpoint Project")
    return store


@pytest.fixture
def applied(project_store, graph):
    requirement, _, behavior, _ = graph
    operations = tuple(
        ReviseRecord(
            expected_revision=record.revision,
            record=record.model_copy(update={"revision": 2}),
        )
        for record in (requirement, behavior)
    )
    proposal = draft_proposal(
        project_store,
        title="Improve information corrections",
        summary="Refine the scoped requirement and behavior.",
        rationale="Keep information corrections reviewable.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=operations,
    )
    assert apply_fixture(project_store, proposal) is not None
    return proposal


def _contract(store, proposal, repository):
    return scope_contract(store, proposal, repository, allowed=("src/api/",))


def _second_contract(store, graph, repository):
    requirement, _, behavior, _ = graph
    operations = tuple(
        ReviseRecord(
            expected_revision=2,
            record=record.model_copy(update={"revision": 3}),
        )
        for record in (requirement, behavior)
    )
    proposal = draft_proposal(
        store,
        title="Second scoped proposal",
        summary="A second contract for mismatch coverage.",
        rationale="Exercise candidate binding across contracts.",
        expected_graph_revision=store.get_summary().graph_revision,
        operations=operations,
    )
    assert apply_fixture(store, proposal) is not None
    return scope_contract(store, proposal, repository, allowed=("src/api/",))


def _authorize_revision(store, contract_id, revision):
    preview = preview_contract_revision_authorization(store, contract_id, revision)
    return authorize_contract_revision(
        store, contract_id, revision, "Owner", expected_digest=preview.digest
    )


def plan(contract):
    """A valid plan for the contract's scoped behaviour fixture."""
    behavior = next(record for record in contract.scope.records if isinstance(record, Behavior))
    criterion = behavior.acceptance_criteria[0].id

    return ImplementationPlan(
        approach="Implement the scoped correction behind the existing interface.",
        responsibilities=(
            PlanResponsibility(
                name="Implementer",
                what="Write the correction and its checks.",
                why="One named owner for the unit keeps the change reviewable.",
            ),
        ),
        files=(
            PlanFile(
                path="src/api/x.py",
                change="modified",
                purpose="Carry the corrected value.",
            ),
        ),
        functions=(
            PlanFunction(
                name="correct",
                file="src/api/x.py",
                purpose="Apply the correction.",
                proves=str(criterion),
            ),
        ),
        new_concepts=(),
        exclusions=("No schema change.",),
        decisions_needed=(),
        checks=(
            PlanCheck(
                criterion_id=str(criterion),
                given="an inaccurate value",
                when="the correction is applied",
                then="the original provenance is preserved",
                command="uv run pytest tests/test_implementation_checkpoints.py",
            ),
        ),
        risks=("Different forks of intent and implementation.",),
    )


def _start(
    store,
    contract,
    title="Implement corrections",
    objective="Ship the unit.",
    plan_value=None,
):
    return start_implementation_checkpoint(
        store,
        contract.id,
        1,
        title,
        objective,
        "Implementer",
        plan_value or plan(contract),
    )


def _approve(store, checkpoint):
    preview = preview_checkpoint_approval(store, checkpoint.id)
    assert preview.plan_digest is not None
    return approve_implementation_checkpoint(store, checkpoint.id, "Owner", preview.plan_digest)


def _transitions(store, checkpoint, *steps):
    latest = checkpoint
    _approve(store, latest)
    for kind, body in steps:
        detail = record_implementation_checkpoint_update(
            store, latest.id, kind, body, "Implementer"
        )
        latest = detail.checkpoint
    return latest


def _event_rows(store):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM implementation_checkpoint_events ORDER BY checkpoint_id, sequence"
            )
        ]


def _checkpoint_rows(store):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        return [
            dict(row)
            for row in connection.execute("SELECT * FROM implementation_checkpoints ORDER BY id")
        ]


def _snapshot(store, repository):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
            if row[0] not in CHECKPOINT_TABLES
        ]
        counts = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }
        revisions = [
            tuple(row)
            for row in connection.execute(
                "SELECT * FROM engineering_record_revisions ORDER BY record_id, revision"
            )
        ]
        contracts = [
            tuple(row)
            for row in connection.execute(
                "SELECT * FROM implementation_contract_revisions ORDER BY contract_id, revision"
            )
        ]
        evidence = [
            tuple(row)
            for row in connection.execute("SELECT * FROM implementation_evidence ORDER BY id")
        ]
    return {
        "counts": counts,
        "record_revisions": revisions,
        "contract_revisions": contracts,
        "evidence": evidence,
        "git_status": _git(repository, "status", "--porcelain"),
        "head": _head(repository),
        "graph_revision": store.get_summary().graph_revision,
    }


# Starting ---------------------------------------------------------------------


def test_start_records_a_proposed_checkpoint_with_the_canonical_plan(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    submitted = plan(contract)

    checkpoint = _start(project_store, contract, plan_value=submitted)

    assert checkpoint.contract_id == contract.id
    assert checkpoint.contract_revision == 1
    assert checkpoint.title == "Implement corrections"
    assert checkpoint.objective == "Ship the unit."
    assert checkpoint.status == "proposed"
    assert checkpoint.plan == submitted
    assert checkpoint.approved_by is None
    assert checkpoint.approved_at is None
    assert checkpoint.candidate_id is None
    assert checkpoint.created_by == "Implementer"
    assert checkpoint.updated_at >= checkpoint.created_at

    detail = get_implementation_checkpoint(project_store, checkpoint.id)
    assert detail.checkpoint == checkpoint
    assert detail.events == ()

    rows = _checkpoint_rows(project_store)
    assert len(rows) == 1
    assert rows[0]["status"] == "proposed"
    assert rows[0]["plan"] == canonical_plan_json(submitted)
    assert rows[0]["approved_by"] is None
    assert rows[0]["approved_at"] is None
    assert rows[0]["candidate_id"] is None
    assert _event_rows(project_store) == []


def test_second_active_checkpoint_on_the_same_revision_is_refused(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    first = _start(project_store, contract)

    with pytest.raises(ImplementationCheckpointArgumentError) as raised:
        _start(project_store, contract, title="Second unit", objective="Another unit.")

    message = str(raised.value)
    assert str(first.id) in message
    assert "proposed" in message
    assert len(_checkpoint_rows(project_store)) == 1


def test_a_completed_checkpoint_frees_the_revision_for_a_new_one(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    first = _start(project_store, contract)
    _approve(project_store, first)
    _transitions(project_store, first, ("progress", "Started."))
    complete_implementation_checkpoint(project_store, first.id, "Implementer", "Finished.")

    second = _start(project_store, contract, title="Next unit", objective="Continue work.")

    assert second.id != first.id
    assert second.status == "proposed"


def test_start_on_a_draft_revision_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Stage a wider scope.",
        baseline_commit=_head(repository),
        allowed_paths=("src/api/",),
    )

    with pytest.raises(ImplementationContractError, match="draft"):
        start_implementation_checkpoint(
            project_store, contract.id, 2, "Title", "Objective", "Implementer", plan(contract)
        )


def test_start_on_a_revoked_revision_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    revoke_contract_revision(project_store, contract.id, 1, "Replaced.", revoked_by="Owner")

    with pytest.raises(ImplementationContractError, match="revoked"):
        _start(project_store, contract)


def test_start_on_a_superseded_revision_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Widen the scope.",
        baseline_commit=_head(repository),
        allowed_paths=("src/api/",),
    )
    _authorize_revision(project_store, contract.id, 2)

    with pytest.raises(ImplementationContractError, match="superseded"):
        _start(project_store, contract)


def test_start_without_a_captured_baseline_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _set_revision_columns(project_store, contract.id, baseline_captured_at=None)

    with pytest.raises(ImplementationCheckpointArgumentError, match="baseline"):
        _start(project_store, contract)

    assert _checkpoint_rows(project_store) == []


def test_start_requires_title_objective_and_author(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    submitted = plan(contract)

    for title, objective, author in (
        ("   ", "Objective", "Implementer"),
        ("Title", "   ", "Implementer"),
        ("Title", "Objective", "   "),
    ):
        with pytest.raises(ImplementationCheckpointArgumentError):
            start_implementation_checkpoint(
                project_store, contract.id, 1, title, objective, author, submitted
            )

    assert _checkpoint_rows(project_store) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", "Line\nBreak"),
        ("objective", "Carriage\rReturn"),
        ("objective", "Null\x00Byte"),
    ],
)
def test_checkpoint_model_rejects_control_characters_in_title_and_objective(
    project_store, applied, repository, field, value
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    document = checkpoint.model_dump()

    with pytest.raises(ValidationError, match=field):
        ImplementationCheckpoint.model_validate({**document, field: value})


@pytest.mark.parametrize(
    ("title", "objective", "field"),
    [
        ("Line\nBreak", "Ship the unit.", "title"),
        ("Title", "Carriage\rReturn", "objective"),
        ("Title", "Null\x00Byte", "objective"),
    ],
)
def test_start_rejects_control_characters_and_stores_nothing(
    project_store, applied, repository, title, objective, field
):
    contract = _contract(project_store, applied, repository)

    with pytest.raises(ImplementationCheckpointArgumentError, match=field):
        _start(project_store, contract, title=title, objective=objective)

    assert _checkpoint_rows(project_store) == []


@pytest.mark.parametrize(
    ("field", "statements"),
    [
        ("exclusions", ("a\nb",)),
        ("assumptions", ("a\rb",)),
        ("open_questions", ("a\x00b",)),
    ],
)
def test_scope_creation_rejects_control_characters(project_store, applied, field, statements):
    with pytest.raises(SingleLineTextError, match=field):
        preview_implementation_scope(
            project_store,
            applied.proposal_id,
            applied.revision,
            **{field: statements},
        )


# Plan validation --------------------------------------------------------------


def test_plan_models_reject_empty_text(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    document = plan(contract).model_dump()

    with pytest.raises(ValidationError):
        ImplementationPlan(**{**document, "approach": "   "})

    with pytest.raises(ValidationError):
        PlanResponsibility(name="  ", what="Write it.", why="It is needed.")

    with pytest.raises(ValidationError):
        PlanResponsibility(name="Implementer", what="Write it.", why="   ")


def test_plan_models_reject_non_repository_paths(project_store, applied, repository):
    for path in ("../x", "/abs/path", "src\\x"):
        with pytest.raises(ValidationError):
            PlanFile(path=path, change="new", purpose="Carry the change.")

        with pytest.raises(ValidationError):
            PlanFunction(
                name="correct",
                file=path,
                purpose="Apply the change.",
                proves="",
            )


def test_plan_criterion_id_and_proves_are_canonical_uuids(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    criterion = (
        next(record for record in contract.scope.records if isinstance(record, Behavior))
        .acceptance_criteria[0]
        .id
    )
    upper = str(criterion).upper()

    check = PlanCheck(
        criterion_id=upper,
        given="a value",
        when="corrected",
        then="it is preserved",
        command="uv run pytest",
    )
    function = PlanFunction(
        name="correct",
        file="src/api/x.py",
        purpose="Apply the change.",
        proves=upper,
    )

    assert check.criterion_id == str(criterion)
    assert function.proves == str(criterion)


@pytest.mark.parametrize("character", ["\n", "\r", "\t", "\x00", "\x1b", "\x9b"])
def test_plan_text_rejects_control_characters_at_plan_creation(
    project_store, applied, repository, character
):
    contract = _contract(project_store, applied, repository)
    base = plan(contract).model_dump(mode="json")
    injected = f"before{character}after"

    with pytest.raises(ValidationError) as raised:
        ImplementationPlan(**{**base, "exclusions": (injected,)})
    message = str(raised.value)
    assert "exclusions" in message
    assert "control" in message or "tab" in message

    responsibilities = [dict(item) for item in base["responsibilities"]]
    responsibilities[0]["name"] = injected
    with pytest.raises(ValidationError) as raised:
        ImplementationPlan(**{**base, "responsibilities": tuple(responsibilities)})
    message = str(raised.value)
    assert "name" in message
    assert "control" in message or "tab" in message

    assert _checkpoint_rows(project_store) == []


def test_a_named_check_round_trips_without_changing_the_schema(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    base = plan(contract)
    named = base.checks[0].model_copy(update={"name": "Preserves provenance"})
    submitted = base.model_copy(update={"checks": (named,)})
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_before = connection.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()

    checkpoint = _start(project_store, contract, plan_value=submitted)

    assert CURRENT_SCHEMA_VERSION == 21
    stored = get_implementation_checkpoint(project_store, checkpoint.id).checkpoint
    assert stored.plan == submitted
    assert stored.plan.checks[0].name == "Preserves provenance"
    assert _checkpoint_rows(project_store)[0]["plan"] == canonical_plan_json(submitted)

    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_after = connection.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        version = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()[0]
    assert version == CURRENT_SCHEMA_VERSION
    assert schema_after == schema_before


def test_start_refuses_empty_files_or_checks_for_behavior_implementation(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    base = plan(contract)

    for changes in ({"files": ()}, {"checks": ()}):
        with pytest.raises(ImplementationCheckpointArgumentError):
            start_implementation_checkpoint(
                project_store,
                contract.id,
                1,
                "Title",
                "Objective",
                "Implementer",
                base.model_copy(update=changes),
            )

    assert _checkpoint_rows(project_store) == []


def test_start_refuses_a_criterion_outside_the_contract_scope(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    base = plan(contract)
    stranger = str(uuid4())

    bad_check = base.model_copy(
        update={"checks": (base.checks[0].model_copy(update={"criterion_id": stranger}),)}
    )
    bad_proves = base.model_copy(
        update={"functions": (base.functions[0].model_copy(update={"proves": stranger}),)}
    )

    for submitted in (bad_check, bad_proves):
        with pytest.raises(ImplementationCheckpointArgumentError) as raised:
            start_implementation_checkpoint(
                project_store, contract.id, 1, "Title", "Objective", "Implementer", submitted
            )
        message = str(raised.value)
        assert stranger in message
        assert "revision 1" in message

    assert _checkpoint_rows(project_store) == []


# Permitted transitions --------------------------------------------------------


def test_progress_moves_open_to_in_progress(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)

    detail = record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started the work.", "Implementer"
    )

    assert detail.checkpoint.status == "in_progress"
    assert [event.kind for event in detail.events] == ["progress"]
    assert [event.sequence for event in detail.events] == [1]
    assert detail.events[0].body == "Started the work."


def test_blocker_moves_in_progress_to_blocked_and_resolution_returns(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)

    blocked = record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started.", "Implementer"
    )
    blocked = record_implementation_checkpoint_update(
        project_store, checkpoint.id, "blocker", "Waiting on owner.", "Implementer"
    )
    assert blocked.checkpoint.status == "blocked"

    resolved = record_implementation_checkpoint_update(
        project_store, checkpoint.id, "blocker_resolved", "Owner answered.", "Implementer"
    )
    assert resolved.checkpoint.status == "in_progress"
    assert [event.kind for event in resolved.events] == [
        "progress",
        "blocker",
        "blocker_resolved",
    ]


def test_candidate_attach_moves_in_progress_to_candidate_ready(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    _transitions(project_store, checkpoint, ("progress", "Started."))
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, _commit(repository, "implemented"), "Implementer"
    )

    detail = attach_implementation_candidate(
        project_store, checkpoint.id, candidate.id, "Implementer"
    )

    assert detail.checkpoint.status == "candidate_ready"
    assert detail.checkpoint.candidate_id == candidate.id
    assert detail.events[-1].kind == "candidate_attached"
    assert str(candidate.id) in detail.events[-1].body


def test_candidate_ready_can_return_to_in_progress_with_progress(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    _transitions(project_store, checkpoint, ("progress", "Started."))
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, _commit(repository, "candidate"), "Implementer"
    )
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")

    detail = record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Review found more work.", "Implementer"
    )

    assert detail.checkpoint.status == "in_progress"


def test_candidate_ready_can_complete(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    _transitions(project_store, checkpoint, ("progress", "Started."))
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, _commit(repository, "candidate"), "Implementer"
    )
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")

    detail = complete_implementation_checkpoint(
        project_store, checkpoint.id, "Implementer", "Finished the unit."
    )

    assert detail.checkpoint.status == "completed"


def test_in_progress_can_complete(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    _transitions(project_store, checkpoint, ("progress", "Started."))

    detail = complete_implementation_checkpoint(
        project_store, checkpoint.id, "Implementer", "Finished."
    )

    assert detail.checkpoint.status == "completed"


# Refused transitions ----------------------------------------------------------


def _assert_refused(project_store, checkpoint_id, call, current, target):
    with pytest.raises(ImplementationCheckpointArgumentError) as raised:
        call()
    message = str(raised.value)
    assert current in message
    assert target in message


def test_blocker_from_open_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)

    _assert_refused(
        project_store,
        checkpoint.id,
        lambda: record_implementation_checkpoint_update(
            project_store, checkpoint.id, "blocker", "Blocked.", "Implementer"
        ),
        "open",
        "blocked",
    )
    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == "open"


def test_blocker_resolved_from_open_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)

    _assert_refused(
        project_store,
        checkpoint.id,
        lambda: record_implementation_checkpoint_update(
            project_store, checkpoint.id, "blocker_resolved", "Resolved.", "Implementer"
        ),
        "open",
        "in_progress",
    )


def test_attach_from_open_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, _commit(repository, "candidate"), "Implementer"
    )

    _assert_refused(
        project_store,
        checkpoint.id,
        lambda: attach_implementation_candidate(
            project_store, checkpoint.id, candidate.id, "Implementer"
        ),
        "open",
        "candidate_ready",
    )


def test_complete_from_open_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)

    _assert_refused(
        project_store,
        checkpoint.id,
        lambda: complete_implementation_checkpoint(
            project_store, checkpoint.id, "Implementer", "Done."
        ),
        "open",
        "completed",
    )


def test_proposed_checkpoint_refuses_all_agent_events(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, _commit(repository, "candidate"), "Implementer"
    )

    for kind, target in (
        ("progress", "in_progress"),
        ("blocker", "blocked"),
        ("blocker_resolved", "in_progress"),
        ("verification_recorded", "verification_recorded"),
        ("note", "note"),
    ):
        with pytest.raises(ImplementationCheckpointArgumentError) as raised:
            record_implementation_checkpoint_update(
                project_store, checkpoint.id, kind, "Agent event.", "Implementer"
            )
        message = str(raised.value)
        assert "proposed" in message
        assert target in message

    for call, target in (
        (
            lambda: attach_implementation_candidate(
                project_store, checkpoint.id, candidate.id, "Implementer"
            ),
            "candidate_ready",
        ),
        (
            lambda: complete_implementation_checkpoint(
                project_store, checkpoint.id, "Implementer", "Done."
            ),
            "completed",
        ),
    ):
        with pytest.raises(ImplementationCheckpointArgumentError) as raised:
            call()
        assert "proposed" in str(raised.value)
        assert target in str(raised.value)

    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == (
        "proposed"
    )
    assert _event_rows(project_store) == []


def test_progress_from_blocked_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."), ("blocker", "Blocked."))

    _assert_refused(
        project_store,
        checkpoint.id,
        lambda: record_implementation_checkpoint_update(
            project_store, checkpoint.id, "progress", "Continuing.", "Implementer"
        ),
        "blocked",
        "in_progress",
    )


def test_progress_and_note_from_completed_are_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."))
    complete_implementation_checkpoint(project_store, checkpoint.id, "Implementer", "Finished.")

    for kind in ("progress", "note"):
        with pytest.raises(ImplementationCheckpointArgumentError) as raised:
            record_implementation_checkpoint_update(
                project_store, checkpoint.id, kind, "After completion.", "Implementer"
            )
        assert "completed" in str(raised.value)


def test_second_completion_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."))
    complete_implementation_checkpoint(project_store, checkpoint.id, "Implementer", "Finished.")

    with pytest.raises(ImplementationCheckpointArgumentError) as raised:
        complete_implementation_checkpoint(
            project_store, checkpoint.id, "Implementer", "Finished again."
        )

    assert "completed" in str(raised.value)


# Candidate binding ------------------------------------------------------------


def test_candidate_from_another_revision_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, _commit(repository, "revision one"), "Implementer"
    )
    revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Next revision.",
        baseline_commit=_head(repository),
        allowed_paths=("src/api/",),
    )
    _authorize_revision(project_store, contract.id, 2)
    checkpoint = start_implementation_checkpoint(
        project_store, contract.id, 2, "Revision two", "Objective", "Implementer", plan(contract)
    )
    _transitions(project_store, checkpoint, ("progress", "Started."))

    with pytest.raises(ImplementationCheckpointArgumentError) as raised:
        attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")

    message = str(raised.value)
    assert str(contract.id) in message
    assert "revision 1" in message
    assert "revision 2" in message


def test_candidate_from_another_contract_is_refused(project_store, applied, graph, repository):
    first = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, first.id, 1, _commit(repository, "first contract"), "Implementer"
    )
    second = _second_contract(project_store, graph, repository)
    checkpoint = _start(project_store, second)
    _transitions(project_store, checkpoint, ("progress", "Started."))

    with pytest.raises(ImplementationCheckpointArgumentError) as raised:
        attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")

    message = str(raised.value)
    assert str(first.id) in message
    assert str(second.id) in message


def test_unknown_candidate_is_refused(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."))

    with pytest.raises(ImplementationCheckpointArgumentError):
        attach_implementation_candidate(project_store, checkpoint.id, uuid4(), "Implementer")


# Completion -------------------------------------------------------------------


def test_completion_records_the_summary_as_a_final_note(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."))

    detail = complete_implementation_checkpoint(
        project_store, checkpoint.id, "Implementer", "All acceptance checks pass."
    )

    assert detail.checkpoint.status == "completed"
    assert detail.events[-1].kind == "note"
    assert detail.events[-1].body == "All acceptance checks pass."
    assert [event.sequence for event in detail.events] == [1, 2]
    assert detail.checkpoint.updated_at >= checkpoint.updated_at


def test_completion_requires_a_summary(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."))

    with pytest.raises(ImplementationCheckpointArgumentError):
        complete_implementation_checkpoint(project_store, checkpoint.id, "Implementer", "   ")

    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == (
        "in_progress"
    )


# Event append-only behaviour --------------------------------------------------


def test_events_are_append_only_and_contiguous(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    for kind, body in (
        ("progress", "Started."),
        ("note", "Observed a detail."),
        ("blocker", "Blocked."),
        ("blocker_resolved", "Resolved."),
        ("verification_recorded", "Ran the checks."),
    ):
        record_implementation_checkpoint_update(
            project_store, checkpoint.id, kind, body, "Implementer"
        )

    first_read = get_implementation_checkpoint(project_store, checkpoint.id)
    rows_before = _event_rows(project_store)

    second_read = get_implementation_checkpoint(project_store, checkpoint.id)
    rows_after = _event_rows(project_store)

    assert [event.kind for event in first_read.events] == [
        "progress",
        "note",
        "blocker",
        "blocker_resolved",
        "verification_recorded",
    ]
    assert [event.sequence for event in first_read.events] == [1, 2, 3, 4, 5]
    assert first_read == second_read
    assert rows_before == rows_after

    import ody_mcp.application.implementation_checkpoints as module

    public = {
        name for name in dir(module) if not name.startswith("_") and callable(getattr(module, name))
    }
    assert not {
        name
        for name in public
        if any(token in name.lower() for token in ("delete", "remove", "drop", "retire"))
    }


# Owner approval ---------------------------------------------------------------


def test_approval_moves_proposed_to_open_and_records_attribution(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    before = _snapshot(project_store, repository)

    outcome = _approve(project_store, checkpoint)

    assert outcome.newly_approved is True
    approved = outcome.checkpoint
    assert approved.id == checkpoint.id
    assert approved.status == "open"
    assert approved.approved_by == "Owner"
    assert approved.approved_at is not None
    assert approved.updated_at >= checkpoint.updated_at
    assert _event_rows(project_store) == []

    detail = get_implementation_checkpoint(project_store, checkpoint.id)
    assert detail.checkpoint == approved
    assert detail.events == ()

    after = _snapshot(project_store, repository)
    assert after["counts"] == before["counts"]
    assert after["record_revisions"] == before["record_revisions"]
    assert after["contract_revisions"] == before["contract_revisions"]
    assert after["evidence"] == before["evidence"]
    assert after["graph_revision"] == before["graph_revision"]
    assert after["head"] == before["head"]
    assert after["git_status"] == before["git_status"]


def test_second_approval_with_the_same_digest_is_a_no_op(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    first = _approve(project_store, checkpoint)
    rows_before = _checkpoint_rows(project_store)

    again = _approve(project_store, checkpoint)

    assert again.newly_approved is False
    assert again.checkpoint == first.checkpoint
    assert _checkpoint_rows(project_store) == rows_before


def test_approval_refuses_a_stored_plan_that_differs_from_the_preview(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    preview = preview_checkpoint_approval(project_store, checkpoint.id)
    original_digest = preview.plan_digest
    assert original_digest is not None
    assert approve_implementation_checkpoint(
        project_store, checkpoint.id, "Owner", original_digest
    ).newly_approved

    changed = plan(contract).model_copy(update={"approach": "A different plan entirely."})
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE implementation_checkpoints SET plan = ? WHERE id = ?",
            (canonical_plan_json(changed), str(checkpoint.id)),
        )

    with pytest.raises(CheckpointApprovalMismatchError, match="differs"):
        approve_implementation_checkpoint(project_store, checkpoint.id, "Owner", original_digest)


def test_approval_refuses_a_checkpoint_that_is_already_in_progress(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    preview = preview_checkpoint_approval(project_store, checkpoint.id)
    _approve(project_store, checkpoint)
    record_implementation_checkpoint_update(
        project_store, checkpoint.id, "progress", "Started.", "Implementer"
    )

    with pytest.raises(ImplementationCheckpointArgumentError) as raised:
        approve_implementation_checkpoint(
            project_store, checkpoint.id, "Owner", preview.plan_digest
        )

    assert "in_progress" in str(raised.value)


def test_approval_requires_an_approver_and_a_digest(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    digest = preview_checkpoint_approval(project_store, checkpoint.id).plan_digest
    assert digest is not None

    with pytest.raises(ImplementationCheckpointArgumentError):
        approve_implementation_checkpoint(project_store, checkpoint.id, "   ", digest)

    with pytest.raises(ImplementationCheckpointArgumentError):
        approve_implementation_checkpoint(project_store, checkpoint.id, "Owner", "not-a-digest")

    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == (
        "proposed"
    )


def test_list_returns_checkpoints_for_a_contract_with_status_filter(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    first = _start(project_store, contract)
    _transitions(project_store, first, ("progress", "Started."))
    complete_implementation_checkpoint(project_store, first.id, "Implementer", "Done.")
    second = _start(project_store, contract, title="Second", objective="Another unit.")

    proposed = list_implementation_checkpoints(project_store, contract.id, "proposed")
    assert [checkpoint.id for checkpoint in proposed] == [second.id]

    _approve(project_store, second)

    everything = list_implementation_checkpoints(project_store, contract.id)
    assert {checkpoint.id for checkpoint in everything} == {first.id, second.id}

    completed = list_implementation_checkpoints(project_store, contract.id, "completed")
    assert [checkpoint.id for checkpoint in completed] == [first.id]

    open_only = list_implementation_checkpoints(project_store, contract.id, "open")
    assert [checkpoint.id for checkpoint in open_only] == [second.id]


# Read-only boundaries ---------------------------------------------------------


def test_no_operation_changes_other_state_or_the_repository(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    _write(repository, "src/api/x.py", "X = 2\n")
    candidate = register_implementation_candidate(
        project_store, contract.id, 1, _commit(repository, "candidate"), "Implementer"
    )
    before = _snapshot(project_store, repository)

    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."), ("note", "A detail."))
    attach_implementation_candidate(project_store, checkpoint.id, candidate.id, "Implementer")
    complete_implementation_checkpoint(project_store, checkpoint.id, "Implementer", "Finished.")

    after = _snapshot(project_store, repository)

    assert after["counts"] == before["counts"]
    assert after["record_revisions"] == before["record_revisions"]
    assert after["contract_revisions"] == before["contract_revisions"]
    assert after["evidence"] == before["evidence"]
    assert after["graph_revision"] == before["graph_revision"]
    assert after["head"] == before["head"]
    assert after["git_status"] == before["git_status"]


def test_no_deletion_path_exists_and_foreign_keys_restrict(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."))

    with sqlite3.connect(project_store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "DELETE FROM implementation_checkpoints WHERE id = ?",
                (str(checkpoint.id),),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "DELETE FROM implementation_contracts WHERE id = ?",
                (str(contract.id),),
            )

    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == (
        "in_progress"
    )


# Schema -----------------------------------------------------------------------


def test_fresh_database_uses_current_schema_with_both_checkpoint_tables(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    store = ProjectStore(tmp_path / "fresh.sqlite3")
    store.initialize(repository, "Fresh Project")

    with sqlite3.connect(store.database_path) as connection:
        assert CURRENT_SCHEMA_VERSION == 21
        version = connection.execute(
            "SELECT value FROM metadata WHERE key = 'schema_version'"
        ).fetchone()[0]
        assert version == CURRENT_SCHEMA_VERSION

        checkpoints = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(implementation_checkpoints)")
        }
        assert set(checkpoints) == {
            "id",
            "contract_id",
            "contract_revision",
            "title",
            "objective",
            "status",
            "plan",
            "approved_by",
            "approved_at",
            "candidate_id",
            "baseline_commit",
            "created_at",
            "created_by",
            "updated_at",
        }
        assert checkpoints["id"][3] == 1
        assert checkpoints["contract_id"][3] == 1
        assert checkpoints["plan"][3] == 1

        events = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(implementation_checkpoint_events)")
        }
        assert set(events) == {
            "id",
            "checkpoint_id",
            "sequence",
            "kind",
            "body",
            "created_at",
            "created_by",
        }
        assert events["id"][3] == 1

        checkpoint_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'implementation_checkpoints'"
        ).fetchone()[0]
        event_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'implementation_checkpoint_events'"
        ).fetchone()[0]

        checkpoint_fks = {
            (row[2], row[3], row[6])
            for row in connection.execute("PRAGMA foreign_key_list(implementation_checkpoints)")
        }
        event_fks = {
            (row[2], row[3], row[6])
            for row in connection.execute(
                "PRAGMA foreign_key_list(implementation_checkpoint_events)"
            )
        }

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO implementation_checkpoints (
                    id, contract_id, contract_revision, title, objective, status,
                    plan, approved_by, approved_at, candidate_id, created_at,
                    created_by, updated_at
                )
                VALUES ('a', 'b', 1, 'T', 'O', 'proposed', NULL, NULL, NULL, NULL,
                        'now', 'A', 'now')
                """
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO implementation_checkpoints (
                    id, contract_id, contract_revision, title, objective, status,
                    plan, approved_by, approved_at, candidate_id, created_at,
                    created_by, updated_at
                )
                VALUES ('a', 'b', 1, 'T', 'O', 'proposed', 'not json', NULL, NULL,
                        NULL, 'now', 'A', 'now')
                """
            )

    assert "Completion is not acceptance" in checkpoint_sql
    for status in (
        "proposed",
        "open",
        "in_progress",
        "blocked",
        "candidate_ready",
        "completed",
    ):
        assert status in checkpoint_sql
    assert "CHECK (json_valid(plan))" in checkpoint_sql
    assert "plan TEXT NOT NULL" in checkpoint_sql
    assert "CHECK (contract_revision >= 1)" in checkpoint_sql
    assert checkpoint_fks == {
        ("implementation_contracts", "contract_id", "RESTRICT"),
        ("implementation_candidates", "candidate_id", "RESTRICT"),
    }

    for kind in (
        "progress",
        "blocker",
        "blocker_resolved",
        "candidate_attached",
        "verification_recorded",
        "note",
    ):
        assert kind in event_sql
    assert "CHECK (sequence >= 1)" in event_sql
    assert "UNIQUE (checkpoint_id, sequence)" in event_sql
    assert event_fks == {("implementation_checkpoints", "checkpoint_id", "RESTRICT")}


def test_migration_from_simulated_sixteen_adds_tables_and_keeps_the_graph(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    store = ProjectStore(tmp_path / "upgrade.sqlite3")
    store.initialize(repository, "Upgrade Project")
    KnowledgeStore(store).append_revision(
        Requirement(
            id=uuid4(),
            revision=1,
            title="Existing requirement",
            requirement_kind=RequirementKind.FUNCTIONAL,
            statement="The graph revision must survive migration.",
        ),
        expected_revision=0,
    )
    before_graph = store.get_summary().graph_revision
    assert before_graph >= 1

    with sqlite3.connect(store.database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DROP TABLE implementation_checkpoint_events")
        connection.execute("DROP TABLE implementation_checkpoints")
        connection.execute("UPDATE metadata SET value = 16 WHERE key = 'schema_version'")

    assert store.migrate_schema() == 21

    with sqlite3.connect(store.database_path) as connection:
        assert (
            connection.execute(
                "SELECT value FROM metadata WHERE key = 'schema_version'"
            ).fetchone()[0]
            == CURRENT_SCHEMA_VERSION
        )
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert set(CHECKPOINT_TABLES) <= tables

    assert store.get_summary().graph_revision == before_graph

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        counts_before = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in CHECKPOINT_TABLES
        }

    # A second migration is a no-op.
    assert store.migrate_schema() == 21
    assert store.get_summary().graph_revision == before_graph

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        counts_after = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in CHECKPOINT_TABLES
        }
    assert counts_after == counts_before


# MCP registration -------------------------------------------------------------


@pytest.mark.anyio
async def test_checkpoint_tools_are_registered_and_start_reads_back(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    before = (
        _git(repository, "status", "--porcelain"),
        _head(repository),
        project_store.get_summary().graph_revision,
    )

    async with Client(build_server(project_store)) as client:
        tools = await client.list_tools()
        started = await client.call_tool(
            "start_implementation_checkpoint",
            {
                "contract_id": str(contract.id),
                "revision": 1,
                "title": "MCP unit",
                "objective": "Exercise the tool surface.",
                "created_by": "Tool Implementer",
                "plan": plan(contract).model_dump(mode="json"),
            },
        )
        assert not started.is_error
        fetched = await client.call_tool(
            "get_implementation_checkpoint",
            {"checkpoint_id": started.structured_content["id"]},
        )

    names = {tool.name for tool in tools.tools}
    assert len(tools.tools) == 42
    assert {
        "start_implementation_checkpoint",
        "record_implementation_checkpoint_update",
        "attach_implementation_candidate",
        "complete_implementation_checkpoint",
        "get_implementation_checkpoint",
        "list_implementation_checkpoints",
    } <= names
    assert not fetched.is_error
    assert fetched.structured_content["checkpoint"]["status"] == "proposed"
    assert fetched.structured_content["events"] == []

    after = (
        _git(repository, "status", "--porcelain"),
        _head(repository),
        project_store.get_summary().graph_revision,
    )
    assert after == before


# CLI approval -----------------------------------------------------------------


def _cli_args(store, checkpoint):
    return [
        "approve-checkpoint",
        "--state",
        str(store.database_path),
        "--checkpoint",
        str(checkpoint.id),
        "--approver",
        "Owner",
    ]


def test_cli_approve_checkpoint_requires_an_interactive_terminal(
    project_store, applied, repository, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: False)

    with pytest.raises(SystemExit) as raised:
        main(_cli_args(project_store, checkpoint))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert "requires an interactive terminal" in captured.err
    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == (
        "proposed"
    )


@pytest.mark.parametrize("answer", ["", "n", "no thanks"])
def test_cli_cancellation_leaves_the_checkpoint_proposed(
    project_store, applied, repository, monkeypatch, capsys, answer
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)

    main(_cli_args(project_store, checkpoint))

    captured = capsys.readouterr()
    assert "cancelled" in captured.out.lower()
    detail = get_implementation_checkpoint(project_store, checkpoint.id)
    assert detail.checkpoint.status == "proposed"
    assert detail.checkpoint.approved_by is None
    assert detail.checkpoint.approved_at is None


@pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
def test_cli_eof_and_interrupt_leave_the_checkpoint_proposed(
    project_store, applied, repository, monkeypatch, capsys, error
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def raise_error(prompt=""):
        raise error()

    monkeypatch.setattr("builtins.input", raise_error)

    main(_cli_args(project_store, checkpoint))

    captured = capsys.readouterr()
    assert "cancelled" in captured.out.lower()
    detail = get_implementation_checkpoint(project_store, checkpoint.id)
    assert detail.checkpoint.status == "proposed"
    assert detail.checkpoint.approved_by is None


def test_cli_approval_flips_proposed_to_open_with_attribution(
    project_store, applied, repository, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    main(_cli_args(project_store, checkpoint))

    captured = capsys.readouterr()
    for section in (
        "Approach:",
        "Responsibilities:",
        "Files:",
        "Functions:",
        "New concepts:",
        "Exclusions:",
        "Decisions needed:",
        "Checks:",
        "Given:",
        "When:",
        "Then:",
        "Command:",
        "Risks:",
        "Contract scope:",
    ):
        assert section in captured.out

    detail = get_implementation_checkpoint(project_store, checkpoint.id)
    assert detail.checkpoint.status == "open"
    assert detail.checkpoint.approved_by == "Owner"
    assert detail.checkpoint.approved_at is not None
    assert detail.events == ()
    assert "approved" in captured.out.lower()


def test_cli_approving_an_open_checkpoint_reports_the_recorded_approval(
    project_store, applied, repository, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _approve(project_store, checkpoint)
    before = _checkpoint_rows(project_store)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    main(_cli_args(project_store, checkpoint))

    captured = capsys.readouterr()
    assert "already approved" in captured.out.lower()
    assert _checkpoint_rows(project_store) == before


def test_cli_refuses_a_checkpoint_in_a_non_approvable_status(
    project_store, applied, repository, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    _transitions(project_store, checkpoint, ("progress", "Started."))
    before = _checkpoint_rows(project_store)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    with pytest.raises(SystemExit) as raised:
        main(_cli_args(project_store, checkpoint))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert "in_progress" in captured.err
    assert "Nothing was changed" in captured.err
    assert _checkpoint_rows(project_store) == before
