"""The digest-bound proposal brief the owner reads before approving.

The brief is generated from the same preview the CLI prints, so the digest,
eligibility, field changes and criterion changes cannot disagree. Verbatim
record text is reproduced in full; composed prose keeps the two-line limit.
"""

# ruff: noqa: F811 - imported fixtures are parameters of the tests below.

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ody_mcp.application.generated_markdown import (
    MAX_BODY_LINES,
    MIN_BODY_LINES,
    PROPOSAL_BRIEF_BODY_BOUNDS,
    VERBATIM_INDENT,
    VERBATIM_INTRO,
    validate_generated_markdown,
)
from ody_mcp.application.proposal_approval import preview_proposal
from ody_mcp.application.proposal_document import (
    ProposalBriefHeader,
    ProposalBriefStaleError,
    ProposalDocumentError,
    read_proposal_brief_header,
    render_proposal_document,
    verify_proposal_brief_matches,
)
from ody_mcp.application.proposal_drafting import draft_proposal, revise_proposal
from ody_mcp.cli import main as runtime_main
from ody_mcp.domain.knowledge import (
    AcceptanceCriterion,
    Behavior,
    Decision,
    DecisionOption,
    Requirement,
    RequirementKind,
)
from ody_mcp.domain.proposals import (
    AddRelationship,
    CreateRecord,
    OpenQuestion,
    RetireRelationship,
    ReviseRecord,
)
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)
from ody_mcp.knowledge_store import KnowledgeStore
from ody_mcp.relationship_store import RelationshipStore

_FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

_LONG_STATEMENT = (
    "Owners must confirm every discovered fact before it is shown on the profile page, "
    "and every correction keeps the original value, the author who made the correction, "
    "the time it was made and the reason it was made, so that a reviewer can follow the "
    "whole history without asking anyone, and no fact is ever overwritten in place or "
    "silently replaced by a later automated import that happens to run after the owner "
    "has already reviewed and accepted the earlier value, and the original provenance "
    "remains visible next to the corrected value for as long as the record exists, "
    "including after the business is renamed, merged or transferred to a new owner."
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


def _new_requirement(title: str, statement: str) -> Requirement:
    return Requirement(
        id=uuid4(),
        revision=1,
        title=title,
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement=statement,
    )


def _revision_proposal(project_store, graph, *, after_statement: str | None = None):
    requirement, _, behavior, _ = graph
    after = after_statement or "Owners must confirm each fact exactly once before it is trusted."
    before = requirement.statement
    criterion = behavior.acceptance_criteria[0]
    changed_criterion = criterion.model_copy(
        update={"statement": "Original provenance is preserved exactly, including the author."}
    )
    operations = (
        ReviseRecord(
            expected_revision=1,
            record=requirement.model_copy(update={"revision": 2, "statement": after}),
        ),
        ReviseRecord(
            expected_revision=1,
            record=behavior.model_copy(
                update={
                    "revision": 2,
                    "acceptance_criteria": (changed_criterion,),
                }
            ),
        ),
    )
    proposal = draft_proposal(
        project_store,
        title="Confirm corrections",
        summary="Make correction confirmation exact.",
        rationale="Keep corrected information reviewable.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=operations,
    )
    return proposal, before, after, criterion, changed_criterion


def _statement_revision(project_store):
    knowledge = KnowledgeStore(project_store)
    requirement = _new_requirement("Readable diffs", "The first statement.")
    knowledge.append_revision(requirement, expected_revision=0)
    after = "The second statement."
    proposal = draft_proposal(
        project_store,
        title="Revise the statement",
        summary="Only the statement changes.",
        rationale="Exercise the paired field rendering.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=(
            ReviseRecord(
                expected_revision=1,
                record=requirement.model_copy(
                    update={"revision": 2, "statement": after},
                ),
            ),
        ),
    )
    return proposal, requirement, after


