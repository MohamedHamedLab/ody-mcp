import hashlib
import json
import sqlite3
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .store import require_schema_version


class RequestConflictError(Exception):
    pass


def require_request_receipts_schema(connection: sqlite3.Connection) -> int:
    return require_schema_version(
        connection,
        feature="Request receipts",
        minimum=8,
    )


class RequestReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: UUID
    operation: str
    request_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    result_payload: str
    created_at: datetime


def canonical_request_payload(request: BaseModel) -> str:
    """Serialize a validated request model into canonical JSON text."""
    return json.dumps(
        request.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def request_digest(request: BaseModel) -> str:
    """Hash the canonical JSON of a validated request model with SHA-256."""
    return hashlib.sha256(
        canonical_request_payload(request).encode("utf-8")
    ).hexdigest()


def get_receipt(
    connection: sqlite3.Connection,
    request_id: UUID,
) -> RequestReceipt | None:
    row = connection.execute(
        """
        SELECT request_id, operation, request_digest, result_payload, created_at
        FROM request_receipts
        WHERE request_id = ?
        """,
        (str(request_id),),
    ).fetchone()

    if row is None:
        return None

    return RequestReceipt(
        request_id=UUID(row["request_id"]),
        operation=row["operation"],
        request_digest=row["request_digest"],
        result_payload=row["result_payload"],
        created_at=row["created_at"],
    )


def insert_receipt(
    connection: sqlite3.Connection,
    receipt: RequestReceipt,
) -> RequestReceipt:
    connection.execute(
        """
        INSERT INTO request_receipts (
            request_id,
            operation,
            request_digest,
            result_payload,
            created_at
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            str(receipt.request_id),
            receipt.operation,
            receipt.request_digest,
            receipt.result_payload,
            receipt.created_at.isoformat(),
        ),
    )

    return receipt
