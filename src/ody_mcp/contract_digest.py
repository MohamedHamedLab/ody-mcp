"""Deterministic digests for stored implementation contract payloads.

A contract revision's digest is the SHA-256 hex digest of the canonical JSON
serialisation of its stored payload: parsed JSON, keys sorted, no insignificant
whitespace and UTF-8 encoded without ASCII escaping. Because the canonical form
is derived from the payload rather than its original formatting, the same
function can be used when backfilling existing rows during migration and when
loading, authorizing or revising contracts later. That keeps a pre-existing
contract's digest stable across migration and every subsequent load.
"""

import hashlib
import json


def contract_payload_digest(payload: str) -> str:
    """Return SHA-256 over the canonical JSON of a stored contract payload."""
    canonical = json.dumps(
        json.loads(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