def _relationship_proposal(project_store, graph):
    knowledge = KnowledgeStore(project_store)
    relationships = RelationshipStore(project_store)
    alpha = _new_requirement("Alpha", "Alpha statement.")
    beta = _new_requirement("Beta", "Beta statement.")
    gamma = _new_requirement("Gamma", "Gamma statement.")
    for record in (alpha, beta, gamma):
        knowledge.append_revision(record, expected_revision=0)

    retired = Relationship(
        id=uuid4(),
        source=RecordReference(id=alpha.id, kind=alpha.kind),
        target=RecordReference(id=beta.id, kind=beta.kind),
        kind=RelationshipKind.DEPENDS_ON,
    )
    relationships.add_relationship(retired)

    added = Relationship(
        id=uuid4(),
        source=RecordReference(id=alpha.id, kind=alpha.kind),
        target=RecordReference(id=gamma.id, kind=gamma.kind),
        kind=RelationshipKind.DEPENDS_ON,
    )
    proposal = draft_proposal(
        project_store,
        title="Move the dependency",
        summary="Alpha now depends on Gamma.",
        rationale="Beta is being retired.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=(
            AddRelationship(relationship=added),
            RetireRelationship(relationship_id=retired.id),
        ),
    )
    return proposal, added, retired, alpha, beta, gamma


def _decision_proposal(project_store):
    first = DecisionOption(id=uuid4(), description="Keep the original value.")
    second = DecisionOption(id=uuid4(), description="Replace the original value.")
    decision = Decision(
        id=uuid4(),
        revision=1,
        title="Correction storage",
        question="How should a correction be stored?",
        options=(first, second),
        selected_option_id=first.id,
        rationale="Traceability matters.",
    )
    proposal = draft_proposal(
        project_store,
        title="Add the storage decision",
        summary="Record how corrections are stored.",
        rationale="The behavior needs a decision.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=(CreateRecord(record=decision),),
    )
    return proposal, decision, first, second


