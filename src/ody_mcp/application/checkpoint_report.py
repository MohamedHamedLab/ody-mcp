"""Render one checkpoint report: what was built, what ran, and what it proves.

A checkpoint report is generated, not edited. It derives everything from state
that already exists — the checkpoint plan, its append-only events, the attached
candidate's stored scope verdict, the contract revision's freshness and
validation, and recorded evidence for the candidate commit. It never invents an
attribution from event prose and never reports an outcome no evidence record
supports.

The renderer validates its own output against the shared Markdown rules. Reading
it writes nothing and never advances the graph revision. A report is not owner
acceptance and does not approve anything.
"""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from ..domain.candidates import CandidateScopeSummary, ImplementationCandidate
from ..domain.checkpoints import (
    ImplementationCheckpoint,
    ImplementationCheckpointEvent,
    plan_digest,
)
from ..domain.evidence import RecordedEvidence, VerificationOutcome
from ..domain.implementation import ContractBaseline, ImplementationContract
from ..domain.knowledge import Behavior
from ..domain.reviews import ImplementationFinding, ImplementationReview
from ..evidence_store import decode_evidence
from ..implementation_store import load_contract_document, load_contract_revision_status
from ..store import ProjectStore
from .acceptance import AcceptanceDrift
from .generated_markdown import (
    MAX_LINE_LENGTH,
    GeneratedMarkdownError,
    single_line_value,
    validate_generated_markdown,
)
from .implementation_acceptance import (
    ImplementationAcceptance,
    acceptance_drift_for_connection,
    acceptance_for_candidate_connection,
)
from .implementation_candidates import _CANDIDATE_COLUMNS, _candidate_from_row
from .implementation_checkpoints import (
    _checkpoint_from_row,
    _require_schema,
    _select_checkpoint,
    _select_events,
)
from .implementation_contract_freshness import (
    ContractFreshness,
    FreshnessSeverity,
    evaluate_contract_freshness,
)
from .implementation_contract_validation import (
    ContractIssueSeverity,
    ImplementationContractValidation,
    validate_implementation_contract_at_connection,
)
from .implementation_reviews import (
    load_findings_for_candidate,
    load_reviews_for_candidate,
)
from .verification_status import record_progress

_REPORT_NOTE = "Generated file. Editing it changes nothing. This is not acceptance."
MAX_REPORT_FINDINGS = 10
_PROOF_BULLETS = (
    "- Observations are what was recorded, not an independent audit.",
    "- Coverage is per acceptance criterion as recorded.",
    "- Acceptance is the owner's decision about this exact candidate.",
    "- Acceptance does not mean the code is correct.",
    "- A completed checkpoint is not acceptance.",
    "- This generated file changes nothing and approves nothing.",
)


class CheckpointReportError(GeneratedMarkdownError):
    """A checkpoint report cannot be rendered honestly."""


@dataclass(frozen=True)
class UncoveredCriterion:
    """One acceptance criterion with no passing observation at the candidate."""

    behavior_title: str
    criterion_id: UUID
    statement: str


@dataclass(frozen=True)
class CheckpointReportData:
    """Everything the report is allowed to render, gathered inside one snapshot."""

    checkpoint: ImplementationCheckpoint
    contract: ImplementationContract
    events: tuple[ImplementationCheckpointEvent, ...]
    candidate: ImplementationCandidate | None
    evidence: tuple[RecordedEvidence, ...]
    baseline: ContractBaseline | None
    freshness: ContractFreshness
    validation: ImplementationContractValidation
    uncovered: tuple[UncoveredCriterion, ...]
    ordinal: int
    schema_version: int
    reviews: tuple[ImplementationReview, ...] = ()
    findings: tuple[ImplementationFinding, ...] = ()
    acceptance: ImplementationAcceptance | None = None
    acceptance_drift: AcceptanceDrift | None = None


