"""Spatial index for obstacle queries.

`SpatialIndex` is the interface the rest of the code relies on; `GridIndex`
is a simple uniform-grid implementation that is plenty fast for boards with a
few thousand items. Swap in an R-tree later without touching the strategies.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Protocol, Tuple

from .geometry import Rect


class SpatialIndex(Protocol):
    def insert(self, rect: Rect, item: Any) -> int: ...
    def remove(self, handle: int) -> None: ...
    def query(self, rect: Rect) -> List[Tuple[Rect, Any]]: ...


class GridIndex:
    """Uniform grid. Items spanning more than `max_cells` cells go to a
    separate list that is scanned linearly, so one huge or bogus rectangle
    can't explode memory or insertion time."""

    def __init__(self, cell: float = 2.0, max_cells: int = 4096):
        self.cell = cell
        self.max_cells = max_cells
        self._cells: Dict[Tuple[int, int], Dict[int, tuple]] = {}
        self._items: Dict[int, Tuple[Rect, Any]] = {}
        self._big: List[int] = []
        self._next = 0

    def _span(self, r: Rect):
        c = self.cell
        return (math.floor(r.x0 / c), math.floor(r.x1 / c),
                math.floor(r.y0 / c), math.floor(r.y1 / c))

    def _is_big(self, r: Rect) -> bool:
        i0, i1, j0, j1 = self._span(r)
        return (i1 - i0 + 1) * (j1 - j0 + 1) > self.max_cells

    def _keys(self, r: Rect):
        i0, i1, j0, j1 = self._span(r)
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                yield (i, j)

    def insert(self, rect: Rect, item: Any) -> int:
        h = self._next
        self._next += 1
        self._items[h] = (rect, item)
        if self._is_big(rect):
            self._big.append(h)
        else:
            entry = (rect.x0, rect.y0, rect.x1, rect.y1, (rect, item))
            for k in self._keys(rect):
                self._cells.setdefault(k, {})[h] = entry
        return h

    def remove(self, handle: int) -> None:
        entry = self._items.pop(handle, None)
        if entry is None:
            return
        if handle in self._big:
            self._big.remove(handle)
            return
        for k in self._keys(entry[0]):
            self._cells.get(k, {}).pop(handle, None)

    def query(self, rect: Rect) -> List[Tuple[Rect, Any]]:
        """Items that overlap `rect`. Called millions of times in a run, hence
        the plain comparisons (the same test as Rect.intersects)."""
        if self._is_big(rect):  # huge query rectangle: just scan everything
            return [(r, item) for r, item in self._items.values() if r.intersects(rect)]
        eps = 1e-9
        x0, y0, x1, y1 = rect.x0 + eps, rect.y0 + eps, rect.x1 - eps, rect.y1 - eps
        i0, i1, j0, j1 = self._span(rect)
        found: Dict[int, Tuple[Rect, Any]] = {}
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                cell = self._cells.get((i, j))
                if cell:
                    for h, (a0, b0, a1, b1, hit) in cell.items():
                        if a0 < x1 and x0 < a1 and b0 < y1 and y0 < b1:
                            found[h] = hit
        out = list(found.values())
        for h in self._big:
            if self._items[h][0].intersects(rect):
                out.append(self._items[h])
        return out

    @property
    def big_count(self) -> int:
        return len(self._big)

    def __len__(self) -> int:
        return len(self._items)