def _governed_snapshot(project_store):
    tables = (
        "engineering_records",
        "engineering_record_revisions",
        "engineering_relationships",
        "change_proposals",
        "change_proposal_revisions",
        "proposal_approvals",
        "implementation_evidence",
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
    """Return consecutive plain lines after removing intro/verbatim lines."""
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
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    headings = [line for line in document.splitlines() if line.startswith("## ")]
    assert headings == [
        "## What this changes",
        "## The full text of each record",
        "## Questions still open",
        "## Is this ready for approval",
        "## Not verified by this document",
    ]
    assert document.startswith("---\nkind: proposal-brief\n")
    assert f"# {proposal.title}" in document
    assert "**Generated file.** Approval binds to digest " in document


def test_the_relationships_section_is_omitted_when_there_are_none(project_store, graph):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    assert "## Relationships" not in document


def test_a_statement_only_revision_pairs_the_changed_field_once(project_store):
    proposal, requirement, after = _statement_revision(project_store)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    lines = document.splitlines()

    assert document.count("- **Statement was:**") == 1
    assert document.count("- **Statement now:**") == 1
    was_index = [index for index, line in enumerate(lines) if line == "- **Statement was:**"]
    now_index = [index for index, line in enumerate(lines) if line == "- **Statement now:**"]
    assert len(was_index) == 1 and len(now_index) == 1
    assert lines[was_index[0] + 1] == VERBATIM_INTRO
    assert lines[was_index[0] + 2] == VERBATIM_INDENT + requirement.statement
    assert lines[now_index[0] + 1] == VERBATIM_INTRO
    assert lines[now_index[0] + 2] == VERBATIM_INDENT + after

    assert document.count(requirement.statement) == 1
    assert document.count(after) == 1

    unchanged = [line for line in lines if line.startswith("- **Unchanged:**")]
    assert len(unchanged) == 1
    named = unchanged[0].lower()
    assert "kind" in named
    assert "rationale" in named
    assert "title" in named
    assert "statement" not in named


def test_a_criteria_only_revision_has_no_statement_pair(project_store):
    knowledge = KnowledgeStore(project_store)
    keep = AcceptanceCriterion(id=uuid4(), statement="Kept criterion.")
    change = AcceptanceCriterion(id=uuid4(), statement="Criterion before.")
    behavior = Behavior(
        id=uuid4(),
        revision=1,
        title="Criteria only",
        statement="The statement is unchanged.",
        acceptance_criteria=(keep, change),
    )
    knowledge.append_revision(behavior, expected_revision=0)

    revised = behavior.model_copy(
        update={
            "revision": 2,
            "acceptance_criteria": (
                keep,
                change.model_copy(update={"statement": "Criterion after."}),
            ),
        }
    )
    proposal = draft_proposal(
        project_store,
        title="Change one criterion",
        summary="Only one criterion changes.",
        rationale="Exercise the criteria-only rendering.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=(ReviseRecord(expected_revision=1, record=revised),),
    )

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    lines = document.splitlines()

    assert "- **Statement was:**" not in document
    assert "- **Statement now:**" not in document

    unchanged = [line for line in lines if line.startswith("- **Unchanged:**")]
    assert len(unchanged) == 1
    assert "statement" in unchanged[0].lower()

    assert document.count("Criterion before.") == 1
    assert document.count("Criterion after.") == 1
    assert f"- **Criterion 2 was** ({change.id}):" in document
    assert f"- **Criterion 2 now** ({change.id}):" in document


def test_each_changed_value_is_printed_exactly_once(project_store, graph):
    proposal, before, after, criterion, changed_criterion = _revision_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    assert document.count(before) == 1
    assert document.count(after) == 1
    assert document.count(criterion.statement) == 1
    assert document.count(changed_criterion.statement) == 1
    assert "- **Statement was:**" in document
    assert "- **Statement now:**" in document


def test_no_line_repeats_the_bullet_prefix(project_store, graph):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    offenders = [line for line in document.splitlines() if line.startswith("  - ")]
    assert offenders == []


def test_the_change_summary_names_the_change_without_quoting_it(project_store, graph):
    proposal, before, after, _, _ = _revision_proposal(project_store, graph)

    document = render_proposal_document(
        store=project_store,
        proposal_id=proposal.proposal_id,
        revision=1,
        generated=_FIXED,
    )

    section = _section_text(document, "## What this changes")
    assert '- Revise requirement "Business information accuracy": statement changed.' in document
    assert 'Revise behavior "Correct discovered informati' in section
    assert "criteria changed (0 added, 0 removed, 1 changed)." in section
    assert "statement changed from" not in document
    assert before not in section
    assert after not in section


def test_operation_rendering_agrees_with_the_cli_preview(project_store, graph, monkeypatch, capsys):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    preview = preview_proposal(project_store, proposal.proposal_id, 1)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")

    main(
        [
            "approve",
            "--state",
            str(project_store.database_path),
            "--proposal",
            str(proposal.proposal_id),
            "--revision",
            "1",
            "--approver",
            "Owner",
        ]
    )

    printed = capsys.readouterr().out
    assert len(preview.record_revisions) == 2
    assert document.count("- Revise ") == 2
    assert len([line for line in document.splitlines() if line.startswith("### ")]) == 2

    for revision in preview.record_revisions:
        identity = str(revision.record_id)
        assert identity in document
        assert identity in printed
        assert (
            f"- {identity}: revision "
            f"{revision.expected_revision} -> {revision.proposed_revision}" in printed
        )

    assert "Field changes:" in printed


def test_criteria_added_removed_and_changed_each_render(project_store, graph):
    knowledge = KnowledgeStore(project_store)
    keep = AcceptanceCriterion(id=uuid4(), statement="Kept criterion.")
    change = AcceptanceCriterion(id=uuid4(), statement="Criterion to change.")
    remove = AcceptanceCriterion(id=uuid4(), statement="Criterion to remove.")
    behavior = Behavior(
        id=uuid4(),
        revision=1,
        title="Criteria behavior",
        statement="The criteria behave.",
        acceptance_criteria=(keep, change, remove),
    )
    knowledge.append_revision(behavior, expected_revision=0)

    added = AcceptanceCriterion(id=uuid4(), statement="A newly added criterion.")
    revised = behavior.model_copy(
        update={
            "revision": 2,
            "acceptance_criteria": (
                keep,
                change.model_copy(update={"statement": "The changed criterion meaning."}),
                added,
            ),
        }
    )
    proposal = draft_proposal(
        project_store,
        title="Change the criteria",
        summary="Add, remove and change criteria.",
        rationale="Exercise every classification.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=(ReviseRecord(expected_revision=1, record=revised),),
    )

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    lines = document.splitlines()

    assert f"- **Criterion 1** ({keep.id}):" in document
    assert f"- **Criterion 2 was** ({change.id}):" in document
    assert f"- **Criterion 2 now** ({change.id}):" in document
    assert f"- **Criterion added** ({added.id}):" in document
    assert f"- **Criterion removed** ({remove.id}):" in document
    assert "- **Criterion changed**" not in document

    assert document.count("Kept criterion.") == 1
    assert document.count("Criterion to change.") == 1
    assert document.count("The changed criterion meaning.") == 1
    assert document.count("A newly added criterion.") == 1
    assert document.count("Criterion to remove.") == 1

    ordered_labels = [
        f"- **Criterion 1** ({keep.id}):",
        f"- **Criterion 2 was** ({change.id}):",
        f"- **Criterion 2 now** ({change.id}):",
        f"- **Criterion added** ({added.id}):",
        f"- **Criterion removed** ({remove.id}):",
    ]
    positions = [lines.index(label) for label in ordered_labels]
    assert positions == sorted(positions)


def test_decision_options_render_with_exactly_one_selected(project_store):
    proposal, _, first, second = _decision_proposal(project_store)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    option_lines = [line for line in document.splitlines() if re.match(r"\d+\. Option ", line)]
    assert len(option_lines) == 2
    assert sum(line.endswith("— selected:") for line in option_lines) == 1
    selected_line = next(line for line in option_lines if line.endswith("— selected:"))
    assert str(first.id) in selected_line
    assert str(second.id) not in selected_line
    assert first.description in document
    assert second.description in document


def test_relationship_addition_and_retirement_render_both_endpoints(project_store, graph):
    proposal, added, retired, alpha, beta, gamma = _relationship_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    section = _section_text(document, "## Relationships")

    assert "## Relationships" in document
    assert (
        f'Add: requirement "Alpha" depends on requirement "Gamma" ({alpha.id}, {gamma.id}).'
    ) in section
    assert (
        f'Retire: requirement "Alpha" depends on requirement "Beta" '
        f"({retired.id}, {alpha.id}, {beta.id})."
    ) in section
    assert str(added.id) not in document


def test_blocking_questions_are_marked(project_store, graph):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    revised = revise_proposal(
        project_store,
        proposal.proposal_id,
        expected_proposal_revision=1,
        expected_graph_revision=project_store.get_summary().graph_revision,
        title=proposal.title,
        summary=proposal.summary,
        rationale=proposal.rationale,
        operations=proposal.operations,
        open_questions=(
            OpenQuestion(id=uuid4(), question="Is the rejection case in scope?", blocking=True),
            OpenQuestion(id=uuid4(), question="Which reviewer signs off?", blocking=False),
        ),
    )

    document = render_proposal_document(project_store, proposal.proposal_id, 2, generated=_FIXED)

    assert "- Is the rejection case in scope? (blocking)" in document
    assert "- Which reviewer signs off?" in document
    assert "- Which reviewer signs off? (blocking)" not in document
    assert "Not eligible for approval." in document
    assert "- Blocking question: Is the rejection case in scope?" in document
    assert revised.revision == 2


def test_non_eligible_proposal_shows_the_blocking_validation_codes(project_store, graph):
    requirement, _, _, _ = graph
    operation = ReviseRecord(
        expected_revision=5,
        record=requirement.model_copy(update={"revision": 6}),
    )
    proposal = draft_proposal(
        project_store,
        title="Stale revision",
        summary="This revision conflict blocks approval.",
        rationale="Exercise the blocking code rendering.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=(operation,),
    )

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    assert "Not eligible for approval." in document
    assert "[structural] record_revision_conflict:" in document
    assert "- The validation reported no specific issue" not in document


def test_verbatim_statement_of_about_six_hundred_characters_round_trips(project_store, graph):
    assert 500 <= len(_LONG_STATEMENT) <= 700
    proposal, _, _, _, _ = _revision_proposal(
        project_store,
        graph,
        after_statement=_LONG_STATEMENT,
    )

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    lines = document.splitlines()
    statement_matches = [
        index for index, line in enumerate(lines) if line == "- **Statement now:**"
    ]
    assert len(statement_matches) == 1
    statement_index = statement_matches[0]
    assert lines[statement_index + 1] == VERBATIM_INTRO
    chunks: list[str] = []
    index = statement_index + 2
    while index < len(lines) and lines[index].startswith(VERBATIM_INDENT):
        chunks.append(lines[index][len(VERBATIM_INDENT) :])
        index += 1

    assert " ".join(chunks) == _LONG_STATEMENT
    assert all(len(line) <= 100 for line in lines)


def test_composed_prose_has_no_three_consecutive_plain_lines(project_store, graph):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    for run in _plain_runs(document):
        assert len(run.splitlines()) <= 2, f"composed run is too long: {run!r}"


# Format rules -----------------------------------------------------------------


def test_format_rules_hold(project_store, graph):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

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
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)

    first = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    second = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    assert first == second


