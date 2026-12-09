"""Read-only checking of changed paths against an authorised contract scope.

This module detects out-of-scope change. It does not prevent an edit, block a
tool or mutate a repository, the engineering graph or any row.
"""

from enum import StrEnum
from fnmatch import fnmatchcase
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.implementation import (
    ContractBaseline,
    ImplementationScopeArgumentError,
    normalise_repository_path,
)
from ..implementation_store import load_contract
from ..integrations.git import (
    ChangedEntry,
    ChangedPathStatus,
    GitNotARepositoryError,
    GitObjectNotFoundError,
    changed_entries,
    is_ancestor,
    resolve_commit,
    resolve_repository_root,
    working_tree_blob_id,
    working_tree_status,
)
from ..store import ProjectStore
from .implementation_baseline import load_contract_baseline

ScopePathSide = Literal["source", "target"]
ScopeUnauthorizedReason = Literal[
    "prohibited",
    "not_allowed",
    "pre_existing_modified",
    "pre_existing_missing",
]
ScopeMatchReason = Literal["allowed", "prohibited", "not_allowed"]


class ScopeVerdict(StrEnum):
    CLEAN = "clean"
    VIOLATIONS = "violations"
    UNCHECKED = "unchecked"


class ScopeCheckReasonCode(StrEnum):
    REPOSITORY_UNKNOWN = "REPOSITORY_UNKNOWN"
    BASELINE_UNKNOWN = "BASELINE_UNKNOWN"
    BASELINE_COMMIT_MISSING = "BASELINE_COMMIT_MISSING"
    CANDIDATE_COMMIT_MISSING = "CANDIDATE_COMMIT_MISSING"
    BASELINE_NOT_ANCESTOR = "BASELINE_NOT_ANCESTOR"


