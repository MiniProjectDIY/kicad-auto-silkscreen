"""Glue between the board model, the config and a strategy.

`run()` is the single entry point used by the CLI, the KiCad plugin and tests:

    result = run(board_model, cfg, only_uids=None)
    result.placements      # one Placement per processed part
    result.report()        # human-readable summary
"""

from __future__ import annotations

import copy
import itertools
import logging
import math
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Callable, Dict, FrozenSet, List, Optional, Set, Tuple

from .compact import compact
from .config import PlacerConfig
from .geometry import Rect
from .i18n import N_, tr
from .model import BoardModel, Obstacle, ObstacleKind, Part, Placement, Side
from . import progress
from .rows import BREAK_COST, MAX_STRIP, SPLIT_COST, alike, place_rows
from .spatial import GridIndex
from .strategies import CollisionChecker, LegibilityChecker, PlacementContext, get_strategy

log = logging.getLogger("auto_silkscreen")

MAX_ITEM_MM = 1000.0     # anything bigger than 1 m is treated as bogus data
FAR_MARGIN_MM = 50.0     # obstacles this far outside the board are irrelevant


def _finite(r: Rect) -> bool:
    return all(math.isfinite(v) for v in (r.x0, r.y0, r.x1, r.y1))


def sanitize(board: BoardModel, cfg: PlacerConfig) -> None:
    """Drop obstacles that can't matter or look broken, and parts whose
    geometry is unusable. Modifies `board` in place and logs what it did."""
    area = board.outline.area if board.outline else 0.0
    far = board.outline.inflate(FAR_MARGIN_MM) if board.outline else None
    kept: List[Obstacle] = []
    dropped: Counter = Counter()
    for ob in board.obstacles:
        r = ob.rect
        if not _finite(r) or r.w < 0 or r.h < 0:
            dropped["non-finite"] += 1
            log.warning("dropped %s obstacle of %s: invalid rect %s", ob.kind.value, ob.owner, r)
        elif r.w > MAX_ITEM_MM or r.h > MAX_ITEM_MM:
            dropped["oversize"] += 1
            log.warning("dropped %s obstacle of %s: %.0f x %.0f mm looks bogus",
                        ob.kind.value, ob.owner, r.w, r.h)
        elif far is not None and not far.intersects(r):
            dropped["far outside board"] += 1
        elif (ob.kind == ObstacleKind.COURTYARD and area > 0
              and r.area > cfg.max_courtyard_ratio * area):
            dropped["huge courtyard"] += 1
            log.warning("courtyard of %s covers %.0f%% of the board; not used as an obstacle",
                        ob.owner, 100 * r.area / area)
        else:
            kept.append(ob)
    board.obstacles = kept

    good: List[Part] = []
    for p in board.parts:
        c = p.courtyard
        if c is None or not _finite(c) or c.w > MAX_ITEM_MM or c.h > MAX_ITEM_MM:
            log.warning("skipping %s: unusable courtyard %s", p.ref, c)
            continue
        if not (math.isfinite(p.text_w) and math.isfinite(p.text_h)) or p.text_w <= 0 or p.text_h <= 0:
            log.warning("skipping %s: bad text size %.3f x %.3f", p.ref, p.text_w, p.text_h)
            continue
        if p.text_rect is not None and not _finite(p.text_rect):
            p.text_rect = None
        good.append(p)
    board.parts = good
    if dropped:
        log.info("sanitize: dropped %s", ", ".join(f"{k}={v}" for k, v in dropped.items()))

# ---------------------------------------------------------------------------
# Part ordering: who gets first pick of the good spots
# ---------------------------------------------------------------------------

OrderFn = Callable[[List[Part]], List[Part]]

ORDERINGS: Dict[str, OrderFn] = {
    # big parts first: ICs and connectors grab the obvious spots,
    # small passives fill in around them
    # (areas rounded so float noise doesn't decide the order of identical parts)
    "area_desc": lambda ps: sorted(ps, key=lambda p: (-round(p.courtyard.area, 3), _natural_key(p.ref))),
    "area_asc": lambda ps: sorted(ps, key=lambda p: (round(p.courtyard.area, 3), _natural_key(p.ref))),
    # reading order, top-left to bottom-right
    "position": lambda ps: sorted(ps, key=lambda p: (round(p.courtyard.cy, 1), p.courtyard.cx)),
    "ref": lambda ps: sorted(ps, key=lambda p: _natural_key(p.ref)),
    # placeholder: the real ordering needs the obstacle index, see order_most_constrained
    "constrained": lambda ps: ps,
}


def _natural_key(s: str):
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


# ---------------------------------------------------------------------------

@dataclass
class RunResult:
    placements: List[Placement]
    skipped: List[str]
    checker_stats: Counter
    seconds: float
    strategy: str
    violations: List[str] = field(default_factory=list)
    duplicates: Dict[str, int] = field(default_factory=dict)    # skipped designators -> parts that have it

    @property
    def placed(self) -> List[Placement]:
        return [p for p in self.placements if p.ok]

    @property
    def failed(self) -> List[Placement]:
        return [p for p in self.placements if not p.ok]

    def report(self) -> str:
        dirs = Counter(p.direction for p in self.placed)
        lines = [
            f"strategy={self.strategy}  processed={len(self.placements)}  "
            f"placed={len(self.placed)}  failed={len(self.failed)}  "
            f"skipped={len(self.skipped)}  time={self.seconds:.2f}s",
            "by direction: " + (", ".join(f"{k}={v}" for k, v in dirs.most_common()) or "-"),
        ]
        if self.duplicates:
            lines.append("skipped, designator used more than once: "
                         + ", ".join(f"{ref} ({n} parts)" for ref, n in self.duplicates.items()))
        if self.failed:
            lines.append("unplaced:")
            lines += [f"  {p.ref:<8} {p.note}" for p in self.failed]
        if self.violations:
            lines.append("VALIDATION PROBLEMS:")
            lines += [f"  {v}" for v in self.violations]
        return "\n".join(lines)


def select_parts(board: BoardModel, cfg: PlacerConfig,
                 only_uids: Optional[Set[str]] = None):
    """Split parts into (to_place, fixed). Fixed refs stay where they are.

    Everything after this tells parts apart by their designator, so parts that
    share one are not placed. `duplicates` has those that would have been."""
    sides = {Side(s) for s in cfg.sides}
    to_place, fixed, skipped = [], [], []
    shared, duplicates = board.duplicate_refs(), {}
    for p in board.parts:
        reason = None
        if only_uids is not None and p.uid not in only_uids:
            reason = "not selected"
        elif p.side not in sides:
            reason = "side not enabled"
        elif cfg.skip_hidden and not p.visible:
            reason = "hidden"
        elif cfg.skip_locked and p.locked:
            reason = "locked"
        elif p.ref in shared:
            reason = "designator used more than once"
            duplicates[p.ref] = shared[p.ref]
        if reason:
            fixed.append(p)
            if only_uids is None or p.uid in only_uids:
                skipped.append(f"{p.ref} ({reason})")
        else:
            to_place.append(p)
    return to_place, fixed, skipped, {ref: duplicates[ref] for ref in sorted(duplicates, key=_natural_key)}


def build_index(board: BoardModel, fixed: List[Part], cell: float = 2.0) -> GridIndex:
    index = GridIndex(cell)
    for ob in board.obstacles:
        index.insert(ob.rect, ob)
    for p in fixed:  # references we are not moving are obstacles for the rest
        if p.visible and p.text_rect is not None:
            index.insert(p.text_rect, Obstacle(p.text_rect, ObstacleKind.REF, p.side, p.ref))
    return index


CORNERS = ["top_left", "top_right", "bottom_left", "bottom_right"]


REPAIR_RADIUS = 2.0     # mm around the failed part's courtyard


def local_repair(ctx: PlacementContext, strategy, parts: Dict[str, Part],
                 placements: List[Placement]) -> List[Placement]:
    """For each part that found no spot: lift the labels of nearby parts that
    were placed in this run, let the failed part choose first, then place the
    neighbours again. Kept only if the failed part and every neighbour end up
    placed; otherwise everything goes back as it was. This is how a neighbour
    gets nudged (e.g. TP3's label moving down) to make room. Labels in strips
    and groups stay where they are, here and in the passes below."""
    by_ref = {pl.ref: pl for pl in placements}
    fixed_up = 0
    todo = [pl for pl in placements if not pl.ok]
    for k, pl in enumerate(todo, 1):
        progress.step(k, len(todo))
        if by_ref[pl.ref].ok:
            continue
        part = parts[pl.ref]
        zone = part.courtyard.inflate(REPAIR_RADIUS)
        neighbours = [q.ref for q in by_ref.values()
                      if q.ok and not q.group and q.ref != part.ref and parts[q.ref].side == part.side
                      and q.rect.intersects(zone)]
        if not neighbours:
            continue
        before = {r: by_ref[r] for r in neighbours}
        for r in neighbours:
            ctx.uncommit(parts[r])
        trial = strategy.place(ctx, [part])                      # commits on success
        trial += strategy.place(ctx, [parts[r] for r in neighbours])
        result = {t.ref: t for t in trial}
        if all(t.ok for t in trial):
            by_ref.update(result)
            fixed_up += 1
            log.info("local repair: %s placed by moving %s", part.ref,
                     ", ".join(r for r in neighbours if result[r].rect != before[r].rect) or "nothing")
        else:                                                    # undo the trial
            log.info("local repair: %s not possible (lifted %s; still failing: %s)", part.ref,
                     ", ".join(neighbours), ", ".join(t.ref for t in trial if not t.ok))
            for t in trial:
                ctx.uncommit(parts[t.ref])
            for r, old in before.items():
                ctx.commit(parts[r], old)
    if fixed_up:
        log.info("local repair: %d more placed", fixed_up)
    return [by_ref[pl.ref] for pl in placements]


