"""Capture and read the repository baseline recorded at authorization time.

The baseline is a property of an authorization, not of a draft: it describes
the repository root, the resolved commit and the working-tree state at the
moment the owner authorised work. Capturing it here lets a later scope check
distinguish the owner's pre-existing edits from the implementer's.

The module reads Git through the adapter and never writes to a repository. It
contains no MCP, CLI or SQLite imports; the column loader accepts any
DB-API-compatible connection and discovers schema 15 by inspecting the table.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ..domain.implementation import (
    ContractBaseline,
    DirtyPath,
    ImplementationScopeArgumentError,
)
from ..integrations.git import (
    GitNotARepositoryError,
    GitObjectNotFoundError,
    WorkingTreeStatus,
    resolve_commit,
    resolve_repository_root,
    working_tree_blob_id,
    working_tree_status,
)

BaselineInspectionReason = Literal["not_a_repository", "commit_not_found"]

_BASELINE_COLUMNS = (
    "repository_root",
    "baseline_commit",
    "baseline_dirty",
    "baseline_dirty_paths",
    "baseline_captured_at",
)


class BaselineInspection(BaseModel):
    """A read-only observation of the repository for a preview.

    Ordinary repository conditions (not a worktree, a missing commit) are
    reported through ``verified``, ``resolved_commit`` and ``reason`` rather
    than raised, so a preview can always render them.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    repository_root: str | None = None
    verified: bool = False
    resolved_commit: str | None = None
    dirty: bool | None = None
    dirty_paths: tuple[DirtyPath, ...] = ()
    reason: BaselineInspectionReason | None = None


def _categorised_paths(
    status: WorkingTreeStatus,
    repository_root: str | Path,
) -> tuple[DirtyPath, ...]:
    paths = [
        *(DirtyPath(category="staged", path=path) for path in status.staged),
        *(DirtyPath(category="unstaged", path=path) for path in status.unstaged),
        *(DirtyPath(category="untracked", path=path) for path in status.untracked),
    ]
    with_blob_ids = [
        path.model_copy(
            update={
                "blob_id": working_tree_blob_id(repository_root, path.path),
            }
        )
        for path in paths
    ]
    return tuple(sorted(with_blob_ids, key=lambda item: (item.category, item.path)))


def inspect_baseline(
    project_root: str,
    *,
    baseline_commit: str | None,
) -> BaselineInspection:
    """Observe the repository without enforcing policy or raising for absence."""
    try:
        repository_root = resolve_repository_root(project_root)
    except GitNotARepositoryError:
        return BaselineInspection(
            repository_root=None,
            verified=False,
            resolved_commit=None,
            dirty=None,
            reason="not_a_repository",
        )
    # A missing git executable is a broken environment, not a verified clean
    # repository, so GitUnavailableError is deliberately not caught here.

    resolved_commit = None
    reason: BaselineInspectionReason | None = None

    if baseline_commit is not None:
        try:
            resolved_commit = resolve_commit(repository_root, baseline_commit)
        except GitObjectNotFoundError:
            reason = "commit_not_found"

    status = working_tree_status(repository_root)

    return BaselineInspection(
        repository_root=str(repository_root),
        verified=True,
        resolved_commit=resolved_commit,
        dirty=status.dirty,
        dirty_paths=_categorised_paths(status, repository_root),
        reason=reason,
    )


def _dirty_message(inspection: BaselineInspection) -> str:
    groups: list[str] = []

    for category in ("staged", "unstaged", "untracked"):
        paths = sorted(item.path for item in inspection.dirty_paths if item.category == category)
        if paths:
            groups.append(f"{category}: {', '.join(paths)}")

    details = "; ".join(groups)
    return (
        "The project working tree has uncommitted changes "
        f"({details}). Commit or stash them first, or pass --allow-dirty to "
        "record them as pre-existing at authorization."
    )


def capture_baseline(
    project_root: str,
    *,
    baseline_commit: str | None,
    allow_dirty: bool,
) -> ContractBaseline:
    """Capture the baseline for an authorization, enforcing the dirty-tree policy.

    A supplied baseline that does not resolve is refused. A dirty working tree
    is refused unless ``allow_dirty`` is set. An unverified repository (the
    registered root is not a Git worktree) is recorded as unknown rather than
    refused, because contract authorization must keep working for projects Ody
    does not manage through Git.
    """
    inspection = inspect_baseline(project_root, baseline_commit=baseline_commit)
    captured_at = datetime.now(UTC)

    if not inspection.verified:
        return ContractBaseline(
            repository_root=None,
            baseline_commit=None,
            dirty=None,
            dirty_paths=(),
            captured_at=captured_at,
        )

    if baseline_commit is not None and inspection.resolved_commit is None:
        raise GitObjectNotFoundError(
            f"Baseline commit {baseline_commit} does not resolve to a commit in "
            f"{inspection.repository_root}."
        )

    if inspection.dirty and not allow_dirty:
        raise ImplementationScopeArgumentError(_dirty_message(inspection))

    return ContractBaseline(
        repository_root=inspection.repository_root,
        baseline_commit=inspection.resolved_commit,
        dirty=inspection.dirty,
        dirty_paths=inspection.dirty_paths,
        captured_at=captured_at,
    )


def baseline_column_values(baseline: ContractBaseline) -> tuple[Any, ...]:
    """Return the five column values in schema order for an INSERT or UPDATE."""
    dirty = None if baseline.dirty is None else int(baseline.dirty)
    dirty_paths = (
        None
        if baseline.dirty is None
        else json.dumps(
            [path.model_dump() for path in baseline.dirty_paths],
            separators=(",", ":"),
        )
    )
    captured_at = baseline.captured_at.isoformat() if baseline.captured_at is not None else None
    return (
        baseline.repository_root,
        baseline.baseline_commit,
        dirty,
        dirty_paths,
        captured_at,
    )


def load_contract_baseline(
    connection: Any,
    contract_id: Any,
    revision: int,
) -> ContractBaseline | None:
    """Read the captured baseline columns, or None when schema 15 is absent."""
    columns = {
        row[1] for row in connection.execute("PRAGMA table_info(implementation_contract_revisions)")
    }
    if not set(_BASELINE_COLUMNS).issubset(columns):
        return None

    row = connection.execute(
        """
        SELECT repository_root, baseline_commit, baseline_dirty,
               baseline_dirty_paths, baseline_captured_at
        FROM implementation_contract_revisions
        WHERE contract_id = ? AND revision = ?
        """,
        (str(contract_id), revision),
    ).fetchone()
    if row is None:
        return None

    dirty_paths: tuple[DirtyPath, ...] = ()
    raw_paths = row["baseline_dirty_paths"]
    if raw_paths is not None:
        try:
            dirty_paths = tuple(DirtyPath.model_validate(item) for item in json.loads(raw_paths))
        except (TypeError, ValueError):
            dirty_paths = ()

    captured_at = (
        datetime.fromisoformat(row["baseline_captured_at"])
        if row["baseline_captured_at"] is not None
        else None
    )

    return ContractBaseline(
        repository_root=row["repository_root"],
        baseline_commit=row["baseline_commit"],
        dirty=None if row["baseline_dirty"] is None else bool(row["baseline_dirty"]),
        dirty_paths=dirty_paths,
        captured_at=captured_at,
    )