def test_default_shared_body_bounds_are_still_thirty_to_ninety():
    assert MIN_BODY_LINES == 30
    assert MAX_BODY_LINES == 90
    assert PROPOSAL_BRIEF_BODY_BOUNDS == (20, 140)


def test_a_stub_below_the_twenty_line_floor_is_rejected():
    stub = "---\nkind: proposal-brief\n---\n\n# Title\n\n- one\n"

    with pytest.raises(ProposalDocumentError) as raised:
        validate_generated_markdown(
            stub,
            error_type=ProposalDocumentError,
            min_body_lines=PROPOSAL_BRIEF_BODY_BOUNDS.minimum,
            max_body_lines=PROPOSAL_BRIEF_BODY_BOUNDS.maximum,
            verbatim_indent=VERBATIM_INDENT,
        )

    assert "20" in str(raised.value)
    assert "lines" in str(raised.value)


def test_a_document_over_one_hundred_and_forty_lines_raises_naming_the_limit(project_store):
    records = tuple(
        _new_requirement(f"Record {index}", f"Statement for record {index}.") for index in range(18)
    )
    proposal = draft_proposal(
        project_store,
        title="Many records",
        summary="A document too long for the ceiling.",
        rationale="Exercise the upper bound.",
        expected_graph_revision=project_store.get_summary().graph_revision,
        operations=tuple(CreateRecord(record=record) for record in records),
    )

    with pytest.raises(ProposalDocumentError) as raised:
        render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    message = str(raised.value)
    assert "140" in message
    assert "lines" in message