GROUP_MAX_MEMBERS = 8
GROUP_GRID = 0.5            # mm, step of the block-position search
NO_ROOM = {}                # _place_group result: no area at all, retrying with fewer parts can't help
GROUP_CANDIDATES = 10       # collision-free block positions compared in detail


def _failed_clusters(parts: Dict[str, Part], failed: List[str], link_gap: float) -> List[List[str]]:
    """Unplaced parts that sit close together (same side) form one group."""
    parent = {r: r for r in failed}

    def find(r):
        while parent[r] != r:
            parent[r] = parent[parent[r]]
            r = parent[r]
        return r
    for i, a in enumerate(failed):
        for b in failed[i + 1:]:
            pa, pb = parts[a], parts[b]
            if pa.side == pb.side and pa.courtyard.gap_to(pb.courtyard) <= link_gap:
                parent[find(a)] = find(b)
    groups: Dict[str, List[str]] = {}
    for r in failed:
        groups.setdefault(find(r), []).append(r)
    return [g for g in groups.values() if len(g) >= 2]


def clusters_across_rows(cfg: PlacerConfig, parts: Dict[str, Part], placements: List[Placement],
                         row_placer) -> Set[str]:
    """Unplaced parts of a cluster that isn't just a piece of one row (a 2x2 block,
    say): their labels should become one block, not one strip per row."""
    failed = [pl.ref for pl in placements if not pl.ok and pl.ref in parts]
    rows = [set(refs) for _, refs in row_placer.homeless]
    return {r for c in _failed_clusters(parts, failed, cfg.group_link_gap)
            if len(c) <= GROUP_MAX_MEMBERS and not any(set(c) <= row for row in rows) for r in c}


def _group_companions(cfg: PlacerConfig, parts: Dict[str, Part], by_ref: Dict[str, Placement],
                      members: List[str]) -> List[str]:
    """Placed parts that belong to the same cluster visually: they sit inside
    the group's bounding box (the missing corner of a 2x2 block, say) or touch
    one of its members, and are not much bigger than they are."""
    cs = [parts[r].courtyard for r in members]
    box = Rect.union_all(cs).inflate(0.3)
    biggest = max(c.area for c in cs)
    out = []
    for ref, pl in by_ref.items():
        part = parts.get(ref)
        if part is None or not pl.ok or ref in members or part.side != parts[members[0]].side:
            continue
        if pl.group or part.courtyard.area > 2.0 * biggest:
            continue
        c = part.courtyard
        inside = box.x0 <= c.cx <= box.x1 and box.y0 <= c.cy <= box.y1
        if inside and min(c.gap_to(k) for k in cs) <= cfg.group_companion_gap:
            out.append(ref)
    return out


def _block_layouts(cfg: PlacerConfig, ps: List[Part], sizes: List[Tuple[float, float]]):
    """Label-centre offsets (relative to the block centre) that copy the parts'
    arrangement, stretched just enough that the labels don't touch. Smallest
    block first."""
    mx = sum(p.courtyard.cx for p in ps) / len(ps)
    my = sum(p.courtyard.cy for p in ps) / len(ps)
    off = [(p.courtyard.cx - mx, p.courtyard.cy - my) for p in ps]
    gap = max(cfg.clearance_for("ref"), 0.0) + 0.1
    seen = []
    steps = [1.0 + 0.1 * i for i in range(0, 31)]
    for sx in steps:
        for sy in steps:
            rects = [Rect.from_center(sx * ox, sy * oy, w, h) for (ox, oy), (w, h) in zip(off, sizes)]
            if all(not a.intersects(b, gap) for i, a in enumerate(rects) for b in rects[i + 1:]):
                seen.append((sx * sy + 0.01 * (sx + sy), sx, sy, rects))
    seen.sort(key=lambda t: t[0])
    out = []
    for _, sx, sy, rects in seen:
        if not any(sx >= a and sy >= b for a, b, _ in out):       # drop variants bigger than one already kept
            out.append((sx, sy, rects))
        if len(out) >= 4:
            break
    return out, (mx, my)


def _place_group(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
                 by_ref: Dict[str, Placement], members: List[str], companions: List[str]) -> Optional[dict]:
    """Find one free area near the group and put all labels there, arranged
    like the parts. Returns {ref: Placement} (committed) or None (nothing changed)."""
    names = members + companions
    ps = [parts[r] for r in names]
    gen = get_strategy(cfg.strategy)(cfg).generator if hasattr(get_strategy(cfg.strategy)(cfg), "generator") else None
    if gen is None:
        return None
    angles = [gen.angles_for(p)[0] for p in ps]
    sizes = [p.text_size_at(a) for p, a in zip(ps, angles)]
    old = {r: by_ref[r] for r in companions}
    for r in companions:
        ctx.uncommit(parts[r])

    def restore():
        for r, o in old.items():
            ctx.commit(parts[r], o)

    layouts, (mx, my) = _block_layouts(cfg, ps, sizes)
    union = Rect.union_all([p.courtyard for p in ps])
    reach = cfg.group_max_gap + max(union.w, union.h) / 2 + 6.0
    n = int(reach / GROUP_GRID)
    found = []                                    # (gap, variant, dx, dy)
    for vi, (sx, sy, rects) in enumerate(layouts):
        block = Rect.union_all(rects)
        for ix in range(-n, n + 1):
            for iy in range(-n, n + 1):
                dx, dy = ix * GROUP_GRID, iy * GROUP_GRID
                b = block.translate(mx + dx, my + dy)
                g = b.gap_to(union)
                if g > cfg.group_max_gap:
                    continue
                found.append((g + 0.15 * (sx * sy - 1.0), vi, dx, dy))
    found.sort()
    good = []
    for cost, vi, dx, dy in found:
        if len(good) >= GROUP_CANDIDATES:
            break
        rects = [r.translate(mx + dx, my + dy) for r in layouts[vi][2]]
        if (all(ctx.checker.check(r, p.side) is None for r, p in zip(rects, ps))
                and all(ctx.legibility is None or ctx.legibility.check(p, r, set(names)) is None
                        for r, p in zip(rects, ps))):
            good.append((cost, rects))
    if not good:
        log.info("group placement %s: no free area (%d positions tried)", ", ".join(names), len(found))
        restore()
        return NO_ROOM

    def commit_all(rects):
        done = {}
        for r, p, a, rc in zip(names, ps, angles, rects):
            if ctx.check(p, rc, set(names)) is not None:
                for q in done:
                    ctx.uncommit(parts[q])
                return None
            pl = Placement(r, p.uid, True, rc, a, p.anchor_for_center(rc.cx, rc.cy, a),
                           "group", 0.0)
            ctx.commit(p, pl)
            done[r] = pl
        return done
    best = None
    for cost, rects in good:
        done = commit_all(rects)
        if done is None:
            continue
        pen = sum(ctx.relative_position_penalty(parts[r], pl.rect) for r, pl in done.items())
        total = cost * cfg.w_gap + cfg.w_relpos * pen
        for r in done:
            ctx.uncommit(parts[r])
        if best is None or total < best[0]:
            best = (total, rects)
    if best is None:
        log.info("group placement %s: free areas found (%d) but none is legible", ", ".join(names), len(good))
        restore()
        return None
    done = commit_all(best[1])
    if done is None:                               # cannot happen; be safe
        restore()
        return None
    reach_l = cfg.relpos_radius + 4.0
    if not all(_neighbours_still_legible(ctx, parts, {**by_ref, **done}, parts[r], reach_l, set(names)) for r in names):
        log.info("group placement %s: would make a neighbour's label ambiguous", ", ".join(names))
        for r in names:
            ctx.uncommit(parts[r])
        restore()
        return None
    for r, pl in done.items():
        pl.direction = "group " + _side_word(parts[r], pl.rect)
        pl.group = tuple(names)
    if ctx.legibility is not None:
        ctx.legibility.join(names)
    return done


def _side_word(part: Part, rect: Rect) -> str:
    dx, dy = rect.cx - part.courtyard.cx, rect.cy - part.courtyard.cy
    return ("right" if dx > 0 else "left") if abs(dx) >= abs(dy) else ("bottom" if dy > 0 else "top")


def group_far(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
              placements: List[Placement]) -> List[Placement]:
    """Parts that sit together and all found no spot: put their labels
    together too, in one free area near them, arranged like the parts. A
    neighbour that would have found a spot on its own (it sits in the middle of
    the group) comes along, so the whole cluster reads as one."""
    by_ref = {pl.ref: pl for pl in placements}
    failed = [r for r, pl in by_ref.items() if not pl.ok and r in parts]
    clusters = [c for c in _failed_clusters(parts, failed, cfg.group_link_gap) if len(c) <= GROUP_MAX_MEMBERS]
    t0 = time.perf_counter()
    for k, members in enumerate(clusters, 1):
        progress.step(k, len(clusters), tr("Placing groups"))
        comp = _group_companions(cfg, parts, by_ref, members) if cfg.group_companions else []
        comp = comp[:max(0, GROUP_MAX_MEMBERS - len(members))]
        done = _place_group(ctx, cfg, parts, by_ref, members, comp)
        if done is None and comp:                  # without the companions, then
            done = _place_group(ctx, cfg, parts, by_ref, members, [])
            comp = []
        if done is NO_ROOM:
            done = None
        if not done:
            log.info("group placement: %s not possible", ", ".join(members))
            continue
        by_ref.update(done)
        log.info("group placement: %s%s placed together", ", ".join(members),
                 f" (with {', '.join(comp)})" if comp else "")
    if clusters:
        log.info("group placement done in %.2fs", time.perf_counter() - t0)
    return [by_ref[pl.ref] for pl in placements]


