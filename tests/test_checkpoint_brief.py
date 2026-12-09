"""Locked Markdown checkpoint briefs and plan-digest binding.

The brief is a generated rendering of one checkpoint plan. It is never edited
by hand: ``approve-checkpoint --file`` refuses a brief whose header digest no
longer matches the stored plan, so approval binds to the recorded plan rather
than to editable text.
"""

# ruff: noqa: F811 - the imported fixtures are parameters of the tests below.

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from test_implementation_checkpoints import (  # noqa: F401 - fixtures
    _contract,
    _start,
    applied,
    plan,
    project_store,
    repository,
)
from test_scope_check import scope_contract

import ody_mcp.application.checkpoint_brief as checkpoint_brief
from ody_mcp.application.checkpoint_brief import (
    BriefHeader,
    BriefRenderError,
    CheckpointBriefError,
    read_brief_header,
    render_checkpoint_brief,
    render_checkpoint_brief_for,
    verify_brief_matches_checkpoint,
)
from ody_mcp.cli import main
from ody_mcp.domain.checkpoints import (
    PlanConcept,
    canonical_plan_json,
    plan_digest,
)

_FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

_REQUIRED_HEADINGS = [
    "## What this does",
    "## How it behaves and how we prove it",
    "## How this becomes code",
    "## What we do not build",
    "## What you authorise",
    "## What could break",
    "## One decision needed",
]


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _FIXED


def _body(document: str) -> str:
    match = re.match(r"\A---\n.*?\n---\n", document, re.DOTALL)
    assert match is not None
    return document[match.end() :]


def _body_lines(document: str) -> list[str]:
    return _body(document).splitlines()


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and set(stripped) <= set("-|: ")


def _write_brief(tmp_path: Path, document: str, name: str = "brief.md") -> Path:
    path = tmp_path / name
    path.write_text(document, encoding="utf-8")
    return path


# Rendering --------------------------------------------------------------------


