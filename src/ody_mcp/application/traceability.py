"""Project-wide traceability completeness reporting.

The report keeps structural graph errors separate from advisory
completeness findings. It is derived from one read-only snapshot and is
deterministic: the same persisted state always produces the same output,
regardless of insertion order.
"""

import json
import sqlite3
from collections import defaultdict
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.knowledge import (
    Behavior,
    Decision,
    KnowledgeRecord,
    RecordKind,
    Requirement,
    UserStory,
)
from ..domain.relationships import ALLOWED_RELATIONSHIPS, RelationshipKind
from ..knowledge_store import RecordIntegrityError, decode_record
from ..migrations import get_schema_version
from ..store import ProjectStore

SCOPE = (
    "This report is derived only from recorded records, recorded relationships and "
    "recorded verification observations. It covers recorded relationships only; an "
    "empty report does not prove that the engineering graph is complete."
)


class TraceabilityError(Exception):
    pass


class FindingSeverity(StrEnum):
    ERROR = "error"
    ADVISORY = "advisory"


class TraceabilityCategory(StrEnum):
    # Structural errors.
    DANGLING_RELATIONSHIP = "dangling_relationship"
    INVALID_RELATIONSHIP_ENDPOINT_KIND = "invalid_relationship_endpoint_kind"
    RECORD_PAYLOAD_IDENTITY_MISMATCH = "record_payload_identity_mismatch"

    # Completeness advisories.
    REQUIREMENT_WITHOUT_SATISFACTION = "requirement_without_satisfaction"
    STORY_WITHOUT_BEHAVIOR = "story_without_behavior"
    BEHAVIOR_WITHOUT_REQUIREMENT = "behavior_without_requirement"
    CRITERION_WITHOUT_OBSERVATION = "criterion_without_observation"
    BEHAVIOR_PARTIALLY_OBSERVED = "behavior_partially_observed"
    DECISION_WITHOUT_BEHAVIOR = "decision_without_behavior"
    ORPHAN_RECORD = "orphan_record"
    BLOCKING_OPEN_QUESTION = "blocking_open_question"


class TraceabilityFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    category: TraceabilityCategory
    severity: FindingSeverity
    subject_id: UUID
    subject_type: Literal["record", "relationship", "proposal"]
    kind: str
    title: str | None = None
    explanation: str


class TraceabilityReport(BaseModel):
    graph_revision: int
    evidence_available: bool
    scope: str
    errors: list[TraceabilityFinding]
    advisories: list[TraceabilityFinding]


def _sort_key(finding: TraceabilityFinding) -> tuple[str, str, str]:
    return (finding.category.value, str(finding.subject_id), finding.explanation)


def _ordered(findings: list[TraceabilityFinding]) -> list[TraceabilityFinding]:
    return sorted(findings, key=_sort_key)


def _record_finding(
    category: TraceabilityCategory,
    record: KnowledgeRecord,
    explanation: str,
) -> TraceabilityFinding:
    return TraceabilityFinding(
        category=category,
        severity=FindingSeverity.ADVISORY,
        subject_id=record.id,
        subject_type="record",
        kind=record.kind.value,
        title=record.title,
        explanation=explanation,
    )


def _graph_revision(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        """
        SELECT value
        FROM metadata
        WHERE key = 'graph_revision'
        """
    ).fetchone()

    if row is None:
        raise TraceabilityError("Graph revision is missing.")

    return int(row["value"])


def _invalid_endpoint_pair(source_kind: str, target_kind: str, kind: str) -> bool:
    try:
        return (RecordKind(source_kind), RecordKind(target_kind)) not in ALLOWED_RELATIONSHIPS[
            RelationshipKind(kind)
        ]
    except (ValueError, KeyError):
        return True


