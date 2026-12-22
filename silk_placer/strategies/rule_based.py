"""Greedy rule-based strategy (v0.1).

For each part, in the order chosen by the engine:
  1. generate candidate text boxes around the courtyard:
       direction (top → left → right → bottom by default)
       × text angle (horizontal, optionally vertical)
       × gap rings (gap, gap+step, … max_gap)
       × slide along the edge (0, ±step, ±2·step, …)
  2. score each candidate with a weighted cost
  3. take the cheapest candidate that passes the collision check
  4. commit it so later parts treat it as an obstacle

Nothing is ever moved twice, so the result depends on part order. A future
strategy can reuse `RingCandidateGenerator` and `CollisionChecker` and add
rip-up / nudging on top (see `ctx.uncommit`).
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Dict, Iterator, List, Tuple

from .. import progress
from ..config import PlacerConfig
from ..geometry import Rect, norm_angle
from ..model import Part, Placement
from .base import Candidate, PlacementContext, PlacementStrategy, register, summarize_reasons

log = logging.getLogger("silk_placer")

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


def is_squarish(part: Part, ratio: float) -> bool:
    """Round or square parts (test points, some ICs, buttons): their rotation
    says nothing about how the label should read, so both text directions
    are fair. ratio <= 1 disables this."""
    c = part.courtyard
    if ratio <= 1.0 or c.w <= 0 or c.h <= 0:
        return False
    return max(c.w, c.h) / min(c.w, c.h) < ratio


def part_is_vertical(part: Part) -> bool:
    """Footprint rotated by about 90° or 270° (nearest quarter turn)."""
    q = round(norm_angle(part.orientation) / 90.0) % 4
    return q in (1, 3)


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
            main, other = (vert, 0.0) if part_is_vertical(part) else (0.0, vert)
            if cfg.follow_fallback or is_squarish(part, cfg.square_ratio):
                return [main, other]
            return [main]
        return [0.0, vert]

    def angle_penalty(self) -> float:
        """Extra cost of every angle after the first one.

        follow: the other direction is only a last resort (when enabled), tried
        after every candidate in the part's own direction.  auto: horizontal is
        preferred by `w_vertical`."""
        return LAST_RESORT if self.cfg.orientation == "follow" else self.cfg.w_vertical

    def directions_for(self, part: Part) -> List[str]:
        """Direction priority. With orientation "follow", a vertically placed
        part uses the priority list turned by 90° (top→left, left→top,
        right→bottom, bottom→right), so its label goes along its long side."""
        cfg = self.cfg
        if cfg.orientation == "follow" and cfg.rotate_directions and part_is_vertical(part):
            return [TRANSPOSE[d] for d in cfg.directions]
        return list(cfg.directions)

    def generate(self, part: Part) -> Iterator[Candidate]:
        cfg = self.cfg
        C = part.courtyard
        # fine steps close to the part (narrow slots between the part's own
        # silkscreen and a neighbour), coarse steps further out
        gaps = sorted(set(_steps(cfg.gap, min(cfg.gap + cfg.fine_range, cfg.max_gap), cfg.fine_step)
                          + _steps(cfg.gap, cfg.max_gap, cfg.gap_step)))
        angles = self.angles_for(part)
        penalty = self.angle_penalty()
        for rank, dname in enumerate(self.directions_for(part)):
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
                    for s in slides:
                        cx = C.cx + nx * (C.w / 2 + g + tw / 2) + (s if nx == 0 else 0.0)
                        cy = C.cy + ny * (C.h / 2 + g + th / 2) + (s if ny == 0 and nx != 0 else 0.0)
                        cost = (cfg.w_direction * rank
                                + cfg.w_gap * (g - cfg.gap)
                                + cfg.w_slide * abs(s)
                                + (penalty if vertical else 0.0))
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

    def place_one(self, ctx: PlacementContext, part: Part) -> Placement:
        if self.keep_existing and part.text_rect is not None:
            if ctx.check(part, part.text_rect) is None:
                anchor = part.anchor_for_center(part.text_rect.cx, part.text_rect.cy, part.text_angle)
                return Placement(part.ref, part.uid, True, part.text_rect, part.text_angle,
                                 anchor, "existing", 0.0)

        reasons: Counter = Counter()
        best = None                      # (total cost, candidate)
        first_cost = None
        n_found = 0
        for c in sorted(self.generator.generate(part), key=lambda c: c.cost):
            if best is not None and (c.cost > first_cost + self.cfg.relpos_window
                                     or n_found >= self.cfg.relpos_candidates):
                break
            why = ctx.check(part, c.rect)
            if why is not None:
                reasons[why] += 1
                continue
            if first_cost is None:
                first_cost = c.cost
                if c.rect.gap_to(part.courtyard) <= self.cfg.relpos_min_gap or self.cfg.w_relpos <= 0:
                    best = (c.cost, c)                   # right next to its part: nothing to compare
                    break
            n_found += 1
            total = c.cost + self.cfg.w_relpos * ctx.relative_position_penalty(part, c.rect)
            if best is None or total < best[0]:
                best = (total, c)
        if best is not None:
            c = best[1]
            anchor = part.anchor_for_center(c.rect.cx, c.rect.cy, c.angle)
            return Placement(part.ref, part.uid, True, c.rect, c.angle, anchor, c.direction, c.cost)
        ctx.checker.stats.update(reasons)
        return Placement(part.ref, part.uid, False, note="blocked by " + summarize_reasons(reasons.elements()))
