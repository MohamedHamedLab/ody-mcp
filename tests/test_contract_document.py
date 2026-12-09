"""The digest-bound contract brief the owner reads before authorising work.

The brief is rendered from the same contract revision preview the CLI prints:
the scoped records, the behaviour being implemented, constraining decisions,
the scope being authorised, the validation verdict and what is not checked.
Verbatim record text is reproduced in full.
"""

# ruff: noqa: F811 - imported fixtures are parameters of the tests below.

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from test_implementation_contracts import apply_fixture

from ody_mcp.application.contract_document import (
    ContractBriefHeader,
    ContractBriefStaleError,
    ContractDocumentError,
    read_contract_brief_header,
    render_contract_document,
    verify_contract_brief_matches,
)
from ody_mcp.application.generated_markdown import (
    CONTRACT_BRIEF_BODY_BOUNDS,
    VERBATIM_INDENT,
    VERBATIM_INTRO,
    validate_generated_markdown,
)
from ody_mcp.application.implementation_contract_authorization import (
    preview_contract_revision_authorization,
)
from ody_mcp.application.proposal_drafting import draft_proposal
from ody_mcp.cli import main as runtime_main
from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    RequirementKind,
)
from ody_mcp.domain.proposals import CreateRecord, ReviseRecord
from ody_mcp.implementation_store import (
    authorize_implementation,
    preview_implementation_scope,
    revise_implementation_contract,
)

_FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
COMMIT = "a" * 40
ALLOWED_PATH = "src/corrections.py"

_LONG_STATEMENT = (
    "When an owner corrects a discovered fact the system preserves the original "
    "value next to the corrected value, records who made the correction and when, "
    "keeps the reason the correction was made, and shows the whole chain to every "
    "reviewer who later opens the profile page, so that no fact is overwritten in "
    "place, no earlier decision is silently lost, and the audit trail remains "
    "readable even after the business is renamed, merged or transferred to a new "
    "owner who has never seen the earlier corrections before."
)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _FIXED


def _body(document: str) -> str:
    match = re.match(r"\A---\n.*?\n---\n", document, re.DOTALL)
    assert match is not None, "the document must start with front matter"
    return document[match.end() :]


def _body_lines(document: str) -> list[str]:
    return _body(document).splitlines()


def _write(tmp_path: Path, document: str, name: str = "brief.md") -> Path:
    path = tmp_path / name
    path.write_text(document, encoding="utf-8")
    return path


def _contract(
    project_store,
    graph,
    *,
    after_statement: str | None = None,
    exclusions=(),
    prohibited_paths=(),
):
    requirement, _, behaviour, _ = graph
    criterion = behaviour.acceptance_criteria[0]
    revised_behaviour = behaviour.model_copy(
        update={
            "revision": 2,
            "statement": after_statement or behaviour.statement,
            "acceptance_criteria": (
                criterion.model_copy(update={"statement": "Original provenance is preserved."}),
            ),
        }
    )
    operations = (
        ReviseRecord(
            expected_revision=1,
            record=requirement.model_copy(
                update={
                    "revision": 2,
                    "requirement_kind": RequirementKind.FUNCTIONAL,
                }
            ),
        ),
        ReviseRecord(expected_revision=1, record=revised_behaviour),
    )
    proposal = draft_proposal(
        project_store,
        title="Improve information corrections",
        summary="Refine the scoped requirement and behavior.",
        rationale="Keep information corrections reviewable.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=operations,
    )
    apply_fixture(project_store, proposal)
    scope = preview_implementation_scope(
        project_store,
        proposal.proposal_id,
        proposal.revision,
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
        prohibited_paths=prohibited_paths,
        exclusions=exclusions,
    )
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")
    return contract, proposal


def _draft(project_store, contract, *, open_questions=()):
    return revise_implementation_contract(
        project_store,
        contract.id,
        expected_revision=1,
        rationale="Widen scope to the correction module.",
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
        exclusions=("Covers the correction module.",),
        open_questions=open_questions,
    )