# Front matter -----------------------------------------------------------------


def _header_text(
    *, kind="proposal-brief", proposal=None, revision=1, digest="a" * 64, eligible="true"
):
    proposal = proposal or uuid4()
    return (
        "---\n"
        f"kind: {kind}\n"
        f"proposal: {proposal}\n"
        f"revision: {revision}\n"
        "status: draft\n"
        f"digest: {digest}\n"
        "base_graph_revision: 1\n"
        "current_graph_revision: 1\n"
        f"eligible: {eligible}\n"
        "generated: 2026-01-02T03:04:05+00:00\n"
        "note: Generated file. Editing it changes nothing. Approval binds to the digest.\n"
        "---\n\n# Title\n"
    )


def test_front_matter_records_the_exact_digest(project_store, graph):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)

    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)

    assert "kind: proposal-brief" in document
    assert f"proposal: {proposal.proposal_id}" in document
    assert "revision: 1" in document
    assert "status: draft" in document
    assert f"digest: {preview_proposal(project_store, proposal.proposal_id, 1).digest}" in document
    assert "eligible: true" in document


def test_read_header_accepts_a_well_formed_document(tmp_path):
    proposal_id = uuid4()
    path = _write(tmp_path, _header_text(proposal=proposal_id))

    header = read_proposal_brief_header(path)

    assert isinstance(header, ProposalBriefHeader)
    assert header.proposal == proposal_id
    assert header.revision == 1
    assert header.eligible is True


