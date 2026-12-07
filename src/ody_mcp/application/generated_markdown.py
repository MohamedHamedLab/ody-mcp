"""Shared format rules and atomic writing for generated Markdown documents.

Every generated document — the checkpoint brief, the checkpoint report, the
project status and the traceability document — is substituted from stored state
into Markdown. The rules that keep such a document honest live here so all four
documents enforce the same shape:

- no table rows or table separators, so a substituted value cannot fabricate a
  table;
- no line over 100 characters and no trailing whitespace;
- exactly one trailing newline;
- a body within that document's declared line bounds;
- at most two consecutive plain-text lines, so prose cannot replace sections;
- every substituted value is single-line and its ``|`` characters are escaped.

Body bounds are explicit per document. The checkpoint brief keeps 30-90 lines;
the proposal and contract briefs use 20-140 so a document that must carry the
full text of several records still fits honestly.

A document may also declare a verbatim indent. A non-blank body line that
starts with that indent is verbatim record text: it is excluded from the
plain-text run and resets the run to zero, so a wrapped verbatim block never
counts as composed prose. Every other rule — the line limit, trailing
whitespace, tables, control characters and the trailing newline — still applies
to verbatim lines unchanged.

A document may separately declare a continuation indent for wrapped composed
messages. A non-blank body line that starts with it is a continuation of the
preceding bullet: it is excluded from the plain-text run and resets it, so a
long validation or not-checked message may wrap without looking like separate
prose. The verbatim indent is checked first. Both indents default to ``None``,
so documents that do not use them keep exactly the previous rules.

The writer renders its own output before returning it and refuses a document
that breaks the shape. Writing is atomic: a temporary file in the destination
directory is flushed, fsynced and renamed, and is removed if anything fails.
"""

import os
import re
import tempfile
from pathlib import Path
from typing import NamedTuple

from ..domain.implementation import ImplementationScopeArgumentError
from ..domain.text import SingleLineTextError, ensure_single_line

MAX_LINE_LENGTH = 100
MIN_BODY_LINES = 30
MAX_BODY_LINES = 90

VERBATIM_INTRO = "Reproduced in full, exactly as stored:"
VERBATIM_INDENT = "    "
WRAPPED_CONTINUATION_INDENT = "  "


class BodyLineBounds(NamedTuple):
    """The inclusive body-line bounds for one generated document."""

    minimum: int
    maximum: int


CHECKPOINT_BRIEF_BODY_BOUNDS = BodyLineBounds(30, 90)
PROPOSAL_BRIEF_BODY_BOUNDS = BodyLineBounds(20, 140)
CONTRACT_BRIEF_BODY_BOUNDS = BodyLineBounds(20, 140)

_FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
_NUMBERED_LINE = re.compile(r"\d+\. ")


class GeneratedMarkdownError(ImplementationScopeArgumentError):
    """A generated document would violate the shared Markdown format."""


def escape_value(value: str) -> str:
    """Escape a substituted value so it can never start a Markdown table."""
    return value.replace("|", "\\|")


def single_line_value(value: str, field: str, *, error_type=GeneratedMarkdownError) -> str:
    """Refuse a value containing a control character, then escape it.

    The renderer is the last line of defence: a stored value may predate model
    validation, so a value that could fabricate a heading or table is refused by
    field rather than rendered. The rejected value is never echoed.
    """
    try:
        checked = ensure_single_line(value, field)
    except SingleLineTextError as error:
        raise error_type(str(error)) from None
    return escape_value(checked)


def shorten_single_line(
    value: str,
    prefix: str,
    field: str,
    *,
    error_type=GeneratedMarkdownError,
) -> str:
    """Return a single-line value that fits after ``prefix`` on one line.

    A value too long for the remaining width is cut and ended with an explicit
    ellipsis, so a long stored message never produces a line over 100
    characters and is never silently truncated without a marker.
    """
    escaped = single_line_value(value, field, error_type=error_type)
    room = MAX_LINE_LENGTH - len(prefix)

    if len(escaped) <= room:
        return escaped

    if room <= 1:
        return "…"

    return escaped[: room - 1].rstrip() + "…"


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and set(stripped) <= set("-|: ")


def validate_generated_markdown(
    document: str,
    *,
    error_type=GeneratedMarkdownError,
    require_front_matter: bool = True,
    min_body_lines: int = MIN_BODY_LINES,
    max_body_lines: int = MAX_BODY_LINES,
    verbatim_indent: str | None = None,
    continuation_indent: str | None = None,
) -> str:
    """Validate one generated document and return its body.

    The body is what follows the closing front-matter delimiter when front
    matter is required, otherwise the whole document. When ``verbatim_indent``
    is supplied, a non-blank body line starting with that indent is verbatim
    record text: it is excluded from the plain-text run and resets the run to
    zero. ``continuation_indent`` works the same way for a wrapped composed
    message. ``verbatim_indent`` is checked first. No other rule is relaxed for
    such a line.
    """
    front = None
    if require_front_matter:
        front = _FRONT_MATTER.match(document)
        if front is None:
            raise error_type("The document must start with front matter delimited by '---'.")

    for character in document:
        code = ord(character)
        if (code < 0x20 and code != 0x0A) or 0x7F <= code <= 0x9F:
            raise error_type("The document contains a control character that cannot be rendered.")

    for number, line in enumerate(document.splitlines(), start=1):
        if len(line) > MAX_LINE_LENGTH:
            raise error_type(
                f"The document violates the {MAX_LINE_LENGTH}-character line limit on line "
                f"{number}: {line!r}."
            )
        if line != line.rstrip():
            raise error_type(f"The document has trailing whitespace on line {number}.")

    if not document.endswith("\n") or document.endswith("\n\n"):
        raise error_type("The document must end with exactly one trailing newline.")

    body = document[front.end() :] if front is not None else document
    lines = body.splitlines()

    if not (min_body_lines <= len(lines) <= max_body_lines):
        raise error_type(
            f"The document body is {len(lines)} lines; the body must be {min_body_lines} to "
            f"{max_body_lines} lines."
        )

    plain_run = 0
    for number, line in enumerate(lines, start=1):
        if not line:
            plain_run = 0
            continue
        if line.startswith("|"):
            raise error_type(
                f"The document has a table row beginning with '|' on body line {number}: {line!r}."
            )
        if _is_table_separator(line):
            raise error_type(f"The document has a table separator on body line {number}: {line!r}.")
        if verbatim_indent is not None and line.startswith(verbatim_indent):
            plain_run = 0
            continue
        if continuation_indent is not None and line.startswith(continuation_indent):
            plain_run = 0
            continue
        stripped = line.lstrip()
        if stripped.startswith("#") or stripped.startswith("- ") or _NUMBERED_LINE.match(stripped):
            plain_run = 0
            continue
        plain_run += 1
        if plain_run > 2:
            raise error_type(
                "The document has more than two consecutive plain text lines on body line "
                f"{number}: {line!r}."
            )

    return body


def write_atomically(
    path: Path,
    document: str,
    *,
    prefix: str = ".ody-report-",
) -> None:
    """Write ``document`` to ``path`` through a flushed temporary file.

    The temporary file lives in the destination directory so ``os.replace`` is
    atomic on the same filesystem. On any failure the temporary file is
    removed and the destination is untouched.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=prefix,
        suffix=".tmp",
    )
    temporary = Path(temporary_name)

    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(document)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise
