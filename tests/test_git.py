"""Tests for the read-only Git adapter."""

import os
import subprocess
from pathlib import Path

import pytest

import ody_mcp.integrations.git as git_module
from ody_mcp.error_mapping import public_failure
from ody_mcp.errors import ErrorCode
from ody_mcp.integrations.git import (
    GitArgumentError,
    GitCommandError,
    GitNotARepositoryError,
    GitObjectNotFoundError,
    GitUnavailableError,
    TreeEntry,
    WorkingTreeStatus,
    blob_id,
    changed_entries,
    changed_paths,
    commit_exists,
    diff_text,
    head_commit,
    is_ancestor,
    list_tree,
    resolve_commit,
    resolve_repository_root,
    working_tree_blob_id,
    working_tree_status,
)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Ody Test",
    "GIT_AUTHOR_EMAIL": "ody@example.com",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00+0000",
    "GIT_COMMITTER_NAME": "Ody Test",
    "GIT_COMMITTER_EMAIL": "ody@example.com",
    "GIT_COMMITTER_DATE": "2020-01-01T00:00:00+0000",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
}


def _git_environment() -> dict[str, str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(_GIT_ENV)
    return environment


def _git(repo: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
            "-C",
            str(repo),
            *args,
        ],
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
        env=_git_environment(),
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    return path


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _unrelated_commit(repo: Path) -> str:
    empty_tree = _git(repo, "mktree", input_text="").stdout.strip()
    return _git(repo, "commit-tree", empty_tree, "-m", "unrelated").stdout.strip()


@pytest.fixture
def sample_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = _init_repo(tmp_path / "repo")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    directory = repo / "dir"
    directory.mkdir()
    (directory / "nested.txt").write_text("nested\n", encoding="utf-8")
    script = repo / "script.sh"
    script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    script.chmod(0o755)
    first = _commit(repo, "first")
    (repo / "base.txt").write_text("base\nsecond\n", encoding="utf-8")
    second = _commit(repo, "second")
    return repo, first, second


def test_resolve_repository_root_from_nested_directory(sample_repo) -> None:
    repo, _, _ = sample_repo

    assert resolve_repository_root(repo / "dir") == repo.resolve()


def test_non_repository_directory_raises(tmp_path: Path) -> None:
    directory = tmp_path / "not-a-repo"
    directory.mkdir()

    with pytest.raises(GitNotARepositoryError):
        resolve_repository_root(directory)


def test_head_commit_matches_git_rev_parse(sample_repo) -> None:
    repo, _, second = sample_repo

    head = head_commit(repo)

    assert head == _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert head == second
    assert len(head) in (40, 64)


def test_resolve_commit_accepts_common_revision_forms(sample_repo) -> None:
    repo, first, second = sample_repo

    assert resolve_commit(repo, "HEAD") == second
    assert resolve_commit(repo, second) == second
    assert resolve_commit(repo, second[:10]) == second
    assert resolve_commit(repo, "HEAD~1") == first

    with pytest.raises(GitObjectNotFoundError):
        resolve_commit(repo, "does-not-exist")


def test_commit_exists(sample_repo) -> None:
    repo, _, second = sample_repo

    assert commit_exists(repo, second) is True
    assert commit_exists(repo, "0" * len(second)) is False


def test_list_tree_reports_paths_modes_and_types(sample_repo) -> None:
    repo, _, second = sample_repo

    entries = {entry.path: entry for entry in list_tree(repo, second)}

    assert entries["base.txt"] == TreeEntry(
        path="base.txt",
        object_id=_git(repo, "rev-parse", f"{second}:base.txt").stdout.strip(),
        mode="100644",
        object_type="blob",
    )
    assert entries["dir"].mode == "040000"
    assert entries["dir"].object_type == "tree"
    assert entries["script.sh"].mode == "100755"
    assert entries["dir/nested.txt"].object_type == "blob"


def test_blob_id_matches_rev_parse_and_returns_none_for_missing(sample_repo) -> None:
    repo, _, second = sample_repo

    expected = _git(repo, "rev-parse", f"{second}:base.txt").stdout.strip()

    assert blob_id(repo, second, "base.txt") == expected
    assert blob_id(repo, second, "missing.txt") is None
    assert blob_id(repo, second, "dir") is None


def test_is_ancestor_for_parent_and_unrelated_commit(sample_repo) -> None:
    repo, first, second = sample_repo
    unrelated = _unrelated_commit(repo)

    assert is_ancestor(repo, first, second) is True
    assert is_ancestor(repo, second, first) is False
    assert is_ancestor(repo, second, unrelated) is False


def test_working_tree_status_reports_categories(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    _commit(repo, "initial")

    clean = working_tree_status(repo)
    assert clean == WorkingTreeStatus(staged=(), unstaged=(), untracked=())
    assert clean.dirty is False

    (repo / "staged.txt").write_text("staged\n", encoding="utf-8")
    _git(repo, "add", "staged.txt")
    (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("untracked\n", encoding="utf-8")

    status = working_tree_status(repo)

    assert status.staged == ("staged.txt",)
    assert status.unstaged == ("tracked.txt",)
    assert status.untracked == ("untracked.txt",)
    assert status.dirty is True


def test_changed_paths_classifies_changes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "modified.txt").write_text("old\n", encoding="utf-8")
    (repo / "deleted.txt").write_text("delete me\n", encoding="utf-8")
    (repo / "renamed.txt").write_text("rename me\n", encoding="utf-8")
    (repo / "source.txt").write_text("copy me\n", encoding="utf-8")
    (repo / "mode.txt").write_text("#!/bin/sh\n", encoding="utf-8")
    (repo / "swap.txt").write_text("regular\n", encoding="utf-8")
    base = _commit(repo, "base")

    (repo / "modified.txt").write_text("new\n", encoding="utf-8")
    (repo / "deleted.txt").unlink()
    _git(repo, "mv", "renamed.txt", "renamed_new.txt")
    (repo / "copied.txt").write_text(
        (repo / "source.txt").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (repo / "mode.txt").chmod(0o755)
    (repo / "swap.txt").unlink()
    os.symlink("modified.txt", repo / "swap.txt")
    target = _commit(repo, "target")

    changed = {
        (entry.status, entry.source_path, entry.target_path)
        for entry in changed_paths(repo, base, target)
    }

    assert ("modified", None, "modified.txt") in changed
    assert ("deleted", None, "deleted.txt") in changed
    assert ("renamed", "renamed.txt", "renamed_new.txt") in changed
    assert ("copied", "source.txt", "copied.txt") in changed
    assert ("modified", None, "mode.txt") in changed
    assert ("type_changed", None, "swap.txt") in changed


def test_changed_entries_expose_old_and_new_modes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "regular.txt").write_text("regular\n", encoding="utf-8")
    (repo / "script.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    base = _commit(repo, "base")
    (repo / "regular.txt").write_text("changed\n", encoding="utf-8")
    (repo / "script.sh").chmod(0o755)
    target = _commit(repo, "target")

    entries = {entry.target_path: entry for entry in changed_entries(repo, base, target)}

    assert (entries["regular.txt"].old_mode, entries["regular.txt"].new_mode) == (
        "100644",
        "100644",
    )
    assert (entries["script.sh"].old_mode, entries["script.sh"].new_mode) == (
        "100644",
        "100755",
    )


def test_changed_entries_reports_untracked_without_modes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    base = _commit(repo, "base")
    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")

    entries = {entry.target_path: entry for entry in changed_entries(repo, base)}

    assert entries["untracked.txt"].status == "added"
    assert entries["untracked.txt"].old_mode is None
    assert entries["untracked.txt"].new_mode is None


def test_changed_paths_includes_untracked_files_for_worktree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    base = _commit(repo, "base")
    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")

    changes = {
        (entry.status, entry.source_path, entry.target_path) for entry in changed_paths(repo, base)
    }

    assert ("added", None, "untracked.txt") in changes


def test_changed_paths_reports_untracked_files_inside_new_directories(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    base = _commit(repo, "base")
    nested = repo / "newdir" / "deeper"
    nested.mkdir(parents=True)
    (nested / "file.txt").write_text("nested\n", encoding="utf-8")

    paths = {entry.target_path for entry in changed_paths(repo, base)}

    assert "newdir/deeper/file.txt" in paths
    assert "newdir" not in paths
    assert "newdir/deeper" not in paths


def test_changed_paths_can_exclude_untracked_files(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    base = _commit(repo, "base")
    (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")

    changes = changed_paths(repo, base, include_untracked=False)

    assert [(entry.status, entry.target_path) for entry in changes] == [("modified", "tracked.txt")]


def test_changed_paths_reports_tracked_modification_once(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    base = _commit(repo, "base")
    (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")

    changes = changed_paths(repo, base)

    assert [entry.target_path for entry in changes] == ["tracked.txt"]
    assert changes[0].status == "modified"


def test_diff_text_contains_expected_hunk(sample_repo) -> None:
    repo, first, second = sample_repo

    text = diff_text(repo, first, second)

    assert "@@" in text
    assert "@@ -1 +1,2 @@" in text
    assert " base" in text
    assert "+second" in text


def test_diff_text_is_empty_for_identical_commits(sample_repo) -> None:
    repo, first, _ = sample_repo

    assert diff_text(repo, first, first) == ""


def test_diff_text_omits_untracked_files(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    base = _commit(repo, "base")
    (repo / "untracked.txt").write_text("brand new content\n", encoding="utf-8")

    text = diff_text(repo, base)

    # Untracked content is deliberately excluded; changed_paths exposes it.
    assert "brand new content" not in text
    assert "untracked.txt" not in text


def _has_adjacent(command: list[str], expected: list[str]) -> bool:
    width = len(expected)
    return any(
        command[index : index + width] == expected for index in range(len(command) - width + 1)
    )


def test_fsmonitor_disabled_on_every_invocation(tmp_path: Path, monkeypatch) -> None:
    captured: list[list[str]] = []

    def capture(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        captured.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(git_module.subprocess, "run", capture)

    working_tree_status(tmp_path)
    resolve_repository_root(tmp_path)

    assert len(captured) == 2
    for command in captured:
        assert _has_adjacent(command, ["-c", "core.fsmonitor=false"])


def test_working_tree_status_does_not_run_fsmonitor_hook(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    _commit(repo, "initial")

    marker = tmp_path / "fsmonitor-ran"
    hook = tmp_path / "fsmonitor.sh"
    hook.write_text(f'#!/bin/sh\n: > "{marker}"\nexit 0\n', encoding="utf-8")
    hook.chmod(0o755)
    _git(repo, "config", "core.fsmonitor", str(hook))

    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")
    status = working_tree_status(repo)

    assert status.untracked == ("untracked.txt",)
    assert status.unstaged == ()
    assert marker.exists() is False


def test_unusual_paths_work(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    names = ["with space.txt", "naïve.txt", "-dash.txt"]
    for name in names:
        (repo / name).write_text(f"original {name}\n", encoding="utf-8")
    first = _commit(repo, "first")
    for name in names:
        (repo / name).write_text(f"changed {name}\n", encoding="utf-8")
    second = _commit(repo, "second")

    for name in names:
        expected = _git(repo, "rev-parse", f"{second}:{name}").stdout.strip()
        assert blob_id(repo, second, name) == expected

    changed = changed_paths(repo, first, second)
    assert {entry.target_path for entry in changed} == set(names)
    assert all(entry.status == "modified" for entry in changed)

    text = diff_text(repo, first, second, paths=names)
    for name in names:
        assert f"+changed {name}" in text


def test_working_tree_blob_id_matches_git_hash_object(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "regular.txt").write_text("regular\n", encoding="utf-8")
    _commit(repo, "initial")
    (repo / "regular.txt").write_text("changed\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")
    (repo / "directory").mkdir()

    expected = _git(repo, "hash-object", "--no-filters", "--", "regular.txt").stdout.strip()
    expected_untracked = _git(
        repo, "hash-object", "--no-filters", "--", "untracked.txt"
    ).stdout.strip()

    assert working_tree_blob_id(repo, "regular.txt") == expected
    assert working_tree_blob_id(repo, "untracked.txt") == expected_untracked
    assert working_tree_blob_id(repo, "missing.txt") is None
    assert working_tree_blob_id(repo, "directory") is None


def test_working_tree_blob_id_hashes_symlink_target(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "regular.txt").write_text("regular\n", encoding="utf-8")
    _commit(repo, "initial")
    os.symlink("regular.txt", repo / "link")

    expected = _git(
        repo, "hash-object", "--no-filters", "--stdin", input_text="regular.txt"
    ).stdout.strip()

    assert working_tree_blob_id(repo, "link") == expected


def test_working_tree_blob_id_is_read_only_and_never_writes(tmp_path: Path, monkeypatch) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "regular.txt").write_text("regular\n", encoding="utf-8")
    _commit(repo, "initial")
    (repo / "regular.txt").write_text("changed\n", encoding="utf-8")
    before_objects = _git(repo, "count-objects", "-v").stdout
    before_status = _git(repo, "status", "--porcelain").stdout
    before_head = _git(repo, "rev-parse", "HEAD").stdout

    commands: list[list[str]] = []
    original_run = git_module.subprocess.run

    def capture(command, **kwargs):
        commands.append(list(command))
        return original_run(command, **kwargs)

    monkeypatch.setattr(git_module.subprocess, "run", capture)

    working_tree_blob_id(repo, "regular.txt")

    hash_commands = [command for command in commands if "hash-object" in command]
    assert hash_commands
    assert all("-w" not in command for command in hash_commands)
    assert _git(repo, "count-objects", "-v").stdout == before_objects
    assert _git(repo, "status", "--porcelain").stdout == before_status
    assert _git(repo, "rev-parse", "HEAD").stdout == before_head


def test_revisions_starting_with_dash_are_rejected_before_subprocess(
    tmp_path: Path, monkeypatch
) -> None:
    calls: list[object] = []

    def fail(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("subprocess.run must not be called")

    monkeypatch.setattr(git_module.subprocess, "run", fail)
    root = tmp_path / "repo"

    with pytest.raises(GitArgumentError):
        resolve_commit(root, "-HEAD")
    with pytest.raises(GitArgumentError):
        commit_exists(root, "--all")
    with pytest.raises(GitArgumentError):
        list_tree(root, "-n1")
    with pytest.raises(GitArgumentError):
        blob_id(root, "-HEAD", "file.txt")
    with pytest.raises(GitArgumentError):
        is_ancestor(root, "-HEAD", "HEAD")
    with pytest.raises(GitArgumentError):
        is_ancestor(root, "HEAD", "-HEAD")
    with pytest.raises(GitArgumentError):
        changed_paths(root, "HEAD", "-target")
    with pytest.raises(GitArgumentError):
        diff_text(root, "-base")
    with pytest.raises(GitArgumentError):
        diff_text(root, "HEAD", "-target")

    assert calls == []


def test_repository_path_with_space_works(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo with space")
    (repo / "file.txt").write_text("content\n", encoding="utf-8")
    _commit(repo, "initial")

    assert resolve_repository_root(repo) == repo.resolve()
    assert head_commit(repo) == _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_adapter_calls_do_not_write(sample_repo) -> None:
    repo, first, second = sample_repo
    before_status = _git(repo, "status", "--porcelain").stdout
    before_head = _git(repo, "rev-parse", "HEAD").stdout

    resolve_repository_root(repo / "dir")
    head_commit(repo)
    resolve_commit(repo, second)
    commit_exists(repo, second)
    list_tree(repo, second)
    blob_id(repo, second, "base.txt")
    is_ancestor(repo, first, second)
    working_tree_status(repo)
    changed_paths(repo, first, second)
    diff_text(repo, first, second)

    assert _git(repo, "status", "--porcelain").stdout == before_status
    assert _git(repo, "rev-parse", "HEAD").stdout == before_head


def test_missing_git_binary_raises_git_unavailable(tmp_path: Path, monkeypatch) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(git_module.subprocess, "run", missing)

    with pytest.raises(GitUnavailableError):
        resolve_repository_root(tmp_path)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (GitArgumentError("argument"), ErrorCode.INVALID_ARGUMENT),
        (GitNotARepositoryError("repository"), ErrorCode.INVALID_ARGUMENT),
        (GitObjectNotFoundError("object"), ErrorCode.COMMIT_NOT_FOUND),
        (GitUnavailableError("git"), ErrorCode.GIT_UNAVAILABLE),
        (GitCommandError("rev-parse", 128), ErrorCode.INTERNAL_ERROR),
    ],
)
def test_git_errors_map_to_public_failure(error: BaseException, expected: ErrorCode) -> None:
    failure = public_failure(error)

    assert failure is not None
    assert failure.code is expected
    assert failure.message == str(error)


def test_git_command_error_carries_only_subcommand_and_exit_code() -> None:
    error = GitCommandError("diff", 2)

    assert error.subcommand == "diff"
    assert error.exit_code == 2
    assert "stderr" not in str(error).lower()