def _governed_snapshot(project_store):
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "change_proposals",
        "change_proposal_revisions",
        "proposal_approvals",
        "implementation_contracts",
        "implementation_contract_revisions",
    )
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        rows = {
            table: [
                tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in tables
        }
    return project_store.get_summary().graph_revision, rows


def _section_text(document: str, heading: str) -> str:
    """Join one section's prose, stripping bullet markers so wrapping is invisible."""
    lines = _body_lines(document)
    start = lines.index(heading) + 1
    collected: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        stripped = line.lstrip()
        while stripped.startswith("- "):
            stripped = stripped[2:]
        collected.append(stripped)
    return " ".join(part for part in collected if part)


def _plain_runs(document: str) -> list[str]:
    lines = _body_lines(document)
    filtered: list[str] = []
    in_verbatim = False
    for line in lines:
        if line.strip() == VERBATIM_INTRO:
            in_verbatim = True
            continue
        if in_verbatim:
            if line.startswith(VERBATIM_INDENT):
                continue
            in_verbatim = False
        filtered.append(line)

    runs: list[str] = []
    current: list[str] = []
    for line in filtered:
        stripped = line.lstrip()
        plain = bool(stripped) and not (
            stripped.startswith("#") or stripped.startswith("- ") or re.match(r"\d+\. ", stripped)
        )
        if plain:
            current.append(line)
        else:
            if current:
                runs.append("\n".join(current))
            current = []
    if current:
        runs.append("\n".join(current))
    return runs


# Rendering --------------------------------------------------------------------


def test_document_contains_every_section_in_order(project_store, graph):
    contract, _ = _contract(project_store, graph)

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    headings = [line for line in document.splitlines() if line.startswith("## ")]
    assert headings == [
        "## What this authorises",
        "## The behaviour being implemented",
        "## Decisions that constrain it",
        "## The scope you are authorising",
        "## How this will be checked",
        "## What this does not check",
        "## What this does not do",
    ]
    assert document.startswith("---\nkind: contract-brief\n")
    assert "**Generated file.** Authorisation binds to digest " in document


def test_scoped_records_and_behaviour_criteria_render(project_store, graph):
    contract, proposal = _contract(project_store, graph)
    behaviour = next(record for record in contract.scope.records if isinstance(record, Behavior))
    criterion = behaviour.acceptance_criteria[0]

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    assert f'Requirement "{proposal.title}"' not in document
    for record in contract.scope.records:
        assert (
            f'{record.kind.value.title()} "{record.title}" — revision '
            f"{record.revision} ({record.id})."
        ) in document
    assert f"### Behavior — {behaviour.title}" in document
    assert behaviour.statement in document
    assert f"- **Criterion 1** ({criterion.id}):" in document
    assert criterion.statement in document


def test_constraining_decisions_render_with_their_selected_option(project_store, graph):
    contract, _ = _contract(project_store, graph)
    _, _, _, decision = graph
    selected = next(
        option for option in decision.options if option.id == decision.selected_option_id
    )

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)
    section = _section_text(document, "## Decisions that constrain it")

    assert f"- **{decision.title}**: " in document
    assert decision.question in section
    assert "— selected: " in section
    assert selected.description in section
    assert str(selected.id) in section


def test_scope_fields_and_exclusions_render(project_store, graph):
    contract, _ = _contract(
        project_store,
        graph,
        exclusions=("Does not cover the MCP transport.",),
    )

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    assert f"- **May change:** {ALLOWED_PATH}" in document
    assert "- **May not change:** anything not listed under May change." in document
    assert "none recorded" not in document
    assert f"- **Baseline:** {COMMIT}" in document
    assert "- **Excluded:**" in document
    assert "  - Does not cover the MCP transport." in document
    assert "- **Work type:** behavior_implementation" in document


def test_prohibited_paths_are_listed_with_the_default_deny_rule(project_store, graph):
    contract, _ = _contract(
        project_store,
        graph,
        prohibited_paths=("docs/", "infra/"),
    )

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    assert (
        "- **May not change:** docs/, infra/, and anything not listed under May change." in document
    )


def test_only_excluded_items_are_nested_bullets(project_store, graph):
    contract, _ = _contract(
        project_store,
        graph,
        exclusions=("Does not cover the MCP transport.",),
    )

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)
    nested = [line for line in document.splitlines() if line.startswith("  - ")]

    assert nested == ["  - Does not cover the MCP transport."]


def test_a_wrapped_not_checked_message_uses_an_indented_continuation(project_store, graph):
    contract, _ = _contract(project_store, graph)

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)
    lines = document.splitlines()

    starts = [
        index for index, line in enumerate(lines) if line.startswith("- diff_scope_unverified: ")
    ]
    assert len(starts) == 1
    continuation = lines[starts[0] + 1]
    assert continuation.startswith("  ")
    assert not continuation.startswith("  - ")
    assert "check_implementation_scope" in continuation


