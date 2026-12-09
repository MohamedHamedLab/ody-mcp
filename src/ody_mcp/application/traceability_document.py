"""Render a traceability report as a generated Markdown document.

The document is a projection of the existing read-only traceability report. It
keeps structural graph errors separate from completeness advisories, lists every
advisory category (including empty ones), and states plainly that an empty
result does not prove completeness. Rendering writes nothing.
"""

from collections import defaultdict
from datetime import UTC, datetime

from ..store import ProjectStore
from .generated_markdown import (
    MAX_LINE_LENGTH,
    GeneratedMarkdownError,
    single_line_value,
    validate_generated_markdown,
)
from .traceability import (
    TraceabilityCategory,
    TraceabilityFinding,
    TraceabilityReport,
    get_traceability_report,
)

_ADVISORY_CATEGORIES = (
    TraceabilityCategory.REQUIREMENT_WITHOUT_SATISFACTION,
    TraceabilityCategory.STORY_WITHOUT_BEHAVIOR,
    TraceabilityCategory.BEHAVIOR_WITHOUT_REQUIREMENT,
    TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION,
    TraceabilityCategory.BEHAVIOR_PARTIALLY_OBSERVED,
    TraceabilityCategory.DECISION_WITHOUT_BEHAVIOR,
    TraceabilityCategory.ORPHAN_RECORD,
    TraceabilityCategory.BLOCKING_OPEN_QUESTION,
)

_HOW_TO_READ = (
    "- Advisories are not errors; they mark incomplete knowledge, not broken state.",
    "- Structural errors and advisories are never mixed in this document.",
    "- Nothing here blocks work; it is a completeness view of the recorded graph.",
    "- The report is one read snapshot and writes nothing.",
    "- Nothing here approves or accepts work.",
)


class TraceabilityDocumentError(GeneratedMarkdownError):
    """A traceability document cannot be rendered honestly."""


def _value(value: str, field: str) -> str:
    return single_line_value(value, field, error_type=TraceabilityDocumentError)


def _fit(prefix: str, value: str, suffix: str, field: str) -> str:
    escaped = _value(value, field)
    room = MAX_LINE_LENGTH - len(prefix) - len(suffix)

    if len(escaped) <= room:
        return escaped
    if room <= 1:
        return "…"
    return escaped[: room - 1].rstrip() + "…"


def _broken_block(report: TraceabilityReport) -> list[str]:
    block = ["## Broken references"]

    if not report.errors:
        block.append("- None found.")
        return block

    for finding in report.errors:
        category = _value(finding.category.value, "traceability.category")
        prefix = f"- [{category}] "
        block.append(prefix + _fit(prefix, finding.explanation, "", "traceability.error"))
    return block


def _advisory_bullet(finding: TraceabilityFinding) -> str:
    subject = _value(str(finding.subject_id), "traceability.subject_id")
    prefix = f"- {subject}: "
    return prefix + _fit(prefix, finding.explanation, "", "traceability.advisory")


def _incomplete_block(report: TraceabilityReport) -> list[str]:
    block = [
        "## Incomplete knowledge",
        "- Every advisory category is listed, including those with no advisory.",
    ]

    grouped: dict[TraceabilityCategory, list[TraceabilityFinding]] = defaultdict(list)
    for finding in report.advisories:
        grouped[finding.category].append(finding)

    for category in _ADVISORY_CATEGORIES:
        findings = grouped.get(category, [])
        category_value = _value(category.value, "traceability.category")
        if not findings:
            block.append(f"- {category_value}: no advisory.")
            continue
        block.append(f"### {category_value}")
        block.extend(_advisory_bullet(finding) for finding in findings)
    return block


def _how_to_read_block() -> list[str]:
    return ["## How to read this", *_HOW_TO_READ]


def render_traceability_document(
    report: TraceabilityReport,
    *,
    generated: datetime,
) -> str:
    """Render one traceability document from an existing report."""
    error_count = _value(str(len(report.errors)), "report.error_count")
    advisory_count = _value(str(len(report.advisories)), "report.advisory_count")
    evidence_available = _value(
        "yes" if report.evidence_available else "no",
        "report.evidence_available",
    )
    blocks = [
        ["# Traceability"],
        ["**Generated file.** Editing it changes nothing."],
        [
            f"generated: {_value(generated.isoformat(), 'generated')}",
            "- Scope: recorded records, relationships and observations only.",
            "- An empty result does not prove completeness.",
            f"- Structural errors: {error_count}; advisories: {advisory_count}.",
            f"- Evidence observations available: {evidence_available}.",
        ],
        _broken_block(report),
        _incomplete_block(report),
        _how_to_read_block(),
    ]

    document = "\n\n".join("\n".join(block) for block in blocks) + "\n"
    validate_generated_markdown(
        document,
        error_type=TraceabilityDocumentError,
        require_front_matter=False,
    )
    return document


def render_traceability_document_for(
    store: ProjectStore,
    *,
    generated: datetime | None = None,
) -> str:
    """Render a stored traceability document without writing anything."""
    report = get_traceability_report(store)
    return render_traceability_document(
        report,
        generated=generated if generated is not None else datetime.now(UTC),
    )
