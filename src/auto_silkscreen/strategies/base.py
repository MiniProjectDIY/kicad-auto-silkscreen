"""Interfaces shared by all placement strategies.

A strategy receives a `PlacementContext` (board model, config, obstacle index,
collision checker) and an ordered list of parts, and returns one `Placement`
per part. Strategies should call `ctx.commit()` for every accepted placement
so later parts see it as an obstacle; iterative strategies can `ctx.uncommit()`
to rip a placement up again.

To add a new algorithm: subclass `PlacementStrategy`, decorate it with
`@register("name")`, import the module in `strategies/__init__.py`, and select
it with `"strategy": "name"` in the config.
"""

from __future__ import annotations

import math

from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Set, Type

from ..config import PlacerConfig
from ..geometry import Rect
from ..model import BoardModel, Obstacle, ObstacleKind, Part, Placement, Side
from ..spatial import SpatialIndex


NEAR_MARGIN = 0.6          # mm: another part this much further away than the own one no longer matters
EDGE_MARGIN = 0.005        # mm, see CollisionChecker.free_shift
CROWD_GAP = 0.3            # mm: labels closer than this read as one text
CROWD_SHARE = 0.4          # ... cost per such label, as a share of w_near


@dataclass
class Candidate:
    rect: Rect          # text bbox
    angle: float        # absolute text angle
    direction: str
    gap: float
    slide: float
    cost: float = 0.0


class CollisionChecker:
    """Answers: may a reference text occupy `rect` on `side`?"""

    def __init__(self, board: BoardModel, cfg: PlacerConfig, index: SpatialIndex):
        self.board = board
        self.cfg = cfg
        self.index = index
        self.ignored = cfg.ignored_kinds
        self._reach = max(cfg.max_clearance, 0.0) + 0.01
        self._clearance = {k: None if k.value in self.ignored else cfg.clearance_for(k.value)
                           for k in ObstacleKind}             # None: never blocks
        self.stats: Counter = Counter()          # rejection reasons, for reports

    def check(self, rect: Rect, side: Side) -> Optional[str]:
        """Return None if the spot is free, else a short reason string."""
        outline = self.board.outline
        if outline is not None:
            edge = self.cfg.clearance_for("edge")
            if not outline.inflate(-edge).contains(rect):
                return "outside_board"
        for orect, ob in self.index.query(rect.inflate(self._reach)):
            if ob.side is not None and ob.side != side:
                continue
            clearance = self._clearance[ob.kind]
            if clearance is not None and rect.intersects(orect, clearance):
                return ob.kind.value
        return None

    def is_free(self, rect: Rect, side: Side) -> bool:
        reason = self.check(rect, side)
        if reason:
            self.stats[reason] += 1
        return reason is None

    def free_shift(self, rect: Rect, side: Side, axis: str, limit: float) -> Optional[float]:
        """The smallest shift along `axis` ("x" / "y"), at most `limit` either way,
        after which `rect` keeps the clearance to everything. None: there is none.
        The result doesn't touch anything exactly (KiCad's DRC would report that):
        it keeps EDGE_MARGIN, or in a narrower gap is in its middle."""
        blocked = []                                     # shifts at which something is in the way
        horizontal = axis == "x"
        for orect, ob in self.index.query(rect.inflate(self._reach + limit)):
            clearance = self._clearance[ob.kind]
            if clearance is None or (ob.side is not None and ob.side is not side):
                continue
            o = orect.inflate(clearance)
            if (rect.y_overlap(o) if horizontal else rect.x_overlap(o)) <= 1e-9 or o.w <= 0 or o.h <= 0:
                continue
            pair = (o.x0 - rect.x1, o.x1 - rect.x0) if horizontal else (o.y0 - rect.y1, o.y1 - rect.y0)
            if pair[0] < -limit and pair[1] > limit:
                return None                              # in the way at every shift
            blocked.append(pair)
        if not any(a + 1e-9 < 0.0 < b - 1e-9 for a, b in blocked):
            return 0.0
        best, start = None, -math.inf                    # start of the current gap between the blocked ranges
        for a, b in sorted(blocked) + [(math.inf, math.inf)]:
            if a > start:
                margin = min(EDGE_MARGIN, (a - start) / 2)
                s = min(max(0.0, start + margin), a - margin)
                if abs(s) <= limit and (best is None or abs(s) < abs(best)):
                    best = s
            start = max(start, b)
        return best


