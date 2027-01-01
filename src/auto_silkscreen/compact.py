"""Bring labels back that ended up far from their part.

The passes before this one place a label at a time, or move a whole group to a
free area. In a crowded corner (a converter with its resistors and capacitors)
that leaves some labels a centimetre away, although there is room for all of
them if the neighbours' labels make way. Here the labels of such a corner are
taken up together and put back in different orders (ruin and recreate); the
cheapest arrangement is kept, if it is clearly better than the one before.

Labels may also be stacked: a label that is nearer to a neighbour than to its
own part is accepted if the neighbour's label is right next to it and the two
are arranged like the parts. Such labels form a group (`Placement.group`).

Everything that doesn't depend on the other labels of the corner is worked out
once per candidate position, so that an attempt only compares rectangles.
"""

from __future__ import annotations

import copy
import logging
import math
import random
import time
from typing import Dict, List, Optional, Set, Tuple

from . import progress
from .config import PlacerConfig
from .geometry import Rect
from .i18n import tr
from .model import Part, Placement
from .strategies.base import CROWD_GAP, CROWD_SHARE, PlacementContext, get_strategy

log = logging.getLogger("auto_silkscreen")

FAR = 2.5                # mm from the part: such a label starts an attempt
REACH = 3.0              # labels of parts this close (mm) to one of those take part
MAX_MEMBERS = 32
MAX_CANDIDATES = 400     # per label ...
MAX_COST = 14.0          # ... and none that costs more than this
ROUNDS = 400             # attempts per corner ...
PATIENCE = 150           # ... or as many in a row without a gain
LIFT = (3, 7)            # labels taken up per attempt
STACK_COST = 1.5         # label nearer to a neighbour, but stacked with its label
STACK_GAP = 1.0          # mm between stacked labels
STACK_OVERLAP = 0.6      # ... which face each other over at least this share of their length
NO_SPOT = 60.0           # cost of a label without a position
MIN_GAIN = 2.0           # cost units; less isn't worth moving labels for


class _Spot:
    """A candidate position with what is known about it in advance."""
    __slots__ = ("rect", "angle", "direction", "gap", "base", "cost", "nearer", "pairs")

    def __init__(self, rect, angle, direction, gap, base, cost, nearer):
        self.rect, self.angle, self.direction, self.gap = rect, angle, direction, gap
        self.base = base         # cost of the position itself, for Placement.cost
        self.cost = cost         # the same plus that of everything that stays
        self.nearer = nearer     # [(member, distance)]: nearer parts whose label may move
        self.pairs = {}          # other spot -> cost of the two together


