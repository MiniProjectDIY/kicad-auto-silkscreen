"""Synthetic test board, built directly as a BoardModel (no KiCad needed).

    python tests/synth_board.py demo_board.json
    python -m auto_silkscreen --from-snapshot demo_board.json --preview demo.svg
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from auto_silkscreen.geometry import Rect, polyline_pieces  # noqa: E402
from auto_silkscreen.model import BoardModel, Obstacle, ObstacleKind, Part, Side  # noqa: E402

TEXT_H = 0.8          # text height (mm)
CHAR_W = 0.72         # rough advance per char at 0.8 mm
PEN = 0.15


class Builder:
    def __init__(self, w: float, h: float):
        self.outline = Rect(0, 0, w, h)
        self.parts: List[Part] = []
        self.obs: List[Obstacle] = []
        corners = [(0, 0), (w, 0), (w, h), (0, h)]
        for r in polyline_pieces(corners, 0.1, closed=True):
            self.obs.append(Obstacle(r, ObstacleKind.EDGE))

    def _part(self, ref, side, pos, rot, courtyard: Rect, pads: List[Rect], tht=False):
        tw = len(ref) * CHAR_W + PEN
        th = TEXT_H + PEN
        # text currently sits on the part centre (as after "Update PCB from schematic")
        self.parts.append(Part(ref=ref, uid=f"uid-{ref}", side=side, position=pos, orientation=rot,
                               courtyard=courtyard, text_w=tw, text_h=th,
                               text_rect=Rect.from_center(pos[0], pos[1], tw, th)))
        self.obs.append(Obstacle(courtyard, ObstacleKind.COURTYARD, side, ref))
        for p in pads:
            self.obs.append(Obstacle(p, ObstacleKind.PAD, None if tht else side, ref))

    def chip(self, ref, x, y, rot=0, pkg="0402", side=Side.TOP):
        dims = {"0402": (0.48, 0.5, 0.55, 1.86, 0.94),
                "0603": (0.775, 0.8, 0.95, 2.96, 1.46),
                "0805": (0.95, 1.0, 1.45, 3.4, 1.9)}[pkg]
        off, pw, ph, cw, ch = dims
        if rot % 180:
            pads = [Rect.from_center(x, y - off, ph, pw), Rect.from_center(x, y + off, ph, pw)]
            crt = Rect.from_center(x, y, ch, cw)
        else:
            pads = [Rect.from_center(x - off, y, pw, ph), Rect.from_center(x + off, y, pw, ph)]
            crt = Rect.from_center(x, y, cw, ch)
        self._part(ref, side, (x, y), rot, crt, pads)

    def qfn(self, ref, x, y, n_side=8, body=5.0, pitch=0.5):
        pads = []
        span = (n_side - 1) * pitch
        for i in range(n_side):
            t = -span / 2 + i * pitch
            e = body / 2 - 0.2
            pads += [Rect.from_center(x + t, y - e, 0.25, 0.7), Rect.from_center(x + t, y + e, 0.25, 0.7),
                     Rect.from_center(x - e, y + t, 0.7, 0.25), Rect.from_center(x + e, y + t, 0.7, 0.25)]
        pads.append(Rect.from_center(x, y, 3.4, 3.4))
        self._part(ref, Side.TOP, (x, y), 0, Rect.from_center(x, y, body + 1.2, body + 1.2), pads)
        # pin-1 dot + body corner marks on silkscreen
        self.obs.append(Obstacle(Rect.from_center(x - body / 2 - 0.5, y - body / 2 - 0.5, 0.3, 0.3),
                                 ObstacleKind.SILK, Side.TOP, ref))

    def soic8(self, ref, x, y, rot=0):
        pads = []
        for i in range(4):
            t = -1.905 + i * 1.27
            if rot % 180:
                pads += [Rect.from_center(x + t, y - 2.7, 0.6, 1.5), Rect.from_center(x + t, y + 2.7, 0.6, 1.5)]
            else:
                pads += [Rect.from_center(x - 2.7, y + t, 1.5, 0.6), Rect.from_center(x + 2.7, y + t, 1.5, 0.6)]
        crt = Rect.from_center(x, y, 7.4, 5.4) if rot % 180 == 0 else Rect.from_center(x, y, 5.4, 7.4)
        self._part(ref, Side.TOP, (x, y), rot, crt, pads)

    def header(self, ref, x, y, cols=5, rows=2, pitch=2.54):
        pads = []
        for c in range(cols):
            for r in range(rows):
                pads.append(Rect.from_center(x + c * pitch, y + r * pitch, 1.7, 1.7))
        crt = Rect(x - 1.33, y - 1.33, x + (cols - 1) * pitch + 1.33, y + (rows - 1) * pitch + 1.33)
        self._part(ref, Side.TOP, (x, y), 0, crt, pads, tht=True)
        # body outline on silkscreen, as stroke pieces
        body = crt.inflate(-0.1)
        pts = [(body.x0, body.y0), (body.x1, body.y0), (body.x1, body.y1), (body.x0, body.y1)]
        for r in polyline_pieces(pts, 0.12, closed=True):
            self.obs.append(Obstacle(r, ObstacleKind.SILK, Side.TOP, ref))

    def via(self, x, y, d=0.6):
        self.obs.append(Obstacle(Rect.from_center(x, y, d, d), ObstacleKind.VIA))

    def build(self, name="synthetic") -> BoardModel:
        return BoardModel(self.parts, self.obs, self.outline, name)


def make_board() -> BoardModel:
    b = Builder(42, 30)
    # MCU with tight decoupling around it
    b.qfn("U1", 13, 13)
    b.chip("C1", 13, 8.2, 0)
    b.chip("C2", 16.6, 8.2, 0)
    b.chip("C3", 18.0, 11.5, 90)
    b.chip("C4", 18.0, 14.6, 90)
    b.chip("C5", 13, 17.8, 0)
    b.chip("C6", 9.6, 17.8, 0)
    b.chip("C7", 8.0, 13.0, 90)
    b.chip("C8", 8.0, 10.0, 90)
    for i, (vx, vy) in enumerate([(10.5, 8.2), (15.3, 8.2), (18.0, 16.6), (11.2, 17.8), (8.0, 15.0)]):
        b.via(vx, vy)
    # regulator + resistor row
    b.soic8("U2", 30, 8, 0)
    b.chip("R1", 24.5, 5.0, 0, "0603")
    b.chip("R2", 24.5, 7.0, 0, "0603")
    b.chip("R3", 24.5, 9.0, 0, "0603")
    b.chip("R4", 24.5, 11.0, 0, "0603")
    for i in range(6):  # dense 0402 row, 1.2 mm pitch
        b.chip(f"R{10 + i}", 24 + i * 2.0, 15.5, 90)
    # connector near the board edge
    b.header("J1", 28, 24.5)
    b.chip("C10", 38.5, 21.0, 90, "0805")
    # isolated part: should simply go on top
    b.chip("D1", 5, 4, 0, "0805")
    # silkscreen logo blocking an area
    b.obs.append(Obstacle(Rect(2, 22, 9, 27), ObstacleKind.SILK, Side.TOP))
    # parts on the bottom side under U1
    b.chip("C20", 12, 13, 0, "0402", side=Side.BOTTOM)
    b.chip("C21", 14.5, 13, 0, "0402", side=Side.BOTTOM)
    return b.build()


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "demo_board.json"
    make_board().to_json(out)
    print("wrote", out)