def far_search(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
               placements: List[Placement]) -> List[Placement]:
    """Second pass for parts that found nothing nearby: search further out,
    also at the corners and with unrestricted sliding. Runs after everyone
    else is placed, so it never takes a close spot from another part."""
    failed = [parts[pl.ref] for pl in placements if not pl.ok]
    if not failed:
        return placements
    far = far_config(cfg)
    strategy = get_strategy(cfg.strategy)(far)
    t = time.perf_counter()
    again = {pl.ref: pl for pl in strategy.place(ctx, failed)}
    n = sum(1 for pl in again.values() if pl.ok)
    log.info("far search (up to %.1f mm): %d of %d more placed in %.2fs", far.max_gap, n, len(failed),
             time.perf_counter() - t)
    for pl in again.values():
        if pl.ok:
            pl.direction = "far " + pl.direction
    return [again.get(pl.ref, pl) if not pl.ok else pl for pl in placements]


REFINE_ROUNDS = 3


def refine_relative_positions(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
                              placements: List[Placement]) -> List[Placement]:
    """Labels that sit away from their part were chosen while many neighbours
    had no label yet. Now that everybody is placed, take each such label again
    (worst arrangement first) and let it pick a better spot relative to its
    neighbours' labels. The new spot must not be much further out than the
    old one, must be clearly better overall (arrangement gain outweighs the
    extra cost), and must not make any nearby label illegal (the "neighbour
    has its own label" exemption depends on where labels are)."""
    far = far_config(cfg)
    by_ref = {pl.ref: pl for pl in placements}
    t0 = time.perf_counter()
    moved_total = 0
    reach = cfg.relpos_radius + 4.0
    moved_from_to: Optional[List[Rect]] = None        # by the previous round; None: look everywhere
    for rnd in range(REFINE_ROUNDS):
        zones, moved_from_to, scored = moved_from_to, [], []
        for ref, pl in by_ref.items():
            part = parts.get(ref)
            if (part is None or not pl.ok or pl.group
                    or pl.rect.gap_to(part.courtyard) <= cfg.relpos_min_gap):
                continue
            if zones is not None and all(part.courtyard.gap_to(z) > reach for z in zones):
                continue                             # nothing moved nearby: same result as before
            scored.append((ctx.relative_position_penalty(part, pl.rect), ref))
        moved = 0
        ordered = sorted(scored, reverse=True)
        for k, (pen_old, ref) in enumerate(ordered, 1):
            progress.step(k, len(ordered), tr("Fine-tuning far references (round {i}/{n})", i=rnd + 1, n=REFINE_ROUNDS),
                          part=rnd, parts=REFINE_ROUNDS)
            if pen_old <= 0:
                break
            part, old = parts[ref], by_ref[ref]
            old_gap = old.rect.gap_to(part.courtyard)
            local = copy.copy(far)                       # search only around the old distance
            local.max_gap = max(min(far.max_gap, old_gap + cfg.refine_extra_gap), cfg.gap + 0.5)
            local.max_slide = min(far.max_slide, local.max_gap)
            local.slide_extra = min(far.slide_extra, local.max_gap)
            strategy = get_strategy(cfg.strategy)(local)
            ctx.uncommit(part)
            new = strategy.place_one(ctx, part, old.cost + cfg.w_relpos * pen_old)
            if new.ok and new.rect != old.rect:
                pen_new = ctx.relative_position_penalty(part, new.rect)
                if (pen_new < pen_old
                        and new.cost - old.cost < cfg.w_relpos * (pen_old - pen_new)):
                    ctx.commit(part, new)
                    if _neighbours_still_legible(ctx, parts, by_ref, part, reach):
                        new.direction = "refined " + new.direction
                        by_ref[ref] = new
                        moved_from_to += [old.rect, new.rect]
                        moved += 1
                        continue
                    ctx.uncommit(part)
            ctx.commit(part, old)
        moved_total += moved
        if not moved:
            break
    if moved_total:
        log.info("relative-position refinement: %d labels moved in %.2fs", moved_total,
                 time.perf_counter() - t0)
    return [by_ref[pl.ref] for pl in placements]


SECOND_LOOK_COST = 1.5   # labels that cost more than this ...
SECOND_LOOK_GAIN = 0.3   # ... move if that saves at least this much


def second_look(ctx: PlacementContext, strategy, parts: Dict[str, Part],
                placements: List[Placement]) -> List[Placement]:
    """Labels without a spot, or with a poor one, try again: spots that a label
    has left in the meantime, and gaps so narrow that the candidate positions
    miss them (`squeeze_in`). Strips, groups and aligned labels stay."""
    if not hasattr(strategy, "squeeze_in") or getattr(strategy, "keep_existing", False):
        return placements
    out, moved = [], []
    by_ref = {pl.ref: pl for pl in placements}
    for pl in placements:
        part, now = parts[pl.ref], math.inf
        out.append(pl)
        if pl.group or pl.direction.startswith("aligned"):
            continue
        ctx.uncommit(part)
        if pl.ok:
            now = strategy.total_cost(ctx, part, pl.rect, pl.cost)
        best = None
        if now > SECOND_LOOK_COST:
            limit = now - SECOND_LOOK_GAIN
            for find in (strategy.place_one, strategy.squeeze_in):
                new = find(ctx, part, limit)
                if new is not None and new.ok:
                    total = strategy.total_cost(ctx, part, new.rect, new.cost)
                    if total < limit:
                        best, limit = new, total
        if best is not None:
            ctx.commit(part, best)
            if not pl.ok or _neighbours_still_legible(ctx, parts, by_ref, part, ctx.cfg.relpos_radius + 4.0):
                out[-1] = by_ref[pl.ref] = best
                moved.append(pl.ref)
                continue
        ctx.commit(part, pl)
    if moved:
        log.info("second look: better spots for %s", ", ".join(moved))
    return out


def _neighbours_still_legible(ctx, parts, by_ref, moved: Part, reach: float,
                              skip: Optional[Set[str]] = None) -> bool:
    if ctx.legibility is None or not ctx.legibility.enabled:
        return True
    zone = moved.courtyard.inflate(reach)
    for ref, pl in by_ref.items():
        other = parts.get(ref)
        if other is None or ref == moved.ref or not pl.ok or other.side != moved.side or (skip and ref in skip):
            continue
        if other.courtyard.intersects(zone) and ctx.legibility.check(other, pl.rect) is not None:
            return False
    return True


PUSH_TRIES = 8           # candidate spots tried per unplaced ref
PUSH_SCAN = 1200         # cheapest candidate spots looked at per unplaced ref
PUSH_PER_SET = 2         # ... of which at most this many for the same set of blocking labels


def far_config(cfg: PlacerConfig) -> PlacerConfig:
    far = copy.deepcopy(cfg)
    far.max_gap = max(cfg.far_max_gap, cfg.max_gap)
    far.directions = list(dict.fromkeys(cfg.directions + CORNERS))
    far.max_slide = max(cfg.max_slide, far.max_gap)
    far.slide_extra = max(cfg.slide_extra, far.max_gap)
    far.gap_step = max(cfg.gap_step, 0.25)
    return far


def push_away(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
              placements: List[Placement]) -> List[Placement]:
    """Unplaced refs whose only obstacle is other reference labels: take the
    spot (near or far) where the fewest labels are in the way, move those
    labels to the next free place (they may go further out than usual), and
    keep the change only if every moved label finds a legal spot. Only labels
    placed in this run are moved; labels of parts outside the selection stay."""
    by_ref = {pl.ref: pl for pl in placements}
    failed = [pl.ref for pl in placements if not pl.ok]
    if not failed:
        return placements
    fcfg = far_config(cfg)
    strategy = get_strategy(cfg.strategy)(fcfg)
    gen = getattr(strategy, "generator", None)
    if gen is None:
        return placements
    t0 = time.perf_counter()
    done = 0
    for k, ref in enumerate(failed, 1):
        progress.step(k, len(failed))
        part = parts[ref]
        movable = {r for r, q in by_ref.items() if q.ok and not q.group and r != ref and parts[r].side == part.side}
        tries = []
        per_set: Counter = Counter()
        for c in itertools.islice(gen.in_order(part), PUSH_SCAN):
            owners = _only_label_blockers(ctx, part, c.rect, movable)
            if not owners or len(owners) > cfg.push_max:
                continue
            key = frozenset(owners)
            if per_set[key] >= PUSH_PER_SET:
                continue
            per_set[key] += 1
            tries.append((c.cost + 2.0 * len(owners), c, sorted(owners)))
        tries.sort(key=lambda t: t[0])
        for _, c, owners in tries[:PUSH_TRIES]:
            moved = _try_push(ctx, strategy, parts, by_ref, part, c, owners)
            if moved:
                done += 1
                log.info("push away: %s placed %s by moving %s", ref, c.direction,
                         ", ".join(f"{r} -> {by_ref[r].direction}" for r in owners))
                break
        else:
            if tries:
                log.info("push away: %s: %d spots tried, no neighbour could move out of the way",
                         ref, min(len(tries), PUSH_TRIES))
    if done:
        log.info("push away: %d more placed in %.2fs", done, time.perf_counter() - t0)
    return [by_ref[pl.ref] for pl in placements]