def _value(value: str, field: str) -> str:
    return single_line_value(value, field, error_type=CheckpointReportError)


def _fit(prefix: str, value: str, suffix: str, field: str) -> str:
    """Return ``value`` escaped and shortened so the whole line is at most 100."""
    escaped = _value(value, field)
    room = MAX_LINE_LENGTH - len(prefix) - len(suffix)

    if len(escaped) <= room:
        return escaped
    if room <= 1:
        return "…"
    return escaped[: room - 1].rstrip() + "…"


def _built_block(data: CheckpointReportData) -> list[str]:
    block = ["## What was built"]
    plan_paths = [file.path for file in data.checkpoint.plan.files]

    if not plan_paths:
        block.append("- The plan names no files.")
        return block

    rows: list[str] = []
    if data.candidate is not None:
        for path in plan_paths:
            matching = [
                evidence
                for evidence in data.evidence
                if path in evidence.implementation_paths
                or (evidence.verification is not None and path in evidence.verification.test_paths)
            ]
            if not matching:
                continue
            first = matching[0]
            short_id = _value(str(first.id)[:12], "evidence.id")
            count = _value(str(len(matching)), "evidence.count")
            if len(matching) == 1:
                label = f"evidence {short_id}…"
            else:
                label = f"{count} evidence records (first {short_id}…)"
            prefix = "- "
            suffix = f": {label}"
            block_path = _fit(prefix, path, suffix, "plan.files.path")
            rows.append(prefix + block_path + suffix)

    if not rows:
        block.append(
            "- No recorded evidence attributes a change to a plan file. Events do not name files."
        )
    else:
        block.extend(rows)
    return block


def _outcome_counts(observations: list[RecordedEvidence]) -> tuple[int, int, int]:
    passed = sum(
        1 for item in observations if item.verification.outcome is VerificationOutcome.PASSED
    )
    failed = sum(
        1 for item in observations if item.verification.outcome is VerificationOutcome.FAILED
    )
    blocked = sum(
        1 for item in observations if item.verification.outcome is VerificationOutcome.BLOCKED
    )
    return passed, failed, blocked


def _ran_block(data: CheckpointReportData) -> list[str]:
    block = ["## What ran"]
    observations = [item for item in data.evidence if item.verification is not None]
    passed, failed, blocked = _outcome_counts(observations)
    block.append(
        f"- Recorded outcomes: passed {_value(str(passed), 'evidence.passed_count')}, "
        f"failed {_value(str(failed), 'evidence.failed_count')}, "
        f"blocked {_value(str(blocked), 'evidence.blocked_count')}."
    )

    if data.candidate is None:
        block.append("- No candidate is attached, so no observation can be derived.")
        return block

    if not observations:
        block.append(
            f"- No verification observation is recorded for candidate "
            f"{_value(data.candidate.candidate_commit, 'candidate.commit')}."
        )

    for item in observations:
        verification = item.verification
        prefix = (
            f"- {_value(verification.method, 'evidence.verification.method')}: "
            f"{_value(verification.outcome.value, 'evidence.verification.outcome')} — "
        )
        suffix = f" (evidence {_value(str(item.id), 'evidence.id')})."
        summary = _fit(prefix, verification.summary, suffix, "evidence.verification.summary")
        block.append(prefix + summary + suffix)

    unverified = [item for item in data.evidence if item.verification is None]
    if unverified:
        block.append(
            f"- {_value(str(len(unverified)), 'evidence.unverified_count')} implementation "
            "evidence record(s) have no verification observation."
        )
    return block


def _observed_outcome(
    evidence: tuple[RecordedEvidence, ...],
    criterion_id: UUID | None,
) -> str:
    if criterion_id is None:
        return "no observation recorded"
    outcomes = {
        item.verification.outcome
        for item in evidence
        if item.verification is not None
        and criterion_id in item.verification.acceptance_criterion_ids
    }
    if VerificationOutcome.FAILED in outcomes:
        return "failed"
    if VerificationOutcome.BLOCKED in outcomes:
        return "blocked"
    if VerificationOutcome.PASSED in outcomes:
        return "passed"
    return "no observation recorded"


