"""KiCad-independent board model.

Everything the placement algorithms see lives here. `kicad_io` builds a
`BoardModel` from a live KiCad board; `BoardModel.to_json/from_json` lets you
save that as a snapshot and iterate on algorithms offline without KiCad.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

from .geometry import Rect, rotate_vec, rotated_extents

SNAPSHOT_VERSION = 1


class Side(str, Enum):
    TOP = "top"
    BOTTOM = "bottom"


class ObstacleKind(str, Enum):
    PAD = "pad"              # copper pads (SMD on their side, THT/NPTH on both)
    VIA = "via"
    COURTYARD = "courtyard"  # other parts' courtyards (≈ component bodies)
    SILK = "silk"            # existing silkscreen graphics/text that won't move
    REF = "ref"              # reference designators already placed / fixed
    MASK = "mask"            # explicit solder-mask openings (non-pad)
    EDGE = "edge"            # board edge / cut-outs, as small stroke pieces
    KEEPOUT = "keepout"      # user-defined no-silk areas (future: rule areas)


@dataclass
class Obstacle:
    rect: Rect
    kind: ObstacleKind
    side: Optional[Side] = None      # None = affects both sides
    owner: Optional[str] = None      # reference of the owning footprint, if any

    def to_dict(self) -> dict:
        return {"rect": self.rect.to_list(), "kind": self.kind.value,
                "side": self.side.value if self.side else None, "owner": self.owner}

    @classmethod
    def from_dict(cls, d: dict) -> "Obstacle":
        return cls(Rect.from_list(d["rect"]), ObstacleKind(d["kind"]),
                   Side(d["side"]) if d.get("side") else None, d.get("owner"))


@dataclass
class Part:
    """A footprint whose reference designator may be (re)placed."""
    ref: str
    uid: str                          # KIID of the footprint, used to write back
    side: Side
    position: tuple                   # footprint anchor (mm)
    orientation: float                # footprint rotation (deg)
    courtyard: Rect                   # courtyard bbox (or a fallback, see kicad_io)
    text_w: float                     # reference text extents at angle 0 (mm)
    text_h: float
    text_offset: tuple = (0.0, 0.0)   # bbox-centre minus text position, at angle 0
    text_angle: float = 0.0           # current absolute text angle (deg)
    text_rect: Optional[Rect] = None  # current reference bbox on the board
    visible: bool = True
    locked: bool = False
    meta: Dict[str, object] = field(default_factory=dict)

    def text_size_at(self, angle: float) -> tuple:
        return rotated_extents(self.text_w, self.text_h, angle)

    def anchor_for_center(self, cx: float, cy: float, angle: float) -> tuple:
        """Text `position` that puts the text bbox centre at (cx, cy)."""
        ox, oy = rotate_vec(self.text_offset[0], self.text_offset[1], angle)
        return (cx - ox, cy - oy)

    def to_dict(self) -> dict:
        return {
            "ref": self.ref, "uid": self.uid, "side": self.side.value,
            "position": list(self.position), "orientation": self.orientation,
            "courtyard": self.courtyard.to_list(),
            "text_w": self.text_w, "text_h": self.text_h,
            "text_offset": list(self.text_offset), "text_angle": self.text_angle,
            "text_rect": self.text_rect.to_list() if self.text_rect else None,
            "visible": self.visible, "locked": self.locked, "meta": self.meta,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Part":
        return cls(
            ref=d["ref"], uid=d["uid"], side=Side(d["side"]),
            position=tuple(d["position"]), orientation=float(d["orientation"]),
            courtyard=Rect.from_list(d["courtyard"]),
            text_w=float(d["text_w"]), text_h=float(d["text_h"]),
            text_offset=tuple(d.get("text_offset", (0.0, 0.0))),
            text_angle=float(d.get("text_angle", 0.0)),
            text_rect=Rect.from_list(d["text_rect"]) if d.get("text_rect") else None,
            visible=bool(d.get("visible", True)), locked=bool(d.get("locked", False)),
            meta=dict(d.get("meta", {})),
        )


@dataclass
class BoardModel:
    parts: List[Part]
    obstacles: List[Obstacle]
    outline: Optional[Rect] = None
    name: str = ""

    def part_by_ref(self, ref: str) -> Optional[Part]:
        return next((p for p in self.parts if p.ref == ref), None)

    def duplicate_refs(self) -> Dict[str, int]:
        """Designators that more than one part has, with the number of these parts."""
        return {ref: n for ref, n in Counter(p.ref for p in self.parts).items() if n > 1}

    def parts_by_ref(self) -> Dict[str, Part]:
        """Without the parts that share a designator, which would be mixed up."""
        duplicates = self.duplicate_refs()
        return {p.ref: p for p in self.parts if p.ref not in duplicates}

    def to_json(self, path) -> None:
        data = {
            "version": SNAPSHOT_VERSION, "name": self.name,
            "outline": self.outline.to_list() if self.outline else None,
            "parts": [p.to_dict() for p in self.parts],
            "obstacles": [o.to_dict() for o in self.obstacles],
        }
        Path(path).write_text(json.dumps(data, indent=1), encoding="utf-8")

    @classmethod
    def from_json(cls, path) -> "BoardModel":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            parts=[Part.from_dict(p) for p in data["parts"]],
            obstacles=[Obstacle.from_dict(o) for o in data["obstacles"]],
            outline=Rect.from_list(data["outline"]) if data.get("outline") else None,
            name=data.get("name", ""),
        )


@dataclass
class Placement:
    """Result for one part. `ok=False` means no valid spot was found."""
    ref: str
    uid: str
    ok: bool
    rect: Optional[Rect] = None       # final text bbox
    angle: float = 0.0                # absolute text angle
    anchor: Optional[tuple] = None    # text position to write back to KiCad
    direction: str = ""
    cost: float = 0.0
    note: str = ""                    # e.g. dominant rejection reason when ok=False
    action: str = ""                  # ok=False only: "" (= cfg.on_fail) | "hide" | "keep_misleading"
    group: tuple = ()                 # refs placed together with this one (see rows.py, engine.group_far)
    group_gap: Optional[float] = None # strips only: distance between the labels and their row of parts
    blockers: list = field(default_factory=list)   # ok=False only: see engine.explain_failure
                                      # keep_misleading: left in place, not treated as an obstacle