class _Corner:
    def __init__(self, ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
                 by_ref: Dict[str, Placement], refs: List[str]):
        self.ctx, self.cfg, self.parts, self.refs = ctx, cfg, parts, refs
        self.ref_gap = cfg.clearance_for("ref")
        self.members = set(refs)
        self.now: Dict[str, Optional[_Spot]] = {}
        max_gap = self._limits(by_ref)
        self.spots = {r: self._spots(parts[r], max_gap.get(r, math.inf)) for r in refs}
        self.depends: Dict[str, Set[str]] = {r: set() for r in refs}   # r -> members it can make ambiguous
        for r in refs:
            for s in self.spots[r]:
                for other, _ in s.nearer:
                    self.depends[other].add(r)
        self.pair_data = {}
        for a in refs:
            for b in refs:
                if a != b:
                    ca, cb = parts[a].courtyard, parts[b].courtyard
                    d = math.hypot(cb.cx - ca.cx, cb.cy - ca.cy)
                    w = cfg.w_relpos / (1.0 + d / 3.0) if d <= cfg.relpos_radius else 0.0
                    self.pair_data[a, b] = (cb.cx - ca.cx, cb.cy - ca.cy, w,
                                            ca.x_overlap(cb) > 0, ca.y_overlap(cb) > 0)

    def _limits(self, by_ref: Dict[str, Placement]) -> Dict[str, float]:
        """A label that stays may be nearer to a member than to its own part only
        because the member's label is right at the member: keep it there."""
        leg, out = self.ctx.legibility, {}
        for ref, pl in by_ref.items():
            part = self.parts.get(ref)
            if ref in self.members or part is None or not pl.ok:
                continue
            own = pl.rect.gap_to(part.courtyard)
            if pl.group_gap is not None:
                own = min(own, pl.group_gap)
            if own <= leg.tol:
                continue
            for body, other in leg.part_index.query(pl.rect.inflate(own)):
                if other.ref in self.members and other.side == part.side and other.ref not in pl.group:
                    g = pl.rect.gap_to(body)
                    if g + leg.tol < own:
                        out[other.ref] = min(out.get(other.ref, math.inf), g)
        return out

    def _spots(self, part: Part, max_gap: float) -> List[_Spot]:
        """Positions that are free once all members are taken up, cheapest first."""
        ctx, leg, cfg = self.ctx, self.ctx.legibility, self.cfg
        out, seen = [], {}
        for c in get_strategy(cfg.strategy)(cfg).generator.in_order(part, MAX_COST):
            key = (round(c.rect.cx * 5), round(c.rect.cy * 5), c.angle)
            if seen.get(key, 0) >= 3:                    # 0.2 mm squares; a few tries in each
                continue
            seen[key] = seen.get(key, 0) + 1
            gap = c.rect.gap_to(part.courtyard)
            if gap > max_gap or ctx.checker.check(c.rect, part.side) is not None:
                continue
            if leg._order(part, c.rect) is not None:
                continue
            nearer, ok = [], True
            if gap > leg.tol:
                for body, other in leg.part_index.query(c.rect.inflate(gap)):
                    if other.ref == part.ref or other.side != part.side:
                        continue
                    g = c.rect.gap_to(body)
                    if g + leg.tol >= gap:
                        continue
                    if other.ref in self.members:
                        nearer.append((other.ref, g))
                    elif not leg._has_own_label(other, g):
                        ok = False
                        break
            if not ok:
                continue
            seen[key] = 3
            cost = c.cost + ctx.near_penalty(part, c.rect)
            if gap > cfg.relpos_min_gap:
                cost += cfg.w_relpos * ctx.relative_position_penalty(part, c.rect)
            out.append(_Spot(c.rect, c.angle, c.direction, gap, c.cost, cost, nearer))
            if len(out) >= MAX_CANDIDATES:
                break
        out.sort(key=lambda s: s.cost)
        return out

    # -- cost of an arrangement ------------------------------------------------

    def pair(self, a: str, s: _Spot, b: str, t: _Spot) -> float:
        """Cost of two labels next to each other, inf if that isn't allowed."""
        cost = s.pairs.get(t)
        if cost is None:
            cost = s.pairs[t] = t.pairs[s] = self._pair(a, s, b, t)
        return cost

    def _pair(self, a: str, s: _Spot, b: str, t: _Spot) -> float:
        r, q = s.rect, t.rect
        if r.intersects(q, self.ref_gap):
            return math.inf
        dx, dy, w, stacked, beside = self.pair_data[a, b]
        lx, ly = q.cx - r.cx, q.cy - r.cy
        if (stacked and abs(dy) > 0.05 and dy * ly < 0 and r.x_overlap(q) > 0
                or beside and abs(dx) > 0.05 and dx * lx < 0 and r.y_overlap(q) > 0):
            return math.inf                              # same rule as LegibilityChecker._order
        cost = 0.0
        if w:
            least = self.cfg.relpos_min_offset
            swapped = ((abs(dx) > least and abs(lx) > least and dx * lx < 0)
                       + (abs(dy) > least and abs(ly) > least and dy * ly < 0))
            if swapped:
                far = (s.gap > self.cfg.relpos_min_gap) + (t.gap > self.cfg.relpos_min_gap)
                cost += w * swapped * far
        if r.intersects(q, CROWD_GAP):
            share = r.x_overlap(q) / min(r.w, q.w) if r.w >= r.h else r.y_overlap(q) / min(r.h, q.h)
            if share > 0.5:
                cost += 2 * self.cfg.w_near * CROWD_SHARE
        return cost

    def stacked(self, a: str, s: _Spot, b: str) -> bool:
        """The labels of a and b stand together like lines of text, arranged
        like the parts."""
        t = self.now.get(b)
        if t is None or s.angle != t.angle or not s.rect.intersects(t.rect, STACK_GAP):
            return False
        r, q = s.rect, t.rect
        lined_up = r.x_overlap(q) / min(r.w, q.w) if r.w >= r.h else r.y_overlap(q) / min(r.h, q.h)
        if lined_up < STACK_OVERLAP:
            return False
        dx, dy = self.pair_data[a, b][:2]
        lx, ly = t.rect.cx - s.rect.cx, t.rect.cy - s.rect.cy
        least = self.cfg.relpos_min_offset
        return not (abs(dx) > least and abs(lx) > least and dx * lx < 0
                    or abs(dy) > least and abs(ly) > least and dy * ly < 0)

    def mixed_up(self, a: str, s: _Spot, final: bool = False) -> float:
        cost = 0.0
        for other, g in s.nearer:
            t = self.now.get(other)
            if t is None and not final:
                cost += STACK_COST                       # not decided yet
            elif t is None or t.gap > g:
                if not self.stacked(a, s, other):
                    return math.inf
                cost += STACK_COST
        return cost

    def total(self) -> float:
        cost = 0.0
        for i, a in enumerate(self.refs):
            s = self.now[a]
            if s is None:
                cost += NO_SPOT
                continue
            cost += s.cost + self.mixed_up(a, s, final=True)
            for b in self.refs[i + 1:]:
                t = self.now[b]
                if t is not None:
                    cost += self.pair(a, s, b, t)
            if cost == math.inf:
                return cost
        return cost

    def insert(self, a: str, rng: random.Random) -> None:
        """Put a label at its cheapest position among those placed already."""
        placed = [(b, t) for b, t in self.now.items() if t is not None]
        watch = [(b, self.now[b]) for b in sorted(self.depends[a]) if self.now.get(b) is not None]
        best, best_cost = None, NO_SPOT
        noise = rng.choice((0.0, 0.0, 1.0, 3.0))         # now and then not quite the cheapest
        for s in self.spots[a]:
            if s.cost >= best_cost:
                break
            cost = s.cost + (noise * rng.random() if noise else 0.0)
            for b, t in placed:
                cost += self.pair(a, s, b, t)
                if cost >= best_cost:
                    break
            if cost >= best_cost:
                continue
            cost += self.mixed_up(a, s)
            if cost >= best_cost:
                continue
            self.now[a] = s
            cost += sum(self.mixed_up(b, t) for b, t in watch)
            self.now[a] = None
            if cost < best_cost:
                best, best_cost = s, cost
        self.now[a] = best

    # -- search ----------------------------------------------------------------

    def search(self) -> float:
        """Leaves the best arrangement in `self.now` and returns its cost."""
        rng = random.Random(1)                           # the same board always gives the same result
        best, best_cost = None, math.inf
        current, current_cost = None, math.inf
        idle = 0
        for k in range(ROUNDS):
            if current is None or k < 12:                # a few complete arrangements to start with
                lifted = list(self.refs)
                self.now = {r: None for r in self.refs}
            else:
                self.now = dict(current)
                bad = [r for r in self.refs if current[r] is None or current[r].cost > 1.5]
                seed = self.parts[rng.choice(bad if bad and rng.random() < 0.7 else self.refs)].courtyard
                near = sorted(self.refs, key=lambda r: (self.parts[r].courtyard.gap_to(seed), r))
                n = min(rng.randint(*LIFT), len(near))
                lifted = rng.sample(near[:n + 3], min(n, len(near)))
                for r in lifted:
                    self.now[r] = None
            rng.shuffle(lifted)
            if rng.random() < 0.5:                       # fewest positions first
                lifted.sort(key=lambda r: len(self.spots[r]))
            for r in lifted:
                self.insert(r, rng)
            cost = self.total()
            if cost < current_cost + (0.5 if k < ROUNDS / 2 else 0.0) and cost < math.inf:
                current, current_cost = dict(self.now), cost
            idle += 1
            if cost < best_cost - 1e-9:
                best, best_cost, idle = dict(self.now), cost, 0
            elif idle >= PATIENCE:
                break
        self.now = best or {}
        return best_cost

    def groups(self) -> Dict[str, Tuple[str, ...]]:
        """Labels that are only unambiguous together."""
        link = {r: {r} for r in self.refs}
        for a in self.refs:
            s = self.now.get(a)
            if s is None:
                continue
            for other, g in s.nearer:
                t = self.now.get(other)
                if t is None or t.gap > g:
                    merged = link[a] | link[other]
                    for r in merged:
                        link[r] = merged
        return {r: tuple(x for x in self.refs if x in link[r]) for r in self.refs if len(link[r]) > 1}


