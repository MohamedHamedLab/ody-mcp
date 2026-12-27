"""Pure-Python inline SVG diagrams for the Delivery Graph and SQLite Knowledge Graph.

Zero JavaScript and zero external assets, so every diagram works under the
board's strict Content-Security-Policy (``default-src 'none'``).
"""

import re
from collections.abc import Callable
from html import escape
from pathlib import Path

from .application.markdown_delivery import MarkdownStory
from .application.queries import StoryContext
from .domain.knowledge import RecordKind

_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s]+)\)")
_ZOOM_SCALES: dict[str, float] = {"compact": 0.75, "normal": 1.0, "wide": 1.25}

_PHASE_PALETTE: dict[str, tuple[str, str, str]] = {
    # phase -> (accent, fill, text)
    "accepted": ("#158055", "#ecfdf5", "#0f5132"),
    "approved": ("#158055", "#ecfdf5", "#0f5132"),
    "active": ("#2563eb", "#eff6ff", "#1e3a8a"),
    "review": ("#d97706", "#fffbeb", "#78350f"),
    "blocked": ("#dc2626", "#fef2f2", "#7f1d1d"),
    "planned": ("#64748b", "#f8fafc", "#334155"),
    "other": ("#64748b", "#f8fafc", "#334155"),
}

_KIND_PALETTE: dict[RecordKind, tuple[str, str, str]] = {
    RecordKind.REQUIREMENT: ("#6d28d9", "#f5f3ff", "#4c1d95"),
    RecordKind.DECISION: ("#b45309", "#fffbeb", "#78350f"),
    RecordKind.STORY: ("#0f766e", "#f0fdfa", "#134e4a"),
    RecordKind.BEHAVIOR: ("#2563eb", "#eff6ff", "#1e3a8a"),
}


def _truncate(text: str, limit: int = 30) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _scale_for(zoom: str) -> float:
    return _ZOOM_SCALES.get(zoom, 1.0)


def _bezier(x1: float, y1: float, x2: float, y2: float) -> str:
    dx = max(36.0, abs(x2 - x1) * 0.45)
    return (
        f"M {x1:.1f} {y1:.1f} C {x1 + dx:.1f} {y1:.1f}, {x2 - dx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"
    )


def _node_svg(
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    accent: str,
    fill: str,
    text_color: str,
    kicker: str,
    title: str,
    subtitle: str = "",
    tooltip: str,
    href: str | None = None,
) -> str:
    short_title = escape(_truncate(title, 29))
    short_kicker = escape(_truncate(kicker, 32))
    tip = escape(tooltip)
    rect_bg = (
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
        f'rx="10" fill="{fill}" stroke="#cbd5e1" stroke-width="1.2"/>'
    )
    bar = (
        f'<rect x="{x:.1f}" y="{y:.1f}" width="6" height="{h:.1f}" '
        f'rx="3" fill="{accent}"/>'
    )
    dot = f'<circle cx="{x + 18:.1f}" cy="{y + 19:.1f}" r="4" fill="{accent}"/>'
    kicker_el = (
        f'<text x="{x + 28:.1f}" y="{y + 22.5:.1f}" font-size="10.5" font-weight="650" '
        f'fill="{accent}" font-family="system-ui,sans-serif">{short_kicker}</text>'
    )
    title_el = (
        f'<text x="{x + 15:.1f}" y="{y + 42:.1f}" font-size="12.5" font-weight="650" '
        f'fill="{text_color}" font-family="system-ui,sans-serif">{short_title}</text>'
    )
    subtitle_el = ""
    if subtitle.strip():
        short_sub = escape(_truncate(subtitle, 36))
        subtitle_el = (
            f'<text x="{x + 15:.1f}" y="{y + 59:.1f}" font-size="10.5" font-weight="500" '
            f'fill="#475569" font-family="system-ui,sans-serif">{short_sub}</text>'
        )
    inner = (
        f"<g class='svg-node'><title>{tip}</title>"
        f"{rect_bg}{bar}{dot}{kicker_el}{title_el}{subtitle_el}</g>"
    )
    if href:
        return f'<a href="{escape(href)}">{inner}</a>'
    return inner


