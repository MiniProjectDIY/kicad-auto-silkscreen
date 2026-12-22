"""Automatic silkscreen reference-designator placement for KiCad (IPC API)."""

__version__ = "0.19.0"

from .config import PlacerConfig  # noqa: F401
from .engine import run  # noqa: F401
from .model import BoardModel, Obstacle, ObstacleKind, Part, Placement, Side  # noqa: F401
