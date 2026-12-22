"""Rows and columns of similar parts: their labels are placed as one strip.

People label a row of resistors as a unit: all labels on the same side, in the
order of the parts, and if there is no room, all of them together a bit
further away. Placing the parts one by one can't produce that, so rows go
first (`place_rows`), in this order of preference:

  side   every label next to its own part, all on one side of the row; a long
         row may be split into several strips
  end    the labels one after the other beyond an end of the row
  away   the whole strip in a free area nearby (`place_away`, run once all other
         labels are placed)

A row that is better off part by part is left to the normal placement. If some
of its parts find no spot in the end, the whole row goes to its ends after all,
and other labels make room for it (engine.regroup_rows).
In this module u runs along the row and v across it.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from . import progress
from .config import PlacerConfig
from .geometry import Rect, is_vertical
from .model import Part, Placement
from .spatial import GridIndex
from .strategies import PlacementContext, get_strategy
from .strategies.rule_based import body_shape, gap_cost

log = logging.getLogger("auto_silkscreen")

ROW_LINK_GAP = 1.5         # mm between the courtyards of two parts in one row
ROW_SIZE_RATIO = 1.7       # parts in a row differ at most this much in size
MAX_STRIP = 12             # labels in one strip
SPLIT_COST = 1.5           # for each additional strip in a row
BREAK_COST = 2.0           # ... that starts between two parts that look like one unit
LEFT_OUT = 6.0             # a part that gets no spot in a strip
STRAY = 10.0               # a part without a spot, or more than 2 mm from its label
STAGGER_COST = 0.2         # per label, when the labels of a strip are not on one line
STRIP_GAP_WEIGHT = 0.35    # distance counts less for a strip: it is read as a whole
SNAP = 0.05                # mm, a label may be this much out of line with its strip
SLIDES = (0.0, 0.2, -0.2, 0.4, -0.4, 0.6, -0.6)
END_MAX_GAP = 3.0          # mm between the row and a strip beyond its end
AWAY_GRID = 0.25           # mm, step of the search for a free area
OUTWARD = {"top": -1, "left": -1, "bottom": 1, "right": 1}


@dataclass
class Strip:
    cost: float
    side: str
    rects: List[Rect]
    gap: float = 0.0       # between the strip and its parts


def find_rows(parts: List[Part], square_ratio: float) -> List[Tuple[str, List[str]]]:
    """[(axis, refs in order)], longest first: parts of the same shape and about
    the same size, side by side ("x") or stacked ("y"). A part is in one row at most."""
    shape = {p.ref: body_shape(p, square_ratio) for p in parts}
    ps = [p for p in parts if shape[p.ref] != "square"]
    index = GridIndex(4.0)
    for p in ps:
        index.insert(p.courtyard, p)
    following: Dict[str, Dict[str, str]] = {"x": {}, "y": {}}
    for a in ps:
        ca, best = a.courtyard, {}
        for cb, b in index.query(ca.inflate(ROW_LINK_GAP + 0.01)):
            if b is a or b.side != a.side or shape[a.ref] != shape[b.ref]:
                continue
            small, big = sorted((ca.area, cb.area))
            if small <= 0 or math.sqrt(big / small) > ROW_SIZE_RATIO:
                continue
            for axis, gap, overlap, width, ahead in (
                    ("x", cb.x0 - ca.x1, ca.y_overlap(cb), min(ca.h, cb.h), cb.cx > ca.cx),
                    ("y", cb.y0 - ca.y1, ca.x_overlap(cb), min(ca.w, cb.w), cb.cy > ca.cy)):
                if ahead and -0.2 <= gap <= ROW_LINK_GAP and overlap >= 0.6 * width:
                    best[axis] = min(best.get(axis, (gap, b.ref)), (gap, b.ref))
        for axis, (_, ref) in best.items():
            following[axis][a.ref] = ref

    chains = []
    for axis, nxt in following.items():
        inner, taken = set(nxt.values()), set()
        for start in (p.ref for p in ps if p.ref in nxt and p.ref not in inner):
            row = [start]
            while row[-1] in nxt and nxt[row[-1]] not in taken:
                row.append(nxt[row[-1]])
            taken.update(row)
            chains.append((axis, row))
    out, used = [], set()
    for axis, row in sorted(chains, key=lambda t: -len(t[1])):
        run: List[str] = []
        for ref in row + [None]:
            if ref is not None and ref not in used:
                run.append(ref)
                continue
            if len(run) >= 2:
                out.append((axis, run))
                used.update(run)
            run = []
    return out


def alike(a: Part, b: Part, axis: str) -> bool:
    """Neighbours in a row that look like one unit: the same size, in line and
    close together. Their labels shouldn't be on different sides."""
    ca, cb = a.courtyard, b.courtyard
    lo, hi = (ca.y0 - cb.y0, ca.y1 - cb.y1) if axis == "x" else (ca.x0 - cb.x0, ca.x1 - cb.x1)
    return max(abs(lo), abs(hi)) <= 0.15 and ca.gap_to(cb) <= 0.5


