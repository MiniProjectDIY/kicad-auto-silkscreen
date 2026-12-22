"""Placement strategies. Import new strategy modules here so they register."""

from .base import (  # noqa: F401
    Candidate,
    CollisionChecker,
    LegibilityChecker,
    PlacementContext,
    PlacementStrategy,
    available_strategies,
    get_strategy,
    register,
)
from . import rule_based  # noqa: F401  (registers "rule")