def _seeds(parts: Dict[str, Part], by_ref: Dict[str, Placement]) -> List[List[str]]:
    """Labels that are missing or far from their part, by corner of the board."""
    seeds = [r for r, pl in by_ref.items() if r in parts and _movable(pl)
             and (not pl.ok or pl.rect.gap_to(parts[r].courtyard) > FAR)]
    out, taken = [], set()
    for first in seeds:
        if first in taken:
            continue
        cluster = [first]
        taken.add(first)
        for a in cluster:
            for b in seeds:
                if (b not in taken and parts[a].side == parts[b].side
                        and parts[a].courtyard.gap_to(parts[b].courtyard) <= REACH):
                    cluster.append(b)
                    taken.add(b)
        out.append(cluster)
    return out


def _movable(pl: Placement) -> bool:
    """Strips and aligned labels stay where they are."""
    return pl.group_gap is None and not pl.direction.startswith(("aligned", "row", "relaxed", "existing"))


def _with_neighbours(parts: Dict[str, Part], by_ref: Dict[str, Placement], cluster: List[str]) -> List[str]:
    """`cluster` and the labels that can make room for it. A group is taken up as a
    whole or not at all."""
    near = []
    for r, pl in by_ref.items():
        if r in parts and r not in cluster and _movable(pl) and parts[r].side == parts[cluster[0]].side:
            d = min(parts[r].courtyard.gap_to(parts[c].courtyard) for c in cluster)
            if d <= REACH:
                near.append((d, r))
    refs = (cluster + [r for _, r in sorted(near)])[:MAX_MEMBERS]
    return [r for r in refs if all(m in refs for m in by_ref[r].group)]