def _only_label_blockers(ctx: PlacementContext, part: Part, rect: Rect, movable: Set[str]):
    """Owners of the reference labels that block `rect`, or None if anything
    else does (pad, silk, courtyard, board edge, a label that can't move...)."""
    cfg = ctx.cfg
    outline = ctx.board.outline
    if outline is not None and not outline.inflate(-cfg.clearance_for("edge")).contains(rect):
        return None
    owners: Set[str] = set()
    for orect, ob in ctx.index.query(rect.inflate(ctx.checker._reach)):
        if ob.side is not None and ob.side != part.side:
            continue
        kind = ob.kind.value
        if kind in cfg.ignored_kinds or not rect.intersects(orect, cfg.clearance_for(kind)):
            continue
        if kind != "ref" or ob.owner not in movable:
            return None
        owners.add(ob.owner)
    return owners


def _try_push(ctx, strategy, parts, by_ref, part, cand, owners, accept=None, label="pushed ") -> bool:
    before = {r: by_ref[r] for r in owners}
    for r in owners:
        ctx.uncommit(parts[r])
    pl = None
    if ctx.check(part, cand.rect) is None:                      # legibility may differ without them
        pl = Placement(part.ref, part.uid, True, cand.rect, cand.angle,
                       part.anchor_for_center(cand.rect.cx, cand.rect.cy, cand.angle),
                       label + cand.direction, cand.cost)
        ctx.commit(part, pl)
        new = {}
        for r in sorted(owners, key=lambda r: -parts[r].courtyard.w * parts[r].courtyard.h):
            q = strategy.place_one(ctx, parts[r])
            if not q.ok:
                break
            q.direction = "moved " + q.direction
            ctx.commit(parts[r], q)
            new[r] = q
        if len(new) == len(owners) and (accept is None or accept(pl, new)):
            by_ref[part.ref] = pl
            by_ref.update(new)
            return True
        for r in new:
            ctx.uncommit(parts[r])
        ctx.uncommit(part)
    for r, old in before.items():
        ctx.commit(parts[r], old)
    return False


REGROUP_SPOTS = 6          # positions of a strip looked at in detail, per end and labels in the way
REGROUP_TRIES = 40         # arrangements of a row tried
REGROUP_DISTANCE = 0.1     # cost per mm between a label and its part: the strip is read as a whole
REGROUP_MOVE = 1.0         # cost per label that has to make room
TORN_PLACES = 3            # similar parts side by side with their labels in this many places ...
TORN_GAP = 2.0             # ... and one of them further away than this (mm): not readable as a row


def regroup_rows(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
                 placements: List[Placement], row_placer, last_resort: bool) -> List[Placement]:
    """Similar parts side by side with their labels all over the place, and rows
    with a part that found no spot at all (`last_resort`): take the labels of
    these parts (of the whole row) and put them beyond its ends, in the order of
    the parts. Up to `push_max` other labels make room, by changing sides if need
    be. Kept only if every label involved ends up with a spot, so the number of
    unplaced references never goes up.

    The last resort also looks at single labels far from their part, or without
    a spot, that would fit next to it but for a short strip (`make_way`)."""
    by_ref = {pl.ref: pl for pl in placements}
    mover = _RowMover(ctx, cfg, parts, by_ref, row_placer)
    if not last_resort:
        for axis, row in row_placer.rows:
            for refs in mover.torn(axis, row):
                mover.regroup(axis, refs, "labels in too many places")
        return [by_ref[pl.ref] for pl in placements]

    def poor():
        return [r for r, pl in by_ref.items() if not pl.ok or (
            not pl.group and pl.rect.gap_to(parts[r].courtyard) > TORN_GAP)]
    for r in poor():
        mover.make_way(r)
    for axis, row in row_placer.rows:
        lost = [r for r in row if not by_ref[r].ok]
        if lost:
            mover.regroup(axis, row, f"no spot for {', '.join(lost)}")
    for r in poor():
        mover.make_way(r)
    return [by_ref[pl.ref] for pl in placements]


@dataclass
class _EndSpot:
    """A strip beyond one end of a row, and the labels that would have to go."""
    cost: float
    strip: object                       # rows.Strip
    run: object                         # its parts, see RowPlacer.measure
    owners: FrozenSet[str]


class _RowMover:
    def __init__(self, ctx, cfg, parts, by_ref, row_placer):
        self.ctx, self.cfg, self.parts, self.by_ref, self.rows = ctx, cfg, parts, by_ref, row_placer
        self.axis_of = {r: axis for axis, row in row_placer.rows for r in row}
        rctx = relaxed_context(ctx, cfg)
        make = get_strategy(cfg.strategy)
        self.near = [(ctx, make(cfg))]                           # searches for a label that makes room
        self.far = [(ctx, make(far_config(cfg)))] if cfg.far_search else []
        self.relaxed = [(rctx, make(rctx.cfg))] if cfg.relax_on_fail else []

    def lift(self, old: Dict[str, Placement]) -> None:
        for r in old:
            self.ctx.uncommit(self.parts[r])
            if self.ctx.legibility is not None:
                self.ctx.legibility.leave(r)

    def put_back(self, old: Dict[str, Placement]) -> None:
        for r, pl in old.items():
            self.ctx.commit(self.parts[r], pl)
            if pl.group and self.ctx.legibility is not None:
                self.ctx.legibility.join(pl.group, pl.group_gap)

    # ------------------------------------------------------------------ what to do
    def regroup(self, axis: str, refs: List[str], why: str, gain: float = math.inf) -> bool:
        """The labels of these neighbouring parts of a row go to its ends, if that
        costs them and those that make room less than `gain`."""
        if any(not set(self.by_ref[r].group) <= set(refs) for r in refs):
            return False
        t0 = time.perf_counter()
        old = {r: self.by_ref[r] for r in refs}
        self.lift(old)
        new = self.to_the_ends(axis, refs)
        if new is not None and sum(pl.cost - self.by_ref[r].cost for r, pl in new.items()) >= gain:
            self.lift(new)
            self.put_back({r: self.by_ref[r] for r in new if r not in old})
            new = None
        if new is None:
            self.put_back(old)
            log.info("row %s: %s, but no good place at its ends either (%.2fs)", " ".join(refs), why, time.perf_counter() - t0)
            return False
        moved = [r for r in new if r not in old and new[r].rect != self.by_ref[r].rect]
        self.by_ref.update(new)
        log.info("row %s: %s, now all at its ends%s (%.2fs)", " ".join(refs), why,
                 "; moved: " + ", ".join(f"{r} -> {new[r].direction}" for r in moved) if moved else "",
                 time.perf_counter() - t0)
        return True

    def torn(self, axis: str, row: List[str]) -> List[List[str]]:
        """Parts of the row that look like one unit, but have their labels in many
        places (counting those without a spot, which can only end up in yet another
        one). With the parts next to them whose label isn't near either."""
        def away(r):
            pl = self.by_ref[r]
            return not pl.ok or pl.rect.gap_to(self.parts[r].courtyard) > TORN_GAP

        def place(r):
            pl = self.by_ref[r]
            return pl.ok and (pl.group or label_side(self.parts[r], pl.rect))
        out, start = [], 0
        for end in range(1, len(row) + 1):
            if end < len(row) and alike(self.parts[row[end - 1]], self.parts[row[end]], axis):
                continue
            unit = row[start:end]
            if any(map(away, unit)) and len(set(map(place, unit))) >= TORN_PLACES:
                first, last = start, end
                while first > 0 and away(row[first - 1]):
                    first -= 1
                while last < len(row) and away(row[last]):
                    last += 1
                if not out or not set(out[-1]) & set(row[first:last]):
                    out.append(row[first:last])
            start = end
        return out

    def make_way(self, ref: str) -> bool:
        """A label without a spot, or far away, may have room next to its part by
        now. If only a short strip is in the way there, that moves to the end of
        its row."""
        part, before, (ctx, strategy) = self.parts[ref], self.by_ref[ref], self.near[0]

        def take() -> bool:
            pl = _best_spot(ctx, strategy, part)
            if pl is None or (before.ok and pl.cost >= before.cost):
                return False
            ctx.commit(part, pl)
            self.by_ref[ref] = pl
            return True
        ctx.uncommit(part)
        if take():
            return True
        strips = {r for r, pl in self.by_ref.items() if self.cfg.push_away and self.parts[r].side == part.side
                  and pl.ok and 0 < len(pl.group) <= self.cfg.push_max and self._beside_its_row(pl)}
        tried = set()
        for c in itertools.islice(strategy.generator.in_order(part, before.cost if before.ok else math.inf), PUSH_SCAN):
            in_the_way = {self.by_ref[r].group for r in _only_label_blockers(ctx, part, c.rect, strips) or ()}
            if len(in_the_way) != 1 or in_the_way <= tried:
                continue
            tried |= in_the_way
            refs, = in_the_way
            old = {r: self.by_ref[r] for r in refs}
            self.lift(old)
            if take():
                gain = before.cost - self.by_ref[ref].cost if before.ok else math.inf
                if self.regroup(self.axis_of[refs[0]], list(refs), f"in the way of {ref}", gain):
                    return True
                ctx.uncommit(part)
                self.by_ref[ref] = before
            self.put_back(old)
        ctx.commit(part, before)
        return False

    # ------------------------------------------------------------------ where the strips could go
    def spots(self, axis: str, refs: List[str], end: str, movable: Set[str], known: dict) -> List[_EndSpot]:
        cfg, run_ = self.cfg, self.rows.measure(axis, refs)
        if run_ is None:
            return []
        found: Dict[frozenset, List[_EndSpot]] = {}
        for strip, off in self.rows.end_spots(run_, (end,)):
            owners: Set[str] = set()
            for p, rect in zip(run_.parts, strip.rects):
                key = (p.ref, round(rect.cx, 3), round(rect.cy, 3))
                if key not in known:
                    known[key] = _only_label_blockers(self.ctx, p, rect, movable)
                if known[key] is None:
                    break
                owners |= known[key]
            else:
                if len(owners) <= cfg.push_max:
                    cost = (cfg.w_gap * strip.gap + cfg.w_slide * off + REGROUP_MOVE * len(owners) + REGROUP_DISTANCE
                            * sum(r.gap_to(p.courtyard) for p, r in zip(run_.parts, strip.rects)))
                    found.setdefault(frozenset(owners), []).append(_EndSpot(cost, strip, run_, frozenset(owners)))
        return [s for same in found.values() for s in sorted(same, key=lambda s: s.cost)[:REGROUP_SPOTS]]

    def to_the_ends(self, axis: str, row: List[str]) -> Optional[Dict[str, Placement]]:
        """The cheapest arrangement of a lifted row at its ends, committed: the new
        placements of the row and of every label that made room. None: there is none."""
        side = self.parts[row[0]].side
        movable = {r for r, pl in self.by_ref.items() if self.cfg.push_away and pl.ok and r not in row
                   and self.parts[r].side == side and (not pl.group or self._beside_its_row(pl))}
        first_end, last_end = ("left", "right") if axis == "x" else ("top", "bottom")
        known: Dict[tuple, Optional[Set[str]]] = {}
        arrangements: List[Tuple[float, int, List[_EndSpot]]] = []
        for cut in range(len(row) + 1):                  # row[:cut] at the first end, the others at the last
            if max(cut, len(row) - cut) > MAX_STRIP:
                continue
            first = self.spots(axis, row[:cut], first_end, movable, known) if cut else [None]
            last = self.spots(axis, row[cut:], last_end, movable, known) if cut < len(row) else [None]
            split = 0.0
            if 0 < cut < len(row):
                split = SPLIT_COST + BREAK_COST * alike(self.parts[row[cut - 1]], self.parts[row[cut]], axis)
            for a, b in itertools.product(first, last):
                spots = [s for s in (a, b) if s is not None]
                if len(frozenset().union(*(s.owners for s in spots))) <= self.cfg.push_max:
                    arrangements.append((split + sum(s.cost for s in spots), len(arrangements), spots))
        arrangements.sort(key=lambda t: t[:2])
        alone: Dict[int, bool] = {}                      # does this strip work without the other one?
        best, tries = None, 0
        for cost, _, spots in arrangements:
            if tries >= REGROUP_TRIES or (best is not None and cost >= best[0]):
                break
            if len(spots) == 2:
                for s in spots:
                    if id(s) not in alone:
                        tries += 1
                        alone[id(s)] = self._try([s]) is not None
                if not all(alone[id(s)] for s in spots):
                    continue
            tries += 1
            got = self._try(spots)
            if got is not None and (best is None or cost + got[0] < best[0]):
                best = (cost + got[0], spots, got[1])
        if best is None:
            return None
        self.lift({r: self.by_ref[r] for r in best[2]})
        return self._commit(best[1], best[2])

    @staticmethod
    def _beside_its_row(pl: Placement) -> bool:
        return pl.direction in ("row top", "row bottom", "row left", "row right")

    # ------------------------------------------------------------------ trying one
    def _try(self, spots: List[_EndSpot]) -> Optional[Tuple[float, List[str]]]:
        """(what it costs the labels that make room, those labels), or None if one
        of them finds no spot. Labels in a strip move alone or with their strip."""
        owners = set().union(*(s.owners for s in spots))
        with_strip = owners.union(*(self.by_ref[r].group for r in owners))
        best = None
        for lifted in [sorted(owners)] + ([sorted(with_strip)] if with_strip != owners else []):
            old = {r: self.by_ref[r] for r in lifted}
            self.lift(old)
            new = self._commit(spots, lifted)
            if new is not None:
                extra = sum(max(0.0, new[r].cost - old[r].cost) for r in lifted)
                if best is None or extra < best[0]:
                    best = (extra, lifted)
                self.lift(new)
            self.put_back(old)
        return best

    def _commit(self, spots: List[_EndSpot], lifted: List[str]) -> Optional[Dict[str, Placement]]:
        """Take the strips and find new spots for the labels lifted for them. None:
        one of them has no spot (nothing is committed then)."""
        new: Dict[str, Placement] = {}
        for s in spots:
            got = self.rows.commit(s.run, s.strip, "row end")
            new.update(got)
            if not got:
                self.lift(new)
                return None
        strips = {self.by_ref[r].group for r in lifted} - {()}
        for refs in sorted(strips, key=len, reverse=True):
            if set(refs) <= set(lifted):
                new.update(self.rows.place_row(self.axis_of[refs[0]], list(refs))[0])
        for r in sorted((r for r in lifted if r not in new), key=lambda r: -self.parts[r].courtyard.area):
            part = self.parts[r]
            was_near = self.by_ref[r].rect.gap_to(part.courtyard) <= self.cfg.max_gap
            pl = None
            for i, (ctx, strategy) in enumerate(self.near + ([] if was_near else self.far) + self.relaxed):
                pl = _best_spot(ctx, strategy, part)
                if pl is not None:
                    pl.direction = ("relaxed " if ctx is not self.ctx else "moved ") + pl.direction
                    break
            if pl is None:
                self.lift(new)
                return None
            self.ctx.commit(part, pl)
            new[r] = pl
        for refs in strips:                              # what is left of a strip without those labels
            rest = tuple(r for r in refs if r not in lifted)
            for r in rest:
                new[r] = replace(self.by_ref[r], group=rest if len(rest) > 1 else ())
        return new


