from datetime import datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from .knowledge import NonEmptyText


def _repository_path(value: str) -> str:
    if "\\" in value or any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("Use a repository-relative path with forward slashes.")
    if ":" in value.split("/", 1)[0]:
        raise ValueError("Use a repository-relative path.")
    return value


RepositoryPath = Annotated[NonEmptyText, AfterValidator(_repository_path)]
SourceCommit = Annotated[
    str, StringConstraints(pattern=r"^([a-f0-9]{40}|[a-f0-9]{64})$")
]


class VerificationOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"


class VerificationEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: NonEmptyText
    outcome: VerificationOutcome
    summary: NonEmptyText
    references: tuple[NonEmptyText, ...] = Field(min_length=1)
    test_paths: tuple[RepositoryPath, ...] = ()
    acceptance_criterion_ids: tuple[UUID, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )


class ImplementationEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    record_id: UUID
    record_revision: int = Field(ge=1)
    source_commit: SourceCommit
    implementation_paths: tuple[RepositoryPath, ...] = Field(min_length=1)
    verification: VerificationEvidence | None = None
    contract_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class RecordedEvidence(ImplementationEvidence):
    recorded_at: datetime


class EvidencePage(BaseModel):
    record_id: UUID
    record_revision: int
    current_record_revision: int
    source_commit: SourceCommit | None
    evidence: list[RecordedEvidence]
    total: int
    limit: int
    offset: int
