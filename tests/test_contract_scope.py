import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ody_mcp import cli
from ody_mcp.application.implementation_contracts import get_implementation_contract
from ody_mcp.application.proposal_approval import approve_proposal
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.domain import implementation as implementation_domain
from ody_mcp.domain.implementation import ImplementationContract
from ody_mcp.domain.proposals import ReviseRecord
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode
from ody_mcp.implementation_store import (
    authorize_implementation,
    list_implementation_contracts,
    preview_implementation_scope,
)
from ody_mcp.proposal_store import proposal_digest

BASELINE = "a" * 40
OTHER_BASELINE = "b" * 64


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
    approve_proposal(
        project_store,
        proposal.proposal_id,
        proposal.revision,
        approver="Fixture owner",
        expected_digest=proposal_digest(proposal),
    )
    return proposal


def scope_for(store, proposal, **execution):
    return preview_implementation_scope(
        store,
        proposal.proposal_id,
        proposal.revision,
        **execution,
    )


def test_contract_records_execution_scope_and_loads_identically(project_store, applied):
    scope = scope_for(
        project_store,
        applied,
        baseline_commit=BASELINE,
        allowed_paths=("src/ody_mcp/domain",),
        prohibited_paths=("docs",),
        exclusions=("Does not cover the MCP transport.",),
        assumptions=("The owner verifies the commit before authorizing.",),
        open_questions=("Which migration introduces the column?",),
    )

    contract = authorize_implementation(project_store, scope, "Fixture authorizer")

    assert contract.scope.baseline_commit == BASELINE
    assert contract.scope.allowed_paths == ("src/ody_mcp/domain",)
    assert contract.scope.prohibited_paths == ("docs",)
    assert contract.scope.exclusions == ("Does not cover the MCP transport.",)

    report = get_implementation_contract(project_store, contract.id)

    assert report.contract == contract
    assert report.scope_recorded is True
    assert list_implementation_contracts(project_store, applied.proposal_id, 20, 0) == [contract]

    with project_store.connect() as connection:
        row = connection.execute(
            """
            SELECT baseline_commit, allowed_paths, payload
            FROM implementation_contracts
            WHERE id = ?
            """,
            (str(contract.id),),
        ).fetchone()

    assert row["baseline_commit"] == BASELINE
    assert json.loads(row["allowed_paths"]) == ["src/ody_mcp/domain"]
    assert ImplementationContract.model_validate_json(row["payload"]) == contract


@pytest.mark.parametrize(
    "path",
    [
        "/absolute/path.py",
        "../escape.py",
        "src\\a.py",
        "",
        "   ",
        "C:/windows/path.py",
        "//server/share",
    ],
)
def test_invalid_repository_paths_are_rejected(project_store, applied, path):
    with pytest.raises(ValidationError, match="path"):
        scope_for(project_store, applied, baseline_commit=BASELINE, allowed_paths=(path,))


def test_allowed_and_prohibited_paths_cannot_overlap(project_store, applied):
    with pytest.raises(ValidationError, match="allowed and prohibited"):
        scope_for(
            project_store,
            applied,
            baseline_commit=BASELINE,
            allowed_paths=("src/a.py",),
            prohibited_paths=("src/a.py",),
        )


def test_duplicate_paths_after_normalisation_are_rejected(project_store, applied):
    with pytest.raises(ValidationError, match="duplicate"):
        scope_for(
            project_store,
            applied,
            baseline_commit=BASELINE,
            allowed_paths=("src/a.py", "./src//a.py"),
        )


def test_paths_are_normalised(project_store, applied):
    scope = scope_for(
        project_store,
        applied,
        baseline_commit=BASELINE,
        allowed_paths=("./src//a.py", "tests/./scope_test.py"),
    )

    assert scope.allowed_paths == ("src/a.py", "tests/scope_test.py")


def test_trailing_slash_directory_pattern_round_trips(project_store, applied):
    scope = scope_for(
        project_store,
        applied,
        baseline_commit=BASELINE,
        allowed_paths=("src/api/",),
    )

    assert scope.allowed_paths == ("src/api/",)


def test_exclusions_accept_prose_verbatim_and_round_trip(project_store, applied):
    statement = "Does not cover /the MCP transport, ../docs, or src\\generated."
    scope = scope_for(
        project_store,
        applied,
        baseline_commit=BASELINE,
        allowed_paths=("src",),
        exclusions=(statement,),
    )

    assert scope.exclusions == (statement,)
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    report = get_implementation_contract(project_store, contract.id)

    assert report.contract.scope.exclusions == (statement,)
    assert list_implementation_contracts(project_store, applied.proposal_id, 20, 0) == [contract]


@pytest.mark.parametrize("statement", ["", "   ", "\t\n"])
def test_blank_exclusions_are_rejected(project_store, applied, statement):
    with pytest.raises(ValidationError, match="exclusion"):
        scope_for(
            project_store,
            applied,
            baseline_commit=BASELINE,
            allowed_paths=("src",),
            exclusions=(statement,),
        )


def test_exclusions_are_not_normalised(project_store, applied):
    statement = "  Does  not//cover   src/a.py  and  tests/./b.py  "
    scope = scope_for(
        project_store,
        applied,
        baseline_commit=BASELINE,
        allowed_paths=("src",),
        exclusions=(statement,),
    )

    assert scope.exclusions == (statement,)


