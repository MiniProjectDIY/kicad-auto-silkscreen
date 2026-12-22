"""Greedy rule-based strategy (v0.1).

For each part, in the order chosen by the engine:
  1. generate candidate text boxes around the courtyard:
       direction (top → left → right → bottom by default)
       × text angle (horizontal, optionally vertical)
       × gap rings (gap, gap+step, … max_gap)
       × slide along the edge (0, ±step, ±2·step, …)
  2. score each candidate with a weighted cost
  3. of those that pass the checks, take the cheapest, counting what is around
     it as well (`near_penalty`, `relative_position_penalty`)
  4. commit it so later parts treat it as an obstacle

Nothing is ever moved twice, so the result depends on part order. A future
strategy can reuse `RingCandidateGenerator` and `CollisionChecker` and add
rip-up / nudging on top (see `ctx.uncommit`).
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from dataclasses import replace
from typing import Dict, Iterator, List, Optional, Tuple

from .. import progress
from ..config import PlacerConfig
from ..geometry import Rect, norm_angle
from ..model import Part, Placement
from .base import Candidate, PlacementContext, PlacementStrategy, register, summarize_reasons

log = logging.getLogger("auto_silkscreen")

# unit normal of each direction in KiCad's Y-down frame
DIRECTIONS: Dict[str, Tuple[int, int]] = {
    "top": (0, -1), "bottom": (0, 1), "left": (-1, 0), "right": (1, 0),
    "top_left": (-1, -1), "top_right": (1, -1),
    "bottom_left": (-1, 1), "bottom_right": (1, 1),
}


# swap the horizontal and vertical meaning of each direction
TRANSPOSE: Dict[str, str] = {
    "top": "left", "left": "top", "bottom": "right", "right": "bottom",
    "top_left": "top_left", "bottom_right": "bottom_right",
    "top_right": "bottom_left", "bottom_left": "top_right",
}


LAST_RESORT = 1000.0
TIGHT_COST = 0.3           # label reaches into its own part's courtyard
TIGHT_STEP = 0.05          # mm
OPPOSITE_COST = 0.5        # the other one of two equally good sides, see direction_costs
COST_BANDS = (1.5, 4.0, 8.0)
SQUEEZE_MAX_COST = 8.0     # squeeze_in looks at spots up to this cost


def is_squarish(part: Part, ratio: float) -> bool:
    """Round or square parts (test points, SOT-23-6, many ICs, buttons): their
    rotation says nothing about how the label should read, so horizontal text
    is preferred and vertical text allowed. ratio <= 1 disables this."""
    c = part.courtyard
    if ratio <= 1.0 or c.w <= 0 or c.h <= 0:
        return False
    return max(c.w, c.h) / min(c.w, c.h) < ratio


def part_is_vertical(part: Part) -> bool:
    """Footprint rotated by about 90° or 270° (nearest quarter turn)."""
    q = round(norm_angle(part.orientation) / 90.0) % 4
    return q in (1, 3)


def body_shape(part: Part, ratio: float) -> str:
    """"square", "tall" or "wide". It is the shape of the courtyard that counts,
    not the rotation: many footprints are drawn upright to begin with."""
    if is_squarish(part, ratio):
        return "square"
    c = part.courtyard
    if abs(c.h - c.w) < 1e-6:
        return "tall" if part_is_vertical(part) else "wide"
    return "tall" if c.h > c.w else "wide"


def gap_cost(cfg: PlacerConfig, gap: float) -> float:
    """Cost of a label `gap` mm from the courtyard (less than cfg.gap: closer
    than intended, down to reaching into the courtyard)."""
    if gap >= cfg.gap:
        return cfg.w_gap * (gap - cfg.gap)
    return TIGHT_COST + cfg.w_gap * (cfg.gap - gap)


def _steps(start: float, stop: float, step: float) -> List[float]:
    out, v = [], start
    while v <= stop + 1e-9:
        out.append(round(v, 6))
        v += step
    return out or [start]


def _slides(limit: float, step: float) -> List[float]:
    out = [0.0]
    k = 1
    while k * step <= limit + 1e-9:
        out += [k * step, -k * step]
        k += 1
    return out


class RingCandidateGenerator:
    """Candidates on concentric rings around the courtyard bbox."""

    def __init__(self, cfg: PlacerConfig):
        self.cfg = cfg
        unknown = [d for d in cfg.directions if d not in DIRECTIONS]
        if unknown:
            raise ValueError(f"Unknown directions {unknown}; choose from {sorted(DIRECTIONS)}")

    def angles_for(self, part: Part) -> List[float]:
        """Text angles to try, preferred first (see `angle_penalty`)."""
        cfg = self.cfg
        vert = norm_angle(cfg.vertical_angle)
        if cfg.orientation == "horizontal":
            return [0.0]
        if cfg.orientation == "keep":
            return [norm_angle(part.text_angle)]
        if cfg.orientation == "follow":
            shape = body_shape(part, cfg.square_ratio)
            main, other = (vert, 0.0) if shape == "tall" else (0.0, vert)
            if cfg.follow_fallback or shape == "square":
                return [main, other]
            return [main]
        return [0.0, vert]

    def angle_penalty(self, part: Part) -> float:
        """Extra cost of every angle after the first one.

        follow: the other direction is only a last resort (when enabled), tried
        after every candidate in the part's own direction; square parts may turn
        their label for `w_square_vertical`.  auto: horizontal is preferred by
        `w_vertical`."""
        if self.cfg.orientation != "follow":
            return self.cfg.w_vertical
        square = body_shape(part, self.cfg.square_ratio) == "square"
        return self.cfg.w_square_vertical if square else LAST_RESORT

    def directions_for(self, part: Part) -> List[str]:
        """Direction priority. With orientation "follow", an upright (tall)
        part uses the priority list turned by 90° (top→left, left→top,
        right→bottom, bottom→right), so its label goes along its long side."""
        cfg = self.cfg
        if cfg.orientation == "follow" and cfg.rotate_directions and body_shape(part, cfg.square_ratio) == "tall":
            return [TRANSPOSE[d] for d in cfg.directions]
        return list(cfg.directions)

    def direction_costs(self, part: Part) -> Dict[str, float]:
        """Cost of each direction, in ranks of the priority list. With "follow",
        two sides are nearly as good as each other: left and right of a tall part
        (vertical text along its long side), above and below a square one."""
        cost = {d: float(rank) for rank, d in enumerate(self.directions_for(part))}
        shape = body_shape(part, self.cfg.square_ratio)
        pair = ()
        if self.cfg.orientation == "follow":
            if shape == "square":
                pair = ("top", "bottom")
            elif shape == "tall" and self.cfg.rotate_directions:
                pair = ("left", "right")
        if pair and all(d in cost for d in pair):
            better = min(cost[d] for d in pair)
            for d in pair:
                cost[d] = min(cost[d], better + OPPOSITE_COST)
        return cost

    def in_order(self, part: Part, limit: float = float("inf")) -> Iterator[Candidate]:
        """Candidates from cheap to expensive, up to cost `limit`. Generated in
        bands: a search usually ends early, and most candidates are far away."""
        above = -1.0
        for upto in COST_BANDS + (float("inf"),):
            upto = min(upto, limit)
            yield from sorted(self.generate(part, above, upto), key=lambda c: c.cost)
            if upto >= limit:
                return
            above = upto

    def generate(self, part: Part, above: float = -1.0, upto: float = float("inf")) -> Iterator[Candidate]:
        """Candidates with above < cost <= upto, in no particular order."""
        cfg = self.cfg
        C = part.courtyard
        # fine steps close to the part (narrow slots between the part's own
        # silkscreen and a neighbour), coarse steps further out
        gaps = sorted(set(_steps(cfg.gap, min(cfg.gap + cfg.fine_range, cfg.max_gap), cfg.fine_step)
                          + _steps(cfg.gap, cfg.max_gap, cfg.gap_step)
                          # ... and a little into the part's own courtyard, for tight places
                          + [round(cfg.gap - TIGHT_STEP * k, 6)
                             for k in range(1, int(cfg.own_overlap / TIGHT_STEP + 1e-6) + 1)]))
        angles = self.angles_for(part)
        penalty = self.angle_penalty(part)
        for dname, rank in self.direction_costs(part).items():
            nx, ny = DIRECTIONS[dname]
            for angle in angles:
                tw, th = part.text_size_at(angle)
                vertical = angle != angles[0]      # i.e. not the preferred angle
                if nx == 0:      # top / bottom: slide horizontally
                    slides = _slides(min(C.w / 2 + cfg.slide_extra, cfg.max_slide), cfg.slide_step)
                elif ny == 0:    # left / right: slide vertically
                    slides = _slides(min(C.h / 2 + cfg.slide_extra, cfg.max_slide), cfg.slide_step)
                else:            # corners: no sliding
                    slides = [0.0]
                for g in gaps:
                    fixed = cfg.w_direction * rank + gap_cost(cfg, g) + (penalty if vertical else 0.0)
                    if fixed > upto:
                        continue
                    for s in slides:
                        cost = fixed + cfg.w_slide * abs(s)
                        if not above < cost <= upto:
                            continue
                        cx = C.cx + nx * (C.w / 2 + g + tw / 2) + (s if nx == 0 else 0.0)
                        cy = C.cy + ny * (C.h / 2 + g + th / 2) + (s if ny == 0 and nx != 0 else 0.0)
                        yield Candidate(Rect.from_center(cx, cy, tw, th), angle, dname, g, s, cost)


@register("rule")
class RuleBasedStrategy(PlacementStrategy):
    """Cheapest valid candidate wins; no backtracking.

    strategy_options:
      keep_existing_if_valid (bool, default False) – leave a reference where it
          is if its current spot already passes every check.
    """

    def __init__(self, cfg: PlacerConfig):
        super().__init__(cfg)
        self.generator = RingCandidateGenerator(cfg)
        self.keep_existing = bool(self.options.get("keep_existing_if_valid", False))

    def place(self, ctx: PlacementContext, parts: List[Part]) -> List[Placement]:
        results: List[Placement] = []
        t_start = time.perf_counter()
        for i, part in enumerate(parts, 1):
            t0 = time.perf_counter()
            pl = self.place_one(ctx, part)
            ctx.commit(part, pl)
            results.append(pl)
            dt = time.perf_counter() - t0
            if dt > 1.0:
                log.warning("slow part %s: %.1fs (courtyard %.1f x %.1f mm)",
                            part.ref, dt, part.courtyard.w, part.courtyard.h)
            progress.tick(i, len(parts))
            if i % 50 == 0 or i == len(parts):
                log.info("  %d/%d parts (%.1fs)", i, len(parts), time.perf_counter() - t_start)
        return results

    def squeeze_in(self, ctx: PlacementContext, part: Part, below: float) -> Optional[Placement]:
        """The best spot next to the part that the candidates miss by a hair, or
        None if there is none for less than `below`: a gap can be only a few
        hundredths of a millimetre wider than the text."""
        best, cfg, below = None, self.cfg, min(below, SQUEEZE_MAX_COST)
        for c in self.generator.in_order(part, below):
            if c.cost >= below:
                break
            if c.rect.gap_to(part.courtyard) > cfg.fine_range:
                continue
            for axis in "xy":
                shift = ctx.checker.free_shift(c.rect, part.side, axis, cfg.slide_step / 2)
                if not shift:                            # no room, or free without a shift (place_one's job)
                    continue
                rect = c.rect.translate(shift, 0.0) if axis == "x" else c.rect.translate(0.0, shift)
                if ctx.check(part, rect) is not None:
                    continue
                total = c.cost + ctx.near_penalty(part, rect)
                if total < below:
                    best, below = replace(c, rect=rect), total
        return None if best is None else self._placement(part, best)

    def total_cost(self, ctx: PlacementContext, part: Part, rect: Rect, cost: float) -> float:
        """Cost of a candidate plus that of what is around it."""
        cost += ctx.near_penalty(part, rect)
        if self.cfg.w_relpos > 0 and rect.gap_to(part.courtyard) > self.cfg.relpos_min_gap:
            cost += self.cfg.w_relpos * ctx.relative_position_penalty(part, rect)
        return cost

    @staticmethod
    def _placement(part: Part, c: Candidate) -> Placement:
        return Placement(part.ref, part.uid, True, c.rect, c.angle,
                         part.anchor_for_center(c.rect.cx, c.rect.cy, c.angle), c.direction, c.cost)

    def place_one(self, ctx: PlacementContext, part: Part, limit: float = float("inf")) -> Placement:
        """`limit`: don't look at candidates that cost more."""
        if self.keep_existing and part.text_rect is not None:
            if ctx.check(part, part.text_rect) is None:
                anchor = part.anchor_for_center(part.text_rect.cx, part.text_rect.cy, part.text_angle)
                return Placement(part.ref, part.uid, True, part.text_rect, part.text_angle,
                                 anchor, "existing", 0.0)

        reasons: Counter = Counter()
        best = None                      # (total cost, candidate)
        first_cost = None
        n_found = 0
        for c in self.generator.in_order(part, limit):
            if best is not None and (c.cost >= best[0] or c.cost > first_cost + self.cfg.relpos_window
                                     or n_found >= self.cfg.relpos_candidates):
                break                                    # penalties only add to the cost
            why = ctx.check(part, c.rect)
            if why is not None:
                reasons[why] += 1
                continue
            if first_cost is None:
                first_cost = c.cost
            n_found += 1
            total = self.total_cost(ctx, part, c.rect, c.cost)
            if best is None or total < best[0]:
                best = (total, c)
        if best is not None:
            return self._placement(part, best[1])
        ctx.checker.stats.update(reasons)
        return Placement(part.ref, part.uid, False, note="blocked by " + summarize_reasons(reasons.elements()))