def spread(centres: Sequence[float], dist: Sequence[float]) -> List[float]:
    """The positions closest to `centres` (least squares) that keep the order and
    are at least `dist` apart."""
    offset = [0.0]
    for d in dist:
        offset.append(offset[-1] + d)
    blocks: List[List[float]] = []                       # [mean, count]
    for c, o in zip(centres, offset):
        blocks.append([c - o, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            v, n = blocks.pop()
            w, m = blocks.pop()
            blocks.append([(v * n + w * m) / (n + m), n + m])
    flat = [v for v, n in blocks for _ in range(int(n))]
    return [v + o for v, o in zip(flat, offset)]


class _Run:
    """Neighbouring parts of a row with the measurements of their labels."""

    def __init__(self, axis: str, parts: List[Part], angle: float, separation: float):
        x = axis == "x"
        self.axis, self.parts, self.angle = axis, parts, angle
        self.refs = [p.ref for p in parts]
        self.sizes = [p.text_size_at(angle) for p in parts]
        self.length = [w if x else h for w, h in self.sizes]        # along the row
        self.depth = [h if x else w for w, h in self.sizes]         # across the row
        self.centres = [p.courtyard.cx if x else p.courtyard.cy for p in parts]
        self.half = [(p.courtyard.w if x else p.courtyard.h) / 2 for p in parts]
        self.box = Rect.union_all([p.courtyard for p in parts])
        self.dist = [(a + b) / 2 + separation for a, b in zip(self.length, self.length[1:])]
        self.spread = spread(self.centres, self.dist)

    def __len__(self) -> int:
        return len(self.parts)

    def rect(self, i: int, u: float, v: float) -> Rect:
        w, h = self.sizes[i]
        return Rect.from_center(u, v, w, h) if self.axis == "x" else Rect.from_center(v, u, w, h)

    def edge(self, i: int, side: str) -> float:
        c = self.parts[i].courtyard
        return {"top": c.y0, "bottom": c.y1, "left": c.x0, "right": c.x1}[side]


class RowPlacer:
    def __init__(self, ctx: PlacementContext, cfg: PlacerConfig, parts: List[Part]):
        self.ctx, self.cfg = ctx, cfg
        self.parts = {p.ref: p for p in parts}
        self.strategy = get_strategy(cfg.strategy)(cfg)
        self.gen = self.strategy.generator
        self.separation = max(cfg.clearance_for("ref"), 0.0) + 0.05
        self.rows: List[Tuple[str, List[str]]] = []      # see find_rows
        self.homeless: List[Tuple[str, List[str]]] = []  # runs without a strip next to the row
        self._spots: Dict[tuple, Optional[float]] = {}
        self._snaps: Dict[tuple, Optional[Rect]] = {}
        self._trouble: Dict[str, int] = {}
        out = max(cfg.max_gap - cfg.gap, 0.0)
        gaps = [0.1 * i for i in range(9) if 0.1 * i <= out + 1e-9]
        gaps += [-0.05 * i for i in range(1, int(cfg.own_overlap / 0.05 + 1e-6) + 1)]
        self.gaps = sorted((gap_cost(cfg, cfg.gap + d), cfg.gap + d) for d in gaps)

    # ------------------------------------------------------------------ helpers
    def measure(self, axis: str, refs: List[str]) -> Optional[_Run]:
        """None if the labels don't run along the parts (text direction setting)."""
        parts = [self.parts[r] for r in refs]
        angles = {self.gen.angles_for(p)[0] for p in parts}
        tall = body_shape(parts[0], self.cfg.square_ratio) == "tall"
        if len(angles) != 1 or is_vertical(min(angles)) != tall:
            return None
        return _Run(axis, parts, angles.pop(), self.separation)

    def _forget(self) -> None:
        """The board changed: results of earlier checks are no longer valid."""
        self._spots, self._snaps, self._trouble = {}, {}, {}

    def _spot(self, part: Part, rect: Rect, mates: set, gap: float) -> Optional[float]:
        """Extra cost of a label at `rect`, or None if it isn't allowed there."""
        key = (part.ref, round(rect.cx, 3), round(rect.cy, 3), round(gap, 2))
        if key not in self._spots:
            why = self.ctx.checker.check(rect, part.side)
            if why is None and self.ctx.legibility is not None:
                why = self.ctx.legibility.check(part, rect, mates, gap)
            self._spots[key] = self.ctx.near_penalty(part, rect, mates) if why is None else None
        return self._spots[key]

    def _try(self, run: _Run, rects: List[Rect], cost: float, budget: float, mates: set, gap: float,
             taken: Sequence[Rect] = (), snap: bool = False) -> Optional[float]:
        """Total cost of the labels at `rects`, or None if one of them isn't
        allowed or the total reaches `budget`. `snap`: labels may leave the line
        by a hair if that makes them fit (changes `rects`)."""
        for i in sorted(range(len(run)), key=lambda i: -self._trouble.get(run.refs[i], 0)):   # troublemakers first
            extra = self._spot(run.parts[i], rects[i], mates, gap)
            if extra is None and snap:
                moved = self._snapped(run.parts[i], rects[i], run.axis)
                if moved is not None:
                    extra = self._spot(run.parts[i], moved, mates, gap)
                    rects[i] = moved
            if extra is None or any(rects[i].intersects(t, self.separation - 0.05) for t in taken):
                self._trouble[run.refs[i]] = self._trouble.get(run.refs[i], 0) + 1
                return None
            cost += extra
            if cost >= budget:
                return None
        return cost

    def _snapped(self, part: Part, rect: Rect, axis: str) -> Optional[Rect]:
        """`rect` moved across the row by at most SNAP so that it touches nothing.
        Space next to a part can be only a few hundredths of a millimetre wider
        than the label; a search in steps would miss it."""
        key = (part.ref, axis, round(rect.cx, 3), round(rect.cy, 3))
        if key not in self._snaps:
            shift = self.ctx.checker.free_shift(rect, part.side, "y" if axis == "x" else "x", SNAP)
            self._snaps[key] = None if shift is None else rect.translate(*((0.0, shift) if axis == "x" else (shift, 0.0)))
        return self._snaps[key]

    def commit(self, run: _Run, strip: Strip, kind: str) -> Dict[str, Placement]:
        """Take the strip, or {} if a label fails the full check after all."""
        out, several = {}, len(run) > 1
        for p, r in zip(run.parts, strip.rects):
            pl = Placement(p.ref, p.uid, True, r, run.angle, p.anchor_for_center(r.cx, r.cy, run.angle),
                           f"{kind} {strip.side}" if several else strip.side, strip.cost / len(run))
            if several:
                pl.group, pl.group_gap = tuple(run.refs), strip.gap
            self.ctx.commit(p, pl)
            out[p.ref] = pl
        if self.ctx.legibility is not None and several:
            self.ctx.legibility.join(run.refs, strip.gap)
        for p in run.parts:
            self.ctx.uncommit(p)
            why = self.ctx.check(p, out[p.ref].rect)
            self.ctx.commit(p, out[p.ref])
            if why is not None:
                log.info("row %s: strip dropped, %s: %s", " ".join(run.refs), p.ref, why)
                for q in run.parts:
                    self.ctx.uncommit(q)
                    if self.ctx.legibility is not None:
                        self.ctx.legibility.leave(q.ref)
                return {}
        return out

    # ------------------------------------------------------------------ the three kinds of strips
    def side_strip(self, run: _Run, budget: float, row: set, taken: Sequence[Rect]) -> Optional[Strip]:
        """Every label next to its own part, all on one side of the row. `taken`:
        labels of the strips already chosen in this row."""
        cfg = self.cfg
        off = [abs(u - c) for u, c in zip(run.spread, run.centres)]
        if any(o > h + 0.35 for o, h in zip(off, run.half)):
            return None                                  # labels too long for parts this close together
        best, n = None, len(run)
        rank = self.gen.direction_costs(run.parts[0])
        for side in ("top", "bottom") if run.axis == "x" else ("left", "right"):
            if side not in rank:
                continue
            out = OUTWARD[side]
            edges = [run.edge(i, side) for i in range(n)]
            outermost = max(edges, key=lambda e: e * out)
            in_line = [outermost] * n
            for line in [in_line] + ([edges] if any(abs(e - outermost) > 0.1 for e in edges) else []):
                fixed = n * cfg.w_direction * rank[side]
                if line is in_line:
                    fixed += 0.5 * cfg.w_gap * sum(abs(outermost - e) for e in edges)
                else:
                    fixed += n * STAGGER_COST
                for gcost, gap in self.gaps:
                    if fixed + n * gcost >= budget:
                        break
                    for slide in SLIDES:
                        cost = fixed + n * gcost + cfg.w_slide * sum(
                            abs(u + slide - c) for u, c in zip(run.spread, run.centres))
                        if cost >= budget or abs(slide) > cfg.max_slide:
                            continue
                        rects = [run.rect(i, run.spread[i] + slide, line[i] + out * (gap + run.depth[i] / 2))
                                 for i in range(n)]
                        total = self._try(run, rects, cost, budget, row, 0.0, taken, snap=True)
                        if total is not None:
                            best, budget = Strip(total, side, rects), total
        return best

    def end_spots(self, run: _Run, sides: Sequence[str]) -> Iterator[Tuple[Strip, float]]:
        """Positions for the labels one after the other beyond an end of the row,
        in the order of the parts, with how far each is off the middle of the row.
        Nothing is checked."""
        cfg, n = self.cfg, len(run)
        x = run.axis == "x"
        first, last = (run.box.x0, run.box.x1) if x else (run.box.y0, run.box.y1)
        middle = run.box.cy if x else run.box.cx
        reach = ((run.box.h if x else run.box.w) + max(run.depth)) / 2
        at = [0.0]
        for d in run.dist:
            at.append(at[-1] + d)
        total_length = at[-1] + (run.length[0] + run.length[-1]) / 2
        shifts = [0.0] + [s * 0.2 * k for k in range(1, int(reach / 0.2) + 1) for s in (1, -1)]
        rank = self.gen.direction_costs(run.parts[0])
        for side in sides:
            if side not in rank:
                continue
            for k in range(int(min(END_MAX_GAP, cfg.group_max_gap) / 0.25 + 1e-6) + 1):
                gap = cfg.gap + 0.25 * k
                start = first - gap - total_length if OUTWARD[side] < 0 else last + gap
                for shift in shifts:
                    rects = [run.rect(i, start + run.length[0] / 2 + at[i], middle + shift) for i in range(n)]
                    cost = (n * (cfg.w_direction * rank[side] + 0.5 * cfg.w_slide * abs(shift))
                            + STRIP_GAP_WEIGHT * cfg.w_gap * sum(r.gap_to(p.courtyard)
                                                                for r, p in zip(rects, run.parts)))
                    yield Strip(cost, side, rects, Rect.union_all(rects).gap_to(run.box)), abs(shift)

    def end_strip(self, run: _Run, budget: float, sides: Sequence[str]) -> Optional[Strip]:
        """The labels one after the other beyond an end of the row, in the order
        of the parts."""
        best = None
        for s, _ in self.end_spots(run, sides):
            if s.cost < budget:
                total = self._try(run, s.rects, s.cost, budget, set(run.refs), s.gap)
                if total is not None:
                    best, budget = Strip(total, s.side, s.rects, s.gap), total
        return best

    def away_strip(self, run: _Run, budget: float) -> Optional[Strip]:
        """The labels in one line, in order, in the nearest free area."""
        cfg, n = self.cfg, len(run)
        v = run.box.cy if run.axis == "x" else run.box.cx
        rects = [run.rect(i, run.spread[i], v) for i in range(n)]
        whole = Rect.union_all(rects)
        steps = int((cfg.group_max_gap + max(run.box.w, run.box.h, whole.w, whole.h)) / AWAY_GRID)
        spots = []
        for ix in range(-steps, steps + 1):
            for iy in range(-steps, steps + 1):
                dx, dy = ix * AWAY_GRID, iy * AWAY_GRID
                cost = n * (1.0 + STRIP_GAP_WEIGHT * cfg.w_gap * math.hypot(dx, dy))
                if cost < budget:
                    gap = whole.translate(dx, dy).gap_to(run.box)
                    if gap <= cfg.group_max_gap:
                        spots.append((cost, dx, dy, gap))
        for cost, dx, dy, gap in sorted(spots):
            moved = [r.translate(dx, dy) for r in rects]
            if self._try(run, moved, 0.0, math.inf, set(run.refs), gap) is not None:
                side = ("right" if dx > 0 else "left") if abs(dx) >= abs(dy) else ("bottom" if dy > 0 else "top")
                return Strip(cost, side, moved, gap)
        return None

    # ------------------------------------------------------------------ rows
    def place_row(self, axis: str, row: List[str]) -> Tuple[Dict[str, Placement], List[List[str]]]:
        """Split the row into side strips with the lowest total cost. Returns the
        placed labels and the runs of parts that are left."""
        self._forget()
        if self.measure(axis, row) is None:
            return {}, []
        # best[j]: (cost, start of the last strip, that strip, labels so far) for the first j parts
        best: List[tuple] = [(0.0, 0, None, ())]
        split = [SPLIT_COST] + [SPLIT_COST + BREAK_COST * alike(self.parts[a], self.parts[b], axis)
                                for a, b in zip(row, row[1:])]                    # cost of a strip that starts at i
        for j in range(1, len(row) + 1):
            top = (best[j - 1][0] + LEFT_OUT, j - 1, None, best[j - 1][3])
            for i in range(max(0, j - MAX_STRIP), j - 1):
                budget = top[0] - best[i][0] - split[i]
                if budget > 0:
                    s = self.side_strip(self.measure(axis, row[i:j]), budget, set(row), best[i][3])
                    if s is not None:
                        top = (best[i][0] + split[i] + s.cost, i, s, best[i][3] + tuple(s.rects))
            best.append(top)
        strips, j = [], len(row)
        while j > 0:
            _, i, s, _ = best[j]
            if s is not None:
                strips.append((i, j, s))
            j = i
        done: Dict[str, Placement] = {}
        for i, j, s in reversed(strips):
            done.update(self.commit(self.measure(axis, row[i:j]), s, "row"))
        left: List[List[str]] = [[]]
        for ref in row:
            if ref in done:
                left.append([])
            else:
                left[-1].append(ref)
        return done, [run for run in left if len(run) >= 2]

    def place_ends(self, axis: str, refs: List[str]) -> Dict[str, Placement]:
        """Parts with no strip beside them: beyond the ends of the row, possibly
        some at each end, if that beats placing them one by one."""
        self._forget()
        self.homeless.append((axis, refs))               # place_away has another look
        singles = []
        for r in refs:
            singles.append(self.strategy.place_one(self.ctx, self.parts[r]))
            self.ctx.commit(self.parts[r], singles[-1])
        for r in refs:
            self.ctx.uncommit(self.parts[r])
        if all(pl.ok and pl.rect.gap_to(self.parts[pl.ref].courtyard) <= 0.3 and "_" not in pl.direction
               for pl in singles):
            return {}                                    # each fits right next to its own part
        budget = sum(min(pl.cost, LEFT_OUT) if pl.ok else LEFT_OUT for pl in singles)
        ends = ("left", "right") if axis == "x" else ("top", "bottom")
        best: List[Tuple[_Run, Strip]] = []
        for cut in range(len(refs)):                     # refs[:cut] at the first end, the others at the last
            segments = [(refs[:cut], ends[:1]), (refs[cut:], ends[1:])] if cut else [(refs, ends)]
            if any(len(seg) > MAX_STRIP for seg, _ in segments):
                continue
            total, found = SPLIT_COST * (len(segments) - 1), []
            for seg, sides in segments:
                run = self.measure(axis, seg)
                strip = self.end_strip(run, budget - total, sides) if budget > total else None
                if strip is None:
                    break
                total += strip.cost
                found.append((run, strip))
            else:
                best, budget = found, total
        done: Dict[str, Placement] = {}
        for run, strip in best:
            done.update(self.commit(run, strip, "row end"))
        return done

    def place_away(self, placements: List[Placement], skip: Sequence[str] = ()) -> List[Placement]:
        """Rows whose labels ended up scattered or without a spot: all of them
        together in a free area, if that is better. Rows with a part in `skip`
        are left alone."""
        by_ref = {pl.ref: pl for pl in placements}
        for k, (axis, refs) in enumerate(self.homeless, 1):
            progress.step(k, len(self.homeless))
            old = {r: by_ref[r] for r in refs}
            if any(r in skip or old[r].group for r in refs) or len(refs) > MAX_STRIP:
                continue
            gap = {r: pl.rect.gap_to(self.parts[r].courtyard) if pl.ok else math.inf for r, pl in old.items()}
            bad = sum(1 for r, pl in old.items() if gap[r] > 1.0 or "_" in pl.direction)
            if 2 * bad <= len(refs):
                continue                                 # most of them are fine where they are
            cost = sum(STRAY if gap[r] > 2.0 else SPLIT_COST + min(pl.cost, LEFT_OUT) for r, pl in old.items())
            for r in refs:
                self.ctx.uncommit(self.parts[r])
            self._forget()
            run = self.measure(axis, refs)
            strip = self.away_strip(run, cost)
            new = self.commit(run, strip, "row away") if strip is not None else {}
            if new:
                by_ref.update(new)
                log.info("row %s: together %s, %.1f mm away (cost %.1f, one by one %.1f)", " ".join(refs), strip.side,
                         strip.gap, strip.cost, cost)
            else:
                for r, pl in old.items():
                    self.ctx.commit(self.parts[r], pl)
        return [by_ref[pl.ref] for pl in placements]


def place_rows(ctx: PlacementContext, cfg: PlacerConfig,
               parts: List[Part]) -> Tuple[Dict[str, Placement], Optional[RowPlacer]]:
    """Strips next to their rows. Returns the placed labels, and the RowPlacer for
    `place_away` later on (None: nothing to do)."""
    strategy = get_strategy(cfg.strategy)(cfg)
    if getattr(strategy, "generator", None) is None or getattr(strategy, "keep_existing", False):
        return {}, None                                  # "leave fine references alone": no rearranging
    t0 = time.perf_counter()
    rows = find_rows(parts, cfg.square_ratio)
    if not rows:
        return {}, None
    placer = RowPlacer(ctx, cfg, parts)
    placer.rows = rows
    done: Dict[str, Placement] = {}
    left = []
    for k, (axis, row) in enumerate(rows, 1):
        progress.step(k, len(rows), part=0, parts=2)
        got, rest = placer.place_row(axis, row)
        done.update(got)
        left += [(axis, run) for run in rest]
    for k, (axis, run) in enumerate(sorted(left, key=lambda t: -len(t[1])), 1):
        progress.step(k, len(left), part=1, parts=2)
        done.update(placer.place_ends(axis, run))
    strips = {pl.group: pl.direction for pl in done.values() if pl.group}
    log.info("rows: %d found, %d references in %d strips in %.2fs", len(rows), len(done), len(strips),
             time.perf_counter() - t0)
    for refs, direction in strips.items():
        log.info("  %s: %s", direction, " ".join(refs))
    return done, placer
