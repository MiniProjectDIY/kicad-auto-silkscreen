"""Placer configuration. All lengths in mm, angles in degrees.

Load from JSON with `PlacerConfig.load(path)`; unknown keys are rejected so
typos don't silently fall back to defaults. Strategy-specific settings go in
`strategy_options` so new algorithms can add knobs without changing this file.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Dict, List

from .i18n import available


PROJECT_CONFIG_NAME = "auto_silkscreen.json"   # per-project overrides, next to the .kicad_pro
OLD_PROJECT_CONFIG_NAME = "silk_placer.json"   # the same up to version 0.18.1


def read_json(path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: invalid JSON ({e})") from None


def _default_clearance() -> Dict[str, float]:
    # Minimum distance between the reference text bbox and each obstacle kind.
    return {
        "pad": 0.05,
        "via": 0.10,
        "courtyard": -0.25,      # negative: labels may reach this far into a courtyard
        "silk": 0.15,
        "ref": 0.15,
        "mask": 0.15,
        "edge": 0.30,
        "keepout": 0.0,
    }


@dataclass
class PlacerConfig:
    language: str = "en"                # interface language (see i18n.py); plugin-wide, not per project
    strategy: str = "rule"
    order: str = "area_desc"            # see engine.ORDERINGS

    # --- candidate generation (used by the rule strategy) -------------------
    directions: List[str] = field(default_factory=lambda: ["top", "left", "right", "bottom"])
    gap: float = 0.05                   # first ring: distance from courtyard edge
    gap_step: float = 0.20
    fine_step: float = 0.05             # gap step within `fine_range` of the courtyard
    fine_range: float = 0.5
    max_gap: float = 1.50
    slide_step: float = 0.20            # sliding along the chosen edge
    slide_extra: float = 0.0            # allowed slide beyond half the edge length
    legibility: bool = True             # label nearest to its own part, keep neighbours' order
    assoc_tolerance: float = 0.05       # mm slack for the "nearest part" rule
    assoc_labelled_neighbour: bool = True   # a neighbour with its own label right at it doesn't claim
                                            # labels that are nearer to it than to their own part
    place_rows: bool = True             # rows / columns of parts: labels as one strip (see rows.py)
    local_repair: bool = True           # nudge nearby labels to make room for unplaced ones
    group_far: bool = True              # unplaced parts that sit together: one free area, arranged like the parts
    group_companions: bool = True       # ... a placed part in the middle of such a group comes along
    group_link_gap: float = 1.5         # unplaced parts closer than this (mm) form a group
    group_companion_gap: float = 1.0    # a part this close to a group member comes along
    group_max_gap: float = 6.0           # the group's area may be this far from the parts (mm)
    align_labels: bool = True           # parts in a row: labels on the same side (all above / all below ...)
    align_extra_cost: float = 2.5       # ... if that costs no more than this (cost units, see w_*)
    push_away: bool = True              # unplaced refs: move label neighbours further out of the way
    push_max: int = 3                   # ... at most this many labels per move
    far_search: bool = True             # second pass for unplaced refs: further out + corners
    far_max_gap: float = 5.0            # how far that second pass may go (mm)
    compact_crowded: bool = True        # labels far from their part: rearrange that corner (see compact.py)
    max_slide: float = 5.0              # hard cap on sliding (bounds work on big parts)
    orientation: str = "follow"         # "follow" | "auto" | "horizontal" | "keep"
    rotate_directions: bool = True      # follow: vertical parts turn the direction priority
    follow_fallback: bool = False       # follow: if nothing fits, also try the other text direction
    square_ratio: float = 1.35          # follow: courtyard aspect < this = square, horizontal text preferred
    vertical_angle: float = 90.0        # angle used for vertical text (reads bottom→top)

    # --- cost weights (lower is better) -------------------------------------
    w_direction: float = 1.0            # per rank in `directions`
    w_gap: float = 1.5                  # per mm beyond `gap`
    w_slide: float = 0.8                # per mm of sliding
    w_vertical: float = 0.6             # "auto" orientation: penalty for vertical text
    w_square_vertical: float = 4.0      # follow: vertical text on a square part
    w_near: float = 2.0                 # label squeezed against another part (see near_penalty)
    w_relpos: float = 2.0               # per inversion against a neighbour's label (see relpos_*)
    relpos_radius: float = 8.0          # neighbours within this distance (part to part, mm) count
    relpos_min_gap: float = 0.5         # labels this close to their part skip the comparison
    relpos_min_offset: float = 0.5      # offsets smaller than this (mm) on an axis aren't compared
    refine_extra_gap: float = 1.0       # refinement may move a label at most this much further out
    protect_footprints: bool = True     # don't write footprints that KiCad would alter beyond the reference
    refine_relpos: bool = True          # after placing, let far labels re-pick given their neighbours
    relpos_window: float = 3.0          # compare the free spots up to this much costlier than the first
    relpos_candidates: int = 80         # ... but at most this many

    # --- obstacles -----------------------------------------------------------
    clearance: Dict[str, float] = field(default_factory=_default_clearance)
    avoid_vias: bool = True             # false: silkscreen may cover vias (filled/plugged vias)
    pad_include_mask: bool = True       # pads count with their solder mask opening, not just copper
    mask_expansion_min: float = 0.0     # assume at least this mask expansion (fab-added), mm
    ignore_kinds: List[str] = field(default_factory=list)   # e.g. ["courtyard"]
    edge_piece_len: float = 1.0         # discretisation of edge/silk strokes
    max_courtyard_ratio: float = 0.3    # courtyards covering more of the board than this
                                        # (enclosures, shields…) are not used as obstacles

    # --- what to touch -------------------------------------------------------
    sides: List[str] = field(default_factory=lambda: ["top", "bottom"])
    skip_hidden: bool = True            # leave invisible references alone
    skip_locked: bool = False           # leave references of locked footprints alone
    normalize_justify: bool = True      # set moved refs to centre/centre justification
    on_fail: str = "keep"               # "keep" | "hide"  (what to do if unplaceable)
    on_fail_misleading: str = "keep"    # on_fail=keep but the old spot is misleading: "keep" | "hide"
                                        # (keep: stays put, but doesn't push placed neighbours away)
    relax_on_fail: bool = True          # last pass for unplaced refs with relaxed clearances
    relax_courtyard: float = -0.35      # courtyard clearance in that pass (negative = intrusion)
    relax_silk: float = 0.08            # silk / ref clearance in that pass

    # --- reference text size ---------------------------------------------------
    ref_text_height: float = 0.8        # mm
    ref_text_width: float = 0.8         # mm
    ref_text_thickness: float = 0.15    # stroke width, mm
    resize_on_place: bool = False       # also apply the size above when placing

    strategy_options: Dict[str, object] = field(default_factory=dict)

    def __post_init__(self):
        # partial clearance dicts (constructor or JSON) keep the other defaults
        merged = _default_clearance()
        merged.update(self.clearance or {})
        self.clearance = merged

    # ------------------------------------------------------------------------
    def clearance_for(self, kind: str) -> float:
        return float(self.clearance.get(kind, 0.0))

    @property
    def own_overlap(self) -> float:
        """How far a label may reach into the courtyard of its own part: as far
        as into any other (pads and silkscreen are checked separately)."""
        return max(0.0, -self.clearance_for("courtyard"))

    @property
    def ignored_kinds(self) -> set:
        """Obstacle kinds that never block a reference."""
        kinds = set(self.ignore_kinds)
        if not self.avoid_vias:
            kinds.add("via")
        return kinds

    @property
    def max_clearance(self) -> float:
        return max([0.0] + list(self.clearance.values()))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "PlacerConfig":
        known = {f.name for f in fields(cls)}
        unknown = set(d) - known - {"_comment"}
        if unknown:
            raise ValueError(f"Unknown config keys: {sorted(unknown)}")
        cfg = cls(**{k: v for k, v in d.items() if k in known})
        if "clearance" in d:  # merge so partial overrides keep the other defaults
            merged = _default_clearance()
            merged.update(d["clearance"])
            cfg.clearance = merged
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path) -> "PlacerConfig":
        return cls.from_dict(read_json(path))

    @classmethod
    def from_layers(cls, layers: List[dict]) -> "PlacerConfig":
        """Merge partial config dicts, later ones win (nested dicts merge too)."""
        merged: dict = {}
        for layer in layers:
            for k, v in layer.items():
                if isinstance(v, dict) and isinstance(merged.get(k), dict):
                    merged[k] = {**merged[k], **v}
                else:
                    merged[k] = v
        return cls.from_dict(merged)

    def validate(self) -> None:
        if self.language not in available():
            raise ValueError("language must be " + " | ".join(available()))
        if self.orientation not in ("follow", "auto", "horizontal", "keep"):
            raise ValueError("orientation must be follow | auto | horizontal | keep")
        # "fab" (move to the Fab layer) was removed in 0.8.3; old config files keep working
        if self.on_fail == "fab":
            self.on_fail = "keep"
        if self.on_fail_misleading == "fab":
            self.on_fail_misleading = "keep"
        if self.on_fail not in ("keep", "hide"):
            raise ValueError("on_fail must be keep | hide")
        if self.on_fail_misleading not in ("keep", "hide"):
            raise ValueError("on_fail_misleading must be keep | hide")
        if self.gap_step <= 0 or self.slide_step <= 0 or self.fine_step <= 0:
            raise ValueError("gap_step and slide_step must be > 0")
        for s in self.sides:
            if s not in ("top", "bottom"):
                raise ValueError("sides entries must be top | bottom")
        if min(self.ref_text_height, self.ref_text_width, self.ref_text_thickness) <= 0:
            raise ValueError("reference text height, width and thickness must be > 0")

    @property
    def ref_text_size(self):
        """(width, height, thickness) in mm."""
        return (self.ref_text_width, self.ref_text_height, self.ref_text_thickness)