class LegibilityChecker:
    """Rules that keep a label unambiguous about which part it belongs to.

    association: the label centre must not be closer to another labelled
        part's courtyard than to its own (a label sitting next to a
        neighbour reads as the neighbour's).
    order: for parts stacked vertically (or side by side), labels that line
        up must keep the parts' order: the upper part's label stays above the
        lower part's label, the left part's stays left.
    """

    ORDER_WINDOW = 6.0     # mm around a candidate to look for other labels

    def __init__(self, board: BoardModel, cfg: PlacerConfig, index: SpatialIndex):
        from ..spatial import GridIndex
        self.cfg = cfg
        self.enabled = cfg.legibility
        self.tol = cfg.assoc_tolerance
        self.index = index
        self.parts = {p.ref: p for p in board.parts}
        self.groups: Dict[str, frozenset] = {}      # ref -> refs whose labels were placed as one block
        self.group_gap: Dict[str, float] = {}       # ref -> distance between its strip and the row
        # only parts whose label is (or will be) shown can be confused with
        # parts are measured by their courtyard minus the allowed intrusion,
        # i.e. roughly the body: brushing a neighbour's courtyard margin is
        # allowed and shouldn't count as "closer to the neighbour"
        self.shrink = max(0.0, -cfg.clearance_for("courtyard"))
        self.part_index = GridIndex(2.0)
        for p in board.parts:
            if p.visible and p.courtyard is not None:
                self.part_index.insert(self.body(p), p)

    def body(self, part: Part) -> Rect:
        c = part.courtyard
        s = min(self.shrink, c.w / 2 - 0.01, c.h / 2 - 0.01)
        return c.inflate(-s) if s > 0 else c

    def join(self, refs: Iterable[str], gap: Optional[float] = None) -> None:
        """These labels are placed as one group (`gap`: see `check`)."""
        members = frozenset(refs)
        for r in members:
            self.groups[r] = members
            if gap is not None:
                self.group_gap[r] = gap

    def leave(self, ref: str) -> None:
        """This label is placed on its own again."""
        self.groups.pop(ref, None)
        self.group_gap.pop(ref, None)

    def check(self, part: Part, rect: Rect, ignore: Optional[Set[str]] = None,
              group_gap: Optional[float] = None) -> Optional[str]:
        """`ignore`: parts that are not compared with (a group whose labels are
        arranged like the parts, which are judged as a whole). `group_gap`: the
        label is in a strip this far from its row; that distance counts, because
        a strip is read as a whole."""
        if not self.enabled:
            return None
        mates = self.groups.get(part.ref)
        if mates:
            ignore = set(ignore or ()) | mates
        if group_gap is None:
            group_gap = self.group_gap.get(part.ref)
        return self._association(part, rect, ignore, group_gap) or self._order(part, rect, ignore)

    def _association(self, part: Part, rect: Rect, ignore: Optional[Set[str]] = None,
                     group_gap: Optional[float] = None) -> Optional[str]:
        """Edge gap from the label to its own courtyard vs. to any other
        labelled part: a neighbour clearly closer means the label reads as
        the neighbour's."""
        # own part: its courtyard; neighbours: courtyard minus the allowed
        # intrusion (brushing a neighbour's courtyard margin is fine)
        g_own = rect.gap_to(part.courtyard)
        if group_gap is not None:
            g_own = min(g_own, group_gap)
        if g_own <= self.tol:
            return None
        for crt, other in self.part_index.query(rect.inflate(g_own)):
            if other.ref == part.ref or other.side != part.side or (ignore and other.ref in ignore):
                continue
            g_other = rect.gap_to(crt)
            if g_other + self.tol < g_own and not self._has_own_label(other, g_other):
                return "ambiguous"
        return None

    def _has_own_label(self, other: Part, g_other: float) -> bool:
        """`other` already has its label right at its own courtyard, at least
        as close as the label being checked: that label is then not taken for
        `other`'s. (A neighbour without a label of its own nearby still
        attracts every label that is closer to it than to the real owner.)"""
        if not self.cfg.assoc_labelled_neighbour:
            return False
        c = other.courtyard
        for lrect, ob in self.index.query(c.inflate(g_other + self.tol)):
            if ob.kind != ObstacleKind.REF or ob.owner != other.ref:
                continue
            if lrect.gap_to(c) <= g_other:
                return True
        return False

    def _order(self, part: Part, rect: Rect, ignore: Optional[Set[str]] = None) -> Optional[str]:
        a = part.courtyard
        for lrect, ob in self.index.query(rect.inflate(self.ORDER_WINDOW)):
            if (ob.kind != ObstacleKind.REF or ob.owner == part.ref or ob.side != part.side
                    or (ignore and ob.owner in ignore)):
                continue
            other = self.parts.get(ob.owner)
            if other is None or other.courtyard is None:
                continue
            b = other.courtyard
            # stacked vertically and the labels share a column
            if a.x_overlap(b) > 0 and rect.x_overlap(lrect) > 0 and abs(a.cy - b.cy) > 0.05:
                if (a.cy - b.cy) * (rect.cy - lrect.cy) < 0:
                    return "order"
            # side by side and the labels share a row
            if a.y_overlap(b) > 0 and rect.y_overlap(lrect) > 0 and abs(a.cx - b.cx) > 0.05:
                if (a.cx - b.cx) * (rect.cx - lrect.cx) < 0:
                    return "order"
        return None


