"""Record lifecycle and retirement policy.

Records are never physically deleted. A record is retired or superseded only
through an owner-approved proposal change; the ``retire_record`` operation is
not implemented today.
"""

import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

from ody_mcp.domain.evidence import ImplementationEvidence
from ody_mcp.domain.knowledge import Requirement, RequirementKind
from ody_mcp.evidence_store import EvidenceStore
from ody_mcp.knowledge_store import KnowledgeStore

DOCUMENT = Path(__file__).resolve().parents[1] / "docs" / "relationship-semantics.md"


def test_record_with_revision_and_evidence_cannot_be_deleted(project_store):
    requirement = Requirement(
        id=uuid4(),
        revision=1,
        title="Retained record",
        requirement_kind=RequirementKind.FUNCTIONAL,
        statement="Records must never be physically deleted.",
    )
    knowledge = KnowledgeStore(project_store)
    knowledge.append_revision(requirement, expected_revision=0)

    EvidenceStore(project_store).record(
        ImplementationEvidence(
            id=uuid4(),
            record_id=requirement.id,
            record_revision=1,
            source_commit="a" * 40,
            implementation_paths=("src/feature.py",),
        )
    )

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        with project_store.connect() as connection:
            connection.execute(
                "DELETE FROM engineering_records WHERE id = ?",
                (str(requirement.id),),
            )

    assert knowledge.get_record(requirement.id) == requirement


def test_retirement_policy_is_documented():
    text = DOCUMENT.read_text(encoding="utf-8")

    assert "Record lifecycle and retirement" in text
    assert "retire_record" in text
    assert "not implemented" in text
    assert "ON DELETE RESTRICT" in text