def _svg_defs(marker_id: str) -> str:
    return (
        "<defs>"
        f'<marker id="{marker_id}" viewBox="0 0 10 10" refX="8.5" refY="5" '
        'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#64748b"/>'
        "</marker>"
        f'<marker id="{marker_id}-dep" viewBox="0 0 10 10" refX="8.5" refY="5" '
        'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        '<path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#0f766e"/>'
        "</marker>"
        "</defs>"
    )


def _record_subtitle(rec: object) -> str:
    for attr in ("statement", "need", "rationale", "benefit"):
        value = getattr(rec, attr, "")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def render_delivery_svg(
    stories: list[MarkdownStory],
    project: Path,
    *,
    phase_fn: Callable[[str], tuple[str, str]],
    url_fn: Callable[..., str],
    rows_fn: Callable[[MarkdownStory], list[tuple[int, str, str, str, str, str]]],
    zoom: str = "normal",
) -> str:
    """Render an inline SVG diagram of stories, checkpoints, and Builds-on edges."""
    if not stories:
        return ""

    root = project.resolve()
    node_w, node_h = 256.0, 74.0
    col_gap, row_gap = 64.0, 20.0
    pad_x, pad_y = 20.0, 20.0
    scale = _scale_for(zoom)

    # Collect all checkpoints and resolve Builds-on dependencies.
    cp_by_abs: dict[Path, str] = {}
    all_nodes: dict[str, dict[str, str]] = {}
    story_children: dict[str, list[str]] = {}
    deps: dict[str, list[str]] = {}

    for entry in stories:
        sid = f"story:{entry.story.path}"
        story_children[sid] = []
        records = {r.path: r for r in entry.checkpoints}
        for number, title, status, outcome, _result, path in rows_fn(entry):
            cid = f"cp:{entry.story.path}:{number:02d}"
            phase, badge = phase_fn(status)
            rec = records.get(path) if path else None
            subtitle = ""
            tooltip_parts = [f"{title} — {status}"]
            if rec is not None:
                if rec.built_summary:
                    subtitle = f"Built: {rec.built_summary}"
                    tooltip_parts.append(subtitle)
                elif rec.how_summary:
                    subtitle = f"How: {rec.how_summary}"
                    tooltip_parts.append(subtitle)
                elif outcome:
                    subtitle = outcome
                if rec.how_summary and rec.built_summary:
                    tooltip_parts.append(f"How: {rec.how_summary}")
                if rec.verified_commit:
                    tooltip_parts.append(f"Commit: {rec.verified_commit[:8]}")
            elif outcome:
                subtitle = outcome
            all_nodes[cid] = {
                "title": title,
                "kicker": f"CP {number:02d} · {badge}",
                "phase": phase,
                "status": status,
                "path": path,
                "subtitle": subtitle,
                "tooltip": " | ".join(tooltip_parts),
            }
            story_children[sid].append(cid)
            deps[cid] = []
            if path:
                cp_by_abs[(root / path).resolve()] = cid

    for entry in stories:
        records = {r.path: r for r in entry.checkpoints}
        for number, _title, _status, _outcome, _result, path in rows_fn(entry):
            if not path or path not in records:
                continue
            cid = f"cp:{entry.story.path}:{number:02d}"
            rec = records[path]
            cp_abs = (root / path).resolve()
            for link in _LINK_RE.findall(rec.builds_on):
                target_cid = cp_by_abs.get((cp_abs.parent / link).resolve())
                if target_cid and target_cid != cid and target_cid not in deps[cid]:
                    deps[cid].append(target_cid)

    # Compute dependency depth (column 1 = independent checkpoints, 2+ = dependent).
    depth_cache: dict[str, int] = {}

    def depth(cid: str, visiting: frozenset[str]) -> int:
        if cid in depth_cache:
            return depth_cache[cid]
        if cid in visiting or not deps.get(cid):
            return 1
        val = 1 + max(depth(parent, visiting | {cid}) for parent in deps[cid])
        depth_cache[cid] = val
        return val

    for cid in all_nodes:
        depth_cache[cid] = depth(cid, frozenset())

    max_col = max(depth_cache.values(), default=1)
    positions: dict[str, tuple[float, float]] = {}
    story_boxes: list[tuple[str, MarkdownStory, float, float]] = []
    cursor_y = pad_y

    for entry in stories:
        sid = f"story:{entry.story.path}"
        children = story_children[sid]
        col_buckets: dict[int, list[str]] = {}
        for cid in children:
            col_buckets.setdefault(depth_cache[cid], []).append(cid)

        block_rows = max((len(v) for v in col_buckets.values()), default=1)
        block_h = block_rows * node_h + max(0, block_rows - 1) * row_gap
        story_y = cursor_y + (block_h - node_h) / 2.0
        story_boxes.append((sid, entry, pad_x, story_y))
        positions[sid] = (pad_x, story_y)

        for col, cids in col_buckets.items():
            x = pad_x + col * (node_w + col_gap)
            col_h = len(cids) * node_h + max(0, len(cids) - 1) * row_gap
            start_y = cursor_y + (block_h - col_h) / 2.0
            for idx, cid in enumerate(cids):
                positions[cid] = (x, start_y + idx * (node_h + row_gap))

        cursor_y += block_h + row_gap * 1.8

    total_w = pad_x * 2 + (max_col + 1) * node_w + max_col * col_gap
    total_h = max(140.0, cursor_y - row_gap * 0.8 + pad_y)
    display_w = total_w * scale
    display_h = total_h * scale

    edges: list[str] = []
    for sid, _entry, sx, sy in story_boxes:
        for cid in story_children[sid]:
            if depth_cache[cid] == 1:
                cx, cy = positions[cid]
                d = _bezier(sx + node_w, sy + node_h / 2, cx, cy + node_h / 2)
                edges.append(
                    f'<path d="{d}" fill="none" stroke="#94a3b8" stroke-width="1.5" '
                    'marker-end="url(#ody-dlv-arrow)"/>'
                )

    for cid, parents in deps.items():
        cx, cy = positions[cid]
        for pid in parents:
            px, py = positions[pid]
            d = _bezier(px + node_w, py + node_h / 2, cx, cy + node_h / 2)
            edges.append(
                f'<path d="{d}" fill="none" stroke="#0f766e" stroke-width="1.8" '
                'marker-end="url(#ody-dlv-arrow-dep)"/>'
            )

    nodes_svg: list[str] = []
    for _sid, entry, sx, sy in story_boxes:
        phase, badge = phase_fn(entry.story.status)
        accent, fill, text_color = _PHASE_PALETTE.get(phase, _PHASE_PALETTE["other"])
        subtitle = entry.story.outcome or f"{len(story_children[f'story:{entry.story.path}'])} cp"
        nodes_svg.append(
            _node_svg(
                sx,
                sy,
                node_w,
                node_h,
                accent="#0f766e" if phase == "planned" else accent,
                fill="#f0fdfa" if phase == "planned" else fill,
                text_color="#134e4a" if phase == "planned" else text_color,
                kicker=f"{entry.milestone} · {badge}",
                title=entry.story.title,
                subtitle=subtitle,
                tooltip=f"{entry.story.title} — {entry.story.status}",
            )
        )

    for cid, info in all_nodes.items():
        cx, cy = positions[cid]
        accent, fill, text_color = _PHASE_PALETTE.get(info["phase"], _PHASE_PALETTE["other"])
        href = url_fn(view="checkpoint", checkpoint=info["path"]) if info["path"] else None
        nodes_svg.append(
            _node_svg(
                cx,
                cy,
                node_w,
                node_h,
                accent=accent,
                fill=fill,
                text_color=text_color,
                kicker=info["kicker"],
                title=info["title"],
                subtitle=info["subtitle"],
                tooltip=info["tooltip"],
                href=href,
            )
        )

    return (
        "<div class='svg-graph-scroll'>"
        f'<svg class="svg-graph" viewBox="0 0 {total_w:.0f} {total_h:.0f}" '
        f'width="{display_w:.0f}" height="{display_h:.0f}" role="img" '
        'aria-label="Delivery story and checkpoint dependency graph">'
        + _svg_defs("ody-dlv-arrow")
        + "".join(edges)
        + "".join(nodes_svg)
        + "</svg></div>"
    )