@dataclass
class PlacementContext:
    board: BoardModel
    cfg: PlacerConfig
    index: SpatialIndex
    checker: CollisionChecker
    handles: Dict[str, int] = field(default_factory=dict)  # ref -> index handle
    legibility: Optional[LegibilityChecker] = None
    _parts: Optional[Dict[str, Part]] = None

    def part_named(self, ref: str) -> Optional[Part]:
        if self._parts is None:
            self._parts = {p.ref: p for p in self.board.parts}
        return self._parts.get(ref)

    def relative_position_penalty(self, part: Part, rect: Rect) -> float:
        """How badly a label at `rect` mirrors the neighbours' arrangement wrongly.

        For every nearby part N whose label L is already placed: if N lies to
        the right of `part` but L lies to the left of `rect` (or above/below),
        that's an inversion; closer neighbours weigh more. 0 = the labels are
        arranged like the parts. Axes where either offset is tiny don't count.
        """
        cfg = self.cfg
        c = part.courtyard
        r = cfg.relpos_radius
        total = 0.0
        seen = set()
        for lrect, ob in self.index.query(c.inflate(r)):
            if ob.kind != ObstacleKind.REF or ob.owner is None or ob.owner == part.ref or ob.side != part.side:
                continue
            if ob.owner in seen:
                continue
            other = self.part_named(ob.owner)
            if other is None or other.courtyard is None:
                continue
            seen.add(ob.owner)
            n = other.courtyard
            d = math.hypot(n.cx - c.cx, n.cy - c.cy)
            if d > r:
                continue
            w = 1.0 / (1.0 + d / 3.0)
            for dp, dl in ((n.cx - c.cx, lrect.cx - rect.cx), (n.cy - c.cy, lrect.cy - rect.cy)):
                if abs(dp) > cfg.relpos_min_offset and abs(dl) > cfg.relpos_min_offset and dp * dl < 0:
                    total += w
        return total

    def near_penalty(self, part: Part, rect: Rect, ignore: Optional[Set[str]] = None) -> float:
        """Cost of a label that is legal but squeezed in: right against another
        part it looks like that part's label, even if it touches its own part as
        well, and lines of text with no space between them read as one. Counts
        how much of the label faces the other part and how close that is compared
        with the own part. `ignore`: members of the same strip."""
        weight, leg = self.cfg.w_near, self.legibility
        if weight <= 0 or leg is None:
            return 0.0
        g_own = min(rect.gap_to(part.courtyard), 1.0)
        worst = 0.0
        for body, other in leg.part_index.query(rect.inflate(g_own + NEAR_MARGIN)):
            if other.ref == part.ref or other.side != part.side or (ignore and other.ref in ignore):
                continue
            close = 1.0 - max(0.0, rect.gap_to(body) - g_own) / NEAR_MARGIN
            if close > 0:
                facing = max(rect.x_overlap(body) / rect.w, rect.y_overlap(body) / rect.h, 0.0)
                worst = max(worst, close * min(facing, 1.0))
        crowd = 0
        for other, ob in self.index.query(rect.inflate(CROWD_GAP)):
            if (ob.kind == ObstacleKind.REF and ob.side == part.side and ob.owner != part.ref
                    and not (ignore and ob.owner in ignore)):
                if rect.w >= rect.h:                     # lines of text next to each other
                    beside = rect.x_overlap(other) / min(rect.w, other.w)
                else:
                    beside = rect.y_overlap(other) / min(rect.h, other.h)
                crowd += beside > 0.5
        return weight * (worst + CROWD_SHARE * crowd)

    def check(self, part: Part, rect: Rect, ignore: Optional[Set[str]] = None) -> Optional[str]:
        """Collision check plus the legibility rules. None = spot is fine."""
        why = self.checker.check(rect, part.side)
        if why is None and self.legibility is not None:
            why = self.legibility.check(part, rect, ignore)
        return why

    def commit(self, part: Part, placement: Placement) -> None:
        """Register an accepted placement as an obstacle for later parts. A part
        has one label: an earlier position is taken out."""
        self.uncommit(part)
        if placement.ok and placement.rect is not None:
            ob = Obstacle(placement.rect, ObstacleKind.REF, part.side, part.ref)
            self.handles[part.ref] = self.index.insert(placement.rect, ob)

    def uncommit(self, part: Part) -> None:
        h = self.handles.pop(part.ref, None)
        if h is not None:
            self.index.remove(h)


class PlacementStrategy(ABC):
    name: str = "base"

    def __init__(self, cfg: PlacerConfig):
        self.cfg = cfg
        self.options = dict(cfg.strategy_options)

    @abstractmethod
    def place(self, ctx: PlacementContext, parts: List[Part]) -> List[Placement]:
        ...


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_REGISTRY: Dict[str, Type[PlacementStrategy]] = {}


def register(name: str) -> Callable[[Type[PlacementStrategy]], Type[PlacementStrategy]]:
    def deco(cls: Type[PlacementStrategy]) -> Type[PlacementStrategy]:
        cls.name = name
        _REGISTRY[name] = cls
        return cls
    return deco


def get_strategy(name: str) -> Type[PlacementStrategy]:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise ValueError(f"Unknown strategy '{name}'. Available: {sorted(_REGISTRY)}") from None


def available_strategies() -> List[str]:
    return sorted(_REGISTRY)


def summarize_reasons(reasons: Iterable[str]) -> str:
    c = Counter(reasons)
    return ", ".join(f"{k}×{v}" for k, v in c.most_common(3))
