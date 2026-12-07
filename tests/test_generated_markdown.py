"""Shared format rules and the atomic writer for generated Markdown documents.

The brief, the checkpoint report, the project status and the traceability
document all substitute stored values into Markdown. These tests fix the
generic rules in one place: no tables, no line over 100 characters, an explicit
body-length window, exactly one trailing newline, and an atomic write that
leaves nothing behind when it fails.
"""

import os

import pytest

import ody_mcp.application.generated_markdown as generated_markdown
from ody_mcp.application.generated_markdown import (
    MAX_BODY_LINES,
    MAX_LINE_LENGTH,
    MIN_BODY_LINES,
    GeneratedMarkdownError,
    escape_value,
    single_line_value,
    validate_generated_markdown,
    write_atomically,
)

_FRONT = "---\nkind: test\ngenerated: 2026-01-02T03:04:05+00:00\n---\n"


def _document(body_lines: list[str]) -> str:
    return _FRONT + "\n".join(body_lines) + "\n"


def _valid_body(lines: int = 35) -> list[str]:
    body = [
        "# Title",
        "",
        "**Generated file.** Editing it changes nothing.",
        "",
        "## Section",
    ]
    while len(body) < lines:
        body.append("- item")
    return body


# Values -----------------------------------------------------------------------


def test_escape_value_escapes_pipes():
    assert escape_value("a | b") == "a \\| b"


def test_single_line_value_escapes_and_keeps_one_line():
    assert single_line_value("a | b", "field") == "a \\| b"


def test_single_line_value_re_raises_control_character_as_the_requested_type():
    class CustomError(GeneratedMarkdownError):
        pass

    with pytest.raises(CustomError) as raised:
        single_line_value("a\nb", "field.name", error_type=CustomError)

    assert "field.name" in str(raised.value)
    assert "\n" not in str(raised.value)


# Validation -------------------------------------------------------------------


def test_valid_document_returns_the_body():
    body = _valid_body()

    returned = validate_generated_markdown(_document(body))

    assert returned == "\n".join(body) + "\n"


def test_limits_have_the_expected_values():
    assert MAX_LINE_LENGTH == 100
    assert MIN_BODY_LINES == 30
    assert MAX_BODY_LINES == 90


def test_missing_front_matter_is_rejected():
    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown("\n".join(_valid_body()) + "\n")


def test_a_line_over_the_limit_is_rejected():
    body = _valid_body()
    body[5] = "- " + "x" * (MAX_LINE_LENGTH + 5)

    with pytest.raises(GeneratedMarkdownError) as raised:
        validate_generated_markdown(_document(body))

    assert "100" in str(raised.value)
    assert "line" in str(raised.value)


def test_a_body_below_the_minimum_is_rejected():
    body = _valid_body()[:10]

    with pytest.raises(GeneratedMarkdownError) as raised:
        validate_generated_markdown(_document(body))

    assert "lines" in str(raised.value)


def test_a_body_above_the_maximum_is_rejected():
    body = _valid_body(MAX_BODY_LINES + 5)

    with pytest.raises(GeneratedMarkdownError) as raised:
        validate_generated_markdown(_document(body))

    assert "90" in str(raised.value)
    assert "lines" in str(raised.value)


def test_a_table_row_is_rejected():
    body = _valid_body()
    body[5] = "| cell |"

    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown(_document(body))


def test_a_table_separator_is_rejected():
    body = _valid_body()
    body[5] = "| --- | --- |"

    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown(_document(body))


def test_more_than_two_consecutive_plain_lines_are_rejected():
    body = ["# Title", "", "plain one", "plain two", "plain three"]
    while len(body) < MIN_BODY_LINES:
        body.append("- item")

    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown(_document(body))


def test_two_consecutive_plain_lines_are_allowed():
    body = ["# Title", "", "plain one", "plain two"]
    while len(body) < MIN_BODY_LINES:
        body.append("- item")

    validate_generated_markdown(_document(body))


def test_trailing_whitespace_is_rejected():
    body = _valid_body()
    body[5] = "- item "

    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown(_document(body))


def test_no_trailing_newline_is_rejected():
    document = _document(_valid_body()).rstrip("\n")

    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown(document)


def test_two_trailing_newlines_are_rejected():
    document = _document(_valid_body()) + "\n"

    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown(document)


def test_a_control_character_is_rejected():
    body = _valid_body()
    body[5] = "- item\x00"

    with pytest.raises(GeneratedMarkdownError):
        validate_generated_markdown(_document(body))


def test_without_front_matter_the_whole_document_is_the_body():
    body = _valid_body()

    returned = validate_generated_markdown("\n".join(body) + "\n", require_front_matter=False)

    assert returned == "\n".join(body) + "\n"


# Atomic writes ----------------------------------------------------------------


def test_write_atomically_writes_the_document(tmp_path):
    target = tmp_path / "nested" / "doc.md"

    write_atomically(target, "hello\n")

    assert target.exists()
    assert target.read_text(encoding="utf-8") == "hello\n"
    assert [path.name for path in target.parent.iterdir()] == ["doc.md"]


def test_write_atomically_leaves_nothing_when_it_fails(tmp_path, monkeypatch):
    target = tmp_path / "doc.md"

    def _boom(descriptor):
        raise OSError("fsync failed")

    monkeypatch.setattr(generated_markdown.os, "fsync", _boom)

    with pytest.raises(OSError):
        write_atomically(target, "hello\n")

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_write_atomically_uses_a_utf8_newline_write(tmp_path):
    target = tmp_path / "doc.md"

    write_atomically(target, "a\nb\n")

    with open(target, "rb") as handle:
        assert handle.read() == b"a\nb\n"
    assert os.linesep  # the module is platform-independent; the bytes above are LF