def _best_spot(ctx: PlacementContext, strategy, part: Part) -> Optional[Placement]:
    """The normal search and the one for narrow gaps, whichever finds the better spot."""
    best, limit = None, math.inf
    for find in (strategy.place_one, strategy.squeeze_in):
        pl = find(ctx, part, limit)
        if pl is not None and pl.ok:
            total = strategy.total_cost(ctx, part, pl.rect, pl.cost)
            if total < limit:
                best, limit = pl, total
    return best


ALIGN_LINK_GAP = 1.5       # mm between courtyards for two parts to count as one row / column
ALIGN_NEAR = 1.5           # labels further than this from their part don't take part
ALIGN_TRIES = 6            # candidate spots tried per label
SIDE_NAME = {"T": "top", "B": "bottom", "L": "left", "R": "right"}


def alignment_mates(board_parts: List[Part]) -> Dict[str, List[Tuple[str, str]]]:
    """ref -> [(other ref, "row" | "col")]: parts side by side (their courtyards
    overlap in y) or stacked (overlap in x), a small gap apart, on one side."""
    ps = sorted((p for p in board_parts if p.visible and p.courtyard is not None), key=lambda p: p.courtyard.x0)
    out: Dict[str, List[Tuple[str, str]]] = {p.ref: [] for p in ps}
    for i, a in enumerate(ps):
        ca = a.courtyard
        for b in ps[i + 1:]:
            cb = b.courtyard
            if cb.x0 - ca.x1 > ALIGN_LINK_GAP:
                break
            if a.side != b.side:
                continue
            xg = max(cb.x0 - ca.x1, ca.x0 - cb.x1, 0.0)
            yg = max(cb.y0 - ca.y1, ca.y0 - cb.y1, 0.0)
            yo = min(ca.y1, cb.y1) - max(ca.y0, cb.y0)
            xo = min(ca.x1, cb.x1) - max(ca.x0, cb.x0)
            if yo >= 0.5 * min(ca.h, cb.h) and xg <= ALIGN_LINK_GAP:
                kind = "row"
            elif xo >= 0.5 * min(ca.w, cb.w) and yg <= ALIGN_LINK_GAP:
                kind = "col"
            else:
                continue
            out[a.ref].append((b.ref, kind))
            out[b.ref].append((a.ref, kind))
    return out


def label_side(part: Part, rect: Rect) -> str:
    """T / B / L / R: on which side of its part the label sits."""
    c = part.courtyard
    dx, dy = rect.cx - c.cx, rect.cy - c.cy
    if abs(dy) * c.w >= abs(dx) * c.h:
        return "T" if dy < 0 else "B"
    return "L" if dx < 0 else "R"