def _relationship_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT
            relationship.id AS id,
            relationship.source_id AS source_id,
            relationship.target_id AS target_id,
            relationship.kind AS kind,
            relationship.retired_at_revision AS retired_at_revision,
            source.id AS source_record_id,
            source.kind AS source_kind,
            target.id AS target_record_id,
            target.kind AS target_kind
        FROM engineering_relationships AS relationship
        LEFT JOIN engineering_records AS source
            ON source.id = relationship.source_id
        LEFT JOIN engineering_records AS target
            ON target.id = relationship.target_id
        ORDER BY relationship.id
        """
    ).fetchall()


def _structural_relationship_findings(
    rows: list[sqlite3.Row],
) -> list[TraceabilityFinding]:
    findings: list[TraceabilityFinding] = []

    for row in rows:
        relationship_id = UUID(row["id"])
        missing = [
            value
            for value, present in (
                (row["source_id"], row["source_record_id"]),
                (row["target_id"], row["target_record_id"]),
            )
            if present is None
        ]

        if missing:
            findings.append(
                TraceabilityFinding(
                    category=TraceabilityCategory.DANGLING_RELATIONSHIP,
                    severity=FindingSeverity.ERROR,
                    subject_id=relationship_id,
                    subject_type="relationship",
                    kind=row["kind"],
                    explanation=(
                        f"Relationship {relationship_id} ({row['kind']}) references "
                        f"missing record(s): {', '.join(sorted(missing))}."
                    ),
                )
            )
            continue

        if _invalid_endpoint_pair(row["source_kind"], row["target_kind"], row["kind"]):
            findings.append(
                TraceabilityFinding(
                    category=TraceabilityCategory.INVALID_RELATIONSHIP_ENDPOINT_KIND,
                    severity=FindingSeverity.ERROR,
                    subject_id=relationship_id,
                    subject_type="relationship",
                    kind=row["kind"],
                    explanation=(
                        f"Relationship {relationship_id} connects source kind "
                        f"'{row['source_kind']}' to target kind '{row['target_kind']}' "
                        f"with kind '{row['kind']}', which is not an allowed endpoint "
                        "kind pair."
                    ),
                )
            )

    return findings


def _payload_identity_findings(connection: sqlite3.Connection) -> list[TraceabilityFinding]:
    rows = connection.execute(
        """
        SELECT
            revision.record_id AS record_id,
            revision.revision AS revision,
            revision.payload AS payload,
            record.kind AS kind
        FROM engineering_record_revisions AS revision
        JOIN engineering_records AS record
            ON record.id = revision.record_id
        ORDER BY revision.record_id, revision.revision
        """
    ).fetchall()

    findings: list[TraceabilityFinding] = []

    for row in rows:
        try:
            decode_record(
                row["payload"],
                record_id=UUID(row["record_id"]),
                revision=row["revision"],
                kind=row["kind"],
            )
        except (RecordIntegrityError, ValueError) as error:
            findings.append(
                TraceabilityFinding(
                    category=TraceabilityCategory.RECORD_PAYLOAD_IDENTITY_MISMATCH,
                    severity=FindingSeverity.ERROR,
                    subject_id=UUID(row["record_id"]),
                    subject_type="record",
                    kind=row["kind"],
                    explanation=(
                        f"Stored payload for record {row['record_id']} revision "
                        f"{row['revision']} does not match its row: {error}"
                    ),
                )
            )

    return findings


def _current_records(connection: sqlite3.Connection) -> dict[str, KnowledgeRecord]:
    rows = connection.execute(
        """
        SELECT
            record.id AS id,
            record.kind AS kind,
            revision.revision AS revision,
            revision.payload AS payload
        FROM engineering_records AS record
        JOIN engineering_record_revisions AS revision
            ON revision.record_id = record.id
        WHERE revision.revision = (
            SELECT MAX(previous.revision)
            FROM engineering_record_revisions AS previous
            WHERE previous.record_id = record.id
        )
        ORDER BY record.id
        """
    ).fetchall()

    records: dict[str, KnowledgeRecord] = {}

    for row in rows:
        try:
            records[row["id"]] = decode_record(
                row["payload"],
                record_id=UUID(row["id"]),
                revision=row["revision"],
                kind=row["kind"],
            )
        except (RecordIntegrityError, ValueError):
            # The structural payload finding already reports this revision.
            continue

    return records


def _observed_criteria(
    connection: sqlite3.Connection,
) -> dict[tuple[str, int], set[UUID]]:
    rows = connection.execute(
        """
        SELECT record_id, record_revision, payload
        FROM implementation_evidence
        """
    ).fetchall()

    observed: dict[tuple[str, int], set[UUID]] = defaultdict(set)

    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue

        verification = payload.get("verification")
        if not isinstance(verification, dict):
            continue

        criterion_ids = verification.get("acceptance_criterion_ids")
        if not isinstance(criterion_ids, list):
            continue

        for value in criterion_ids:
            try:
                criterion_id = UUID(value)
            except (TypeError, ValueError, AttributeError):
                continue
            observed[(row["record_id"], row["record_revision"])].add(criterion_id)

    return observed


def _advisory_findings(
    connection: sqlite3.Connection,
    records: dict[str, KnowledgeRecord],
    rows: list[sqlite3.Row],
    evidence_available: bool,
) -> list[TraceabilityFinding]:
    findings: list[TraceabilityFinding] = []

    active_rows = [row for row in rows if row["retired_at_revision"] is None]

    active_endpoint_ids: set[str] = set()
    valid_edges: list[sqlite3.Row] = []

    for row in active_rows:
        active_endpoint_ids.add(row["source_id"])
        active_endpoint_ids.add(row["target_id"])

        if row["source_record_id"] is None or row["target_record_id"] is None:
            continue
        if _invalid_endpoint_pair(row["source_kind"], row["target_kind"], row["kind"]):
            continue
        valid_edges.append(row)

    satisfied_requirements: set[str] = set()
    behaviors_by_story: set[str] = set()
    behaviors_satisfying_requirement: set[str] = set()
    decisions_constraining_behavior: set[str] = set()

    for row in valid_edges:
        if row["kind"] == RelationshipKind.SATISFIES.value:
            satisfied_requirements.add(row["target_id"])
            if row["source_kind"] == RecordKind.BEHAVIOR.value:
                behaviors_satisfying_requirement.add(row["source_id"])
        elif row["kind"] == RelationshipKind.BELONGS_TO.value:
            behaviors_by_story.add(row["target_id"])
        elif row["kind"] == RelationshipKind.CONSTRAINS.value:
            if (
                row["source_kind"] == RecordKind.DECISION.value
                and row["target_kind"] == RecordKind.BEHAVIOR.value
            ):
                decisions_constraining_behavior.add(row["source_id"])

    observed_criteria = _observed_criteria(connection) if evidence_available else {}

    for record in records.values():
        record_id = str(record.id)

        if isinstance(record, Requirement):
            if record_id not in satisfied_requirements:
                findings.append(
                    _record_finding(
                        TraceabilityCategory.REQUIREMENT_WITHOUT_SATISFACTION,
                        record,
                        f"Requirement {record_id} ('{record.title}') has no incoming "
                        "active satisfies relationship from a story or behavior.",
                    )
                )

        elif isinstance(record, UserStory):
            if record_id not in behaviors_by_story:
                findings.append(
                    _record_finding(
                        TraceabilityCategory.STORY_WITHOUT_BEHAVIOR,
                        record,
                        f"Story {record_id} ('{record.title}') has no incoming active "
                        "belongs_to relationship from a behavior.",
                    )
                )

        elif isinstance(record, Behavior):
            if record_id not in behaviors_satisfying_requirement:
                findings.append(
                    _record_finding(
                        TraceabilityCategory.BEHAVIOR_WITHOUT_REQUIREMENT,
                        record,
                        f"Behavior {record_id} ('{record.title}') has no active "
                        "satisfies relationship to a requirement.",
                    )
                )

            if evidence_available:
                observed = observed_criteria.get((record_id, record.revision), set())
                total = len(record.acceptance_criteria)
                observed_count = 0

                for acceptance_criterion in record.acceptance_criteria:
                    if acceptance_criterion.id in observed:
                        observed_count += 1
                        continue
                    findings.append(
                        _record_finding(
                            TraceabilityCategory.CRITERION_WITHOUT_OBSERVATION,
                            record,
                            f"Criterion {acceptance_criterion.id} "
                            f"('{acceptance_criterion.statement}') of behavior "
                            f"{record_id} has no recorded observation at revision "
                            f"{record.revision}.",
                        )
                    )

                if 0 < observed_count < total:
                    findings.append(
                        _record_finding(
                            TraceabilityCategory.BEHAVIOR_PARTIALLY_OBSERVED,
                            record,
                            f"Behavior {record_id} ('{record.title}') has "
                            f"{observed_count} of {total} acceptance criteria observed "
                            f"at revision {record.revision}; "
                            f"{total - observed_count} remain unobserved.",
                        )
                    )

        elif isinstance(record, Decision):
            if record_id not in decisions_constraining_behavior:
                findings.append(
                    _record_finding(
                        TraceabilityCategory.DECISION_WITHOUT_BEHAVIOR,
                        record,
                        f"Decision {record_id} ('{record.title}') has no active "
                        "constrains relationship targeting a behavior.",
                    )
                )

        if record_id not in active_endpoint_ids:
            findings.append(
                _record_finding(
                    TraceabilityCategory.ORPHAN_RECORD,
                    record,
                    f"{record.kind.value.capitalize()} {record_id} ('{record.title}') "
                    "has no active incoming or outgoing relationship.",
                )
            )

    return findings


def _blocking_question_findings(connection: sqlite3.Connection) -> list[TraceabilityFinding]:
    rows = connection.execute(
        """
        SELECT
            proposal.id AS id,
            proposal.current_revision AS current_revision,
            revision.payload AS payload
        FROM change_proposals AS proposal
        JOIN change_proposal_revisions AS revision
            ON revision.proposal_id = proposal.id
            AND revision.revision = proposal.current_revision
        WHERE proposal.status = 'draft'
        ORDER BY proposal.id
        """
    ).fetchall()

    findings: list[TraceabilityFinding] = []

    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue

        title = payload.get("title")
        questions = payload.get("open_questions")

        if not isinstance(questions, list):
            continue

        for question in questions:
            if not isinstance(question, dict) or question.get("blocking") is not True:
                continue

            findings.append(
                TraceabilityFinding(
                    category=TraceabilityCategory.BLOCKING_OPEN_QUESTION,
                    severity=FindingSeverity.ADVISORY,
                    subject_id=UUID(row["id"]),
                    subject_type="proposal",
                    kind="proposal",
                    title=title if isinstance(title, str) else None,
                    explanation=(
                        f"Draft proposal {row['id']} has blocking open question "
                        f"{question.get('id')}: {question.get('question')}"
                    ),
                )
            )

    return findings


def get_traceability_report(store: ProjectStore) -> TraceabilityReport:
    """Build one deterministic traceability report from one read snapshot."""

    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")

        graph_revision = _graph_revision(connection)
        evidence_available = get_schema_version(connection) >= 6
        rows = _relationship_rows(connection)

        errors = [
            *_structural_relationship_findings(rows),
            *_payload_identity_findings(connection),
        ]
        records = _current_records(connection)
        advisories = [
            *_advisory_findings(connection, records, rows, evidence_available),
            *_blocking_question_findings(connection),
        ]

    return TraceabilityReport(
        graph_revision=graph_revision,
        evidence_available=evidence_available,
        scope=SCOPE,
        errors=_ordered(errors),
        advisories=_ordered(advisories),
    )