def test_verify_accepts_the_matching_revision_and_digest(tmp_path):
    proposal_id = uuid4()
    digest = "a" * 64
    path = _write(tmp_path, _header_text(proposal=proposal_id, digest=digest))

    verify_proposal_brief_matches(path, proposal_id, 1, digest)


def test_verify_refuses_a_stale_digest_and_names_both(tmp_path):
    proposal_id = uuid4()
    file_digest = "a" * 64
    stored_digest = "b" * 64
    path = _write(tmp_path, _header_text(proposal=proposal_id, digest=file_digest))

    with pytest.raises(ProposalBriefStaleError) as raised:
        verify_proposal_brief_matches(path, proposal_id, 1, stored_digest)

    message = str(raised.value)
    assert file_digest in message
    assert stored_digest in message
    assert "stale" in message.lower()


def test_verify_refuses_a_different_proposal_or_revision(tmp_path):
    proposal_id = uuid4()
    digest = "a" * 64

    wrong_proposal = _write(
        tmp_path,
        _header_text(proposal=uuid4(), digest=digest),
        name="wrong-proposal.md",
    )
    with pytest.raises(ProposalBriefStaleError):
        verify_proposal_brief_matches(wrong_proposal, proposal_id, 1, digest)

    wrong_revision = _write(
        tmp_path,
        _header_text(proposal=proposal_id, digest=digest, revision=2),
        name="wrong-revision.md",
    )
    with pytest.raises(ProposalBriefStaleError):
        verify_proposal_brief_matches(wrong_revision, proposal_id, 1, digest)


# CLI --------------------------------------------------------------------------


def test_cli_proposal_brief_writes_the_default_path(project_store, graph, monkeypatch, capsys):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    monkeypatch.setattr("ody_mcp.application.proposal_document.datetime", _FrozenDatetime)
    expected = render_proposal_document(project_store, proposal.proposal_id, 1)

    main(
        [
            "proposal-brief",
            "--state",
            str(project_store.database_path),
            "--proposal",
            str(proposal.proposal_id),
            "--revision",
            "1",
        ]
    )

    summary = project_store.get_summary()
    target = (
        Path(summary.repository_root)
        / ".ody"
        / "proposals"
        / f"proposal-{str(proposal.proposal_id)[:12]}-r1.md"
    )
    captured = capsys.readouterr()
    assert Path(captured.out.strip()) == target.resolve()
    assert target.read_text(encoding="utf-8") == expected
    assert "# Confirm corrections" in expected


def test_cli_proposal_brief_writes_an_explicit_out_path(
    project_store, graph, monkeypatch, capsys, tmp_path
):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    monkeypatch.setattr("ody_mcp.application.proposal_document.datetime", _FrozenDatetime)
    expected = render_proposal_document(project_store, proposal.proposal_id, 1)
    target = tmp_path / "nested" / "proposal.md"

    main(
        [
            "proposal-brief",
            "--state",
            str(project_store.database_path),
            "--proposal",
            str(proposal.proposal_id),
            "--revision",
            "1",
            "--out",
            str(target),
        ]
    )

    assert target.read_text(encoding="utf-8") == expected
    assert "# Confirm corrections" in expected


def _approve_args(store, proposal, *, revision=1, file: Path | None = None):
    arguments = [
        "approve",
        "--state",
        str(store.database_path),
        "--proposal",
        str(proposal.proposal_id),
        "--revision",
        str(revision),
        "--approver",
        "Owner",
    ]
    if file is not None:
        arguments.extend(["--file", str(file)])
    return arguments