def align_labels(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
                 placements: List[Placement]) -> List[Placement]:
    """Parts in a row should have their labels on the same side (all above or
    all below), parts in a column on the same side (all left or all right).
    A label that differs from the rest of its row is taken again: it goes to
    the side the others use, and labels in the way (placed in this run) are
    moved aside. Kept only when every moved label finds a legal spot, the
    number of mismatches drops and the labels' total cost rises by no more than
    `align_extra_cost`."""
    by_ref = {pl.ref: pl for pl in placements}
    all_parts = ctx.board.parts_by_ref()
    mates = alignment_mates(list(all_parts.values()))

    def rect_of(ref, over=None):
        pl = (over or {}).get(ref) or by_ref.get(ref)
        if pl is not None:
            return pl.rect if pl.ok else None
        p = all_parts.get(ref)
        return p.text_rect if p is not None and p.visible else None

    def side_of(ref, over=None):
        r, p = rect_of(ref, over), all_parts.get(ref)
        if r is None or p is None or r.gap_to(p.courtyard) > ALIGN_NEAR:
            return None
        return label_side(p, r)

    def mismatches(ref, over=None):
        a = side_of(ref, over)
        if a is None:
            return 0
        n = 0
        for other, kind in mates.get(ref, ()):
            b = side_of(other, over)
            if b is not None and a != b and ((kind == "row" and a in "TB" and b in "TB")
                                             or (kind == "col" and a in "LR" and b in "LR")):
                n += 1
        return n

    def target_of(ref):
        mine = side_of(ref)
        votes: Counter = Counter()
        for other, kind in mates.get(ref, ()):
            b = side_of(other)
            if b is not None and ((kind == "row" and b in "TB" and mine in "TB")
                                  or (kind == "col" and b in "LR" and mine in "LR")):
                votes[b] += 1
        if not votes or votes[mine] >= max(votes.values()):
            return None
        top = votes.most_common()
        return top[0][0] if len(top) == 1 or top[0][1] > top[1][1] else None

    todo = sorted(((mismatches(r), r) for r, pl in by_ref.items()
                   if pl.ok and r in parts and not pl.group and side_of(r) is not None), reverse=True)
    todo = [r for n, r in todo if n > 0]
    if not todo:
        return placements
    strategy = get_strategy(cfg.strategy)(cfg)
    t0 = time.perf_counter()
    moved = 0
    for k, ref in enumerate(todo, 1):
        progress.step(k, len(todo), tr("Aligning references in rows"))
        old = by_ref[ref]
        part = parts[ref]
        target = target_of(ref)
        if target is None or mismatches(ref) == 0:
            continue
        lcfg = copy.copy(cfg)
        lcfg.directions = [SIDE_NAME[target]]
        lcfg.rotate_directions = False
        local = get_strategy(cfg.strategy)(lcfg)
        gen = getattr(local, "generator", None)
        if gen is None:
            continue
        costs = getattr(strategy, "generator").direction_costs(part)
        rank = costs.get(SIDE_NAME[target], len(costs))
        movable = {r for r, q in by_ref.items() if q.ok and not q.group and r != ref and parts[r].side == part.side}
        ctx.uncommit(part)                               # its own old spot is free and not in the way
        tries = []
        per_set: Counter = Counter()
        for c in itertools.islice(gen.in_order(part), PUSH_SCAN):
            owners = _only_label_blockers(ctx, part, c.rect, movable)
            if owners is None or len(owners) > cfg.push_max:
                continue
            key = frozenset(owners)
            if per_set[key] >= PUSH_PER_SET:
                continue
            per_set[key] += 1
            tries.append((c.cost + 1.0 * len(owners), c, sorted(owners)))
            if len(tries) >= ALIGN_TRIES * 2:
                break
        tries.sort(key=lambda t: t[0])
        for _, c, owners in tries[:ALIGN_TRIES]:
            c = copy.copy(c)
            c.cost += cfg.w_direction * rank                           # on the scale of the normal ranking
            group = [ref] + owners
            before_cost = sum(by_ref[r].cost for r in group)
            before_mis = sum(mismatches(r) for r in group)

            def accept(pl, new, group=group, before_cost=before_cost, before_mis=before_mis):
                over = {pl.ref: pl, **new}
                after_mis = sum(mismatches(r, over) for r in group)
                extra = sum(over[r].cost for r in group) - before_cost
                if after_mis >= before_mis or extra > cfg.align_extra_cost:
                    return False
                trial = {**by_ref, **over}
                return all(_neighbours_still_legible(ctx, parts, trial, parts[r], cfg.relpos_radius + 4.0)
                           for r in group)
            if _try_push(ctx, strategy, parts, by_ref, part, c, owners, accept, label="aligned "):
                moved += 1
                log.info("align: %s -> %s side (like its row/column)%s", ref, SIDE_NAME[target],
                         f", moving {', '.join(owners)}" if owners else "")
                break
        else:
            ctx.commit(part, old)
    if moved:
        log.info("align: %d labels moved to match their neighbours in %.2fs", moved, time.perf_counter() - t0)
    return [by_ref[pl.ref] for pl in placements]


def relaxed_config(cfg: PlacerConfig) -> PlacerConfig:
    rcfg = copy.deepcopy(cfg)
    rcfg.clearance["courtyard"] = min(cfg.clearance_for("courtyard"), cfg.relax_courtyard)
    for k in ("silk", "ref"):
        rcfg.clearance[k] = min(cfg.clearance_for(k), cfg.relax_silk)
    return rcfg


def relaxed_context(ctx: PlacementContext, cfg: PlacerConfig) -> PlacementContext:
    """The same labels and obstacles, checked with the relaxed clearances."""
    rcfg = relaxed_config(cfg)
    return PlacementContext(ctx.board, rcfg, ctx.index, CollisionChecker(ctx.board, rcfg, ctx.index),
                            handles=ctx.handles, legibility=ctx.legibility)


def relaxed_pass(ctx: PlacementContext, cfg: PlacerConfig, parts: Dict[str, Part],
                 placements: List[Placement]) -> List[Placement]:
    """Last try for unplaced refs: labels may reach further into courtyards
    and closer to other silkscreen. Pads, vias, board edge and the
    legibility rules are unchanged. Searches near and far."""
    failed = [parts[pl.ref] for pl in placements if not pl.ok]
    if not failed:
        return placements
    rcfg = relaxed_config(cfg)
    if cfg.far_search:
        rcfg.max_gap = max(cfg.far_max_gap, cfg.max_gap)
        rcfg.directions = list(dict.fromkeys(cfg.directions + CORNERS))
        rcfg.max_slide = max(cfg.max_slide, rcfg.max_gap)
        rcfg.slide_extra = max(cfg.slide_extra, rcfg.max_gap)
    rctx = relaxed_context(ctx, rcfg)
    again = {pl.ref: pl for pl in get_strategy(cfg.strategy)(rcfg).place(rctx, failed)}
    n = sum(1 for pl in again.values() if pl.ok)
    log.info("relaxed pass (courtyard %.2f, silk/ref %.2f mm): %d of %d more placed",
             rcfg.clearance["courtyard"], rcfg.clearance["silk"], n, len(failed))
    for pl in again.values():
        if pl.ok:
            pl.direction = "relaxed " + pl.direction
    return [again.get(pl.ref, pl) if not pl.ok else pl for pl in placements]


CONSTRAINED_CAP = 40


def count_options(ctx: PlacementContext, strategy, part: Part, cap: int = CONSTRAINED_CAP) -> int:
    """Number of free candidate spots (up to `cap`) against the fixed
    obstacles, i.e. before any of the parts being placed has taken a spot.
    Counts distinct spots so sliding by 0.2 mm doesn't inflate the number."""
    gen = getattr(strategy, "generator", None)
    if gen is None:
        return cap
    seen = set()
    for c in gen.generate(part):
        key = (round(c.rect.cx, 0), round(c.rect.cy, 0), c.angle)   # ~1 mm buckets
        if key in seen:
            continue
        if ctx.check(part, c.rect) is None:
            seen.add(key)
            if len(seen) >= cap:
                break
    return len(seen)


def order_most_constrained(ctx: PlacementContext, strategy, parts: List[Part]) -> List[Part]:
    """Parts with the fewest free spots go first, so a big part with room
    all around doesn't take the only spot a small, boxed-in part had.
    Ties: bigger parts first (the old default)."""
    t = time.perf_counter()
    n = {p.ref: count_options(ctx, strategy, p) for p in parts}
    ordered = sorted(parts, key=lambda p: (n[p.ref], -round(p.courtyard.area, 3), _natural_key(p.ref)))
    tight = [f"{p.ref}:{n[p.ref]}" for p in ordered[:8]]
    log.info("order: most constrained first (%.2fs): %s%s", time.perf_counter() - t, ", ".join(tight),
             " …" if len(ordered) > 8 else "")
    return ordered


def kept_rect(part: Part, cfg: PlacerConfig) -> Optional[Rect]:
    """Where an unplaceable reference ends up with on_fail="keep": its current
    spot (grown to the new text size around its centre when resize_on_place)."""
    if not part.visible or part.text_rect is None:
        return None
    if not cfg.resize_on_place:
        return part.text_rect
    w, h = part.text_size_at(part.text_angle)
    return Rect.from_center(part.text_rect.cx, part.text_rect.cy, w, h)


MAX_RIPUP_ROUNDS = 6


def resolve_kept_failures(ctx: PlacementContext, strategy, parts: Dict[str, Part],
                          placements: List[Placement]) -> List[Placement]:
    """Refs that couldn't be placed stay where they are (on_fail="keep"), so
    they must count like any other label: placed refs that now overlap them,
    or break the legibility rules against them, are ripped up and placed
    again. Repeat while that creates new kept failures; when out of rounds,
    give up on the remaining conflicts rather than leave them."""
    by_ref = {pl.ref: pl for pl in placements}
    registered: Set[str] = set()
    for rnd in range(1, MAX_RIPUP_ROUNDS + 1):
        if not register_kept(ctx, parts, by_ref, registered):
            break
        ripped = conflicting(ctx, parts, by_ref, registered)
        if not ripped:
            break
        log.info("rip-up round %d: %s conflict with references that stay in place", rnd,
                 ", ".join(ripped))
        if rnd == MAX_RIPUP_ROUNDS:
            demote(ctx, parts, by_ref, ripped, registered)
            break
        if ctx.legibility is not None:
            for r in ripped:
                ctx.legibility.leave(r)
        for pl in strategy.place(ctx, [parts[r] for r in ripped]):
            by_ref[pl.ref] = pl
    return [by_ref[pl.ref] for pl in placements]


