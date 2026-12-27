import subprocess
from pathlib import Path

from ody_mcp.application.story_build_readiness import story_build_readiness


def test_group_continues_ready_work_and_uses_verified_base(tmp_path: Path):
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "--allow-empty",
        "-qm",
        "checkpoint",
    )
    sha = git("rev-parse", "HEAD")
    story = tmp_path / "delivery/sam/story"
    story.mkdir(parents=True)
    (story / "STORY.md").write_text("# Story\n**Status** — Draft\n")

    def write(number: int, builds_on: str, *, metadata="", approval="Owner approved", result=""):
        (story / f"{number:02}-checkpoint.md").write_text(
            f"# Checkpoint {number}\n**Status** — Draft\n**Builds on** — {builds_on}\n"
            f"{metadata}\n## What you authorise\n- **Plan approval** — {approval}\n"
            f"## Result\n{result}\n"
        )

    write(1, "Independent")
    write(2, "[One](01-checkpoint.md)")
    write(3, "Independent", metadata="**Run by** — Owner")
    write(4, "Independent", approval="Not approved")
    write(5, "[Missing](99-checkpoint.md)")
    write(6, "[Seven](07-checkpoint.md)")
    write(7, "[Six](06-checkpoint.md)")

    def assess():
        return story_build_readiness(tmp_path, str(story))

    assert [step.status for step in assess()] == [
        "ready",
        "waiting",
        "needs_decision",
        "needs_decision",
        "blocked",
        "blocked",
        "blocked",
    ]
    approval_digest = assess()[3].plan_digest
    batch = f"- **Batch approval** — Owner approved\n- **Approved plan digest** — {approval_digest}"
    write(4, "Independent", approval="Not approved", result=batch)
    assert assess()[3].status == "ready"
    write(4, "Independent", approval="Not approved", metadata="Scope changed", result=batch)
    assert assess()[3].status == "needs_decision"
    digest = assess()[0].plan_digest
    write(
        1,
        "Independent",
        result=(f"- **Verified commit** — {sha}\n- **Verified plan digest** — {digest}"),
    )
    steps = assess()
    assert steps[0].status == "verified"
    assert steps[1].status == "ready"
    assert steps[1].base == sha
    write(1, "Independent", result="- **Build outcome** — failed")
    assert [step.status for step in assess()[:2]] == ["blocked", "waiting"]
    write(
        1,
        "Independent",
        metadata="Changed plan",
        result=(f"- **Verified commit** — {sha}\n- **Verified plan digest** — {digest}"),
    )
    assert [step.status for step in assess()[:2]] == ["blocked", "waiting"]

    (story.parent / "REQUIREMENTS.md").write_text("# Sam requirements\n")
    other = story.parent / "second-story"
    other.mkdir()
    (other / "STORY.md").write_text("# Second story\n**Status** — Draft\n")
    (other / "01-next.md").write_text(
        "# Next\n**Status** — Draft\n"
        "**Builds on** — [First](../story/01-checkpoint.md)\n"
        "## What you authorise\n- **Plan approval** — Owner approved\n"
    )
    write(
        1,
        "Independent",
        result=(f"- **Verified commit** — {sha}\n- **Verified plan digest** — {digest}"),
    )
    steps = story_build_readiness(tmp_path, feature="delivery/sam/REQUIREMENTS.md")
    assert len(steps) == 8
    next_step = next(step for step in steps if step.checkpoint.endswith("01-next.md"))
    assert next_step.status == "ready"
    assert next_step.base == sha

    fresh = tmp_path / "delivery/planning-agent"
    fresh.mkdir()
    (fresh / "REQUIREMENTS.md").write_text("# Planning agent requirements\n")
    assert story_build_readiness(tmp_path, feature="planning-agent") == []