def _worth_splitting(parts: Dict[str, Part], old: Dict[str, Placement],
                     now: Dict[str, Optional[_Spot]]) -> bool:
    """A block that is arranged like its parts reads well even at a distance.
    Give it up only if its labels aren't far from their parts any more, on average."""
    for members in {pl.group for pl in old.values() if len(pl.group) > 1}:
        gaps = [now[r].gap for r in members if now[r] is not None]
        was = [old[r].rect.gap_to(parts[r].courtyard) for r in members]
        if len(gaps) < len(members) or sum(gaps) > len(gaps) * FAR and sum(was) > len(was) * FAR:
            return False
    return True


def _cost_now(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
              placements: Dict[str, Placement]) -> float:
    """Cost of the labels as they are, by the measure of `_Corner.total`."""
    cost = 0.0
    for r, pl in placements.items():
        if not pl.ok:
            cost += NO_SPOT
            continue
        gap = pl.rect.gap_to(parts[r].courtyard)
        cost += (cfg.w_gap * gap if pl.group else pl.cost) + ctx.near_penalty(parts[r], pl.rect)
        if gap > cfg.relpos_min_gap:
            cost += cfg.w_relpos * ctx.relative_position_penalty(parts[r], pl.rect)
    return cost


def _fits(ctx: PlacementContext, part: Part, pl: Placement) -> bool:
    """Independent of the search: the usual checks, with all other labels in place."""
    ctx.uncommit(part)
    why = ctx.check(part, pl.rect)
    ctx.commit(part, pl)
    return why is None


def compact(ctx: PlacementContext, cfg: PlacerConfig, far: PlacerConfig, parts: Dict[str, Part],
            placements: List[Placement], legible) -> List[Placement]:
    """`far`: settings that limit how far a label may go. `legible(by_ref, ref)`: are the labels
    around this one still unambiguous?"""
    if ctx.legibility is None or not ctx.legibility.enabled \
            or not hasattr(get_strategy(cfg.strategy)(cfg), "generator"):
        return placements
    far = copy.copy(far)
    far.max_gap = min(far.max_gap, 4.5)
    far.slide_step, far.gap_step = max(far.slide_step, 0.2), max(far.gap_step, 0.3)
    by_ref = {pl.ref: pl for pl in placements}
    corners = _seeds(parts, by_ref)
    t0 = time.perf_counter()
    for k, cluster in enumerate(corners, 1):
        progress.step(k, len(corners), tr("Rearranging crowded areas"))
        refs = _with_neighbours(parts, by_ref, cluster)
        if len(refs) < 2 or not any(r in refs for r in cluster):
            continue
        old = {r: by_ref[r] for r in refs}
        before = _cost_now(ctx, cfg, parts, old)
        for r in refs:
            ctx.uncommit(parts[r])
            ctx.legibility.leave(r)
        corner = _Corner(ctx, far, parts, by_ref, refs)
        after = corner.search()
        new: Dict[str, Placement] = {}
        if (after < before - MIN_GAIN and all(corner.now[r] is not None or not old[r].ok for r in refs)
                and _worth_splitting(parts, old, corner.now)):
            groups = corner.groups()
            for r in refs:
                s, p = corner.now[r], parts[r]
                if s is None:
                    new[r] = old[r]
                    continue
                new[r] = Placement(r, p.uid, True, s.rect, s.angle,
                                   p.anchor_for_center(s.rect.cx, s.rect.cy, s.angle),
                                   "compact " + s.direction, s.base, group=groups.get(r, ()))
                ctx.commit(p, new[r])
            for members in set(groups.values()):
                ctx.legibility.join(members)
            merged = {**by_ref, **new}
            if all(_fits(ctx, parts[r], pl) and legible(merged, r) for r, pl in new.items() if pl.ok):
                by_ref = merged
                log.info("crowded area %s: cost %.1f -> %.1f", ", ".join(refs), before, after)
                continue
            log.info("crowded area %s: the new arrangement would be ambiguous", ", ".join(refs))
        else:
            log.info("crowded area %s: left as it is (possible %.1f, now %.1f)", ", ".join(refs), after, before)
        for r in refs:
            ctx.uncommit(parts[r])
            ctx.legibility.leave(r)
        for r in refs:
            ctx.commit(parts[r], old[r])
            if old[r].group:
                ctx.legibility.join(old[r].group)
    if corners:
        log.info("crowded areas: %d in %.2fs", len(corners), time.perf_counter() - t0)
    return [by_ref[pl.ref] for pl in placements]