def make_room_for_misleading(ctx: PlacementContext, strategy, parts: Dict[str, Part],
                             placements: List[Placement]) -> List[Placement]:
    """A label left at a misleading old spot (keep_misleading) still prints
    there. It is not allowed to block anyone, but labels that sit on top of it
    and could just as well go elsewhere are moved away, so the user only has
    to fix the one misleading label instead of untangling two overlapping
    ones. Moves that find no legal spot are undone."""
    by_ref = {pl.ref: pl for pl in placements}
    clr = ctx.cfg.clearance_for("ref")
    for pl in placements:
        if pl.action != "keep_misleading":
            continue
        kr = kept_rect(parts[pl.ref], ctx.cfg)
        if kr is None:
            continue
        # owner None: blocks collisions only, never used for the order rule
        ctx.index.insert(kr, Obstacle(kr, ObstacleKind.REF, parts[pl.ref].side, None))
        for q in list(by_ref.values()):
            if not q.ok or parts[q.ref].side != parts[pl.ref].side or not q.rect.intersects(kr, clr):
                continue
            if ctx.legibility is not None:
                ctx.legibility.leave(q.ref)
            ctx.uncommit(parts[q.ref])
            new = strategy.place(ctx, [parts[q.ref]])[0]     # commits on success
            if new.ok:
                log.info("%s moved off the misleading old label of %s", q.ref, pl.ref)
                by_ref[q.ref] = new
            else:
                ctx.commit(parts[q.ref], q)
                if q.group and ctx.legibility is not None:
                    ctx.legibility.groups[q.ref] = frozenset(q.group)
                    if q.group_gap is not None:
                        ctx.legibility.group_gap[q.ref] = q.group_gap
                log.info("%s overlaps the old label of %s and has nowhere else to go", q.ref, pl.ref)
    return [by_ref[pl.ref] for pl in placements]


def register_kept(ctx: PlacementContext, parts: Dict[str, Part], by_ref: Dict[str, Placement],
                  registered: Set[str]) -> bool:
    """Add labels that stay in place to the index. True if any exist.

    An old spot that is itself misleading (closer to another part than to its
    own, e.g. left over from an earlier bad run) is not kept: it would push
    correctly placed neighbours away. Such refs get `on_fail_misleading`."""
    any_kept = False
    for pl in by_ref.values():
        if pl.ok or pl.action in ("hide", "keep_misleading"):
            continue
        part = parts[pl.ref]
        r = kept_rect(part, ctx.cfg)
        if r is None:
            continue
        if (pl.ref not in registered and ctx.legibility is not None and ctx.legibility.enabled
                and ctx.legibility._association(part, r) is not None):
            pl.action = "hide" if ctx.cfg.on_fail_misleading == "hide" else "keep_misleading"
            pl.note += "; old spot is misleading"
            log.info("%s: no spot found and its old spot is misleading -> %s", pl.ref, pl.action)
            continue
        any_kept = True
        if pl.ref not in registered:
            ctx.index.insert(r, Obstacle(r, ObstacleKind.REF, parts[pl.ref].side, pl.ref))
            registered.add(pl.ref)
    return any_kept


def conflicting(ctx: PlacementContext, parts: Dict[str, Part], by_ref: Dict[str, Placement],
                registered: Set[str]) -> List[str]:
    """Placed refs whose spot no longer passes the full check (collision +
    legibility). They are left uncommitted; the others are re-committed.
    `registered`: refs that keep their old spot."""
    out = []
    rctx = relaxed_context(ctx, ctx.cfg)
    clr = ctx.cfg.clearance_for("ref")
    kept = [(parts[r].side, kept_rect(parts[r], ctx.cfg)) for r in registered]

    def fits(part: Part, pl: Placement) -> bool:
        if ctx.check(part, pl.rect) is None:
            return True
        # a label placed with the relaxed clearances, or one next to such a label
        return rctx.check(part, pl.rect) is None and (pl.direction.startswith("relaxed") or not any(
            side == part.side and pl.rect.intersects(r, clr) for side, r in kept))
    for pl in by_ref.values():
        if not pl.ok:
            continue
        part = parts[pl.ref]
        ctx.uncommit(part)
        if fits(part, pl):
            ctx.commit(part, pl)
        else:
            out.append(pl.ref)
    return out


def demote(ctx: PlacementContext, parts: Dict[str, Part], by_ref: Dict[str, Placement],
           refs: List[str], registered: Set[str]) -> None:
    cfg = ctx.cfg
    while refs:
        log.info("giving up on %s (conflict with references that could not be placed)", ", ".join(refs))
        for ref in refs:
            ctx.uncommit(parts[ref])
            by_ref[ref] = Placement(ref, parts[ref].uid, False,
                                    note="conflicts with references that could not be placed")
            if ctx.legibility is not None and ctx.legibility.enabled:
                r = kept_rect(parts[ref], cfg)
                if r is not None and ctx.legibility._association(parts[ref], r) is not None:
                    by_ref[ref].action = "hide" if cfg.on_fail_misleading == "hide" else "keep_misleading"
                    by_ref[ref].note += "; old spot is misleading"
        register_kept(ctx, parts, by_ref, registered)
        refs = conflicting(ctx, parts, by_ref, registered)


def run(board: BoardModel, cfg: PlacerConfig,
        only_uids: Optional[Set[str]] = None) -> RunResult:
    t0 = time.perf_counter()
    if cfg.order not in ORDERINGS:
        raise ValueError(f"Unknown order '{cfg.order}'. Available: {sorted(ORDERINGS)}")
    progress.phase(0.06, 0.09, tr("Preparing data…"))
    sanitize(board, cfg)
    to_place, fixed, skipped, duplicates = select_parts(board, cfg, only_uids)
    log.info("to place: %d  (fixed: %d)%s", len(to_place), len(fixed),
             "  refs: " + ", ".join(p.ref for p in to_place[:20]) if len(to_place) <= 20 else "")
    if skipped and len(skipped) <= 20:
        log.info("skipped: %s", "; ".join(skipped))

    index = build_index(board, fixed)
    log.info("index: %d items (%d oversize) in %.2fs", len(index), index.big_count,
             time.perf_counter() - t0)
    checker = CollisionChecker(board, cfg, index)
    ctx = PlacementContext(board, cfg, index, checker,
                           legibility=LegibilityChecker(board, cfg, index))

    strategy = get_strategy(cfg.strategy)(cfg)
    in_rows: Dict[str, Placement] = {}
    row_placer = None
    if cfg.place_rows:
        progress.phase(0.09, 0.22, tr("Placing rows of references"))
        in_rows, row_placer = place_rows(ctx, cfg, to_place)
    singles = [p for p in to_place if p.ref not in in_rows]
    if cfg.order == "constrained":
        ordered = order_most_constrained(ctx, strategy, singles)
    else:
        ordered = ORDERINGS[cfg.order](singles)
    progress.phase(0.22, 0.38, tr("Placing references"), ticks=True)
    placements = list(in_rows.values()) + strategy.place(ctx, ordered)
    by_part = {p.ref: p for p in to_place}
    n_failed = sum(1 for p in placements if not p.ok)
    if n_failed:
        log.info("%d of %d not placed in the first pass", n_failed, len(placements))
    if cfg.local_repair:
        progress.phase(0.38, 0.46, tr("Moving nearby references to make room"))
        placements = local_repair(ctx, strategy, by_part, placements)
    if row_placer is not None:
        progress.phase(0.46, 0.47, tr("Placing rows of references"))
        placements = regroup_rows(ctx, cfg, by_part, placements, row_placer, last_resort=False)
        blocks = clusters_across_rows(cfg, by_part, placements, row_placer) if cfg.group_far else set()
        placements = row_placer.place_away(placements, skip=blocks)
    if cfg.group_far:
        progress.phase(0.47, 0.49, tr("Placing groups"))
        placements = group_far(ctx, cfg, by_part, placements)
    if row_placer is not None:
        progress.phase(0.49, 0.50, tr("Placing rows of references"))
        placements = row_placer.place_away(placements)
    if cfg.far_search:
        progress.phase(0.50, 0.58, tr("Searching further away"), ticks=True)
        placements = far_search(ctx, cfg, by_part, placements)
    if cfg.push_away:
        progress.phase(0.58, 0.68, tr("Pushing blocking references away"))
        placements = push_away(ctx, cfg, by_part, placements)
    if cfg.relax_on_fail:
        progress.phase(0.68, 0.78, tr("Trying smaller clearances"), ticks=True)
        placements = relaxed_pass(ctx, cfg, by_part, placements)
    if row_placer is not None:
        placements = regroup_rows(ctx, cfg, by_part, placements, row_placer, last_resort=True)
    if cfg.align_labels:
        progress.phase(0.78, 0.80, tr("Aligning references in rows"))
        placements = align_labels(ctx, cfg, by_part, placements)
    if cfg.refine_relpos and cfg.w_relpos > 0:
        progress.phase(0.80, 0.90, tr("Fine-tuning far references"))
        placements = refine_relative_positions(ctx, cfg, by_part, placements)
    placements = second_look(ctx, strategy, by_part, placements)
    if cfg.compact_crowded:
        progress.phase(0.90, 0.92, tr("Rearranging crowded areas"))
        reach = cfg.relpos_radius + 4.0
        placements = compact(ctx, cfg, far_config(cfg) if cfg.far_search else cfg, by_part, placements,
                             lambda by_ref, ref: _neighbours_still_legible(ctx, by_part, by_ref, by_part[ref], reach))
    if cfg.on_fail == "keep":
        progress.phase(0.92, 0.93, tr("Checking for conflicts"))
        placements = resolve_kept_failures(ctx, strategy, {p.ref: p for p in to_place}, placements)
        placements = make_room_for_misleading(ctx, strategy, by_part, placements)

    progress.phase(0.93, 0.97, tr("Checking the result"))
    if len(to_place) <= SMALL_RUN:
        log_choices(ctx, strategy, by_part, placements)
    result = RunResult(placements, skipped, checker.stats,
                       time.perf_counter() - t0, cfg.strategy, duplicates=duplicates)
    result.violations = validate(board, cfg, placements, fixed)
    explain_failures(ctx, strategy, by_part, placements)
    return result


SMALL_RUN = 40


