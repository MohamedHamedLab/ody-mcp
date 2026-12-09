"""Keep the relationship-semantics document in step with the domain matrix."""

from pathlib import Path

from ody_mcp.domain.relationships import ALLOWED_RELATIONSHIPS, RelationshipKind

DOCUMENT = Path(__file__).resolve().parents[1] / "docs" / "relationship-semantics.md"


def _document_text() -> str:
    return DOCUMENT.read_text(encoding="utf-8")


def test_document_covers_every_relationship_kind():
    text = _document_text()

    assert [kind.value for kind in RelationshipKind if kind.value not in text] == []


def test_document_covers_every_allowed_endpoint_pair():
    text = _document_text()

    missing = [
        f"{source.value} {kind.value} {target.value}"
        for kind, pairs in ALLOWED_RELATIONSHIPS.items()
        for source, target in pairs
        if f"{source.value} {kind.value} {target.value}" not in text
    ]

    assert missing == []