def _results_block(data: CheckpointReportData) -> list[str]:
    block = ["## Results against the plan"]
    checks = data.checkpoint.plan.checks

    if not checks:
        block.append("- The plan records no acceptance checks.")
        return block

    if data.candidate is None:
        block.append(
            "- No candidate is attached, so every check is reported as no observation recorded."
        )

    statements: dict[UUID, str] = {}
    for record in data.contract.scope.records:
        if isinstance(record, Behavior):
            for criterion in record.acceptance_criteria:
                statements[criterion.id] = criterion.statement

    for check in checks:
        try:
            criterion_id = UUID(check.criterion_id)
        except (ValueError, AttributeError, TypeError):
            criterion_id = None
        statement = statements.get(criterion_id) if criterion_id is not None else None
        if statement is not None:
            label = statement.rstrip(".")
        else:
            label = (
                f"<unresolved criterion> {_value(check.criterion_id, 'plan.checks.criterion_id')}"
            )
        outcome = _value(
            _observed_outcome(data.evidence, criterion_id),
            "plan.checks.outcome",
        )
        prefix = "- "
        suffix = f": {outcome}."
        block.append(prefix + _fit(prefix, label, suffix, "plan.checks.criterion") + suffix)
    return block


def _scope_block(data: CheckpointReportData) -> list[str]:
    block = ["## Scope"]

    if data.candidate is None:
        block.append("- No candidate is attached, so no scope verdict is stored.")
    else:
        summary: CandidateScopeSummary = data.candidate.scope_summary
        verdict = _value(str(summary.verdict), "candidate.scope_summary.verdict")
        block.append(f"- Verdict: {verdict}.")
        changed = _value(
            str(summary.changed_path_count), "candidate.scope_summary.changed_path_count"
        )
        authorized = _value(
            str(summary.authorized_path_count), "candidate.scope_summary.authorized_path_count"
        )
        unauthorized = _value(
            str(summary.unauthorized_path_count), "candidate.scope_summary.unauthorized_path_count"
        )
        unsupported = _value(
            str(summary.unsupported_path_count), "candidate.scope_summary.unsupported_path_count"
        )
        ignored = _value(
            str(summary.ignored_pre_existing_count),
            "candidate.scope_summary.ignored_pre_existing_count",
        )
        block.append(
            f"- Changed paths {changed}; authorized {authorized}; "
            f"unauthorized {unauthorized}; unsupported {unsupported}; "
            f"ignored pre-existing {ignored}."
        )
        if summary.unchecked_reason:
            prefix = "- Unchecked reason: "
            reason = _fit(
                prefix,
                summary.unchecked_reason,
                ".",
                "candidate.scope_summary.unchecked_reason",
            )
            block.append(prefix + reason + ".")
        if summary.unauthorized_paths:
            joined = ", ".join(summary.unauthorized_paths)
            prefix = "- Unauthorized paths: "
            omitted = _value(
                str(summary.omitted_unauthorized_path_count),
                "candidate.scope_summary.omitted_unauthorized_path_count",
            )
            suffix = (
                f" ({omitted} more omitted)." if summary.omitted_unauthorized_path_count else "."
            )
            block.append(
                prefix
                + _fit(prefix, joined, suffix, "candidate.scope_summary.unauthorized_paths")
                + suffix
            )
        elif summary.omitted_unauthorized_path_count:
            omitted = _value(
                str(summary.omitted_unauthorized_path_count),
                "candidate.scope_summary.omitted_unauthorized_path_count",
            )
            block.append(f"- {omitted} unauthorized path(s) were omitted.")
        else:
            block.append("- Unauthorized paths: none recorded.")

    if data.baseline is None:
        block.append("- Pre-existing paths recorded at authorisation: not captured.")
    elif data.baseline.dirty_paths:
        joined = ", ".join(item.path for item in data.baseline.dirty_paths)
        prefix = "- Pre-existing paths recorded at authorisation: "
        suffix = "."
        block.append(prefix + _fit(prefix, joined, suffix, "baseline.dirty_paths") + suffix)
    else:
        block.append("- Pre-existing paths recorded at authorisation: none.")
    return block