def log_choices(ctx: PlacementContext, strategy, parts: Dict[str, Part],
                placements: List[Placement]) -> None:
    """Small runs (a selection): one line per label, and for labels that did not
    get their best spot, who is in the way of the better ones."""
    for pl in placements:
        part = parts.get(pl.ref)
        if part is None:
            continue
        if not pl.ok:
            log.info("  %s: no spot (%s)", pl.ref, pl.note)
            continue
        line = f"  {pl.ref}: {pl.direction}, {pl.rect.gap_to(part.courtyard):.2f} mm from the part, cost {pl.cost:.2f}"
        if pl.cost > 0.01 and not pl.group and not pl.direction.startswith(("pushed", "moved")):
            try:
                b = explain_failure(ctx, strategy, part, below_cost=pl.cost - 1e-6)
            except Exception:                                      # diagnostics only
                b = []
            if b:
                line += "; better spots blocked by " + blockers_text(b, 4)
        log.info(line)


# English in logs and reports; the dialogs translate them when shown
KIND_LABEL = {"pad": N_("pad"), "via": N_("via"), "silk": N_("silkscreen"), "ref": N_("reference"),
              "mask": N_("mask opening"), "edge": N_("board edge"), "outside_board": N_("off the board"),
              "keepout": N_("keepout"), "courtyard": N_("courtyard"),
              "ambiguous": N_("closer to another part"), "order": N_("order swapped with a neighbour")}
BOARD_LEVEL = {"silk": N_("board silkscreen/text"), "via": N_("via"), "edge": N_("board edge"),
               "outside_board": N_("board edge"), "mask": N_("board mask opening"), "keepout": N_("keepout"),
               "ref": N_("other references"), "pad": N_("pad")}
OWN_PART = N_("the part itself")
LEGIBILITY = N_("rules against mix-ups")


def explain_failure(ctx: PlacementContext, strategy, part: Part,
                    below_cost: Optional[float] = None) -> List[dict]:
    """Who blocks `part`: every candidate spot is checked against everything it
    touches (not just the first hit), grouped by the footprint that owns the
    obstacle. Returns [{"owner", "kinds": {kind: n}, "n"}] with n = number of
    candidate spots that owner blocks, most blocking first. Owner is a
    reference, OWN_PART for the part's own silkscreen, or a board-level label."""
    gen = getattr(strategy, "generator", None)
    if gen is None:
        return []
    cfg = ctx.cfg
    counts: Dict[str, Counter] = {}
    spots: Counter = Counter()
    outline = ctx.board.outline
    edge_in = outline.inflate(-cfg.clearance_for("edge")) if outline is not None else None
    for c in gen.generate(part):
        if below_cost is not None and c.cost >= below_cost:
            continue                      # only the spots that were preferred over the chosen one
        hits = set()
        if edge_in is not None and not edge_in.contains(c.rect):
            hits.add((BOARD_LEVEL["edge"], "outside_board"))
        for orect, ob in ctx.index.query(c.rect.inflate(ctx.checker._reach)):
            if ob.side is not None and ob.side != part.side:
                continue
            kind = ob.kind.value
            if kind in cfg.ignored_kinds or (kind == "ref" and ob.owner == part.ref):
                continue
            if c.rect.intersects(orect, cfg.clearance_for(kind)):
                owner = (OWN_PART if ob.owner == part.ref else ob.owner) or BOARD_LEVEL.get(kind, kind)
                hits.add((owner, kind))
        if not hits and ctx.legibility is not None:
            why = ctx.legibility.check(part, c.rect)
            if why:
                hits.add((LEGIBILITY, why))
        for owner in {o for o, _ in hits}:
            spots[owner] += 1
        for owner, kind in hits:
            counts.setdefault(owner, Counter())[kind] += 1
    return [{"owner": o, "kinds": dict(counts[o].most_common()), "n": n} for o, n in spots.most_common()]


def blockers_text(blockers: List[dict], limit: int = 5) -> str:
    """Short English summary for the log."""
    out = []
    for b in blockers[:limit]:
        kinds = "/".join(KIND_LABEL.get(k, k) for k in b["kinds"])
        out.append(f"{b['owner']} ({kinds})")
    return ", ".join(out) + (" …" if len(blockers) > limit else "")


def explain_failures(ctx: PlacementContext, strategy, parts: Dict[str, Part],
                     placements: List[Placement]) -> None:
    t0 = time.perf_counter()
    n = 0
    todo = [pl for pl in placements if not pl.ok and pl.ref in parts]
    for k, pl in enumerate(todo, 1):
        progress.step(k, len(todo), tr("Analysing unplaced references"))
        pl.blockers = explain_failure(ctx, strategy, parts[pl.ref])
        if pl.blockers:
            pl.note += "; mainly blocked by: " + blockers_text(pl.blockers)
            n += 1
    if n:
        log.info("explained %d unplaced references in %.2fs", n, time.perf_counter() - t0)


def validate(board: BoardModel, cfg: PlacerConfig, placements: List[Placement],
             fixed: List[Part]) -> List[str]:
    """Independent re-check of the final layout (doesn't trust the strategy).

    Placed refs are checked against obstacles, fixed refs, refs that stayed in
    place because they couldn't be placed (on_fail="keep"), and each other.
    Useful as a regression check when writing new strategies.
    """
    problems: List[str] = []
    parts = {p.ref: p for p in board.parts}
    index = build_index(board, fixed)
    if cfg.on_fail == "keep":
        for pl in placements:
            r = None if pl.ok or pl.action in ("hide", "keep_misleading") else kept_rect(parts[pl.ref], cfg)
            if r is not None:
                index.insert(r, Obstacle(r, ObstacleKind.REF, parts[pl.ref].side, pl.ref))
    checker = CollisionChecker(board, cfg, index)
    relaxed = CollisionChecker(board, relaxed_config(cfg), index)
    placed = [pl for pl in placements if pl.ok]
    for pl in placed:
        chk = relaxed if pl.direction.startswith("relaxed") else checker
        why = chk.check(pl.rect, parts[pl.ref].side)
        if why:
            problems.append(f"{pl.ref}: overlaps {why}")
    # legibility of the final layout (every label now in the index)
    if cfg.legibility:
        handles = {pl.ref: index.insert(pl.rect, Obstacle(pl.rect, ObstacleKind.REF, parts[pl.ref].side, pl.ref))
                   for pl in placed}
        leg = LegibilityChecker(board, cfg, index)
        for pl in placed:
            if pl.group:
                leg.groups[pl.ref] = frozenset(pl.group)
            if pl.group_gap is not None:
                leg.group_gap[pl.ref] = pl.group_gap
        for pl in placed:
            index.remove(handles[pl.ref])
            why = leg.check(parts[pl.ref], pl.rect)
            handles[pl.ref] = index.insert(pl.rect, Obstacle(pl.rect, ObstacleKind.REF, parts[pl.ref].side, pl.ref))
            if why:
                problems.append(f"{pl.ref}: label {why}")
    # placed refs against each other (same side only)
    for i, a in enumerate(placed):
        for b in placed[i + 1:]:
            if parts[a.ref].side != parts[b.ref].side:
                continue
            clr = cfg.clearance_for("ref")
            if a.direction.startswith("relaxed") or b.direction.startswith("relaxed"):
                clr = min(clr, cfg.relax_silk)
            if a.rect.intersects(b.rect, clr):
                problems.append(f"{a.ref} overlaps {b.ref}")
    return problems


# ---------------------------------------------------------------------------
# Overlap report for references that are NOT re-placed (e.g. after resizing)
# ---------------------------------------------------------------------------

def overlaps_for(board: BoardModel, cfg: PlacerConfig, rects: Dict[str, Rect]) -> Set[Tuple[str, str, str]]:
    """Actual overlaps (zero clearance) of the given reference rects with
    obstacles and with every other visible reference. Courtyards are ignored
    (references inside a part body are normal). Returns {(ref, kind, other)}."""
    parts = {p.ref: p for p in board.parts}
    index = GridIndex(2.0)
    for ob in board.obstacles:
        if ob.kind != ObstacleKind.COURTYARD:
            index.insert(ob.rect, ob)
    for p in board.parts:
        r = rects.get(p.ref, p.text_rect if p.visible else None)
        if r is not None:
            index.insert(r, Obstacle(r, ObstacleKind.REF, p.side, p.ref))
    ignored = cfg.ignored_kinds
    out: Set[Tuple[str, str, str]] = set()
    for ref, r in rects.items():
        side = parts[ref].side
        if board.outline is not None and not board.outline.contains(r):
            out.add((ref, "outside_board", ""))
        for orect, ob in index.query(r):
            if ob.kind == ObstacleKind.REF and ob.owner == ref:
                continue
            if ob.side is not None and ob.side != side or ob.kind.value in ignored:
                continue
            if r.intersects(orect):
                out.add((ref, ob.kind.value, ob.owner or ""))
    return out


def new_overlaps(board: BoardModel, cfg: PlacerConfig, new_rects: Dict[str, Rect]) -> List[str]:
    """Overlaps that the new rects introduce (ones that already existed with
    the current rects are not reported). Human-readable, one line per ref."""
    old = {ref: board.part_by_ref(ref).text_rect for ref in new_rects
           if board.part_by_ref(ref) is not None and board.part_by_ref(ref).text_rect is not None}
    before = overlaps_for(board, cfg, old)
    after = overlaps_for(board, cfg, new_rects)
    by_ref: Dict[str, List[str]] = {}
    for ref, kind, other in sorted(after - before):
        label = KIND_LABEL.get(kind, kind) + (f" {other}" if other and kind == "ref" else "")
        by_ref.setdefault(ref, [])
        if label not in by_ref[ref]:
            by_ref[ref].append(label)
    return [f"{ref} ({', '.join(v)})" for ref, v in by_ref.items()]