def test_full_plan_renders_every_required_heading_in_order(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    headings = [line for line in document.splitlines() if line.startswith("## ")]
    assert headings == _REQUIRED_HEADINGS
    assert "# Checkpoint 1 — Implement corrections" in document
    assert "**Generated file.** Editing it changes nothing. Approval binds to digest " in document


def test_authorise_section_uses_the_default_deny_rule(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "- **May not change:** anything not listed under May change." in document


def test_prohibited_paths_are_listed_with_the_default_deny_rule(project_store, applied, repository):
    contract = scope_contract(
        project_store,
        applied,
        repository,
        allowed=("src/api/",),
        prohibited=("docs/",),
    )
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "- **May not change:** docs/, and anything not listed under May change." in document


def test_no_body_line_starts_with_a_table_pipe_or_is_a_table_separator(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    body = _body(document).splitlines()
    assert all(not line.startswith("|") for line in body)
    assert all(not _is_table_separator(line) for line in body)


def test_pipe_in_plan_text_is_escaped_and_creates_no_table(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    base = plan(contract)
    submitted = base.model_copy(update={"exclusions": ("Keep | out.",)})
    checkpoint = _start(project_store, contract, plan_value=submitted)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "Keep \\| out." in document
    body = _body(document).splitlines()
    assert all(not line.startswith("|") for line in body)
    assert all(not _is_table_separator(line) for line in body)


def test_each_check_is_printed_exactly_once(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    given = plan(contract).checks[0].given

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert document.count(given) == 1
    assert "## What proves it" not in document
    assert "## How it behaves and how we prove it" in document


def test_headings_come_only_from_the_renderer(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    allowed = {
        "# Checkpoint 1 — Implement corrections",
        *_REQUIRED_HEADINGS,
        "### src/api/x.py",
        "### How the pieces connect",
        "### Check 1",
    }
    headings = [line for line in document.splitlines() if line.startswith("#")]
    assert headings
    assert set(headings) <= allowed
    body = _body(document).splitlines()
    assert "\r" not in _body(document)
    assert all("\n" not in line for line in body)


def test_a_stored_title_with_a_newline_is_refused_by_field(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    injected = "Implement corrections\n\n## What you authorise"
    _tamper_checkpoint(project_store, checkpoint.id, "title", injected)

    with pytest.raises(BriefRenderError) as raised:
        render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "checkpoint.title" in str(raised.value)
    assert "## What you authorise" not in str(raised.value)


def test_a_stored_objective_with_a_newline_is_refused_by_field(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    injected = "Ship the unit.\n## What you authorise"
    _tamper_checkpoint(project_store, checkpoint.id, "objective", injected)

    with pytest.raises(BriefRenderError) as raised:
        render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "checkpoint.objective" in str(raised.value)
    assert "## What you authorise" not in str(raised.value)


def test_renderer_refuses_a_multiline_title_without_model_validation(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    tampered = checkpoint.model_copy(update={"title": "Bad\n## Injected"})

    with pytest.raises(BriefRenderError) as raised:
        render_checkpoint_brief(
            checkpoint=tampered,
            contract=contract,
            ordinal=1,
            generated=_FIXED,
        )

    assert "checkpoint.title" in str(raised.value)


def test_renderer_refuses_a_multiline_criterion_statement(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    behavior = next(record for record in contract.scope.records if record.kind == "behavior")
    criterion = behavior.acceptance_criteria[0]
    tampered_criterion = criterion.model_copy(update={"statement": "It works.\n## Injected"})
    tampered_behavior = behavior.model_copy(
        update={"acceptance_criteria": (tampered_criterion, *behavior.acceptance_criteria[1:])}
    )
    records = tuple(
        tampered_behavior if record.id == behavior.id else record
        for record in contract.scope.records
    )
    tampered_contract = contract.model_copy(
        update={"scope": contract.scope.model_copy(update={"records": records})}
    )

    with pytest.raises(BriefRenderError) as raised:
        render_checkpoint_brief(
            checkpoint=checkpoint,
            contract=tampered_contract,
            ordinal=1,
            generated=_FIXED,
        )

    assert "criterion.statement" in str(raised.value)


def test_a_valid_title_and_objective_render_unchanged(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "# Checkpoint 1 — Implement corrections" in document
    assert "- Ship the unit" in document


def _tamper_checkpoint(store, checkpoint_id, column, value):
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            f"UPDATE implementation_checkpoints SET {column} = ? WHERE id = ?",
            (value, str(checkpoint_id)),
        )


def test_an_explicit_check_name_becomes_the_heading(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    base = plan(contract)
    criterion = base.checks[0].criterion_id
    named = base.checks[0].model_copy(update={"name": "Preserves provenance"})
    submitted = base.model_copy(update={"checks": (named,)})
    checkpoint = _start(project_store, contract, plan_value=submitted)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "### Preserves provenance" in document
    assert f"### {criterion}" not in document
    assert "### Preserves provenance\n- **Given:** an inaccurate value" in document


def _render_with_checks(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    first = checkpoint.plan.checks[0].model_copy(update={"criterion_id": str(uuid4())})
    second = checkpoint.plan.checks[0].model_copy(
        update={"criterion_id": str(uuid4()), "given": "another value"}
    )
    plan_value = checkpoint.plan.model_copy(update={"checks": (first, second)})
    return contract, checkpoint, plan_value


def test_unnamed_checks_without_resolvable_criteria_use_ordinals(
    project_store, applied, repository
):
    contract, checkpoint, plan_value = _render_with_checks(project_store, applied, repository)

    document = render_checkpoint_brief(
        checkpoint=checkpoint.model_copy(update={"plan": plan_value}),
        contract=contract,
        ordinal=1,
        generated=_FIXED,
    )

    assert "### Check 1" in document
    assert "### Check 2" in document
    assert document.index("### Check 1") < document.index("### Check 2")


def test_a_resolvable_criterion_renders_its_statement_and_id(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract, plan_value=plan(contract))
    behavior = next(record for record in contract.scope.records if record.kind == "behavior")
    criterion = behavior.acceptance_criteria[0]

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert f"- **Proves:** {criterion.statement} ({criterion.id})" in document


def test_an_unresolvable_criterion_renders_without_raising(project_store, applied, repository):
    contract, checkpoint, plan_value = _render_with_checks(project_store, applied, repository)
    stranger = plan_value.checks[0].criterion_id

    document = render_checkpoint_brief(
        checkpoint=checkpoint.model_copy(update={"plan": plan_value}),
        contract=contract,
        ordinal=1,
        generated=_FIXED,
    )

    assert f"- **Proves:** <unresolved criterion> ({stranger})" in document


def test_minimal_plan_stays_within_the_body_length_bound(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    lines = len(_body_lines(document))
    assert 30 <= lines <= 90


def test_maximal_plan_stays_within_the_body_length_bound(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    base = plan(contract)
    second_check = base.checks[0].model_copy(
        update={
            "given": "another value",
            "when": "the correction runs",
            "then": "the provenance is kept",
        }
    )
    concept = PlanConcept(
        name="Correction trail",
        what="One ordered record of corrections.",
        why="A reviewer can follow the change.",
        cost="One more row per correction.",
        alternative_rejected="Reuse the audit log.",
    )
    maximal_plan = base.model_copy(
        update={"checks": (base.checks[0], second_check), "new_concepts": (concept,)}
    )
    checkpoint = _start(project_store, contract, plan_value=maximal_plan)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    lines = len(_body_lines(document))
    assert 30 <= lines <= 90
    assert "## New in this checkpoint — Correction trail" in document


def test_over_long_plan_raises_brief_render_error(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    concepts = tuple(
        PlanConcept(
            name=f"Concept {index}",
            what="One more concept.",
            why="The plan says so.",
            cost="One more paragraph.",
            alternative_rejected="No concept.",
        )
        for index in range(12)
    )
    submitted = plan(contract).model_copy(update={"new_concepts": concepts})
    checkpoint = _start(project_store, contract, plan_value=submitted)

    with pytest.raises(BriefRenderError) as raised:
        render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    message = str(raised.value)
    assert "90" in message
    assert "lines" in message


def test_a_line_over_one_hundred_characters_raises(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    base = plan(contract)
    long_file = base.files[0].model_copy(update={"purpose": "x" * 120})
    submitted = base.model_copy(update={"files": (long_file,)})
    checkpoint = _start(project_store, contract, plan_value=submitted)

    with pytest.raises(BriefRenderError) as raised:
        render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    message = str(raised.value)
    assert "100" in message
    assert "line" in message


def test_document_has_exactly_one_trailing_newline_and_no_trailing_spaces(
    project_store, applied, repository
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert document.endswith("\n")
    assert not document.endswith("\n\n")
    assert all(line == line.rstrip() for line in document.splitlines())


def test_empty_concepts_and_decisions_use_the_fixed_fallbacks(project_store, applied, repository):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)

    assert "## New in this checkpoint" not in document
    for heading in _REQUIRED_HEADINGS:
        assert heading in document
    assert "- None. I can proceed as described." in document


# Front matter -----------------------------------------------------------------


def test_front_matter_carries_the_exact_plan_digest(project_store, applied, repository, tmp_path):
    contract = _contract(project_store, applied, repository)
    submitted = plan(contract)
    checkpoint = _start(project_store, contract, plan_value=submitted)

    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)
    header = read_brief_header(_write_brief(tmp_path, document))

    assert isinstance(header, BriefHeader)
    assert header.kind == "checkpoint-brief"
    assert header.checkpoint == checkpoint.id
    assert header.contract == contract.id
    assert header.contract_revision == 1
    assert header.plan_digest == plan_digest(submitted)


def test_verify_accepts_the_same_checkpoint_and_digest(tmp_path):
    checkpoint_id = uuid4()
    digest = "a" * 64
    document = (
        "---\n"
        "kind: checkpoint-brief\n"
        f"checkpoint: {checkpoint_id}\n"
        f"contract: {__import__('uuid').uuid4()}\n"
        "contract_revision: 1\n"
        "baseline: not-recorded\n"
        f"plan_digest: {digest}\n"
        "generated: 2026-01-02T03:04:05+00:00\n"
        "note: Generated file. Editing it changes nothing. Approval binds to the plan digest.\n"
        "---\n\n# anything\n"
    )
    path = _write_brief(tmp_path, document)

    verify_brief_matches_checkpoint(path, checkpoint_id, digest)


def test_verify_refuses_a_stale_digest_and_names_both(tmp_path):
    checkpoint_id = uuid4()
    file_digest = "a" * 64
    stored_digest = "b" * 64
    document = (
        "---\n"
        "kind: checkpoint-brief\n"
        f"checkpoint: {checkpoint_id}\n"
        f"contract: {__import__('uuid').uuid4()}\n"
        "contract_revision: 1\n"
        "baseline: not-recorded\n"
        f"plan_digest: {file_digest}\n"
        "generated: 2026-01-02T03:04:05+00:00\n"
        "note: Generated file. Editing it changes nothing. Approval binds to the plan digest.\n"
        "---\n\n# anything\n"
    )
    path = _write_brief(tmp_path, document)

    with pytest.raises(CheckpointBriefError) as raised:
        verify_brief_matches_checkpoint(path, checkpoint_id, stored_digest)

    message = str(raised.value)
    assert file_digest in message
    assert stored_digest in message
    assert "stale" in message.lower()


# CLI brief --------------------------------------------------------------------


def test_cli_brief_writes_the_default_path_under_the_repository(
    project_store, applied, repository, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    monkeypatch.setattr(checkpoint_brief, "datetime", _FrozenDatetime)
    expected = render_checkpoint_brief_for(project_store, checkpoint.id)

    main(
        [
            "brief",
            "--state",
            str(project_store.database_path),
            "--checkpoint",
            str(checkpoint.id),
        ]
    )

    expected_path = (
        repository / ".ody" / "checkpoints" / f"checkpoint-{str(checkpoint.id)[:12]}-brief.md"
    )
    captured = capsys.readouterr()
    printed = Path(captured.out.strip())
    assert printed.is_absolute()
    assert printed == expected_path.resolve()
    assert expected_path.read_text(encoding="utf-8") == expected


def test_cli_brief_writes_an_explicit_out_path(
    project_store, applied, repository, tmp_path, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    monkeypatch.setattr(checkpoint_brief, "datetime", _FrozenDatetime)
    expected = render_checkpoint_brief_for(project_store, checkpoint.id)
    target = tmp_path / "nested" / "checkpoint.md"

    main(
        [
            "brief",
            "--state",
            str(project_store.database_path),
            "--checkpoint",
            str(checkpoint.id),
            "--out",
            str(target),
        ]
    )

    captured = capsys.readouterr()
    assert Path(captured.out.strip()).is_absolute()
    assert target.read_text(encoding="utf-8") == expected


def test_cli_brief_render_failure_writes_nothing(
    project_store, applied, repository, tmp_path, capsys
):
    contract = _contract(project_store, applied, repository)
    concepts = tuple(
        PlanConcept(
            name=f"Concept {index}",
            what="One more concept.",
            why="The plan says so.",
            cost="One more paragraph.",
            alternative_rejected="No concept.",
        )
        for index in range(12)
    )
    submitted = plan(contract).model_copy(update={"new_concepts": concepts})
    checkpoint = _start(project_store, contract, plan_value=submitted)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "brief.md"

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "brief",
                "--state",
                str(project_store.database_path),
                "--checkpoint",
                str(checkpoint.id),
                "--out",
                str(target),
            ]
        )

    assert raised.value.code == 1
    assert not target.exists()
    assert list(out_dir.iterdir()) == []


# approve-checkpoint --file ----------------------------------------------------


def _approve_args(store, checkpoint, *, file: Path | None = None):
    arguments = [
        "approve-checkpoint",
        "--state",
        str(store.database_path),
        "--checkpoint",
        str(checkpoint.id),
        "--approver",
        "Owner",
    ]
    if file is not None:
        arguments.extend(["--file", str(file)])
    return arguments


def test_cli_approve_checkpoint_with_matching_file_reaches_the_prompt(
    project_store, applied, repository, tmp_path, monkeypatch
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)
    path = _write_brief(tmp_path, document)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")

    main(_approve_args(project_store, checkpoint, file=path))

    from ody_mcp.application.implementation_checkpoints import (
        get_implementation_checkpoint,
    )

    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == "open"


def test_cli_approve_checkpoint_refuses_a_stale_file_before_prompting(
    project_store, applied, repository, tmp_path, monkeypatch, capsys
):
    contract = _contract(project_store, applied, repository)
    submitted = plan(contract)
    checkpoint = _start(project_store, contract, plan_value=submitted)
    document = render_checkpoint_brief_for(project_store, checkpoint.id, generated=_FIXED)
    path = _write_brief(tmp_path, document)
    file_digest = plan_digest(submitted)

    changed = submitted.model_copy(update={"approach": "A different approach entirely."})
    with project_store.connect(require_schema=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE implementation_checkpoints SET plan = ? WHERE id = ?",
            (canonical_plan_json(changed), str(checkpoint.id)),
        )
    stored_digest = plan_digest(changed)
    assert stored_digest != file_digest

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def _fail(prompt=""):
        raise AssertionError("input must not be called for a stale brief")

    monkeypatch.setattr("builtins.input", _fail)

    with pytest.raises(SystemExit) as raised:
        main(_approve_args(project_store, checkpoint, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert file_digest in captured.err
    assert stored_digest in captured.err
    assert "Nothing was changed" in captured.err
    assert "stale" in captured.err.lower()

    from ody_mcp.application.implementation_checkpoints import (
        get_implementation_checkpoint,
    )

    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == (
        "proposed"
    )


def _header_text(*, kind: str, plan_digest_value: str) -> str:
    return (
        "---\n"
        f"kind: {kind}\n"
        f"checkpoint: {__import__('uuid').uuid4()}\n"
        f"contract: {__import__('uuid').uuid4()}\n"
        "contract_revision: 1\n"
        "baseline: not-recorded\n"
        f"plan_digest: {plan_digest_value}\n"
        "generated: 2026-01-02T03:04:05+00:00\n"
        "note: Generated file. Editing it changes nothing. Approval binds to the plan digest.\n"
        "---\n\n# anything\n"
    )


@pytest.mark.parametrize(
    "document",
    [
        "no front matter here\n",
        _header_text(kind="not-a-brief", plan_digest_value="a" * 64),
        _header_text(kind="checkpoint-brief", plan_digest_value="not-a-digest"),
    ],
)
def test_cli_approve_checkpoint_refuses_a_malformed_file(
    project_store, applied, repository, tmp_path, monkeypatch, capsys, document
):
    contract = _contract(project_store, applied, repository)
    checkpoint = _start(project_store, contract)
    path = _write_brief(tmp_path, document)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def _fail(prompt=""):
        raise AssertionError("input must not be called for a malformed brief")

    monkeypatch.setattr("builtins.input", _fail)

    with pytest.raises(SystemExit) as raised:
        main(_approve_args(project_store, checkpoint, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert "Ody error [INVALID_ARGUMENT]:" in captured.err
    assert "Nothing was changed" in captured.err

    from ody_mcp.application.implementation_checkpoints import (
        get_implementation_checkpoint,
    )

    assert get_implementation_checkpoint(project_store, checkpoint.id).checkpoint.status == (
        "proposed"
    )