def _unresolved_blockers(events: tuple[ImplementationCheckpointEvent, ...]):
    stack: list[ImplementationCheckpointEvent] = []
    for event in events:
        if event.kind == "blocker":
            stack.append(event)
        elif event.kind == "blocker_resolved" and stack:
            stack.pop()
    return stack


def _open_block(data: CheckpointReportData) -> list[str]:
    block = ["## What is still open"]

    blockers = _unresolved_blockers(data.events)
    if blockers:
        for event in blockers:
            sequence = _value(str(event.sequence), "checkpoint.event.sequence")
            prefix = f"- Checkpoint blocker (event {sequence}): "
            block.append(prefix + _fit(prefix, event.body, "", "checkpoint.event.body"))
    else:
        block.append("- No unresolved checkpoint blocker is recorded.")

    stale = [
        reason for reason in data.freshness.reasons if reason.severity is FreshnessSeverity.STALE
    ]
    if stale:
        for reason in stale:
            code = _value(reason.code.value, "contract.freshness.reason.code")
            prefix = f"- Stale contract ({code}): "
            block.append(prefix + _fit(prefix, reason.message, "", "contract.freshness.reason"))
    else:
        block.append("- The contract is not stale.")

    errors = [
        issue for issue in data.validation.issues if issue.severity is ContractIssueSeverity.ERROR
    ]
    if errors:
        for issue in errors:
            code = _value(issue.code.value, "contract.validation.issue.code")
            prefix = f"- Blocking validation ({code}): "
            block.append(prefix + _fit(prefix, issue.message, "", "contract.validation.issue"))
    else:
        block.append("- No blocking contract-validation error is recorded.")

    if data.candidate is None:
        block.append("- No candidate is attached, so coverage and scope cannot be derived.")
    elif data.uncovered:
        for item in data.uncovered:
            criterion = _value(str(item.criterion_id), "criterion.id")
            prefix = f"- Uncovered criterion {criterion}: "
            block.append(prefix + _fit(prefix, item.statement, "", "criterion.statement"))
    else:
        block.append("- No acceptance criterion is uncovered at the candidate commit.")

    not_checked = [
        issue
        for issue in data.validation.issues
        if issue.severity is ContractIssueSeverity.NOT_CHECKED
    ]
    if not_checked:
        for issue in not_checked:
            code = _value(issue.code.value, "contract.validation.not_checked.code")
            prefix = f"- Not checked ({code}): "
            block.append(
                prefix + _fit(prefix, issue.message, "", "contract.validation.not_checked")
            )
    else:
        block.append("- No contract-validation boundary was left unchecked.")
    return block


def _review_block(data: CheckpointReportData) -> list[str]:
    block = ["## Review"]

    if data.schema_version < 19:
        block.append("- Reviews require schema 19; run ody-mcp migrate to enable them.")
        return block

    if data.candidate is None:
        block.append("- No candidate is attached, so no review can be reported.")
        return block

    commit = _value(data.candidate.candidate_commit, "candidate.commit")
    if not data.reviews:
        block.append(f"- No review is recorded for candidate {commit}.")
        return block
    if not data.findings:
        block.append("- No finding is recorded for this candidate.")
        return block

    visible = data.findings[:MAX_REPORT_FINDINGS]
    for finding in visible:
        severity = _value(finding.severity, "finding.severity")
        status = _value(finding.status, "finding.status")
        blocking = "blocking" if finding.blocking else "non-blocking"
        description = " ".join(finding.description.replace("\t", " ").splitlines())
        prefix = f"- {severity}, {blocking}, {status}: "
        block.append(prefix + _fit(prefix, description, "", "finding.description"))

    omitted = len(data.findings) - len(visible)
    if omitted:
        block.append(f"- {omitted} more finding(s) omitted.")
    return block


