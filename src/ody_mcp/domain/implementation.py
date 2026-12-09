import re
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .delivery import NativeScopeApproval
from .knowledge import Behavior, NonEmptyText, Requirement
from .proposals import Approval

ImplementationRecord = Annotated[Requirement | Behavior, Field(discriminator="kind")]
ContractState = Literal["authorized", "stale"]
ContractRevisionState = Literal["draft", "authorized", "revoked", "superseded"]
DirtyPathCategory = Literal["staged", "unstaged", "untracked"]
WorkType = Literal[
    "behavior_implementation",
    "refactor",
    "infrastructure",
    "investigation",
]
DEFAULT_WORK_TYPE: WorkType = "behavior_implementation"
BASELINE_COMMIT_PATTERN = r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$"
_DRIVE_LETTER = re.compile(r"^[A-Za-z]:")


class ImplementationScopeArgumentError(ValueError):
    """An invalid execution scope supplied by the owner."""


def normalise_repository_path(value: str) -> str:
    """Normalise one repository-relative path without losing directory meaning.

    A single trailing ``/`` is preserved so a directory pattern such as
    ``src/api/`` keeps its "this directory and everything beneath it" meaning.
    Every other rule is unchanged: paths are relative, use forward slashes and
    contain no empty, ``.`` or ``..`` segments after normalisation.
    """
    if not isinstance(value, str) or not value.strip():
        raise ImplementationScopeArgumentError("Repository paths must be non-empty relative paths.")
    if "\\" in value:
        raise ImplementationScopeArgumentError(
            f"Repository path must use forward slashes: {value!r}."
        )
    if value.startswith("/"):
        raise ImplementationScopeArgumentError(f"Repository path must be relative: {value!r}.")
    if _DRIVE_LETTER.match(value):
        raise ImplementationScopeArgumentError(f"Repository path must be relative: {value!r}.")

    segments: list[str] = []
    for segment in value.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise ImplementationScopeArgumentError(
                f"Repository path must not traverse upward: {value!r}."
            )
        segments.append(segment)

    if not segments:
        raise ImplementationScopeArgumentError("Repository paths must name a file or directory.")

    normalised = "/".join(segments)
    return f"{normalised}/" if value.endswith("/") else normalised


def _normalise_paths(value: tuple[str, ...]) -> tuple[str, ...]:
    normalised = tuple(normalise_repository_path(path) for path in value)
    duplicates = sorted({path for path in normalised if normalised.count(path) > 1})

    if duplicates:
        raise ImplementationScopeArgumentError(
            f"Repository paths contain duplicates after normalisation: {duplicates}."
        )

    return normalised


class ImplementationScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approval: Approval | NativeScopeApproval
    title: NonEmptyText
    records: tuple[ImplementationRecord, ...] = Field(min_length=1)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    baseline_commit: Annotated[str, Field(pattern=BASELINE_COMMIT_PATTERN)] | None = None
    allowed_paths: tuple[str, ...] = ()
    prohibited_paths: tuple[str, ...] = ()
    exclusions: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    work_type: WorkType = DEFAULT_WORK_TYPE

    @field_validator("allowed_paths", "prohibited_paths")
    @classmethod
    def _validate_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _normalise_paths(tuple(value))

    @field_validator("exclusions")
    @classmethod
    def _validate_exclusions(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for statement in value:
            if not isinstance(statement, str) or not statement.strip():
                raise ImplementationScopeArgumentError(
                    "Exclusion statements must be non-empty strings."
                )

        return tuple(value)

    @model_validator(mode="after")
    def _validate_scope(self):
        overlap = sorted(set(self.allowed_paths) & set(self.prohibited_paths))

        if overlap:
            raise ImplementationScopeArgumentError(
                f"A repository path cannot be both allowed and prohibited: {overlap}."
            )

        if (
            self.work_type == "behavior_implementation"
            and self.baseline_commit is not None
            and not self.allowed_paths
        ):
            raise ImplementationScopeArgumentError(
                "Behavior implementation scope with a recorded baseline requires at "
                "least one allowed path."
            )

        return self

    @property
    def scope_recorded(self) -> bool:
        """Whether the owner recorded execution details beyond the record revisions."""
        return (
            self.baseline_commit is not None
            or bool(self.allowed_paths)
            or bool(self.prohibited_paths)
            or bool(self.exclusions)
            or bool(self.assumptions)
            or bool(self.open_questions)
            or self.work_type != DEFAULT_WORK_TYPE
        )


def require_owner_execution_scope(
    *,
    work_type: WorkType,
    baseline_commit: str | None,
    allowed_paths: Sequence[str],
) -> None:
    """Refuse a behavior implementation scope the owner could not execute as recorded."""
    if work_type != "behavior_implementation":
        return

    if baseline_commit is None:
        raise ImplementationScopeArgumentError(
            "Behavior implementation authorization requires a baseline commit. "
            "The baseline must resolve in the project repository when authorization "
            "captures it."
        )

    if not allowed_paths:
        raise ImplementationScopeArgumentError(
            "Behavior implementation authorization requires at least one allowed path."
        )


class ImplementationContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    scope: ImplementationScope
    authorized_by: NonEmptyText
    authorized_at: datetime
    authorized_graph_revision: int = Field(ge=1)


class DirtyPath(BaseModel):
    """One working-tree path recorded at authorization time.

    ``blob_id`` is the working-tree content identifier captured without
    writing objects. ``None`` means no working-tree content was hashable at
    capture (missing path, directory, submodule or non-regular file). Rows
    written before this field existed load with ``None``, so an old
    pre-existing path is reported rather than silently excluded because its
    content identity is unknown.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: DirtyPathCategory
    path: str
    blob_id: str | None = None


class ContractBaseline(BaseModel):
    """The repository baseline facts captured when a revision was authorized.

    These facts describe the authorization, not the draft. ``captured_at`` is
    None for rows written before schema 15 and for drafts, so an unknown
    baseline is never presented as a verified clean one.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    repository_root: str | None = None
    baseline_commit: str | None = None
    dirty: bool | None = None
    dirty_paths: tuple[DirtyPath, ...] = ()
    captured_at: datetime | None = None

    @property
    def captured(self) -> bool:
        return self.captured_at is not None

    @property
    def verified(self) -> bool:
        return self.captured_at is not None and self.repository_root is not None


class ContractRevisionStatus(BaseModel):
    """The lifecycle and revocation facts recorded for one contract revision.

    This is a read model over ``implementation_contract_revisions``. It never
    contains the contract payload and cannot authorize work by itself.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: int = Field(ge=1)
    state: ContractRevisionState
    revoked_by: str | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    superseded_by_revision: int | None = None
    baseline: ContractBaseline | None = None
