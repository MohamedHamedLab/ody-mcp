from ody_mcp.application.markdown_delivery import read_markdown_delivery
from ody_mcp.board import markdown_delivery_view


def test_saved_markdown_drives_handoff_and_board_without_duplicate_state(tmp_path):
    delivery = tmp_path / "delivery"
    folder = delivery / "sam" / "first-story"
    folder.mkdir(parents=True)
    (delivery / "PROGRESS.md").write_text("**Next action** — Build checkpoint 02.")
    (folder / "STORY.md").write_text("# First story\n\n**Status** — Draft\n")
    checkpoint = folder / "01-catalog.md"
    checkpoint.write_text(
        "# Catalog\n\n**Status** — Accepted by owner\n\n"
        "## Result\n\nCoverage tests passed.\n"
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
    assert "Coverage tests passed." in board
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