def test_validation_verdict_and_not_checked_boundaries_render(project_store, graph):
    contract, _ = _contract(project_store, graph)

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    assert "Eligible for authorisation." in document
    assert "- Nothing blocks authorisation." in document
    assert "- baseline_commit_unverified: " in document
    assert "- diff_scope_unverified: " in document
    assert "- symbol_restrictions_unsupported: " in document
    assert "- It does not verify the commit exists." in document
    assert "- It does not check a diff at authorisation." in document
    assert "- It does not restrict symbols." in document


def test_ineligible_revision_names_the_blocking_code(project_store, graph):
    contract, _ = _contract(project_store, graph)
    _draft(project_store, contract, open_questions=("Is the rejection case in scope?",))

    document = render_contract_document(project_store, contract.id, 2, generated=_FIXED)

    assert "Not eligible for authorisation." in document
    assert "[scope_completeness] unresolved_implementation_question:" in document


def test_verbatim_behaviour_statement_of_about_six_hundred_characters_round_trips(
    project_store, graph
):
    assert 500 <= len(_LONG_STATEMENT) <= 700
    contract, _ = _contract(project_store, graph, after_statement=_LONG_STATEMENT)

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    lines = document.splitlines()
    statement_index = next(index for index, line in enumerate(lines) if line == "- **Statement:**")
    assert lines[statement_index + 1] == VERBATIM_INTRO
    chunks: list[str] = []
    index = statement_index + 2
    while index < len(lines) and lines[index].startswith(VERBATIM_INDENT):
        chunks.append(lines[index][len(VERBATIM_INDENT) :])
        index += 1

    assert " ".join(chunks) == _LONG_STATEMENT
    assert all(len(line) <= 100 for line in lines)


def test_composed_prose_has_no_three_consecutive_plain_lines(project_store, graph):
    contract, _ = _contract(project_store, graph)

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    for run in _plain_runs(document):
        assert len(run.splitlines()) <= 2, f"composed run is too long: {run!r}"


# Format rules -----------------------------------------------------------------


def test_format_rules_hold(project_store, graph):
    contract, _ = _contract(project_store, graph)

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    body = _body_lines(document)
    assert 20 <= len(body) <= 140
    assert all(len(line) <= 100 for line in document.splitlines())
    assert all(not line.startswith("|") for line in body)
    assert all(
        not (line.strip() and "|" in line.strip() and set(line.strip()) <= set("-|: "))
        for line in body
    )
    assert document.endswith("\n") and not document.endswith("\n\n")
    assert "\r" not in document
    assert all(line == line.rstrip() for line in document.splitlines())


def test_document_is_deterministic_given_a_frozen_timestamp(project_store, graph):
    contract, _ = _contract(project_store, graph)

    first = render_contract_document(project_store, contract.id, 1, generated=_FIXED)
    second = render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    assert first == second


def test_a_stub_below_the_twenty_line_floor_is_rejected():
    stub = "---\nkind: contract-brief\n---\n\n# Contract\n\n- one\n"

    with pytest.raises(ContractDocumentError) as raised:
        validate_generated_markdown(
            stub,
            error_type=ContractDocumentError,
            min_body_lines=CONTRACT_BRIEF_BODY_BOUNDS.minimum,
            max_body_lines=CONTRACT_BRIEF_BODY_BOUNDS.maximum,
            verbatim_indent=VERBATIM_INDENT,
        )

    assert "20" in str(raised.value)
    assert "lines" in str(raised.value)


def test_a_document_over_one_hundred_and_forty_lines_raises_naming_the_limit(project_store):
    records = tuple(
        Behavior(
            id=uuid4(),
            revision=1,
            title=f"Behavior {index}",
            statement=f"Behavior statement {index}.",
            acceptance_criteria=(
                AcceptanceCriterion(
                    id=uuid4(),
                    statement=f"Criterion statement {index}.",
                ),
            ),
        )
        for index in range(14)
    )
    proposal = draft_proposal(
        project_store,
        title="Many behaviours",
        summary="A contract too long for the ceiling.",
        rationale="Exercise the upper bound.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=tuple(CreateRecord(record=record) for record in records),
    )
    apply_fixture(project_store, proposal)
    scope = preview_implementation_scope(
        project_store,
        proposal.proposal_id,
        proposal.revision,
        baseline_commit=COMMIT,
        allowed_paths=(ALLOWED_PATH,),
    )
    contract = authorize_implementation(project_store, scope, "Fixture authorizer")

    with pytest.raises(ContractDocumentError) as raised:
        render_contract_document(project_store, contract.id, 1, generated=_FIXED)

    message = str(raised.value)
    assert "140" in message
    assert "lines" in message


