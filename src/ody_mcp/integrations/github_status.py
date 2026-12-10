"""Read pull request progress for links attached to checkpoint records."""

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PULL_REQUEST_URL = re.compile(
    r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*"
)


@dataclass(frozen=True)
class PullRequestStatus:
    state: str
    ci: str
    base: str


def _check_status(checks: list[dict]) -> str:
    if not checks:
        return "CI not reported"
    outcomes = {check.get("conclusion") or check.get("state") for check in checks}
    if outcomes & {
        "FAILURE",
        "ERROR",
        "CANCELLED",
        "TIMED_OUT",
        "ACTION_REQUIRED",
        "STALE",
        "STARTUP_FAILURE",
    }:
        return "CI failed"
    if outcomes <= {"SUCCESS", "NEUTRAL", "SKIPPED"}:
        return "CI passed" if "SUCCESS" in outcomes else "CI skipped"
    return "CI pending"


@lru_cache(maxsize=64)
def _read(url: str, refresh_window: int) -> PullRequestStatus | None:
    gh = shutil.which("gh")
    if gh is None:
        gh = next(
            (
                str(path)
                for path in (Path("/opt/homebrew/bin/gh"), Path("/usr/local/bin/gh"))
                if path.is_file()
            ),
            None,
        )
    if gh is None:
        return None
    try:
        result = subprocess.run(
            [gh, "pr", "view", url, "--json", "state,isDraft,baseRefName,statusCheckRollup"],
            env=os.environ | {"GH_PROMPT_DISABLED": "1"},
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        value = json.loads(result.stdout)
        state = {
            "OPEN": "Draft" if value["isDraft"] else "Open",
            "CLOSED": "Closed",
            "MERGED": "Merged",
        }[value["state"]]
        return PullRequestStatus(
            state, _check_status(value["statusCheckRollup"]), value["baseRefName"]
        )
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def read_pull_request(url: str) -> PullRequestStatus | None:
    if not PULL_REQUEST_URL.fullmatch(url):
        return None
    return _read(url, int(time.monotonic() // 30))
