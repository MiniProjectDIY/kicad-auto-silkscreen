"""Minimal 2D geometry used by the placer.

All coordinates are millimetres in KiCad's board frame: +X to the right,
+Y downwards. "Above" a part therefore means a *smaller* Y value.

Only axis-aligned rectangles are used for collision checks. Long or curved
strokes (board edges, silkscreen lines) are split into short pieces, each with
its own small rectangle, so a diagonal line does not turn into one huge box.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Iterator, Sequence, Tuple

Point = Tuple[float, float]


@dataclass(frozen=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    # ---- construction -------------------------------------------------
    @classmethod
    def from_center(cls, cx: float, cy: float, w: float, h: float) -> "Rect":
        return cls(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)

    @classmethod
    def from_points(cls, pts: Iterable[Point]) -> "Rect":
        xs, ys = [], []
        for x, y in pts:
            xs.append(x)
            ys.append(y)
        if not xs:
            raise ValueError("Rect.from_points needs at least one point")
        return cls(min(xs), min(ys), max(xs), max(ys))

    @classmethod
    def union_all(cls, rects: Iterable["Rect"]) -> "Rect | None":
        out = None
        for r in rects:
            out = r if out is None else out.union(r)
        return out

    # ---- properties ---------------------------------------------------
    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def area(self) -> float:
        return max(self.w, 0.0) * max(self.h, 0.0)

    # ---- operations ---------------------------------------------------
    def inflate(self, d: float) -> "Rect":
        return Rect(self.x0 - d, self.y0 - d, self.x1 + d, self.y1 + d)

    def translate(self, dx: float, dy: float) -> "Rect":
        return Rect(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)

    def union(self, o: "Rect") -> "Rect":
        return Rect(min(self.x0, o.x0), min(self.y0, o.y0), max(self.x1, o.x1), max(self.y1, o.y1))

    def intersects(self, o: "Rect", clearance: float = 0.0) -> bool:
        """True if the rectangles overlap or come closer than `clearance`.
        Merely touching edges (gap exactly == clearance) is NOT a collision."""
        eps = 1e-9
        return (
            self.x0 < o.x1 + clearance - eps
            and o.x0 < self.x1 + clearance - eps
            and self.y0 < o.y1 + clearance - eps
            and o.y0 < self.y1 + clearance - eps
        )

    def contains(self, o: "Rect") -> bool:
        return self.x0 <= o.x0 and self.y0 <= o.y0 and self.x1 >= o.x1 and self.y1 >= o.y1

    def gap_to(self, o: "Rect") -> float:
        """Euclidean gap between two rectangles (0 if they overlap)."""
        dx = max(o.x0 - self.x1, self.x0 - o.x1, 0.0)
        dy = max(o.y0 - self.y1, self.y0 - o.y1, 0.0)
        return math.hypot(dx, dy)

    def dist_to_point(self, x: float, y: float) -> float:
        """Distance from a point to this rectangle (0 if inside)."""
        dx = max(self.x0 - x, 0.0, x - self.x1)
        dy = max(self.y0 - y, 0.0, y - self.y1)
        return math.hypot(dx, dy)

    def x_overlap(self, o: "Rect") -> float:
        return min(self.x1, o.x1) - max(self.x0, o.x0)

    def y_overlap(self, o: "Rect") -> float:
        return min(self.y1, o.y1) - max(self.y0, o.y0)

    def to_list(self) -> list:
        return [round(self.x0, 6), round(self.y0, 6), round(self.x1, 6), round(self.y1, 6)]

    @classmethod
    def from_list(cls, v: Sequence[float]) -> "Rect":
        return cls(float(v[0]), float(v[1]), float(v[2]), float(v[3]))


# ---------------------------------------------------------------------------
# Rotation helpers (KiCad angles are CCW on screen, Y axis points down)
# ---------------------------------------------------------------------------

def norm_angle(deg: float) -> float:
    """Normalise to [0, 360)."""
    a = math.fmod(deg, 360.0)
    return a + 360.0 if a < 0 else a


def is_vertical(deg: float) -> bool:
    """True if a text at this angle runs vertically (90° / 270°, ±1°)."""
    a = norm_angle(deg) % 180.0
    return abs(a - 90.0) < 1.0


def rotate_vec(dx: float, dy: float, deg: float) -> Point:
    """Rotate a vector CCW-on-screen by `deg` in a Y-down frame."""
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return (dx * c + dy * s, -dx * s + dy * c)


def rotated_extents(w: float, h: float, deg: float) -> Point:
    """Axis-aligned size of a w×h box rotated by `deg`."""
    r = math.radians(deg)
    c, s = abs(math.cos(r)), abs(math.sin(r))
    return (w * c + h * s, w * s + h * c)


# ---------------------------------------------------------------------------
# Stroke discretisation: turn lines/arcs into chains of small rectangles
# ---------------------------------------------------------------------------

def segment_pieces(a: Point, b: Point, width: float, piece_len: float = 1.0) -> Iterator[Rect]:
    """Split a stroked segment into short pieces and yield each piece's bbox."""
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    n = max(1, int(math.ceil(length / max(piece_len, 1e-3))))
    half = width / 2
    for i in range(n):
        t0, t1 = i / n, (i + 1) / n
        p0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
        p1 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
        yield Rect.from_points([p0, p1]).inflate(half)


def polyline_pieces(pts: Sequence[Point], width: float, closed: bool = False,
                    piece_len: float = 1.0) -> Iterator[Rect]:
    if len(pts) < 2:
        if pts:
            yield Rect.from_points(pts).inflate(width / 2)
        return
    seq = list(pts) + ([pts[0]] if closed else [])
    for a, b in zip(seq, seq[1:]):
        yield from segment_pieces(a, b, width, piece_len)


def arc_points(start: Point, mid: Point, end: Point, step_deg: float = 10.0) -> list:
    """Sample a 3-point arc into a polyline. Falls back to the 3 points if degenerate."""
    center = _circumcenter(start, mid, end)
    if center is None:
        return [start, mid, end]
    cx, cy = center
    r = math.hypot(start[0] - cx, start[1] - cy)
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    am = math.atan2(mid[1] - cy, mid[0] - cx)
    a1 = math.atan2(end[1] - cy, end[0] - cx)

    def ccw(a, b):  # positive sweep from a to b in (0, 2pi]
        d = b - a
        while d <= 0:
            d += 2 * math.pi
        return d

    sweep = ccw(a0, a1)
    if ccw(a0, am) > sweep:  # mid not on the CCW path -> go the other way
        sweep = sweep - 2 * math.pi
    n = max(2, int(abs(math.degrees(sweep)) / step_deg) + 1)
    return [(cx + r * math.cos(a0 + sweep * i / n), cy + r * math.sin(a0 + sweep * i / n))
            for i in range(n + 1)]


def circle_points(center: Point, radius: float, step_deg: float = 15.0) -> list:
    n = max(8, int(360 / step_deg))
    return [(center[0] + radius * math.cos(2 * math.pi * i / n),
             center[1] + radius * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _circumcenter(a: Point, b: Point, c: Point):
    ax, ay = a
    bx, by = b
    cx, cy = c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay)
          + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx)
          + (cx * cx + cy * cy) * (bx - ax)) / d
    return (ux, uy)