# Front matter -----------------------------------------------------------------


def _header_text(*, kind="contract-brief", contract=None, revision=1, digest="a" * 64):
    contract = contract or uuid4()
    return (
        "---\n"
        f"kind: {kind}\n"
        f"contract: {contract}\n"
        f"revision: {revision}\n"
        "state: authorized\n"
        f"digest: {digest}\n"
        f"baseline: {COMMIT}\n"
        "eligible: true\n"
        "generated: 2026-01-02T03:04:05+00:00\n"
        "note: Generated file. Editing it changes nothing. Authorisation binds to the digest.\n"
        "---\n\n# Contract\n"
    )


def test_front_matter_records_the_exact_digest(project_store, graph):
    contract, _ = _contract(project_store, graph)

    document = render_contract_document(project_store, contract.id, 1, generated=_FIXED)
    preview = preview_contract_revision_authorization(project_store, contract.id, 1)

    assert "kind: contract-brief" in document
    assert f"contract: {contract.id}" in document
    assert "revision: 1" in document
    assert "state: authorized" in document
    assert f"digest: {preview.digest}" in document
    assert f"baseline: {COMMIT}" in document
    assert "eligible: true" in document


def test_read_header_accepts_a_well_formed_document(tmp_path):
    contract_id = uuid4()
    path = _write(tmp_path, _header_text(contract=contract_id))

    header = read_contract_brief_header(path)

    assert isinstance(header, ContractBriefHeader)
    assert header.contract == contract_id
    assert header.revision == 1
    assert header.eligible is True


def test_verify_accepts_the_matching_revision_and_digest(tmp_path):
    contract_id = uuid4()
    digest = "a" * 64
    path = _write(tmp_path, _header_text(contract=contract_id, digest=digest))

    verify_contract_brief_matches(path, contract_id, 1, digest)


def test_verify_refuses_a_stale_digest_and_names_both(tmp_path):
    contract_id = uuid4()
    file_digest = "a" * 64
    stored_digest = "b" * 64
    path = _write(tmp_path, _header_text(contract=contract_id, digest=file_digest))

    with pytest.raises(ContractBriefStaleError) as raised:
        verify_contract_brief_matches(path, contract_id, 1, stored_digest)

    message = str(raised.value)
    assert file_digest in message
    assert stored_digest in message
    assert "stale" in message.lower()


def test_verify_refuses_a_different_contract_or_revision(tmp_path):
    contract_id = uuid4()
    digest = "a" * 64

    wrong_contract = _write(
        tmp_path,
        _header_text(contract=uuid4(), digest=digest),
        name="wrong-contract.md",
    )
    with pytest.raises(ContractBriefStaleError):
        verify_contract_brief_matches(wrong_contract, contract_id, 1, digest)

    wrong_revision = _write(
        tmp_path,
        _header_text(contract=contract_id, digest=digest, revision=2),
        name="wrong-revision.md",
    )
    with pytest.raises(ContractBriefStaleError):
        verify_contract_brief_matches(wrong_revision, contract_id, 1, digest)


# CLI --------------------------------------------------------------------------


def test_cli_contract_brief_writes_the_default_path(project_store, graph, monkeypatch, capsys):
    contract, _ = _contract(project_store, graph)
    monkeypatch.setattr("ody_mcp.application.contract_document.datetime", _FrozenDatetime)
    expected = render_contract_document(project_store, contract.id, 1)

    main(
        [
            "contract-brief",
            "--state",
            str(project_store.database_path),
            "--contract",
            str(contract.id),
            "--revision",
            "1",
        ]
    )

    summary = project_store.get_summary()
    target = (
        Path(summary.repository_root)
        / ".ody"
        / "contracts"
        / f"contract-{str(contract.id)[:12]}-r1.md"
    )
    captured = capsys.readouterr()
    assert Path(captured.out.strip()) == target.resolve()
    assert target.read_text(encoding="utf-8") == expected
    assert "# Implementation contract — Improve information corrections" in expected