def test_refactor_exclusions_without_baseline_are_recorded(project_store, applied):
    statement = "Does not cover the MCP transport."
    scope = scope_for(
        project_store,
        applied,
        work_type="refactor",
        exclusions=(statement,),
    )

    assert scope.baseline_commit is None
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    report = get_implementation_contract(project_store, contract.id)

    assert report.contract.scope.exclusions == (statement,)
    assert report.scope_recorded is True


def test_behavior_implementation_with_baseline_requires_an_allowed_path(project_store, applied):
    with pytest.raises(ValidationError, match="allowed path"):
        scope_for(project_store, applied, baseline_commit=BASELINE)


def test_owner_helper_requires_baseline_and_allowed_path_for_behavior(project_store):
    helper = implementation_domain.require_owner_execution_scope
    with pytest.raises(
        implementation_domain.ImplementationScopeArgumentError, match="baseline"
    ) as error:
        helper(
            work_type="behavior_implementation",
            baseline_commit=None,
            allowed_paths=("src/a.py",),
        )
    assert public_failure(error.value).code is ErrorCode.INVALID_ARGUMENT

    with pytest.raises(
        implementation_domain.ImplementationScopeArgumentError, match="allowed path"
    ) as error:
        helper(
            work_type="behavior_implementation",
            baseline_commit=BASELINE,
            allowed_paths=(),
        )
    assert public_failure(error.value).code is ErrorCode.INVALID_ARGUMENT

    helper(work_type="refactor", baseline_commit=None, allowed_paths=())


def test_refactor_scope_without_baseline_is_allowed_and_recorded(project_store, applied):
    scope = scope_for(
        project_store,
        applied,
        work_type="refactor",
        allowed_paths=("src/ody_mcp",),
    )

    assert scope.baseline_commit is None
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    report = get_implementation_contract(project_store, contract.id)

    assert report.contract.scope.work_type == "refactor"
    assert report.scope_recorded is True


def test_pre_v11_contract_loads_with_defaults_and_unchanged_digest(project_store, applied):
    scope = scope_for(project_store, applied)
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")

    legacy_payload = contract.model_dump(mode="json")
    for key in (
        "baseline_commit",
        "allowed_paths",
        "prohibited_paths",
        "exclusions",
        "assumptions",
        "open_questions",
        "work_type",
    ):
        legacy_payload["scope"].pop(key, None)

    with project_store.connect() as connection:
        connection.execute(
            "UPDATE implementation_contracts SET payload = ? WHERE id = ?",
            (json.dumps(legacy_payload), str(contract.id)),
        )

    loaded = get_implementation_contract(project_store, contract.id)

    assert loaded.contract.scope.baseline_commit is None
    assert loaded.contract.scope.allowed_paths == ()
    assert loaded.contract.scope.prohibited_paths == ()
    assert loaded.contract.scope.exclusions == ()
    assert loaded.contract.scope.assumptions == ()
    assert loaded.contract.scope.open_questions == ()
    assert loaded.contract.scope.work_type == "behavior_implementation"
    assert loaded.contract.scope.digest == contract.scope.digest
    assert loaded.scope_recorded is False


def test_reauthorizing_with_a_different_execution_scope_is_refused(project_store, applied):
    scope = scope_for(
        project_store,
        applied,
        baseline_commit=BASELINE,
        allowed_paths=("src/ody_mcp",),
    )
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    assert authorize_implementation(project_store, scope, "Retry") == contract

    other = scope_for(
        project_store,
        applied,
        baseline_commit=OTHER_BASELINE,
        allowed_paths=("tests",),
    )
    assert other.digest == scope.digest

    with pytest.raises(
        implementation_domain.ImplementationScopeArgumentError,
        match="already authorized with different execution",
    ) as error:
        authorize_implementation(project_store, other, "Retry")

    assert public_failure(error.value).code is ErrorCode.INVALID_ARGUMENT
    assert list_implementation_contracts(project_store, applied.proposal_id, 20, 0) == [contract]


def test_cli_parser_accepts_execution_scope_flags():
    args = cli._build_parser(_legacy=True).parse_args(
        [
            "authorize-implementation",
            "--state",
            "state.sqlite3",
            "--proposal",
            str(uuid4()),
            "--revision",
            "1",
            "--baseline-commit",
            BASELINE,
            "--allow",
            "src",
            "--allow",
            "tests",
            "--prohibit",
            "docs",
            "--exclude",
            "Does not cover /the MCP transport or ../docs, including src\\generated.",
            "--work-type",
            "refactor",
        ]
    )

    assert args.baseline_commit == BASELINE
    assert args.allow == ["src", "tests"]
    assert args.prohibit == ["docs"]
    assert args.exclude == [
        "Does not cover /the MCP transport or ../docs, including src\\generated."
    ]
    assert args.work_type == "refactor"


def test_scope_recorded_is_false_for_a_plain_scope(project_store, applied):
    scope = scope_for(project_store, applied)

    assert scope.baseline_commit is None
    assert scope.work_type == "behavior_implementation"
    assert scope.scope_recorded is False
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    assert get_implementation_contract(project_store, contract.id).scope_recorded is False
