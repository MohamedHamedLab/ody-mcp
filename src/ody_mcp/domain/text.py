"""Single-line text rules shared by generated documents and owner input.

A value substituted into generated Markdown must not contain a newline, tab or
other control character: a stored value could otherwise fabricate a heading or
a fake authorisation section. The rules here are framework-free and never echo
the rejected value, so a caller can report which field broke the rule without
copying attacker-controlled text into a message.
"""

from typing import Annotated

from pydantic import AfterValidator, StringConstraints


class SingleLineTextError(ValueError):
    """Text that cannot be rendered as one safe Markdown line."""


def _control_class(value: str) -> str | None:
    for character in value:
        code = ord(character)
        if code == 0x09:
            return "a tab"
        if code < 0x20:
            return "a C0 control character"
        if 0x7F <= code <= 0x9F:
            return "a C1 control character"
    return None


def reject_control(value: str) -> str:
    """Reject C0, DEL/C1 and tab characters so text stays on one line."""
    kind = _control_class(value)
    if kind is not None:
        raise SingleLineTextError(f"Single-line text must not contain {kind}.")
    return value


SingleLine = Annotated[str, AfterValidator(reject_control)]
SingleLineText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
    AfterValidator(reject_control),
]
SingleLineTextAllowEmpty = Annotated[
    str,
    StringConstraints(strip_whitespace=True),
    AfterValidator(reject_control),
]


def ensure_single_line(value: str, field: str) -> str:
    """Reject control characters in one named, owner-supplied field."""
    kind = _control_class(value)
    if kind is not None:
        raise SingleLineTextError(f"{field} must be a single line; it contains {kind}.")
    return value