def _authorize_args(store, contract, *, revision=1, file: Path | None = None):
    arguments = [
        "authorize-implementation",
        "--state",
        str(store.database_path),
        "--contract",
        str(contract.id),
        "--revision",
        str(revision),
        "--approver",
        "Owner",
    ]
    if file is not None:
        arguments.extend(["--file", str(file)])
    return arguments


def test_cli_authorize_with_a_matching_file_reaches_the_prompt(
    project_store, graph, tmp_path, monkeypatch
):
    contract, _ = _contract(project_store, graph)
    draft = _draft(project_store, contract)
    path = _write(
        tmp_path,
        render_contract_document(project_store, contract.id, 2, generated=_FIXED),
    )
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    called = {"value": False}

    def fake_input(prompt=""):
        called["value"] = True
        return "n"

    monkeypatch.setattr("builtins.input", fake_input)

    main(_authorize_args(project_store, contract, revision=2, file=path))

    assert called["value"] is True
    assert draft.revision == 2


def test_cli_authorize_refuses_an_old_revision_file_as_stale(
    project_store, graph, tmp_path, monkeypatch, capsys
):
    contract, _ = _contract(project_store, graph)
    _draft(project_store, contract)
    first_digest = preview_contract_revision_authorization(project_store, contract.id, 1).digest
    path = _write(
        tmp_path,
        render_contract_document(project_store, contract.id, 1, generated=_FIXED),
    )
    second_digest = preview_contract_revision_authorization(project_store, contract.id, 2).digest
    assert first_digest != second_digest

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for a stale brief")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(_authorize_args(project_store, contract, revision=2, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert "Nothing was changed" in captured.err
    assert "stale" in captured.err.lower()
    assert "revision 1" in captured.err


def test_cli_authorize_refuses_a_mismatched_digest_naming_both(
    project_store, graph, tmp_path, monkeypatch, capsys
):
    contract, _ = _contract(project_store, graph)
    _draft(project_store, contract)
    first_digest = preview_contract_revision_authorization(project_store, contract.id, 1).digest
    second_digest = preview_contract_revision_authorization(project_store, contract.id, 2).digest
    document = render_contract_document(project_store, contract.id, 2, generated=_FIXED)
    tampered = document.replace(f"digest: {second_digest}", f"digest: {first_digest}")
    assert tampered != document
    path = _write(tmp_path, tampered)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for a mismatched digest")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(_authorize_args(project_store, contract, revision=2, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert first_digest in captured.err
    assert second_digest in captured.err
    assert "Nothing was changed" in captured.err
    assert "stale" in captured.err.lower()


def test_cli_authorize_refuses_a_malformed_file(
    project_store, graph, tmp_path, monkeypatch, capsys
):
    contract, _ = _contract(project_store, graph)
    _draft(project_store, contract)
    path = _write(tmp_path, "no front matter here\n")
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for a malformed brief")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(_authorize_args(project_store, contract, revision=2, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert "Ody error [INVALID_ARGUMENT]:" in captured.err
    assert "Nothing was changed" in captured.err


def test_cli_authorize_refuses_file_in_proposal_mode(project_store, monkeypatch, capsys):
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for an invalid argument")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "authorize-implementation",
                "--state",
                str(project_store.database_path),
                "--proposal",
                str(uuid4()),
                "--revision",
                "1",
                "--file",
                "brief.md",
            ]
        )

    assert raised.value.code == 1
    assert "Ody error [INVALID_ARGUMENT]:" in capsys.readouterr().err


def test_rendering_and_writing_are_read_only(project_store, graph, tmp_path):
    contract, _ = _contract(project_store, graph)
    before = _governed_snapshot(project_store)
    target = tmp_path / "contract.md"

    render_contract_document(project_store, contract.id, 1, generated=_FIXED)
    main(
        [
            "contract-brief",
            "--state",
            str(project_store.database_path),
            "--contract",
            str(contract.id),
            "--revision",
            "1",
            "--out",
            str(target),
        ]
    )

    after = _governed_snapshot(project_store)
    assert after == before
    assert target.exists()


def main(argv):
    return runtime_main(argv, _legacy=True)
