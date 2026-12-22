"""Debug preview: render a board model + placements as SVG.

Handy when iterating on a strategy offline:
    python -m auto_silkscreen --from-snapshot board.json --preview out.svg
"""

from __future__ import annotations

from html import escape
from typing import Iterable, List, Optional

from .geometry import Rect, is_vertical
from .model import BoardModel, ObstacleKind, Placement, Side

STYLE = {
    ObstacleKind.PAD: 'fill="#d4a24c" stroke="none"',
    ObstacleKind.VIA: 'fill="#7a7a7a" stroke="none"',
    ObstacleKind.COURTYARD: 'fill="none" stroke="#c03fc0" stroke-width="0.05" stroke-dasharray="0.25 0.15"',
    ObstacleKind.SILK: 'fill="#9aa4b1" stroke="none" opacity="0.8"',
    ObstacleKind.REF: 'fill="#9aa4b1" stroke="none" opacity="0.8"',
    ObstacleKind.MASK: 'fill="none" stroke="#2f9e44" stroke-width="0.05"',
    ObstacleKind.EDGE: 'fill="#d9c400" stroke="none"',
    ObstacleKind.KEEPOUT: 'fill="#e03131" opacity="0.15" stroke="none"',
}


def _rect(r: Rect, attrs: str) -> str:
    return (f'<rect x="{r.x0:.3f}" y="{r.y0:.3f}" width="{max(r.w, 0.001):.3f}" '
            f'height="{max(r.h, 0.001):.3f}" {attrs}/>')


def render_svg(board: BoardModel, placements: Iterable[Placement] = (),
               side: Side = Side.TOP, title: str = "", scale: float = 20.0) -> str:
    placements = list(placements)
    parts = {p.ref: p for p in board.parts}

    box = board.outline
    if box is None:
        rects = [o.rect for o in board.obstacles] + [p.courtyard for p in board.parts]
        box = Rect.union_all(rects) or Rect(0, 0, 10, 10)
    box = box.inflate(2.0)

    out: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box.x0:.2f} {box.y0:.2f} '
        f'{box.w:.2f} {box.h:.2f}" width="{box.w * scale:.0f}" height="{box.h * scale:.0f}" '
        f'font-family="DejaVu Sans Mono, monospace">',
        _rect(box, 'fill="#1f2a24"'),
    ]
    if board.outline is not None:
        out.append(_rect(board.outline, 'fill="#2d4a38" stroke="none"'))

    order = [ObstacleKind.COURTYARD, ObstacleKind.MASK, ObstacleKind.PAD, ObstacleKind.VIA,
             ObstacleKind.SILK, ObstacleKind.REF, ObstacleKind.EDGE, ObstacleKind.KEEPOUT]
    for kind in order:
        for ob in board.obstacles:
            if ob.kind == kind and (ob.side is None or ob.side == side):
                out.append(_rect(ob.rect, STYLE[kind]))

    # parts on this side whose refs were not processed: show their current ref
    processed = {pl.ref for pl in placements}
    for p in board.parts:
        if p.side == side and p.ref not in processed and p.visible and p.text_rect:
            out.append(_text_box(p.text_rect, p.ref, p.text_angle, "#9aa4b1", "#1f2a24"))

    for pl in placements:
        p = parts.get(pl.ref)
        if p is None or p.side != side:
            continue
        if pl.ok:
            c = p.courtyard
            out.append(f'<line x1="{c.cx:.3f}" y1="{c.cy:.3f}" x2="{pl.rect.cx:.3f}" '
                       f'y2="{pl.rect.cy:.3f}" stroke="#ffffff" stroke-width="0.03" opacity="0.5"/>')
            out.append(_text_box(pl.rect, pl.ref, pl.angle, "#f8f9fa", "#1f2a24"))
        else:
            out.append(_rect(p.courtyard.inflate(0.1),
                             'fill="none" stroke="#ff4d4f" stroke-width="0.12"'))
            out.append(f'<text x="{p.courtyard.cx:.3f}" y="{p.courtyard.cy:.3f}" '
                       f'font-size="0.6" fill="#ff4d4f" text-anchor="middle" '
                       f'dominant-baseline="central">{escape(p.ref)}?</text>')

    if title:
        out.append(f'<text x="{box.x0 + 0.5:.2f}" y="{box.y0 + 1.2:.2f}" font-size="0.9" '
                   f'fill="#e9ecef">{escape(title)}</text>')
    out.append("</svg>")
    return "\n".join(out)


def _text_box(r: Rect, label: str, angle: float, fg: str, bg: str) -> str:
    vertical = is_vertical(angle)
    size = (r.w if vertical else r.h) * 0.78
    rot = f' transform="rotate(-90 {r.cx:.3f} {r.cy:.3f})"' if vertical else ""
    return (_rect(r, f'fill="{fg}" opacity="0.9"') +
            f'<text x="{r.cx:.3f}" y="{r.cy:.3f}" font-size="{size:.3f}" fill="{bg}" '
            f'text-anchor="middle" dominant-baseline="central"{rot}>{escape(label)}</text>')


def write_svg(path, board: BoardModel, placements: Iterable[Placement] = (),
              side: Side = Side.TOP, title: Optional[str] = None) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_svg(board, placements, side, title or ""))
