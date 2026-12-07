"""Read-only access to a local Git repository.

This module is a narrow boundary around the ``git`` executable. It resolves
repository roots and commits, reads trees and blobs, checks ancestry, reports
working-tree state, lists changed paths and renders diffs.

Detection is not prevention. Reading a diff here reports what has already
changed; it does not stop an agent or tool from editing files. Scope checks
built on this data can observe that a commit or working tree moved outside an
approved path set, but they cannot prevent the edit. Enforcement requires a
separate mechanism, such as refusing to accept verification evidence.

The adapter never writes: it does not run commands that can update the index,
create objects, alter refs or touch the working tree.

Every invocation uses an argument array with ``shell=False``. Repository paths,
revisions and file paths are treated as data, never as shell syntax. Revisions
starting with ``-`` are refused before a subprocess runs, file paths follow
``--`` and ``--literal-pathspecs`` prevents pathspec magic, and ``-z`` is used
where Git supports it so paths are returned unquoted.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

_GIT_TIMEOUT_SECONDS = 30.0
_ENVIRONMENT_OVERRIDES = {
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
}
# Global options must precede the subcommand. The empty hooks path disables
# hooks for these read commands, core.fsmonitor=false stops repository config
# from running a configured command during status, and --literal-pathspecs
# stops caller-supplied paths from being interpreted as pathspec magic.
_GLOBAL_ARGUMENTS = (
    "-c",
    "core.hooksPath=",
    "-c",
    "core.fsmonitor=false",
    "--literal-pathspecs",
)

TreeObjectType = Literal["blob", "tree", "commit"]
ChangedPathStatus = Literal[
    "added",
    "modified",
    "deleted",
    "renamed",
    "copied",
    "type_changed",
]

_TREE_OBJECT_TYPES = frozenset(("blob", "tree", "commit"))
_CHANGED_PATH_STATUS: dict[str, ChangedPathStatus] = {
    "A": "added",
    "M": "modified",
    "D": "deleted",
    "R": "renamed",
    "C": "copied",
    "T": "type_changed",
}


@dataclass(frozen=True)
class TreeEntry:
    """One entry from a Git tree, with a repository-relative path."""

    path: str
    object_id: str
    mode: str
    object_type: TreeObjectType


@dataclass(frozen=True)
class WorkingTreeStatus:
    """Paths grouped by how they differ from the index and HEAD."""

    staged: tuple[str, ...]
    unstaged: tuple[str, ...]
    untracked: tuple[str, ...]

    @property
    def dirty(self) -> bool:
        return bool(self.staged or self.unstaged or self.untracked)


@dataclass(frozen=True)
class ChangedPath:
    """One path-level change between two commits or a commit and the worktree."""

    status: ChangedPathStatus
    source_path: str | None
    target_path: str


@dataclass(frozen=True)
class ChangedEntry:
    """One raw diff entry, including the Git file modes on each side.

    ``old_mode`` and ``new_mode`` are the modes recorded in the diff header.
    Untracked paths have no diff entry and therefore report ``None`` for both,
    which a scope check treats as an ordinary, judgeable file.
    """

    status: ChangedPathStatus
    source_path: str | None
    target_path: str
    old_mode: str | None
    new_mode: str | None


class GitError(Exception):
    """Base class for Git adapter failures."""


class GitArgumentError(GitError):
    """Caller supplied an argument the adapter refuses to execute."""


class GitNotARepositoryError(GitError):
    """The supplied directory is not inside a Git worktree."""


class GitObjectNotFoundError(GitError):
    """A revision does not resolve to an existing commit."""


class GitUnavailableError(GitError):
    """The git executable is not available."""


class GitCommandError(GitError):
    """A Git command failed for a reason that is not otherwise classified."""

    def __init__(self, subcommand: str, exit_code: int) -> None:
        super().__init__(f"git {subcommand} failed with exit code {exit_code}")
        self.subcommand = subcommand
        self.exit_code = exit_code


def _run(
    root: str | Path,
    arguments: Sequence[str],
    *,
    subcommand: str,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    command = ["git", "-C", os.fspath(root), *_GLOBAL_ARGUMENTS, *arguments]
    environment = os.environ.copy()
    environment.update(_ENVIRONMENT_OVERRIDES)

    try:
        return subprocess.run(
            command,
            shell=False,
            check=False,
            capture_output=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL if input_bytes is None else None,
            input=input_bytes,
            env=environment,
        )
    except FileNotFoundError as exc:
        raise GitUnavailableError("Git executable is not available.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitCommandError(subcommand, -1) from exc


def _require_success(
    completed: subprocess.CompletedProcess[bytes],
    subcommand: str,
) -> None:
    if completed.returncode != 0:
        raise GitCommandError(subcommand, completed.returncode)


def _decode(value: bytes) -> str:
    return value.decode("utf-8", errors="surrogateescape")


def _split_nul(value: bytes) -> list[bytes]:
    return [record for record in value.split(b"\0") if record]


def _require_revision(revision: str) -> None:
    if (
        not isinstance(revision, str)
        or not revision
        or revision.startswith("-")
        or "\0" in revision
    ):
        raise GitArgumentError("Revision must be a non-empty string that does not start with '-'.")


def _require_path(path: str) -> None:
    if not isinstance(path, str) or not path or "\0" in path:
        raise GitArgumentError("Git paths must be non-empty strings without NUL bytes.")


def _parse_tree_record(
    record: bytes,
    *,
    subcommand: str,
    exit_code: int,
) -> TreeEntry:
    metadata, separator, raw_path = record.partition(b"\t")
    parts = metadata.split(b" ")

    if not separator or len(parts) != 3:
        raise GitCommandError(subcommand, exit_code)

    mode, raw_type, raw_object_id = parts
    object_type = _decode(raw_type)
    if object_type not in _TREE_OBJECT_TYPES:
        raise GitCommandError(subcommand, exit_code)

    return TreeEntry(
        path=_decode(raw_path),
        object_id=_decode(raw_object_id),
        mode=_decode(mode),
        object_type=cast(TreeObjectType, object_type),
    )


def _changed_path_status(code: str, *, exit_code: int) -> ChangedPathStatus:
    status = _CHANGED_PATH_STATUS.get(code)
    if status is not None:
        return status
    # Unmerged and unknown entries have no exact counterpart in the public
    # vocabulary; treating them as modified keeps them visible rather than
    # silently dropping a changed path.
    if code in ("U", "X"):
        return "modified"
    raise GitCommandError("diff", exit_code)


def resolve_repository_root(path: str | Path) -> Path:
    """Return the worktree root containing ``path``."""
    completed = _run(path, ("rev-parse", "--show-toplevel"), subcommand="rev-parse")
    if completed.returncode != 0:
        raise GitNotARepositoryError("Path is not inside a Git repository.")
    return Path(_decode(completed.stdout).rstrip("\n"))


def head_commit(root: str | Path) -> str:
    """Return the full hash of the commit at HEAD."""
    completed = _run(root, ("rev-parse", "--verify", "HEAD"), subcommand="rev-parse")
    if completed.returncode != 0:
        raise GitObjectNotFoundError("HEAD does not resolve to a commit.")
    return _decode(completed.stdout).strip()


def resolve_commit(root: str | Path, revision: str) -> str:
    """Resolve a revision expression to a full commit hash."""
    _require_revision(revision)
    completed = _run(
        root,
        (
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{revision}^{{commit}}",
        ),
        subcommand="rev-parse",
    )
    if completed.returncode != 0:
        raise GitObjectNotFoundError("Revision does not resolve to a commit.")
    return _decode(completed.stdout).strip()


def symbolic_ref_name(root: str | Path, revision: str) -> str | None:
    """Return the ref name a revision expression names, or None for an object name.

    ``HEAD``, a branch, a tag and a fully qualified ref report their symbolic
    name. A raw or abbreviated object name reports nothing, so this returns
    ``None``. An expression that does not resolve also returns ``None`` rather
    than raising, because the caller is asking a classification question.
    """
    _require_revision(revision)
    completed = _run(
        root,
        (
            "rev-parse",
            "--symbolic-full-name",
            "--verify",
            "--quiet",
            "--end-of-options",
            revision,
        ),
        subcommand="rev-parse",
    )
    if completed.returncode != 0:
        return None
    return _decode(completed.stdout).strip() or None


def commit_exists(root: str | Path, commit: str) -> bool:
    """Return whether ``commit`` resolves to an object in this repository."""
    try:
        resolve_commit(root, commit)
    except GitObjectNotFoundError:
        return False
    return True


def list_tree(root: str | Path, commit: str) -> tuple[TreeEntry, ...]:
    """Return every tree and blob entry reachable from ``commit``."""
    resolved = resolve_commit(root, commit)
    completed = _run(
        root,
        ("ls-tree", "-r", "-t", "-z", resolved),
        subcommand="ls-tree",
    )
    _require_success(completed, "ls-tree")

    return tuple(
        _parse_tree_record(
            record,
            subcommand="ls-tree",
            exit_code=completed.returncode,
        )
        for record in _split_nul(completed.stdout)
    )


def blob_id(root: str | Path, commit: str, path: str) -> str | None:
    """Return the blob id at ``path`` in ``commit``, or None."""
    _require_path(path)
    resolved = resolve_commit(root, commit)
    completed = _run(
        root,
        ("ls-tree", "-z", resolved, "--", path),
        subcommand="ls-tree",
    )
    _require_success(completed, "ls-tree")

    records = _split_nul(completed.stdout)
    if len(records) != 1:
        return None

    entry = _parse_tree_record(
        records[0],
        subcommand="ls-tree",
        exit_code=completed.returncode,
    )
    if entry.object_type != "blob":
        return None
    return entry.object_id


def is_ancestor(root: str | Path, ancestor: str, descendant: str) -> bool:
    """Return whether ``ancestor`` is an ancestor of ``descendant``."""
    _require_revision(ancestor)
    _require_revision(descendant)
    ancestor_commit = resolve_commit(root, ancestor)
    descendant_commit = resolve_commit(root, descendant)

    completed = _run(
        root,
        ("merge-base", "--is-ancestor", ancestor_commit, descendant_commit),
        subcommand="merge-base",
    )
    if completed.returncode == 0:
        return True
    if completed.returncode == 1:
        return False
    raise GitCommandError("merge-base", completed.returncode)


def working_tree_status(root: str | Path) -> WorkingTreeStatus:
    """Report staged, unstaged and untracked paths without modifying them."""
    # --no-renames keeps the porcelain records to one path each, so the NUL
    # separated stream has a single parse shape. A staged rename therefore
    # reports as separate deletions and additions.
    completed = _run(
        root,
        ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"),
        subcommand="status",
    )
    _require_success(completed, "status")

    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []

    for record in _split_nul(completed.stdout):
        if len(record) < 3:
            raise GitCommandError("status", completed.returncode)
        status = record[:2].decode("ascii", errors="replace")
        path = _decode(record[3:])
        if status == "??":
            untracked.append(path)
            continue
        if status[0] != " ":
            staged.append(path)
        if status[1] != " ":
            unstaged.append(path)

    return WorkingTreeStatus(
        staged=tuple(staged),
        unstaged=tuple(unstaged),
        untracked=tuple(untracked),
    )


def _parse_raw_diff_entries(
    records: list[bytes],
    *,
    exit_code: int,
) -> list[ChangedEntry]:
    entries: list[ChangedEntry] = []
    index = 0

    while index < len(records):
        header = _decode(records[index])
        index += 1

        if not header.startswith(":"):
            raise GitCommandError("diff", exit_code)

        fields = header[1:].split(" ")
        if len(fields) != 5:
            raise GitCommandError("diff", exit_code)

        old_mode, new_mode, _old_object, _new_object, status_token = fields
        status = _changed_path_status(status_token[:1], exit_code=exit_code)

        if status in ("renamed", "copied"):
            if index + 1 >= len(records):
                raise GitCommandError("diff", exit_code)
            source_path = _decode(records[index])
            target_path = _decode(records[index + 1])
            index += 2
            entries.append(
                ChangedEntry(
                    status=status,
                    source_path=source_path,
                    target_path=target_path,
                    old_mode=old_mode,
                    new_mode=new_mode,
                )
            )
            continue

        if index >= len(records):
            raise GitCommandError("diff", exit_code)
        target_path = _decode(records[index])
        index += 1
        entries.append(
            ChangedEntry(
                status=status,
                source_path=None,
                target_path=target_path,
                old_mode=old_mode,
                new_mode=new_mode,
            )
        )

    return entries


def working_tree_blob_id(root: str | Path, path: str) -> str | None:
    """Return the working-tree blob id for ``path``, without writing objects.

    Regular files are hashed with ``git hash-object --no-filters -- <path>``.
    Symlinks are hashed from their link target bytes through ``--stdin`` because
    Git stores the link target as the blob content. Nothing is written: the
    adapter never passes ``-w``. Returns ``None`` when the path has no hashable
    working-tree content (missing, a directory, or another non-regular type).
    """
    _require_path(path)
    candidate = Path(root) / path

    if not os.path.lexists(candidate):
        return None

    input_bytes: bytes | None = None
    if candidate.is_symlink():
        arguments = ("hash-object", "--no-filters", "--stdin")
        input_bytes = os.fsencode(os.readlink(candidate))
    elif candidate.is_file():
        arguments = ("hash-object", "--no-filters", "--", path)
    else:
        return None

    completed = _run(
        root,
        arguments,
        subcommand="hash-object",
        input_bytes=input_bytes,
    )
    _require_success(completed, "hash-object")
    return _decode(completed.stdout).strip()


def changed_entries(
    root: str | Path,
    base: str,
    target: str | None = None,
    include_untracked: bool = True,
) -> tuple[ChangedEntry, ...]:
    """Return raw diff entries from ``base`` to ``target`` or the worktree.

    This is the mode-aware sibling of :func:`changed_paths`. It uses
    ``git diff --raw -z`` so each entry carries both Git file modes, letting a
    caller detect submodule pointers and unusual modes. Renames and copies keep
    both sides. When comparing to the working tree and ``include_untracked`` is
    true, untracked paths are appended as ``added`` entries with no modes.

    Ordering is deterministic: tracked changes keep Git's diff order, followed
    by untracked paths sorted lexically.
    """
    _require_revision(base)
    if target is not None:
        _require_revision(target)

    base_commit = resolve_commit(root, base)
    target_commit = None if target is None else resolve_commit(root, target)

    arguments = [
        "diff",
        "--raw",
        "-z",
        "--no-ext-diff",
        "--no-textconv",
        "-M",
        "-C",
        "--find-copies-harder",
        base_commit,
    ]
    if target_commit is not None:
        arguments.append(target_commit)
    arguments.append("--")

    completed = _run(root, arguments, subcommand="diff")
    _require_success(completed, "diff")

    entries = _parse_raw_diff_entries(
        _split_nul(completed.stdout),
        exit_code=completed.returncode,
    )

    if target_commit is None and include_untracked:
        reported = {entry.target_path for entry in entries}
        for path in sorted(working_tree_status(root).untracked):
            if path in reported:
                continue
            entries.append(
                ChangedEntry(
                    status="added",
                    source_path=None,
                    target_path=path,
                    old_mode=None,
                    new_mode=None,
                )
            )

    return tuple(entries)


def changed_paths(
    root: str | Path,
    base: str,
    target: str | None = None,
    include_untracked: bool = True,
) -> tuple[ChangedPath, ...]:
    """Return path-level changes from ``base`` to ``target`` or the worktree.

    When ``target`` is a commit, the comparison is commit-to-commit: every
    tracked path is covered, so ``include_untracked`` has no effect. When
    ``target`` is None, the comparison is against the working tree; because
    ``git diff`` omits files that Git has never tracked, ``include_untracked``
    (default True) also reports them as ``added``. Pass ``include_untracked=False``
    to compare only paths Git already tracks.

    Ordering is deterministic: tracked changes keep Git's diff order, followed
    by untracked paths sorted lexically.
    """
    return tuple(
        ChangedPath(
            status=entry.status,
            source_path=entry.source_path,
            target_path=entry.target_path,
        )
        for entry in changed_entries(root, base, target, include_untracked)
    )


def diff_text(
    root: str | Path,
    base: str,
    target: str | None = None,
    paths: Sequence[str] | None = None,
) -> str:
    """Return a unified diff from ``base`` to ``target`` or the worktree.

    Untracked files are not included: when ``target`` is None this renders only
    changes to paths Git already tracks. Untracked paths and their content are
    reachable through ``working_tree_status`` and
    ``changed_paths(..., include_untracked=True)``.
    """
    _require_revision(base)
    if target is not None:
        _require_revision(target)
    if paths is not None:
        for path in paths:
            _require_path(path)

    base_commit = resolve_commit(root, base)
    target_commit = None if target is None else resolve_commit(root, target)

    arguments = [
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        base_commit,
    ]
    if target_commit is not None:
        arguments.append(target_commit)
    arguments.append("--")
    if paths is not None:
        arguments.extend(paths)

    # As with changed_paths, a missing target means base versus the working
    # tree. --no-textconv matters because textconv can execute configured
    # commands from gitattributes.
    completed = _run(root, arguments, subcommand="diff")
    _require_success(completed, "diff")
    return completed.stdout.decode("utf-8", errors="replace")