def render_knowledge_svg(context: StoryContext, *, zoom: str = "normal") -> str:
    """Render an inline 3-column SVG diagram for one SQLite StoryContext."""
    left_records = [*context.requirements, *context.decisions]
    right_records = list(context.behaviors)
    node_w, node_h = 256.0, 74.0
    col_gap, row_gap = 88.0, 18.0
    pad_x, pad_y = 20.0, 22.0
    scale = _scale_for(zoom)

    rows = max(len(left_records), len(right_records), 1)
    content_h = rows * node_h + max(0, rows - 1) * row_gap
    total_w = pad_x * 2 + 3 * node_w + 2 * col_gap
    total_h = pad_y * 2 + content_h
    display_w = total_w * scale
    display_h = total_h * scale

    positions: dict[object, tuple[float, float]] = {}
    records_by_id = {
        rec.id: rec
        for rec in (context.story, *left_records, *right_records)
    }

    def place_column(items_list, col_idx: int) -> None:
        col_h = len(items_list) * node_h + max(0, len(items_list) - 1) * row_gap
        start_y = pad_y + (content_h - col_h) / 2.0
        x = pad_x + col_idx * (node_w + col_gap)
        for idx, rec in enumerate(items_list):
            positions[rec.id] = (x, start_y + idx * (node_h + row_gap))

    place_column(left_records, 0)
    place_column([context.story], 1)
    place_column(right_records, 2)

    edges_svg: list[str] = []
    for edge in context.relationships:
        src_pos = positions.get(edge.source.id)
        tgt_pos = positions.get(edge.target.id)
        if not src_pos or not tgt_pos:
            continue
        sx, sy = src_pos
        tx, ty = tgt_pos
        if sx < tx:
            x1, y1, x2, y2 = sx + node_w, sy + node_h / 2, tx, ty + node_h / 2
        elif sx > tx:
            x1, y1, x2, y2 = sx, sy + node_h / 2, tx + node_w, ty + node_h / 2
        else:
            x1, y1, x2, y2 = sx + node_w, sy + node_h / 2, tx + node_w, ty + node_h / 2
        d = _bezier(x1, y1, x2, y2)
        mid_x, mid_y = (x1 + x2) / 2, (y1 + y2) / 2
        rel_label = escape(edge.kind.value.replace("_", " ").capitalize())
        edges_svg.append(
            f'<path d="{d}" fill="none" stroke="#94a3b8" stroke-width="1.5" '
            'marker-end="url(#ody-kg-arrow)"/>'
            f'<rect x="{mid_x - 34:.1f}" y="{mid_y - 9:.1f}" width="68" height="17" '
            'rx="8" fill="#ffffff" stroke="#e2e8f0"/>'
            f'<text x="{mid_x:.1f}" y="{mid_y + 3:.1f}" text-anchor="middle" '
            f'font-size="9.5" fill="#475569" font-family="system-ui,sans-serif">{rel_label}</text>'
        )

    nodes_svg: list[str] = []
    for rec_id, (x, y) in positions.items():
        rec = records_by_id[rec_id]
        accent, fill, text_color = _KIND_PALETTE.get(rec.kind, _PHASE_PALETTE["other"])
        kicker = f"{rec.kind.value.capitalize()} · r{rec.revision}"
        subtitle = _record_subtitle(rec)
        tooltip = f"{rec.kind.value.capitalize()}: {rec.title} (rev {rec.revision})"
        if subtitle:
            tooltip = f"{tooltip} — {subtitle}"
        nodes_svg.append(
            _node_svg(
                x,
                y,
                node_w,
                node_h,
                accent=accent,
                fill=fill,
                text_color=text_color,
                kicker=kicker,
                title=rec.title,
                subtitle=subtitle,
                tooltip=tooltip,
            )
        )

    return (
        "<div class='svg-graph-scroll'>"
        f'<svg class="svg-graph" viewBox="0 0 {total_w:.0f} {total_h:.0f}" '
        f'width="{display_w:.0f}" height="{display_h:.0f}" role="img" '
        'aria-label="Knowledge graph relationships">'
        + _svg_defs("ody-kg-arrow")
        + "".join(edges_svg)
        + "".join(nodes_svg)
        + "</svg></div>"
    )
