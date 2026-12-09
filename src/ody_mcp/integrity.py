"""Shared payload integrity helpers for canonical row decoding."""

from collections.abc import Callable

from pydantic import ValidationError


class PayloadIntegrityError(Exception):
    pass


def decode_payload[PayloadT](
    decoder: Callable[[str], PayloadT],
    payload: str,
    *,
    error: type[PayloadIntegrityError],
    context: str,
) -> PayloadT:
    try:
        return decoder(payload)
    except ValidationError as exc:
        raise error(f"{context} payload failed validation.") from exc


def require_matching(
    actual: object,
    expected: object,
    *,
    error: type[PayloadIntegrityError],
    context: str,
    field: str,
) -> None:
    if actual != expected:
        raise error(f"{context} does not match the stored {field}.")