def _acceptance_block(data: CheckpointReportData) -> list[str]:
    block = ["## Acceptance"]

    if data.schema_version < 20:
        block.append(
            "- Acceptance requires schema 20; run ody-mcp migrate to record or read an acceptance."
        )
        return block

    if data.candidate is None:
        block.append("- No candidate is attached, so acceptance cannot be reported.")
        return block

    if data.acceptance is None:
        block.append("- Not accepted. The owner has not recorded an acceptance for this candidate.")
        return block

    accepted_at = _value(data.acceptance.accepted_at.isoformat(), "acceptance.accepted_at")
    block.append(
        f"- Accepted by {_value(data.acceptance.accepted_by, 'acceptance.accepted_by')} "
        f"at {accepted_at}."
    )
    if data.acceptance_drift is None:
        block.append("- Acceptance drift: not available.")
    else:
        block.append(
            f"- Acceptance drift: {_value(data.acceptance_drift.state.value, 'acceptance.drift')}."
        )
        for reason in data.acceptance_drift.reasons:
            code = _value(reason.code.value, "acceptance.drift.reason.code")
            prefix = f"- Drift reason {code}: "
            block.append(prefix + _fit(prefix, reason.message, "", "acceptance.drift.reason"))
    return block


def render_checkpoint_report(data: CheckpointReportData, *, generated: datetime) -> str:
    """Render one checkpoint report from already gathered data."""
    checkpoint = data.checkpoint
    candidate_commit = data.candidate.candidate_commit if data.candidate is not None else "none"
    digest = plan_digest(checkpoint.plan)

    front = [
        "---",
        "kind: checkpoint-report",
        f"checkpoint: {_value(str(checkpoint.id), 'checkpoint.id')}",
        f"contract: {_value(str(data.contract.id), 'contract.id')}",
        "contract_revision: "
        f"{_value(str(checkpoint.contract_revision), 'checkpoint.contract_revision')}",
        f"candidate: {_value(candidate_commit, 'candidate.commit')}",
        f"plan_digest: {_value(digest, 'plan_digest')}",
        f"generated: {_value(generated.isoformat(), 'generated')}",
        f"note: {_value(_REPORT_NOTE, 'note')}",
        "---",
    ]

    blocks: list[list[str]] = [
        [
            f"# Checkpoint {_value(str(data.ordinal), 'checkpoint.ordinal')} — "
            f"{_value(checkpoint.title, 'checkpoint.title')} — report"
        ],
        ["**Generated file.** This records what happened. It is not acceptance."],
        _built_block(data),
        _ran_block(data),
        _results_block(data),
        _scope_block(data),
        _open_block(data),
        _review_block(data),
        _acceptance_block(data),
        ["## What this does not prove", *_PROOF_BULLETS],
    ]

    document = "\n\n".join("\n".join(block) for block in [front, *blocks]) + "\n"
    validate_generated_markdown(document, error_type=CheckpointReportError)
    return document


def _attached_candidate(connection: sqlite3.Connection, checkpoint: ImplementationCheckpoint):
    if checkpoint.candidate_id is None:
        return None
    row = connection.execute(
        f"""
        SELECT {", ".join(_CANDIDATE_COLUMNS)}
        FROM implementation_candidates
        WHERE id = ?
        """,
        (str(checkpoint.candidate_id),),
    ).fetchone()
    if row is None:
        return None
    return _candidate_from_row(row)