class ScopeCheckReason(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: ScopeCheckReasonCode
    message: str


class ScopeCheckedPath(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    change_type: ChangedPathStatus
    side: ScopePathSide | None = None


class ScopeUnauthorizedPath(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    change_type: ChangedPathStatus
    reason: ScopeUnauthorizedReason
    side: ScopePathSide | None = None


class ScopeUnsupportedPath(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    change_type: ChangedPathStatus
    side: ScopePathSide | None = None
    detail: str


class ScopeCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    checked: bool
    contract_id: UUID
    revision: int
    repository_root: str | None
    baseline_commit: str | None
    candidate: str
    changed_paths: tuple[ScopeCheckedPath, ...] = ()
    authorized_paths: tuple[ScopeCheckedPath, ...] = ()
    unauthorized_paths: tuple[ScopeUnauthorizedPath, ...] = ()
    ignored_pre_existing: tuple[str, ...] = ()
    unsupported: tuple[ScopeUnsupportedPath, ...] = ()
    verdict: ScopeVerdict
    reasons: tuple[ScopeCheckReason, ...] = ()


def path_matches(pattern: str, path: str) -> bool:
    """Return whether one scope pattern matches one repository path.

    Rules, in order:

    - a pattern ending in ``/`` matches that directory and everything beneath
      it, so ``src/api/`` matches ``src/api/x.py`` but not ``src/apis/x.py``;
    - a pattern containing ``*``, ``?`` or ``[`` is matched with
      :func:`fnmatch.fnmatchcase` against the full relative path;
    - any other pattern is an exact path match.
    """
    normalised_pattern = normalise_repository_path(pattern)
    normalised_path = normalise_repository_path(path)

    if normalised_pattern.endswith("/"):
        return normalised_path.startswith(normalised_pattern)
    if any(character in normalised_pattern for character in "*?["):
        return fnmatchcase(normalised_path, normalised_pattern)
    return normalised_path == normalised_pattern


def classify_path(
    path: str,
    allowed_paths: tuple[str, ...],
    prohibited_paths: tuple[str, ...],
) -> ScopeMatchReason:
    """Classify one path, with prohibited patterns taking precedence.

    An empty ``allowed_paths`` allows nothing: it is never treated as
    "everything is allowed".
    """
    normalised_path = normalise_repository_path(path)

    if any(path_matches(pattern, normalised_path) for pattern in prohibited_paths):
        return "prohibited"
    if any(path_matches(pattern, normalised_path) for pattern in allowed_paths):
        return "allowed"
    return "not_allowed"


_JUDGEABLE_MODES = frozenset((None, "000000", "100644", "100755", "120000"))


def _normalise_or_none(path: str) -> str | None:
    try:
        return normalise_repository_path(path)
    except ImplementationScopeArgumentError:
        return None


def _is_unsupported_modes(entry: ChangedEntry) -> bool:
    return entry.old_mode not in _JUDGEABLE_MODES or entry.new_mode not in _JUDGEABLE_MODES


def _entry_sides(
    entry: ChangedEntry,
) -> list[tuple[ScopePathSide | None, str]]:
    if entry.status in ("renamed", "copied"):
        sides: list[tuple[ScopePathSide | None, str]] = []
        if entry.source_path is not None:
            sides.append(("source", entry.source_path))
        sides.append(("target", entry.target_path))
        return sides
    return [(None, entry.target_path)]


def _current_categories(root) -> dict[str, set[str]]:
    status = working_tree_status(root)
    categories: dict[str, set[str]] = {}
    for category, paths in (
        ("staged", status.staged),
        ("unstaged", status.unstaged),
        ("untracked", status.untracked),
    ):
        for path in paths:
            categories.setdefault(path, set()).add(category)
    return categories


def _is_ignored_pre_existing(
    path: str,
    recorded: dict[str, tuple[set[str], str | None]],
    current: dict[str, set[str]],
    current_blob_id: str | None,
) -> bool:
    """A path is ignored only when both its dirt and its content are unchanged.

    Current dirty categories must be a non-empty subset of the recorded
    categories, and the working-tree content identifier must equal the one
    captured at authorisation. Comparing content, not mtime, keeps an identical
    rewrite excluded while reporting any real edit to a previously dirty path.
    """
    recorded_categories, recorded_blob_id = recorded[path]
    current_categories = current.get(path)
    if not current_categories or not current_categories <= recorded_categories:
        return False
    return current_blob_id == recorded_blob_id


def _unchecked(
    contract_id: UUID,
    revision: int,
    *,
    repository_root: str | None,
    baseline_commit: str | None,
    candidate: str,
    code: ScopeCheckReasonCode,
    message: str,
) -> ScopeCheck:
    return ScopeCheck(
        checked=False,
        contract_id=contract_id,
        revision=revision,
        repository_root=repository_root,
        baseline_commit=baseline_commit,
        candidate=candidate,
        verdict=ScopeVerdict.UNCHECKED,
        reasons=(ScopeCheckReason(code=code, message=message),),
    )


def check_scope(
    store: ProjectStore,
    contract_id: UUID,
    revision: int,
    candidate_commit: str | None = None,
    include_untracked: bool = True,
) -> ScopeCheck:
    """Check changed paths against an authorised contract revision.

    This is a read-only detection: it never writes to the database, the graph
    or the repository. It reports what has already changed; it cannot prevent
    an edit.
    """
    with store.connect(require_schema=True) as connection:
        connection.execute("BEGIN")
        contract = load_contract(connection, contract_id, revision)
        baseline: ContractBaseline | None = load_contract_baseline(
            connection, contract_id, revision
        )

    repository_root = baseline.repository_root if baseline is not None else None
    baseline_commit = baseline.baseline_commit if baseline is not None else None
    candidate_label = candidate_commit if candidate_commit is not None else "worktree"

    if repository_root is None:
        return _unchecked(
            contract_id,
            revision,
            repository_root=None,
            baseline_commit=baseline_commit,
            candidate=candidate_label,
            code=ScopeCheckReasonCode.REPOSITORY_UNKNOWN,
            message=(
                "The contract revision records no resolvable repository root, so the "
                "changed paths cannot be judged. This is unknown, not clean."
            ),
        )

    try:
        resolved_root = resolve_repository_root(repository_root)
    except GitNotARepositoryError:
        return _unchecked(
            contract_id,
            revision,
            repository_root=repository_root,
            baseline_commit=baseline_commit,
            candidate=candidate_label,
            code=ScopeCheckReasonCode.REPOSITORY_UNKNOWN,
            message=(
                f"The recorded repository root {repository_root!r} no longer resolves, "
                "so the changed paths cannot be judged. This is unknown, not clean."
            ),
        )

    resolved_root_text = str(resolved_root)

    if baseline_commit is None:
        return _unchecked(
            contract_id,
            revision,
            repository_root=resolved_root_text,
            baseline_commit=None,
            candidate=candidate_label,
            code=ScopeCheckReasonCode.BASELINE_UNKNOWN,
            message=(
                "The contract revision records no baseline commit, so the changed paths "
                "cannot be judged. This is unknown, not clean."
            ),
        )

    try:
        resolved_baseline = resolve_commit(resolved_root, baseline_commit)
    except GitObjectNotFoundError:
        return _unchecked(
            contract_id,
            revision,
            repository_root=resolved_root_text,
            baseline_commit=baseline_commit,
            candidate=candidate_label,
            code=ScopeCheckReasonCode.BASELINE_COMMIT_MISSING,
            message=(
                f"The recorded baseline commit {baseline_commit} no longer exists in "
                f"{resolved_root_text}, so the changed paths cannot be judged. This is "
                "unknown, not clean."
            ),
        )

    compare_worktree = candidate_commit is None

    if candidate_commit is not None:
        try:
            resolved_candidate = resolve_commit(resolved_root, candidate_commit)
        except GitObjectNotFoundError:
            return _unchecked(
                contract_id,
                revision,
                repository_root=resolved_root_text,
                baseline_commit=resolved_baseline,
                candidate=candidate_commit,
                code=ScopeCheckReasonCode.CANDIDATE_COMMIT_MISSING,
                message=(
                    f"The candidate commit {candidate_commit} does not exist in "
                    f"{resolved_root_text}, so the changed paths cannot be judged. This "
                    "is unknown, not clean."
                ),
            )

        if not is_ancestor(resolved_root, resolved_baseline, resolved_candidate):
            return _unchecked(
                contract_id,
                revision,
                repository_root=resolved_root_text,
                baseline_commit=resolved_baseline,
                candidate=resolved_candidate,
                code=ScopeCheckReasonCode.BASELINE_NOT_ANCESTOR,
                message=(
                    f"The baseline commit {resolved_baseline} is not an ancestor of the "
                    f"candidate commit {resolved_candidate}, so their difference does not "
                    "describe this implementation. This is unknown, not clean."
                ),
            )

        entries = changed_entries(
            resolved_root,
            resolved_baseline,
            resolved_candidate,
            include_untracked=False,
        )
        resolved_candidate_label = resolved_candidate
    else:
        entries = changed_entries(
            resolved_root,
            resolved_baseline,
            None,
            include_untracked=include_untracked,
        )
        resolved_candidate_label = "worktree"

    recorded: dict[str, tuple[set[str], str | None]] = {}
    for dirty in baseline.dirty_paths if baseline is not None else ():
        categories, _ = recorded.get(dirty.path, (set(), None))
        categories.add(dirty.category)
        recorded[dirty.path] = (categories, dirty.blob_id)

    # The dirty facts describe the working tree, so they are applied only when
    # the candidate is the working tree. A commit is the candidate artifact:
    # committing a path that was dirty at authorisation is a change relative to
    # the baseline.
    current_categories = _current_categories(resolved_root) if compare_worktree else {}

    blob_cache: dict[str, str | None] = {}

    def current_blob_id(path: str) -> str | None:
        if not compare_worktree:
            return None
        if path not in blob_cache:
            blob_cache[path] = working_tree_blob_id(resolved_root, path)
        return blob_cache[path]

    changed_paths: list[ScopeCheckedPath] = []
    authorized_paths: list[ScopeCheckedPath] = []
    unauthorized_paths: list[ScopeUnauthorizedPath] = []
    unsupported: list[ScopeUnsupportedPath] = []
    ignored: set[str] = set()

    for entry in entries:
        unsupported_modes = _is_unsupported_modes(entry)

        for side, raw_path in _entry_sides(entry):
            normalised_path = _normalise_or_none(raw_path)
            if normalised_path is None:
                unsupported.append(
                    ScopeUnsupportedPath(
                        path=raw_path,
                        change_type=entry.status,
                        side=side,
                        detail=(
                            "The changed path cannot be normalised to a repository-relative "
                            "forward-slash path."
                        ),
                    )
                )
                changed_paths.append(
                    ScopeCheckedPath(path=raw_path, change_type=entry.status, side=side)
                )
                continue

            changed_paths.append(
                ScopeCheckedPath(path=normalised_path, change_type=entry.status, side=side)
            )

            # Unsupported modes take precedence over pre-existing exclusion: a
            # submodule pointer or unusual mode is never silently excluded.
            if unsupported_modes:
                unsupported.append(
                    ScopeUnsupportedPath(
                        path=normalised_path,
                        change_type=entry.status,
                        side=side,
                        detail=(
                            f"Git modes {entry.old_mode!r} -> {entry.new_mode!r} include a "
                            "submodule pointer or an unusual mode that cannot be judged."
                        ),
                    )
                )
                continue

            is_pre_existing = normalised_path in recorded

            if compare_worktree and is_pre_existing:
                if _is_ignored_pre_existing(
                    normalised_path,
                    recorded,
                    current_categories,
                    current_blob_id(normalised_path),
                ):
                    ignored.add(normalised_path)
                    continue

            if compare_worktree and is_pre_existing:
                recorded_blob_id = recorded[normalised_path][1]
                prohibited = any(
                    path_matches(pattern, normalised_path)
                    for pattern in contract.scope.prohibited_paths
                )
                if prohibited:
                    reason: ScopeUnauthorizedReason = "prohibited"
                elif (
                    compare_worktree
                    and current_blob_id(normalised_path) is None
                    and recorded_blob_id is not None
                ):
                    reason = "pre_existing_missing"
                else:
                    reason = "pre_existing_modified"
                unauthorized_paths.append(
                    ScopeUnauthorizedPath(
                        path=normalised_path,
                        change_type=entry.status,
                        reason=reason,
                        side=side,
                    )
                )
                continue

            reason = classify_path(
                normalised_path,
                contract.scope.allowed_paths,
                contract.scope.prohibited_paths,
            )

            if reason == "allowed":
                authorized_paths.append(
                    ScopeCheckedPath(
                        path=normalised_path,
                        change_type=entry.status,
                        side=side,
                    )
                )
            else:
                unauthorized_paths.append(
                    ScopeUnauthorizedPath(
                        path=normalised_path,
                        change_type=entry.status,
                        reason=reason,
                        side=side,
                    )
                )

    # A recorded path that had content at authorisation but is absent now must
    # be reported even when Git lists no entry for it, such as a deleted
    # untracked file. A path already absent at authorisation and still absent is
    # unchanged pre-existing dirt and stays excluded.
    if compare_worktree:
        represented = {item.path for item in changed_paths}
        for recorded_path, (_, recorded_blob_id) in recorded.items():
            if recorded_path in represented:
                continue
            normalised_path = _normalise_or_none(recorded_path)
            if normalised_path is None:
                continue
            if current_blob_id(normalised_path) is not None:
                continue
            if recorded_blob_id is None:
                ignored.add(normalised_path)
                continue

            changed_paths.append(ScopeCheckedPath(path=normalised_path, change_type="deleted"))
            prohibited = any(
                path_matches(pattern, normalised_path)
                for pattern in contract.scope.prohibited_paths
            )
            unauthorized_paths.append(
                ScopeUnauthorizedPath(
                    path=normalised_path,
                    change_type="deleted",
                    reason="prohibited" if prohibited else "pre_existing_missing",
                )
            )

    def _checked_key(item: ScopeCheckedPath) -> tuple[str, str, str]:
        return (item.path, item.change_type, item.side or "")

    def _unauthorized_key(item: ScopeUnauthorizedPath) -> tuple[str, str, str, str]:
        return (item.path, item.change_type, item.reason, item.side or "")

    def _unsupported_key(item: ScopeUnsupportedPath) -> tuple[str, str, str]:
        return (item.path, item.change_type, item.side or "")

    verdict = ScopeVerdict.VIOLATIONS if unauthorized_paths or unsupported else ScopeVerdict.CLEAN

    return ScopeCheck(
        checked=True,
        contract_id=contract_id,
        revision=revision,
        repository_root=resolved_root_text,
        baseline_commit=resolved_baseline,
        candidate=resolved_candidate_label,
        changed_paths=tuple(sorted(changed_paths, key=_checked_key)),
        authorized_paths=tuple(sorted(authorized_paths, key=_checked_key)),
        unauthorized_paths=tuple(sorted(unauthorized_paths, key=_unauthorized_key)),
        ignored_pre_existing=tuple(sorted(ignored)),
        unsupported=tuple(sorted(unsupported, key=_unsupported_key)),
        verdict=verdict,
    )