def test_cli_approve_with_a_matching_file_reaches_the_prompt(
    project_store, graph, tmp_path, monkeypatch
):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    path = _write(
        tmp_path,
        render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED),
    )
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)
    called = {"value": False}

    def fake_input(prompt=""):
        called["value"] = True
        return "n"

    monkeypatch.setattr("builtins.input", fake_input)

    main(_approve_args(project_store, proposal, file=path))

    assert called["value"] is True
    assert project_store.get_summary().graph_revision == proposal.base_graph_revision


def _revise_to_second_revision(project_store, proposal):
    return revise_proposal(
        project_store,
        proposal.proposal_id,
        expected_proposal_revision=1,
        expected_graph_revision=project_store.get_summary().graph_revision,
        title="A revised title",
        summary=proposal.summary,
        rationale=proposal.rationale,
        operations=proposal.operations,
    )


def test_cli_approve_refuses_an_old_revision_file_as_stale(
    project_store, graph, tmp_path, monkeypatch, capsys
):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    first_digest = preview_proposal(project_store, proposal.proposal_id, 1).digest
    path = _write(
        tmp_path,
        render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED),
    )
    assert _revise_to_second_revision(project_store, proposal).revision == 2
    second_digest = preview_proposal(project_store, proposal.proposal_id, 2).digest
    assert first_digest != second_digest

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for a stale brief")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(_approve_args(project_store, proposal, revision=2, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert "Nothing was changed" in captured.err
    assert "stale" in captured.err.lower()
    assert "revision 1" in captured.err
    assert project_store.get_summary().graph_revision == proposal.base_graph_revision


def test_cli_approve_refuses_a_mismatched_digest_naming_both(
    project_store, graph, tmp_path, monkeypatch, capsys
):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    first_digest = preview_proposal(project_store, proposal.proposal_id, 1).digest
    _revise_to_second_revision(project_store, proposal)
    second_digest = preview_proposal(project_store, proposal.proposal_id, 2).digest
    document = render_proposal_document(project_store, proposal.proposal_id, 2, generated=_FIXED)
    tampered = document.replace(f"digest: {second_digest}", f"digest: {first_digest}")
    assert tampered != document
    path = _write(tmp_path, tampered)

    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for a mismatched digest")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(_approve_args(project_store, proposal, revision=2, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert first_digest in captured.err
    assert second_digest in captured.err
    assert "Nothing was changed" in captured.err
    assert "stale" in captured.err.lower()
    assert project_store.get_summary().graph_revision == proposal.base_graph_revision


def test_cli_approve_refuses_a_malformed_file(project_store, graph, tmp_path, monkeypatch, capsys):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    path = _write(tmp_path, "no front matter here\n")
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for a malformed brief")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(_approve_args(project_store, proposal, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert "Ody error [INVALID_ARGUMENT]:" in captured.err
    assert "Nothing was changed" in captured.err


def test_cli_approve_refuses_a_different_proposal_id(
    project_store, graph, tmp_path, monkeypatch, capsys
):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    digest = preview_proposal(project_store, proposal.proposal_id, 1).digest
    other = uuid4()
    document = render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    document = document.replace(f"proposal: {proposal.proposal_id}", f"proposal: {other}")
    path = _write(tmp_path, document)
    monkeypatch.setattr("ody_mcp.cli._is_interactive_terminal", lambda: True)

    def fail_input(prompt=""):
        raise AssertionError("input must not be called for a wrong proposal brief")

    monkeypatch.setattr("builtins.input", fail_input)

    with pytest.raises(SystemExit) as raised:
        main(_approve_args(project_store, proposal, file=path))

    assert raised.value.code == 1
    captured = capsys.readouterr()
    assert str(other) in captured.err
    assert str(proposal.proposal_id) in captured.err
    assert digest in document


def test_rendering_and_writing_are_read_only(project_store, graph, tmp_path, monkeypatch):
    proposal, _, _, _, _ = _revision_proposal(project_store, graph)
    before = _governed_snapshot(project_store)
    target = tmp_path / "proposal.md"

    render_proposal_document(project_store, proposal.proposal_id, 1, generated=_FIXED)
    main(
        [
            "proposal-brief",
            "--state",
            str(project_store.database_path),
            "--proposal",
            str(proposal.proposal_id),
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
