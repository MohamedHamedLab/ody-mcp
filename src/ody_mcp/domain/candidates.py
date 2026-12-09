"""Immutable implementation candidate records.

A candidate names one immutable Git commit under one exact contract revision.
The scope verdict computed when the candidate was registered is stored with
it. The module is framework-free: it imports no SQLite, MCP, CLI or filesystem
code.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .implementation import BASELINE_COMMIT_PATTERN
from .knowledge import NonEmptyText

CandidateScopeVerdict = Literal["clean", "violations", "unchecked"]

MAX_CANDIDATE_UNAUTHORIZED_PATHS = 200


class CandidateScopeReasonCount(BaseModel):
    """How many unauthorized path entries share one reason code."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: str
    count: Annotated[int, Field(ge=1)]


class CandidateScopeSummary(BaseModel):
    """A bounded record of the scope check computed at registration time.

    Unauthorized paths are truncated to ``MAX_CANDIDATE_UNAUTHORIZED_PATHS`` so
    one candidate row stays small; ``omitted_unauthorized_path_count`` reports
    how many unique paths were left out, never that they were clean.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    verdict: CandidateScopeVerdict
    changed_path_count: Annotated[int, Field(ge=0)]
    authorized_path_count: Annotated[int, Field(ge=0)]
    unauthorized_path_count: Annotated[int, Field(ge=0)]
    unsupported_path_count: Annotated[int, Field(ge=0)]
    ignored_pre_existing_count: Annotated[int, Field(ge=0)]
    unauthorized_by_reason: tuple[CandidateScopeReasonCount, ...] = ()
    unauthorized_paths: Annotated[
        tuple[str, ...], Field(max_length=MAX_CANDIDATE_UNAUTHORIZED_PATHS)
    ] = ()
    omitted_unauthorized_path_count: Annotated[int, Field(ge=0)] = 0
    unchecked_reason: str | None = None


class ImplementationCandidate(BaseModel):
    """One immutable commit registered under an exact contract revision.

    ``digest`` covers every stored field except itself, so a candidate row can
    be verified without trusting the database contents. The model is frozen and
    is never updated or deleted after insertion.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    contract_id: UUID
    contract_revision: Annotated[int, Field(ge=1)]
    baseline_commit: str = Field(pattern=BASELINE_COMMIT_PATTERN)
    candidate_commit: str = Field(pattern=BASELINE_COMMIT_PATTERN)
    scope_verdict: CandidateScopeVerdict
    scope_summary: CandidateScopeSummary
    created_at: datetime
    created_by: NonEmptyText
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
