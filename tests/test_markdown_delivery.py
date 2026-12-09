import pytest

from ody_mcp.application.markdown_delivery import read_markdown_delivery
from ody_mcp.board import checkpoint_review_view, kanban_view, markdown_delivery_view


def test_saved_markdown_drives_handoff_and_board_without_duplicate_state(tmp_path):
    delivery = tmp_path / "delivery"
    folder = delivery / "sam" / "first-story"
    folder.mkdir(parents=True)
    (delivery / "PROGRESS.md").write_text("**Next action** — Build checkpoint 02.")
    (folder / "STORY.md").write_text("# First story\n\n**Status** — Draft\n")
    checkpoint = folder / "01-catalog.md"
    checkpoint.write_text(
        "# Catalog\n\n**Status** — Accepted by owner\n\n## Result\n\nCoverage tests passed.\n"
    )
    (folder / "01-catalog-details.md").write_text("# Detail\n")
    (folder / "02-save.md").write_text("# Save <facts>\n\n**Status** — Approved\n")
    first = read_markdown_delivery(tmp_path, "sam")
    assert read_markdown_delivery(tmp_path, "sam") == first
    assert read_markdown_delivery(tmp_path, "other").stories == []
    assert first.progress == "**Next action** — Build checkpoint 02."
    records = first.stories[0].checkpoints
    assert [(item.title, item.status) for item in records] == [
        ("Catalog", "Accepted by owner"),
        ("Save <facts>", "Approved"),
    ]
    assert records[0].result == "Coverage tests passed."
    board = markdown_delivery_view(tmp_path)
    assert "Open checkpoint" in board
    assert "Coverage tests passed." in checkpoint_review_view(
        tmp_path, {"checkpoint": records[0].path}
    )
    assert "Save &lt;facts&gt;" in board
    checkpoint.write_text("# Catalog\n\n**Status** — Revised draft\n")
    assert "Revised draft" in markdown_delivery_view(tmp_path)


def test_handoff_ignores_symlinked_records(tmp_path):
    folder = tmp_path / "delivery" / "sam" / "story"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Story\n\n**Status** — Draft\n")
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n\n**Status** — Accepted\n")
    (folder / "01-outside.md").symlink_to(outside)
    assert read_markdown_delivery(tmp_path).stories[0].checkpoints == []


def test_delivery_map_includes_outlines_and_uses_saved_checkpoint_status(tmp_path):
    folder = tmp_path / "delivery" / "sam" / "story"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text(
        "# First story\n\n**Status** — Draft\n\n## Checkpoints in order\n\n"
        "1. **Old title** — Original plan.\n"
        "2. **Review the outcome** — The owner checks what changed.\n"
    )
    (folder / "01-build.md").write_text(
        "# Build the screen\n\n**Status** — In progress since Tuesday\n"
    )
    pipeline = markdown_delivery_view(tmp_path)
    graph = markdown_delivery_view(tmp_path, graph=True)
    for document in (pipeline, graph):
        assert "Build the screen" in document
        assert "Old title" not in document
        assert "Review the outcome" in document
        assert "In progress" in document
        assert "Outline" in document
    assert "Needs attention" in pipeline
    assert "Delivery map" in graph


def test_kanban_groups_checkpoint_cards_and_filters_by_story(tmp_path):
    story = tmp_path / "delivery" / "sam" / "setup"
    story.mkdir(parents=True)
    (story / "STORY.md").write_text("# Set up Sam\n\n**Status** — Draft\n")
    for number, title, status in (
        (1, "Plan screen", "Outline"),
        (2, "Build screen", "In progress"),
        (3, "Review storage", "Implemented; awaiting review"),
        (4, "Finish catalog", "Accepted by owner"),
    ):
        (story / f"{number:02d}-checkpoint.md").write_text(f"# {title}\n\n**Status** — {status}\n")
    other = tmp_path / "delivery" / "other" / "story"
    other.mkdir(parents=True)
    (other / "STORY.md").write_text(
        "# Other story\n\n**Status** — Draft\n\n## Checkpoints in order\n\n"
        "1. **Other milestone checkpoint** — Outline.\n"
    )
    assert "Other milestone checkpoint" in kanban_view(tmp_path, {})
    html = kanban_view(tmp_path, {"delivery_story": "delivery/sam/setup/STORY.md"})
    for lane, title in (
        ("todo", "Plan screen"),
        ("active", "Build screen"),
        ("review", "Review storage"),
        ("accepted", "Finish catalog"),
    ):
        assert title in html.split(f"id='lane-{lane}'", 1)[1].split("</section>", 1)[0]
    assert "Other milestone checkpoint" not in html
    assert "Set up Sam" in html


def test_checkpoint_review_renders_plan_and_result_as_safe_html(tmp_path):
    folder = tmp_path / "delivery" / "sam" / "setup"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text("# Set up Sam\n\n**Status** — Draft\n")
    checkpoint = folder / "01-screen.md"
    checkpoint.write_text(
        "# Review screen\n\n**Status** — Implemented\n\n"
        "## How it behaves\n### A reader opens Sam\n"
        "- **Then** the reader sees `Sam`.\n\n"
        "## Result\n- <script>unsafe</script>\n"
    )
    path = checkpoint.relative_to(tmp_path).as_posix()
    html = checkpoint_review_view(tmp_path, {"checkpoint": path, "milestone": "sam"})
    assert "<h3>A reader opens Sam</h3>" in html
    assert "<strong>Then</strong> the reader sees <code>Sam</code>." in html
    assert "&lt;script&gt;unsafe&lt;/script&gt;" in html
    assert "milestone=sam" in html
    with pytest.raises(KeyError):
        checkpoint_review_view(tmp_path, {"checkpoint": "../../README.md"})


def test_story_heading_can_rename_board_card_without_editing_accepted_record(tmp_path):
    folder = tmp_path / "delivery" / "sam" / "story"
    folder.mkdir(parents=True)
    (folder / "STORY.md").write_text(
        "# Review Sam\n\n**Status** — Draft\n\n"
        "## Checkpoints in order\n\n### Checkpoint 01 — Calculate missing facts\n"
    )
    checkpoint = folder / "01-catalog.md"
    checkpoint.write_text("# Original catalog plan\n\n**Status** — Accepted by owner\n")
    delivery = read_markdown_delivery(tmp_path)
    assert delivery.stories[0].checkpoints[0].title == "Original catalog plan"
    assert "Calculate missing facts" in kanban_view(tmp_path, {})
    assert "Calculate missing facts" in checkpoint_review_view(
        tmp_path, {"checkpoint": checkpoint.relative_to(tmp_path).as_posix()}
    )