def _evidence_for_commit(
    connection: sqlite3.Connection,
    commit: str,
) -> tuple[RecordedEvidence, ...]:
    rows = connection.execute(
        """
        SELECT payload, id, record_id, record_revision, source_commit, contract_id
        FROM implementation_evidence
        WHERE source_commit = ?
        ORDER BY recorded_at DESC, id DESC
        """,
        (commit,),
    ).fetchall()
    return tuple(decode_evidence(row["payload"], row=row) for row in rows)


def _uncovered_criteria(
    connection: sqlite3.Connection,
    contract: ImplementationContract,
    candidate,
) -> tuple[UncoveredCriterion, ...]:
    if candidate is None:
        return ()

    uncovered: list[UncoveredCriterion] = []
    for record in contract.scope.records:
        progress = record_progress(
            connection,
            record,
            candidate.candidate_commit,
            True,
            contract_id=contract.id,
        )
        if not isinstance(record, Behavior):
            continue
        for criterion in progress.uncovered_criteria:
            uncovered.append(
                UncoveredCriterion(
                    behavior_title=record.title,
                    criterion_id=criterion.id,
                    statement=criterion.statement,
                )
            )
    return tuple(uncovered)


def _ordinal(connection: sqlite3.Connection, row: sqlite3.Row) -> int:
    return (
        connection.execute(
            """
            SELECT COUNT(*)
            FROM implementation_checkpoints
            WHERE contract_id = ? AND contract_revision = ?
              AND (created_at < ? OR (created_at = ? AND id < ?))
            """,
            (
                row["contract_id"],
                row["contract_revision"],
                row["created_at"],
                row["created_at"],
                row["id"],
            ),
        ).fetchone()[0]
        + 1
    )


def render_checkpoint_report_for(
    store: ProjectStore,
    checkpoint_id: UUID,
    *,
    generated: datetime | None = None,
) -> str:
    """Render one stored checkpoint report without writing anything."""
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        schema_version = _require_schema(connection)
        row = _select_checkpoint(connection, checkpoint_id)
        _value(row["title"], "checkpoint.title")
        _value(row["objective"], "checkpoint.objective")
        checkpoint = _checkpoint_from_row(row)
        contract = load_contract_document(
            connection,
            checkpoint.contract_id,
            checkpoint.contract_revision,
        )
        status = load_contract_revision_status(
            connection,
            checkpoint.contract_id,
            checkpoint.contract_revision,
        )
        events = _select_events(connection, checkpoint.id)
        candidate = _attached_candidate(connection, checkpoint)
        evidence = (
            _evidence_for_commit(connection, candidate.candidate_commit)
            if candidate is not None
            else ()
        )
        freshness = evaluate_contract_freshness(connection, contract, status=status)
        validation = validate_implementation_contract_at_connection(
            connection,
            contract.id,
            status.revision,
        )
        uncovered = _uncovered_criteria(connection, contract, candidate)
        ordinal = _ordinal(connection, row)
        if candidate is not None and schema_version >= 19:
            reviews = tuple(load_reviews_for_candidate(connection, candidate.id))
            findings = tuple(load_findings_for_candidate(connection, candidate.id))
        else:
            reviews = ()
            findings = ()

        if candidate is not None and schema_version >= 20:
            acceptance = acceptance_for_candidate_connection(connection, candidate.id)
            drift = (
                acceptance_drift_for_connection(connection, acceptance)
                if acceptance is not None
                else None
            )
        else:
            acceptance = None
            drift = None

        data = CheckpointReportData(
            checkpoint=checkpoint,
            contract=contract,
            events=events,
            candidate=candidate,
            evidence=evidence,
            baseline=status.baseline,
            freshness=freshness,
            validation=validation,
            uncovered=uncovered,
            ordinal=ordinal,
            schema_version=schema_version,
            reviews=reviews,
            findings=findings,
            acceptance=acceptance,
            acceptance_drift=drift,
        )

    return render_checkpoint_report(
        data,
        generated=generated if generated is not None else datetime.now(UTC),
    )
