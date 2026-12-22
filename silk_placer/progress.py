"""Progress reporting for long runs.

The engine calls `phase()` / `step()` / `tick()`; a front end (the wx progress
window in gui.py) registers a handler. Without a handler everything is a
no-op, so tests and the CLI are unaffected. The handler may raise `Cancelled`
(user pressed Cancel); nothing has been written to the board at that point.
"""

from __future__ import annotations

import time
from typing import Callable, Optional


class Cancelled(Exception):
    """The user cancelled the run."""


_handler: Optional[Callable[[float, str], None]] = None
_closer: Optional[Callable[[], None]] = None
_lo, _hi, _text, _ticks = 0.0, 1.0, "", False
_last = 0.0
MIN_INTERVAL = 0.08            # seconds between UI updates


def set_handler(handler: Optional[Callable[[float, str], None]],
                closer: Optional[Callable[[], None]] = None) -> None:
    global _handler, _closer, _lo, _hi, _text, _ticks
    _handler, _closer = handler, closer
    _lo, _hi, _text, _ticks = 0.0, 1.0, "", False


def active() -> bool:
    return _handler is not None


def finish() -> None:
    """Close the progress window (if any), e.g. before showing the result."""
    global _handler, _closer
    closer, _handler, _closer = _closer, None, None
    if closer is not None:
        try:
            closer()
        except Exception:
            pass


def phase(lo: float, hi: float, text: str, ticks: bool = False) -> None:
    """Start a stage covering [lo, hi] of the bar. `ticks`: the placement loop
    inside reports per part (see tick)."""
    global _lo, _hi, _text, _ticks
    _lo, _hi, _text, _ticks = lo, hi, text, ticks
    _emit(lo, text, force=True)


def step(i: int, n: int, text: Optional[str] = None, part: int = 0, parts: int = 1) -> None:
    """Progress inside the current stage: item i of n. For a stage made of
    several rounds, `part` (0-based) of `parts` places this round on the bar."""
    inner = i / n if n else 1.0
    frac = _lo + (_hi - _lo) * (part + inner) / parts
    label = text or _text
    _emit(frac, f"{label}  {i}/{n}" if n > 1 else label)


def tick(i: int, n: int) -> None:
    """Called by the strategy for every placed part; only counts when the
    current stage asked for it."""
    if _ticks:
        step(i, n)


def report(text: str, frac: Optional[float] = None) -> None:
    _emit(_lo if frac is None else frac, text, force=True)


def _emit(frac: float, text: str, force: bool = False) -> None:
    global _last
    if _handler is None:
        return
    now = time.monotonic()
    if not force and now - _last < MIN_INTERVAL:
        return
    _last = now
    _handler(max(0.0, min(1.0, frac)), text)
