"""Read a live KiCad board into a `BoardModel` and write placements back.

Uses the official IPC API (`kicad-python`, module `kipy`), so it needs
KiCad 9.0.1+ with Preferences → Plugins → "Enable KiCad API server" turned on.
kipy is imported lazily: the rest of the package works without it (offline
snapshots, tests).

Every KiCad call that can fail on older versions has a geometric fallback, so
a partial API never stops the run; it only makes boxes a bit less precise.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .api_owner import other_kicad
from .config import PlacerConfig
from .geometry import (Rect, arc_points, circle_points, polyline_pieces, rotate_vec,
                       rotated_extents, segment_pieces)
from .i18n import tr
from .model import BoardModel, Obstacle, ObstacleKind, Part, Placement, Side

log = logging.getLogger(__name__)


def _mm(v: int) -> float:
    return v / 1_000_000.0


def _pt(v) -> Tuple[float, float]:
    return (_mm(v.x), _mm(v.y))


# kipy waits 2 s by default, but closing a commit on a real board can take KiCad longer
ANSWER_TIMEOUT_MS = 60_000
QUICK_TIMEOUT_MS = 2_000             # for things that can do without KiCad, like the menu header


def connect(socket_path: Optional[str] = None, token: Optional[str] = None, timeout_ms: int = ANSWER_TIMEOUT_MS):
    from kipy import KiCad
    other = other_kicad(socket_path or os.environ.get("KICAD_API_SOCKET"))
    if other:
        raise RuntimeError(tr("Another KiCad process (PID {pid}) holds the connection that plugins use, so this "
                              "KiCad can't be reached.\n\nIf a second KiCad is open, close it. If not, it is left "
                              "over from an earlier session: end PID {pid} in Task Manager → Details. "
                              "Then restart KiCad.", pid=other))
    tolerate_unknown_items()
    return KiCad(socket_path=socket_path, kicad_token=token, client_name="auto-silkscreen", timeout_ms=timeout_ms)


# ---------------------------------------------------------------------------
# Item types newer than the installed kicad-python
# ---------------------------------------------------------------------------

_UNKNOWN_TYPES: Dict[str, type] = {}         # type_url -> message class made up for it


def tolerate_unknown_items() -> None:
    """Let kipy read boards containing item types it has no class for.

    KiCad adds item types in patch releases (10.0.7: ReferencePoint, inside
    footprints), and kipy raises NotImplementedError for the whole board on the
    first one it doesn't know. The plugin's environment keeps the kipy it was
    created with, so a KiCad update alone is enough to trigger this.

    Unknown items are kept, not skipped: a footprint written back as a whole
    must still contain them, or KiCad would delete them. They become messages
    without any declared field, which protobuf passes through byte for byte."""
    try:
        from kipy import board_types
        from kipy.util import proto as kproto
        from kipy.wrapper import Wrapper
        urls, wrappers = kproto._any_urls, board_types._proto_to_object
    except (ImportError, AttributeError) as e:
        log.debug("cannot make kipy tolerate unknown item types: %s", e)
        return
    if isinstance(urls, _TolerantTypes):
        return

    class UnknownItem(Wrapper):
        def __init__(self, proto=None, proto_ref=None):
            self._proto = proto_ref if proto_ref is not None else proto

        def __repr__(self) -> str:
            return f"UnknownItem({self._proto.DESCRIPTOR.full_name})"

    kproto._any_urls = _TolerantTypes(urls, wrappers, UnknownItem)


class _TolerantTypes(dict):
    """kipy's type_url -> message class table, making up classes for missing entries."""

    def __init__(self, urls, wrappers, unknown_item):
        super().__init__(urls)
        self._wrappers, self._unknown_item = wrappers, unknown_item

    def get(self, url, default=None):
        cls = super().get(url)
        if cls is not None:
            return cls
        try:
            cls = _message_class(url.rsplit("/", 1)[-1])
        except Exception as e:
            log.debug("no stand-in for %s: %s", url, e)
            return default                              # kipy raises its usual error
        log.info("%s is newer than the installed kicad-python; kept as is", url.rsplit(".", 1)[-1])
        self[url] = _UNKNOWN_TYPES[url] = cls
        self._wrappers.setdefault(cls, self._unknown_item)
        return cls


def _message_class(full_name: str):
    """Message class for `full_name`, declared without fields if nothing defines it.
    It goes in the default pool, where MessageToDict looks up packed items."""
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    pool = descriptor_pool.Default()
    try:
        descriptor = pool.FindMessageTypeByName(full_name)
    except KeyError:
        package, _, name = full_name.rpartition(".")
        fd = descriptor_pb2.FileDescriptorProto(name=f"auto_silkscreen/unknown/{full_name}.proto",
                                                package=package, syntax="proto3")
        fd.message_type.add(name=name)
        pool.AddSerializedFile(fd.SerializeToString())
        descriptor = pool.FindMessageTypeByName(full_name)
    return message_factory.GetMessageClass(descriptor)


# ---------------------------------------------------------------------------
# Shape → rectangles
# ---------------------------------------------------------------------------

def shape_rects(shape, piece_len: float = 1.0, as_outline: bool = False) -> List[Rect]:
    """Approximate a kipy board shape by small rectangles.

    Stroked shapes become chains of pieces; filled shapes become one bbox.
    `as_outline=True` forces the stroked treatment (used for board edges).
    """
    from kipy.board_types import (BoardArc, BoardBezier, BoardCircle, BoardPolygon,
                                  BoardRectangle, BoardSegment)

    width = max(_mm(shape.attributes.stroke.width), 0.05)
    filled = (not as_outline) and _is_filled(shape)

    if isinstance(shape, BoardSegment):
        return list(segment_pieces(_pt(shape.start), _pt(shape.end), width, piece_len))

    if isinstance(shape, BoardRectangle):
        (x0, y0), (x1, y1) = _pt(shape.top_left), _pt(shape.bottom_right)
        if filled:
            return [Rect.from_points([(x0, y0), (x1, y1)]).inflate(width / 2)]
        return list(polyline_pieces([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], width, True, piece_len))

    if isinstance(shape, BoardCircle):
        c = _pt(shape.center)
        rp = _pt(shape.radius_point)
        r = ((rp[0] - c[0]) ** 2 + (rp[1] - c[1]) ** 2) ** 0.5
        if filled:
            return [Rect(c[0] - r, c[1] - r, c[0] + r, c[1] + r).inflate(width / 2)]
        return list(polyline_pieces(circle_points(c, r), width, True, piece_len))

    if isinstance(shape, BoardArc):
        pts = arc_points(_pt(shape.start), _pt(shape.mid), _pt(shape.end))
        return list(polyline_pieces(pts, width, False, piece_len))

    if isinstance(shape, BoardPolygon):
        out: List[Rect] = []
        for poly in shape.polygons:
            pts = _polyline_points(poly.outline)
            if not pts:
                continue
            if filled:
                out.append(Rect.from_points(pts).inflate(width / 2))
            else:
                out += list(polyline_pieces(pts, width, True, piece_len))
        return out

    if isinstance(shape, BoardBezier):  # control-point hull: conservative
        pts = [_pt(shape.start), _pt(shape.control1), _pt(shape.control2), _pt(shape.end)]
        return [Rect.from_points(pts).inflate(width / 2)]

    log.debug("unhandled shape type %s", type(shape).__name__)
    return []


def _is_filled(shape) -> bool:
    try:
        return bool(shape.attributes.fill.filled)
    except Exception:
        return False


def _polyline_points(polyline) -> List[Tuple[float, float]]:
    pts = []
    for node in polyline.nodes:
        if node.has_point:
            pts.append(_pt(node.point))
        elif node.has_arc:
            a = node.arc
            pts += arc_points(_pt(a.start), _pt(a.mid), _pt(a.end))
    return pts


# ---------------------------------------------------------------------------
# Text measurement
# ---------------------------------------------------------------------------

def shapes_bbox(compound, pen_fallback: float) -> Optional[Rect]:
    """Ink bounding box of a kipy CompoundShape (stroke widths included)."""
    from kipy.common_types import Arc, Bezier, Circle, Polygon, Rectangle, Segment
    out: Optional[Rect] = None
    for sh in compound.shapes:
        try:
            w = _mm(sh.attributes.stroke.width)
        except Exception:
            w = 0.0
        half = (w if w > 0 else pen_fallback) / 2
        r: Optional[Rect] = None
        if isinstance(sh, Segment):
            r = Rect.from_points([_pt(sh.start), _pt(sh.end)]).inflate(half)
        elif isinstance(sh, Arc):
            r = Rect.from_points(arc_points(_pt(sh.start), _pt(sh.mid), _pt(sh.end))).inflate(half)
        elif isinstance(sh, Circle):
            c, rp = _pt(sh.center), _pt(sh.radius_point)
            rad = ((rp[0] - c[0]) ** 2 + (rp[1] - c[1]) ** 2) ** 0.5
            r = Rect(c[0] - rad, c[1] - rad, c[0] + rad, c[1] + rad).inflate(half)
        elif isinstance(sh, Rectangle):
            r = Rect.from_points([_pt(sh.top_left), _pt(sh.bottom_right)]).inflate(half)
        elif isinstance(sh, Polygon):                      # outline (TrueType) fonts
            pts = [p for poly in sh.polygons for p in _polyline_points(poly.outline)]
            r = Rect.from_points(pts) if pts else None
        elif isinstance(sh, Bezier):
            r = Rect.from_points([_pt(sh.start), _pt(sh.control1), _pt(sh.control2),
                                  _pt(sh.end)]).inflate(half)
        if r is not None:
            out = r if out is None else out.union(r)
    return out


class TextMeasurer:
    """Measures text at the origin, angle 0, so results don't depend on how the
    API reports absolute positions. Returns (w, h, offset_x, offset_y) in mm,
    where offset = bbox centre − text anchor.

    Uses the actual glyph strokes (GetTextAsShapes), i.e. the ink that KiCad's
    silkscreen DRC checks. GetTextExtents is only a fallback: it returns the
    layout box, which includes the font's full line height (descenders, accents)
    and is much bigger than the ink, e.g. 1.46 mm tall for 0.8 mm text."""

    def __init__(self, kicad):
        self.kicad = kicad
        self.api_ok = kicad is not None
        self.fallbacks = 0
        self.layout_box = 0          # times we had to use GetTextExtents

    def measure(self, board_text, center_justify: bool = False,
                size: Optional[Tuple[float, float, float]] = None):
        from kipy.geometry import Vector2
        from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment

        t = board_text.as_text()          # Text(proto) copies, the board item stays untouched
        t.position = Vector2.from_xy(0, 0)
        t.attributes.angle = 0.0
        if size is not None:                      # (width, height, thickness) mm
            set_text_size(t.attributes, size)
        if center_justify:
            t.attributes.horizontal_alignment = HorizontalAlignment.HA_CENTER
            t.attributes.vertical_alignment = VerticalAlignment.VA_CENTER

        if self.api_ok:
            try:
                compound = self.kicad.get_text_as_shapes(t)[0]
                r = shapes_bbox(compound, _mm(t.attributes.stroke_width))
                if r is not None and r.w > 0 and r.h > 0:
                    return (r.w, r.h, r.cx, r.cy)
            except Exception as e:
                log.debug("get_text_as_shapes failed: %s", e)
            try:
                box = self.kicad.get_text_extents(t)
                w, h = _mm(box.size.x), _mm(box.size.y)
                if w > 0 and h > 0:
                    self.layout_box += 1
                    return (w, h, _mm(box.pos.x) + w / 2, _mm(box.pos.y) + h / 2)
            except Exception as e:  # older KiCad or transient error
                log.debug("get_text_extents failed: %s", e)
        self.fallbacks += 1
        return self._estimate(t)

    @staticmethod
    def _estimate(t):
        """Rough stroke-font ink estimate, used only if the API can't measure."""
        from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment
        a = t.attributes
        n = max(len(t.value), 1)
        sx, sy = _mm(a.size.x) or 1.0, _mm(a.size.y) or 1.0
        pen = _mm(a.stroke_width) or sy * 0.15
        w = n * sx * 0.9 + pen
        h = sy + pen
        ox = {HorizontalAlignment.HA_LEFT: w / 2, HorizontalAlignment.HA_RIGHT: -w / 2}.get(
            a.horizontal_alignment, 0.0)
        oy = {VerticalAlignment.VA_TOP: h / 2, VerticalAlignment.VA_BOTTOM: -h / 2}.get(
            a.vertical_alignment, 0.0)
        return (w, h, ox, oy)

    def rect_on_board(self, board_text,
                      size: Optional[Tuple[float, float, float]] = None) -> Rect:
        """Board bbox of the text as it is, or as it would be with `size`
        (same anchor, angle and justification)."""
        w, h, ox, oy = self.measure(board_text, size=size)
        angle = board_text.attributes.angle
        px, py = _pt(board_text.position)
        dx, dy = rotate_vec(ox, oy, angle)
        rw, rh = rotated_extents(w, h, angle)
        return Rect.from_center(px + dx, py + dy, rw, rh)


# ---------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------

class KiCadReader:
    def __init__(self, kicad, board, cfg: PlacerConfig):
        self.kicad = kicad
        self.board = board
        self.cfg = cfg
        self.measurer = TextMeasurer(kicad)
        self.footprints: Dict[str, object] = {}   # uid -> FootprintInstance

    def read(self) -> BoardModel:
        from kipy.proto.board.board_types_pb2 import BoardLayer as L

        cfg = self.cfg
        parts: List[Part] = []
        obstacles: List[Obstacle] = []
        pad_items: List[tuple] = []          # (pad, side, ref, uid of the footprint, mask margin, mask openings)
        board_mask = self._board_mask_expansion() if cfg.pad_include_mask else 0.0
        mask_stats = {"override": 0, "tented": 0, "mask_layers_seen": 0}

        silk = {L.BL_F_SilkS: Side.TOP, L.BL_B_SilkS: Side.BOTTOM}
        mask = {L.BL_F_Mask: Side.TOP, L.BL_B_Mask: Side.BOTTOM}

        for fp in self.board.get_footprints():
            uid = fp.id.value
            self.footprints[uid] = fp
            side = Side.BOTTOM if fp.layer == L.BL_B_Cu else Side.TOP
            ref_field = fp.reference_field
            ref = ref_field.text.value
            crt_layer = L.BL_B_CrtYd if side == Side.BOTTOM else L.BL_F_CrtYd

            # courtyard + footprint silkscreen
            crt_rects: List[Rect] = []
            for sh in fp.definition.shapes:
                if sh.layer == crt_layer:
                    crt_rects += shape_rects(sh, cfg.edge_piece_len, as_outline=True)
                elif sh.layer in silk:
                    for r in shape_rects(sh, cfg.edge_piece_len):
                        obstacles.append(Obstacle(r, ObstacleKind.SILK, silk[sh.layer], ref))

            # pads (bboxes fetched in one batch below)
            fp_pads = list(fp.definition.pads)
            fp_mask = self._footprint_mask_override(fp) if cfg.pad_include_mask else None
            for pad in fp_pads:
                margin = (self._pad_mask_margin(pad, fp_mask, board_mask, mask_stats)
                          if cfg.pad_include_mask else 0.0)
                pside = self._pad_side(pad, side)
                pad_items.append((pad, pside, ref, uid, margin, self._mask_openings(pad, pside, mask_stats)))

            # other visible texts/fields of this footprint on silkscreen
            for t in self._footprint_silk_texts(fp, silk):
                obstacles.append(Obstacle(self.measurer.rect_on_board(t), ObstacleKind.SILK,
                                          silk[t.layer], ref))

            courtyard = Rect.union_all(crt_rects)
            parts.append(self._make_part(fp, ref, uid, side, courtyard, fp_pads, silk))

        # pads
        pad_boxes = self._bboxes([it[0] for it in pad_items], fallback=self._pad_fallback)
        pad_rects: Dict[str, List[Rect]] = {}       # by uid, like masked_only: designators may not be unique
        min_mask = max(cfg.mask_expansion_min, 0.0) if cfg.pad_include_mask else 0.0
        # If KiCad reported no mask layer on any pad, the layer sets can't be
        # trusted for this; then every pad counts as opened (old behaviour).
        trust_layers = mask_stats["mask_layers_seen"] > 0
        if cfg.pad_include_mask and not trust_layers and pad_items:
            log.warning("no pad reports a solder mask layer; treating all pads as having an opening")
        masked_only: Dict[str, bool] = {}           # uid -> all pads covered by mask
        skipped = 0
        for (pad, pside, ref, uid, margin, openings), r in zip(pad_items, pad_boxes):
            if r is None:
                continue
            pad_rects.setdefault(uid, []).append(r)      # copper, for courtyard fallback
            if not cfg.pad_include_mask or not trust_layers:
                openings = {pside} if pside is not None else {None}
            if not openings:
                # covered by solder mask: silkscreen on top is fine, like a trace
                skipped += 1
                masked_only.setdefault(uid, True)
                continue
            masked_only[uid] = False
            grow = 0.0 if margin is None else max(margin, min_mask)
            rr = r.inflate(grow) if grow > 0 else r
            for oside in openings:
                obstacles.append(Obstacle(rr, ObstacleKind.PAD, oside, ref))
        if cfg.pad_include_mask:
            log.info("solder mask: board expansion %.3f mm (min %.3f), %d pads with own value; "
                     "%d pads covered by mask are not avoided", board_mask, min_mask,
                     mask_stats["override"], skipped)

        # parts without a courtyard: use pads (+0.25 mm), then the footprint bbox
        for p in parts:
            if p.meta.get("no_courtyard"):
                pr = Rect.union_all(pad_rects.get(p.uid, []))
                if pr is not None:
                    p.courtyard = pr.inflate(0.25)
                    p.meta["courtyard_source"] = "pads"
            if p.courtyard is None:
                continue
            if cfg.pad_include_mask and masked_only.get(p.uid):
                # every pad is under solder mask (net ties, mask-covered pads):
                # nothing there that silkscreen could collide with
                p.meta["courtyard_ignored"] = "all pads covered by solder mask"
                continue
            obstacles.append(Obstacle(p.courtyard, ObstacleKind.COURTYARD, p.side, p.ref))

        # vias
        vias = list(self.board.get_vias())
        for r in self._bboxes(vias, fallback=self._via_fallback):
            if r is not None:
                obstacles.append(Obstacle(r, ObstacleKind.VIA, None, None))

        # board-level graphics
        edge_rects: List[Rect] = []
        for sh in self.board.get_shapes():
            if sh.layer == L.BL_Edge_Cuts:
                rs = shape_rects(sh, cfg.edge_piece_len, as_outline=True)
                edge_rects += rs
                obstacles += [Obstacle(r, ObstacleKind.EDGE, None, None) for r in rs]
            elif sh.layer in silk:
                obstacles += [Obstacle(r, ObstacleKind.SILK, silk[sh.layer], None)
                              for r in shape_rects(sh, cfg.edge_piece_len)]
            elif sh.layer in mask:
                obstacles += [Obstacle(r, ObstacleKind.MASK, mask[sh.layer], None)
                              for r in shape_rects(sh, cfg.edge_piece_len)]
        for t in self.board.get_text():
            if t.layer not in silk:
                continue
            r = self._board_text_rect(t)
            if r is not None:
                obstacles.append(Obstacle(r, ObstacleKind.SILK, silk[t.layer], None))

        outline = Rect.union_all(edge_rects)
        parts = [p for p in parts if p.courtyard is not None]
        sample = next((p for p in parts if p.visible), None)
        if sample is not None:
            fp = self.footprints[sample.uid]
            a = fp.reference_field.text.attributes
            log.info("reference text e.g. %s: font %.2f x %.2f mm, stroke %.2f mm -> ink %.2f x %.2f mm",
                     sample.ref, _mm(a.size.x), _mm(a.size.y), _mm(a.stroke_width),
                     sample.text_w, sample.text_h)
        if self.measurer.layout_box:
            log.warning("text ink unavailable for %d texts; used KiCad's (larger) layout box",
                        self.measurer.layout_box)
        if self.measurer.fallbacks:
            log.warning("text size estimated without KiCad for %d texts", self.measurer.fallbacks)
        return BoardModel(parts=parts, obstacles=obstacles, outline=outline,
                          name=getattr(self.board, "name", ""))

    # -- helpers -------------------------------------------------------------
    def _make_part(self, fp, ref, uid, side, courtyard, fp_pads, silk) -> Part:
        field = fp.reference_field
        text = field.text
        try:
            visible = bool(field.visible)
        except Exception:
            visible = True
        on_silk = field.layer in silk
        w, h, ox, oy = self.measurer.measure(
            text, center_justify=self.cfg.normalize_justify,
            size=self.cfg.ref_text_size if self.cfg.resize_on_place else None)
        meta = {"on_silk": on_silk}
        if courtyard is None:
            meta["no_courtyard"] = True
            meta["courtyard_source"] = "none"
        else:
            meta["courtyard_source"] = "courtyard"
        return Part(
            ref=ref, uid=uid, side=side,
            position=_pt(fp.position), orientation=fp.orientation.degrees,
            courtyard=courtyard,  # may be None until pads are known
            text_w=w, text_h=h, text_offset=(ox, oy),
            text_angle=text.attributes.angle,
            text_rect=self.measurer.rect_on_board(text) if (visible and on_silk) else None,
            visible=visible and on_silk,
            locked=bool(fp.locked),
            meta=meta,
        )

    def _footprint_silk_texts(self, fp, silk) -> Iterable:
        from kipy.board_types import BoardText, Field
        fields = [fp.value_field]
        fields += [t for t in fp.definition.texts
                   if isinstance(t, Field) and t.name.lower() != "reference"]
        for f in fields:
            try:
                vis = bool(f.visible)
            except Exception:
                vis = True
            if vis and f.layer in silk and f.text.value:
                yield f.text
        for t in fp.definition.texts:
            if isinstance(t, BoardText) and t.layer in silk and t.value:
                yield t

    def _board_text_rect(self, t) -> Optional[Rect]:
        from kipy.board_types import BoardText, BoardTextBox
        if isinstance(t, BoardText):
            return self.measurer.rect_on_board(t)
        if isinstance(t, BoardTextBox):
            return Rect.from_points([_pt(t.top_left), _pt(t.bottom_right)])
        return None

    # -- solder mask -----------------------------------------------------------
    def _board_mask_expansion(self) -> float:
        """Board setup "solder mask expansion" (pad_to_mask_clearance). The IPC
        API has no direct call for it, so it is read from the board file text."""
        import re
        try:
            text = self.board.get_as_string()
            m = re.search(r"\(pad_to_mask_clearance\s+(-?[\d.]+)\)", text[:200_000])
            if m:
                return float(m.group(1))
            return 0.0                                      # not written = KiCad default 0
        except Exception as e:
            log.warning("could not read board solder mask expansion (%s); using 0", e)
            return 0.0

    @staticmethod
    def _footprint_mask_override(fp) -> Optional[float]:
        try:
            sm = fp.overrides.solder_mask
        except Exception:                                   # kipy < 0.8
            return None
        if sm is not None and sm._proto.HasField("solder_mask_margin"):
            return _mm(sm.solder_mask_margin)
        return None

    @staticmethod
    def _pad_mask_margin(pad, fp_mask: Optional[float], board_mask: float,
                         stats: Dict[str, int]) -> Optional[float]:
        """Mask expansion around this pad in mm, or None if the pad is tented
        (covered by mask, so only the copper matters)."""
        from kipy.proto.board.board_types_pb2 import SolderMaskMode
        try:
            outers = [pad.padstack.front_outer_layers, pad.padstack.back_outer_layers]
        except Exception:
            outers = []
        modes = [o.solder_mask_mode for o in outers]
        if modes and all(m == SolderMaskMode.SMM_MASKED for m in modes):
            stats["tented"] += 1
            return None
        own = [o.solder_mask_settings.solder_mask_margin for o in outers
               if o._proto.HasField("solder_mask_settings")
               and o.solder_mask_settings._proto.HasField("solder_mask_margin")]
        if own:
            stats["override"] += 1
            return _mm(max(own))
        return fp_mask if fp_mask is not None else board_mask

    @staticmethod
    def _mask_openings(pad, pside: Optional[Side], stats: Dict[str, int]) -> set:
        """Sides on which this pad has a solder mask opening: a subset of
        {TOP, BOTTOM}. NPTH holes always count (on both sides)."""
        from kipy.proto.board.board_types_pb2 import BoardLayer as L, PadType, SolderMaskMode
        if pad.pad_type == PadType.PT_NPTH:
            return {None}
        try:
            layers = set(pad.padstack.layers)
            outers = {Side.TOP: pad.padstack.front_outer_layers,
                      Side.BOTTOM: pad.padstack.back_outer_layers}
        except Exception:
            return {pside}
        mask_layer = {Side.TOP: L.BL_F_Mask, Side.BOTTOM: L.BL_B_Mask}
        if layers & set(mask_layer.values()):
            stats["mask_layers_seen"] += 1
        copper = {Side.TOP: L.BL_F_Cu, Side.BOTTOM: L.BL_B_Cu}
        out = set()
        for side in (Side.TOP, Side.BOTTOM):
            if pside is not None and side != pside:
                continue
            mode = outers[side].solder_mask_mode
            if mode == SolderMaskMode.SMM_MASKED:
                continue
            if mode == SolderMaskMode.SMM_UNMASKED and copper[side] in layers or mask_layer[side] in layers:
                out.add(side)
        return {None} if out == {Side.TOP, Side.BOTTOM} else out

    @staticmethod
    def _pad_side(pad, fp_side: Side) -> Optional[Side]:
        from kipy.proto.board.board_types_pb2 import BoardLayer as L, PadType
        if pad.pad_type in (PadType.PT_PTH, PadType.PT_NPTH):
            return None
        try:
            layers = set(pad.padstack.layers)
        except Exception:
            layers = set()
        if L.BL_F_Cu in layers and L.BL_B_Cu in layers:
            return None
        if L.BL_B_Cu in layers:
            return Side.BOTTOM
        if L.BL_F_Cu in layers:
            return Side.TOP
        return fp_side

    def _bboxes(self, items: Sequence, fallback) -> List[Optional[Rect]]:
        """KiCad-computed bboxes, falling back to geometry if the call fails or
        the API drops entries (it filters out None, which breaks positional zip)."""
        if not items:
            return []
        try:
            boxes = self.board.get_item_bounding_box(list(items))
            if len(boxes) == len(items):
                return [Rect(_mm(b.pos.x), _mm(b.pos.y),
                             _mm(b.pos.x + b.size.x), _mm(b.pos.y + b.size.y)) for b in boxes]
            log.warning("bbox count mismatch (%d/%d); using geometric fallback",
                        len(boxes), len(items))
        except Exception as e:
            log.warning("get_item_bounding_box failed (%s); using geometric fallback", e)
        return [fallback(it) for it in items]

    @staticmethod
    def _pad_fallback(pad) -> Optional[Rect]:
        x, y = _pt(pad.position)
        size = 0.0
        try:
            for layer in pad.padstack.copper_layers:
                size = max(size, _mm(layer.size.x), _mm(layer.size.y))
        except Exception:
            pass
        try:
            d = pad.padstack.drill.diameter
            size = max(size, _mm(d.x), _mm(d.y))
        except Exception:
            pass
        if size <= 0:
            return None
        # square of the largest dimension, inflated for arbitrary rotation
        half = size / 2 * 1.42
        return Rect(x - half, y - half, x + half, y + half)

    @staticmethod
    def _via_fallback(via) -> Optional[Rect]:
        x, y = _pt(via.position)
        r = _mm(via.diameter) / 2 or 0.3
        return Rect(x - r, y - r, x + r, y + r)


# ---------------------------------------------------------------------------
# Reference text size
# ---------------------------------------------------------------------------

def _nm(mm: float) -> int:
    return int(round(mm * 1_000_000))


def set_text_size(attributes, size: Tuple[float, float, float]) -> None:
    """Apply (width, height, thickness) in mm to kipy TextAttributes."""
    from kipy.geometry import Vector2
    w, h, t = size
    attributes.size = Vector2.from_xy(_nm(w), _nm(h))
    attributes.stroke_width = _nm(t)


@dataclass
class RestoreItem:
    uid: str
    ref: str
    side: Side
    hidden: bool
    layer: str              # current layer name if not on silkscreen, else ""
    all_pads_masked: bool   # e.g. net ties: their reference is usually hidden on purpose

    @property
    def problem(self) -> str:
        parts = []
        if self.hidden:
            parts.append(tr("hidden"))
        if self.layer:
            parts.append(tr("on {layer}", layer=self.layer))
        return tr(", ").join(parts)


def find_references_to_restore(board, scope: Optional[Set[str]] = None
                               ) -> Tuple[List[RestoreItem], Dict[str, object]]:
    """Reference fields that are hidden or not on the silkscreen of their side."""
    from kipy.proto.board.board_types_pb2 import BoardLayer as L
    items: List[RestoreItem] = []
    fps: Dict[str, object] = {}
    stats = {"mask_layers_seen": 0}
    masked_flags: Dict[str, bool] = {}
    footprints = list(board.get_footprints())
    for fp in footprints:
        uid = fp.id.value
        if scope is not None and uid not in scope:
            continue
        fps[uid] = fp
        side = Side.BOTTOM if fp.layer == L.BL_B_Cu else Side.TOP
        pads = list(fp.definition.pads)
        openings = [KiCadReader._mask_openings(p, KiCadReader._pad_side(p, side), stats) for p in pads]
        masked_flags[uid] = bool(pads) and all(not o for o in openings)
        field = fp.reference_field
        try:
            hidden = not bool(field.visible)
        except Exception:
            hidden = False
        want = L.BL_B_SilkS if side == Side.BOTTOM else L.BL_F_SilkS
        layer = ""
        if field.layer != want:
            try:
                layer = board.get_layer_name(field.layer)
            except Exception:
                layer = L.Name(field.layer).replace("BL_", "").replace("_", ".")
        if hidden or layer:
            items.append(RestoreItem(uid, field.text.value, side, hidden, layer, False))
    trust = stats["mask_layers_seen"] > 0          # API reported mask layers at all
    for it in items:
        it.all_pads_masked = trust and masked_flags.get(it.uid, False)
    return items, fps


def restore_reference(fp, side: Side) -> None:
    """Make the reference visible on the silkscreen of the footprint's side."""
    from kipy.proto.board.board_types_pb2 import BoardLayer as L
    field = fp.reference_field
    field.visible = True
    field.layer = L.BL_B_SilkS if side == Side.BOTTOM else L.BL_F_SilkS


def restore_references(board, footprints: Dict[str, object], items: Sequence["RestoreItem"],
                       message: str = "Show hidden references") -> int:
    changed = []
    for it in items:
        fp = footprints.get(it.uid)
        if fp is not None:
            restore_reference(fp, it.side)
            changed.append(fp)
    return _commit(board, changed, message)


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _document_field(board, field_number: int) -> bytes:
    """`ItemHeader header = <field_number>` naming this board, as raw protobuf bytes.

    KiCad 10 refuses BeginCommit/EndCommit without a document when more than one
    editor is open (schematic editor next to the PCB editor), but kicad-python
    0.8's messages have no `header` field, so it is appended to the message as
    an unknown field (a server that doesn't know it ignores it)."""
    from kipy.proto.common.types import base_types_pb2
    header = base_types_pb2.ItemHeader()
    header.document.CopyFrom(board._doc)
    body = header.SerializeToString()
    return _varint((field_number << 3) | 2) + _varint(len(body)) + body


def begin_commit(board):
    """board.begin_commit() that names the document. Falls back to the plain call."""
    try:
        from kipy.board import BeginCommit, BeginCommitResponse
        from kipy.common_types import Commit
        doc = board._doc
    except (ImportError, AttributeError) as e:
        log.debug("document-aware BeginCommit unavailable (%s); using the plain call", e)
        return board.begin_commit()
    command = BeginCommit()
    command.MergeFromString(_document_field(board, 1))
    return Commit(board._kicad.send(command, BeginCommitResponse).id)


def end_commit(board, commit, message: str = "", drop: bool = False) -> None:
    try:
        from kipy.board import CommitAction, EndCommit, EndCommitResponse
        doc = board._doc
    except (ImportError, AttributeError) as e:
        log.debug("document-aware EndCommit unavailable (%s); using the plain call", e)
        board.drop_commit(commit) if drop else board.push_commit(commit, message)
        return
    command = EndCommit()
    command.id.CopyFrom(commit.id)
    command.action = CommitAction.CMA_DROP if drop else CommitAction.CMA_COMMIT
    command.message = message
    command.MergeFromString(_document_field(board, 4))
    board._kicad.send(command, EndCommitResponse)


PROTECT_FOOTPRINTS = True            # set from the settings (protect_footprints)
WRITE_REPORT: Dict[str, list] = {"lossy": [], "altered": []}


def write_warning() -> str:
    """Text for the result dialog about footprints the last write couldn't leave alone."""
    def names(refs):
        return ", ".join(refs[:10]) + (" …" if len(refs) > 10 else "")
    skipped, altered = WRITE_REPORT["lossy"], WRITE_REPORT["altered"]
    out = ""
    if skipped:
        out += "\n\n" + tr("⚠ Footprints not written ({n}): {refs}\nKiCad would change other data in them "
                           "(simplify shapes, say), and they would no longer match the library. "
                           "Their references stay as they were.", n=len(skipped), refs=names(skipped))
    if altered:
        out += "\n\n" + tr("⚠ KiCad also changed data other than the reference in these footprints ({n}): {refs}\n"
                           "They may no longer match the library. Ctrl+Z undoes this.",
                           n=len(altered), refs=names(altered))
    return out


def _commit(board, items: List[object], message: str) -> int:
    """Write the reference fields back as ONE undo step.

    1. Normally only the fields are sent, so nothing else in the footprints is
       touched (checked by reading them back before the commit is pushed).
    2. If KiCad doesn't take that, whole footprints are sent, and KiCad rebuilds
       them from that data. Footprints that wouldn't survive this unchanged are
       left out beforehand (PROTECT_FOOTPRINTS): KiCad swaps footprints only when
       the commit is pushed, so reading back earlier shows the old ones, and
       KiCad 10.0.9 crashes when a commit with many whole footprints is dropped."""
    WRITE_REPORT["lossy"], WRITE_REPORT["altered"] = [], []
    if not items:
        return 0
    before = _snapshot(items)
    if _try_field_only(board, items, message):
        _log_collateral_changes(board, before)
        return len(items)

    if PROTECT_FOOTPRINTS:
        skipped = [it for it in items if _loses_points(it)]
        if skipped:
            WRITE_REPORT["lossy"] = [it.reference_field.text.value for it in skipped]
            log.warning("not written, KiCad would drop repeated polygon points: %s",
                        ", ".join(WRITE_REPORT["lossy"]))
            items = [it for it in items if not _loses_points(it)]
            if not items:
                return 0
            before = _snapshot(items)

    commit = begin_commit(board)
    try:
        board.update_items(items)
    except Exception as e:
        # keep what KiCad already took: dropping it could crash KiCad, undo can't
        _close_commit(board, commit, message)
        raise _half_written(e) from e
    try:
        end_commit(board, commit, message)
    except Exception as e:
        raise _half_written(e) from e
    _log_collateral_changes(board, before)
    return len(items)


def _close_commit(board, commit, message: str) -> None:
    try:
        end_commit(board, commit, message)
    except Exception as e:
        log.warning("could not close the commit: %s", e)


def _half_written(error: Exception) -> RuntimeError:
    return RuntimeError(tr("Not everything was written, and some references may already have changed. "
                           "Ctrl+Z undoes this. ({error})", error=error))


def _no_answer(error: Exception) -> bool:
    """KiCad didn't reply (in time), as opposed to replying that it refuses."""
    from kipy.errors import ConnectionError as NoConnection
    return isinstance(error, NoConnection)


def _loses_points(footprint) -> bool:
    """True if KiCad would drop polygon points when rebuilding this footprint."""
    items = getattr(getattr(footprint, "definition", None), "items", ())
    return any(_has_repeated_points(it.proto) for it in items)


def _has_repeated_points(msg) -> bool:
    """A point equal to the next one (or, in a closed outline, the last equal to
    the first) anywhere in `msg`. KiCad merges those when it reads a polygon."""
    if msg.DESCRIPTOR.full_name == "kiapi.common.types.PolyLine":
        pts = [(n.point.x_nm, n.point.y_nm) if n.HasField("point") else None for n in msg.nodes]
        following = pts[1:] + (pts[:1] if msg.closed and len(pts) > 1 else [])
        return any(a is not None and a == b for a, b in zip(pts, following))
    for field, value in msg.ListFields():
        if field.message_type is not None:
            children = [value] if hasattr(value, "ListFields") else value
            if any(_has_repeated_points(child) for child in children):
                return True
    return False


def _try_field_only(board, items, message: str) -> bool:
    """Send just the reference fields. True if the board now has them as
    intended; otherwise nothing is changed and False is returned. Raises if
    KiCad doesn't answer: it may still carry the request out later, and writing
    whole footprints on top of that would mix both.

    KiCad only accepts a field together with the footprint it belongs to (the
    request's container), hence one request per footprint."""
    try:
        from kipy.board import UpdateItems, UpdateItemsResponse
        from kipy.proto.common.commands import editor_commands_pb2 as ec
        from kipy.util.proto import pack_any
        doc, client = board._doc, board._kicad
    except (ImportError, AttributeError) as e:
        log.debug("field-only update unavailable: %s", e)
        return False
    wanted = {}
    for it in items:
        uid = getattr(getattr(it, "id", None), "value", None)
        if not uid:
            return False
        wanted[uid] = _ref_key(it.proto.reference_field)
    commit = None
    try:
        commit = begin_commit(board)
        ok = True
        for it in items:
            command = UpdateItems()
            command.header.document.CopyFrom(doc)
            command.header.container.CopyFrom(it.id)
            command.items.append(pack_any(it.reference_field.proto))
            results = client.send(command, UpdateItemsResponse).updated_items
            if [r.status.code for r in results] != [ec.ItemStatusCode.ISC_OK]:
                log.info("reference field of %s refused: %s", it.reference_field.text.value,
                         "; ".join(r.status.error_message for r in results) or "no answer")
                ok = False
                break
        if ok:
            now = {fp.id.value: _ref_key(fp.proto.reference_field) for fp in board.get_footprints()
                   if fp.id.value in wanted}
            ok = now == wanted
        if not ok:
            log.info("field-only update not applied as intended; falling back to whole footprints")
            end_commit(board, commit, drop=True)
            return False
        end_commit(board, commit, message)
        log.info("reference fields updated on their own (footprints untouched)")
        return True
    except Exception as e:
        if _no_answer(e):
            log.warning("no answer to the field-only update: %s", e)
            if commit is not None:
                _close_commit(board, commit, message)
            raise _half_written(e) from e
        log.info("field-only update failed (%s); falling back to whole footprints", e)
        if commit is not None:
            try:
                end_commit(board, commit, drop=True)
            except Exception as e2:
                log.debug("drop after failed field update: %s", e2)
        return False


def _ref_key(field_proto) -> tuple:
    bt = field_proto.text            # board Text
    t = bt.text                      # common Text: position / attributes / text
    at = t.attributes
    return (at.size.x_nm, at.size.y_nm, at.stroke_width.value_nm, t.position.x_nm, t.position.y_nm,
            bt.layer, field_proto.visible, at.angle.value_degrees)


def _comparable(proto) -> dict:
    """Footprint message as a plain dict without the reference field, which is
    expected to change; the rest is not."""
    from google.protobuf.json_format import MessageToDict
    d = MessageToDict(proto, preserving_proto_field_name=True)
    d["__ref__"] = proto.reference_field.text.text.text
    d.pop("reference_field", None)
    # MessageToDict shows nothing of these items' contents
    unknown = [f"{it.type_url.rsplit('.', 1)[-1]} {it.value.hex()}"
               for it in proto.definition.items if it.type_url in _UNKNOWN_TYPES]
    if unknown:
        d["__unknown_items__"] = unknown
    return d


def _snapshot(items) -> Dict[str, dict]:
    """uid -> footprint as a plain dict, taken before the write."""
    out = {}
    try:
        for it in items:
            proto = getattr(it, "proto", None)
            uid = getattr(getattr(it, "id", None), "value", None)
            if proto is not None and uid:
                out[uid] = _comparable(proto)
    except Exception as e:
        log.debug("snapshot failed: %s", e)
    return out


def _collateral(board, before: Dict[str, dict]) -> Dict[str, Tuple[str, List[str]]]:
    """uid -> (ref, differences) for written footprints that changed in more
    than the reference field. Empty on any problem reading back."""
    if not before:
        return {}
    try:
        out = {}
        for fp in board.get_footprints():
            uid = fp.id.value
            if uid not in before:
                continue
            diffs = dict_diff(before[uid], _comparable(fp.proto))
            if diffs:
                out[uid] = (before[uid].get("__ref__") or uid, diffs)
        return out
    except Exception as e:
        log.debug("read-back check failed: %s", e)
        return {}


def _log_collateral_changes(board, before: Dict[str, dict]) -> None:
    """After the write: log, and remember for the result dialog."""
    if not before:
        return
    damaged = _collateral(board, before)
    for uid, (ref, diffs) in damaged.items():
        log.warning("footprint %s: other data changed by the write: %s", ref,
                    "; ".join(diffs[:12]) + (" …" if len(diffs) > 12 else ""))
    if damaged:
        WRITE_REPORT["altered"] = [ref for ref, _ in damaged.values()]
        log.warning("%d of %d written footprints changed in more than the reference field",
                    len(damaged), len(before))
    else:
        log.info("read-back check: only reference fields changed")


def dict_diff(a, b, path: str = "") -> List[str]:
    """Differences between two nested dicts/lists as 'path: old -> new'."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: List[str] = []
        for key in sorted(set(a) | set(b)):
            out += dict_diff(a.get(key), b.get(key), f"{path}.{key}" if path else key)
        return out
    if isinstance(a, list) and isinstance(b, list):
        out = []
        for i in range(max(len(a), len(b))):
            out += dict_diff(a[i] if i < len(a) else None, b[i] if i < len(b) else None, f"{path}[{i}]")
        return out
    if a == b:
        return []
    return [f"{path}: {str(a)[:40]} -> {str(b)[:40]}"]


# ---------------------------------------------------------------------------
# Selection & writer
# ---------------------------------------------------------------------------

def _parent_uid(item) -> Optional[str]:
    try:
        p = item.parent            # kipy >= 0.8 / KiCad >= 10.0.6
    except Exception:
        return None
    return p.value if p is not None and getattr(p, "value", "") else None


def _selection(board, types) -> list:
    """board.get_selection() that also works with texts of footprints. kipy 0.9.3
    (0.8.0 didn't) raises an AssertionError for the whole selection if there is a
    reference or value in it: its Field class doesn't count as a board item."""
    try:
        from kipy.board_types import unwrap
        from kipy.proto.common.commands import editor_commands_pb2 as ec
        doc, client = board._doc, board._kicad
    except (ImportError, AttributeError) as e:
        log.debug("reading the selection with kipy (%s)", e)
        return list(board.get_selection(types=types))
    command = ec.GetSelection()
    command.header.document.CopyFrom(doc)
    command.types.extend(types)
    return [unwrap(item) for item in client.send(command, ec.SelectionResponse).items]


def selected_footprint_uids(board, footprints: Optional[Dict[str, object]] = None
                            ) -> Tuple[Set[str], Dict[str, int]]:
    """Footprints to process from the current selection.

    Accepts selected footprints, but also their reference/value texts, other
    footprint texts and pads, which are mapped to their parent footprint (via
    the API's parent id when available, else by matching the designator).
    `footprints` (uid -> footprint) are those of the board; if they are not
    given, KiCad is asked for them when they are needed.

    Returns (uids, counts of selected item types). Counts without uids: something
    is selected, but no part. That is not the same as an empty selection, which
    stands for the whole board, so an unreadable selection raises an error.
    """
    from kipy.board_types import BoardText, Field, FootprintInstance, Pad
    from kipy.proto.common.types.enums_pb2 import KiCadObjectType as K

    try:
        items = _selection(board, [K.KOT_PCB_FOOTPRINT, K.KOT_PCB_FIELD, K.KOT_PCB_PAD, K.KOT_PCB_TEXT])
    except Exception as e:
        log.warning("reading selected texts and pads failed (%r); retrying with footprints only", e)
        items = _selection(board, [K.KOT_PCB_FOOTPRINT])
        if not items:
            raise RuntimeError(tr("The selection could not be read, so nothing was changed. Select the parts "
                                  "themselves instead of their texts, then run this again. ({error})",
                                  error=str(e) or type(e).__name__)) from e

    ref_to_uid: Dict[str, str] = {}

    def on_board() -> Dict[str, object]:
        nonlocal footprints
        if footprints is None:
            footprints = {fp.id.value: fp for fp in board.get_footprints()}
        return footprints

    uids: Set[str] = set()
    kinds: Dict[str, int] = {}
    for it in items:
        kinds[type(it).__name__] = kinds.get(type(it).__name__, 0) + 1
        if isinstance(it, FootprintInstance):
            uids.add(it.id.value)
            continue
        if not isinstance(it, (Field, BoardText, Pad)):
            continue
        text = it.text if isinstance(it, Field) else it
        uid = _parent_uid(text)
        if uid:
            if isinstance(it, BoardText) and uid not in on_board():
                uid = None                  # a text of the board itself: its parent is the board
        elif not isinstance(it, Pad):       # KiCad before 10.0.6 doesn't tell the parent
            if not ref_to_uid:
                ref_to_uid.update((fp.reference_field.text.value, u) for u, fp in on_board().items())
            uid = ref_to_uid.get(text.value)
        if uid:
            uids.add(uid)
    return uids, kinds


def apply_placements(board, footprints: Dict[str, object], parts: Dict[str, Part],
                     placements: List[Placement], cfg: PlacerConfig,
                     message: str = "Auto-place reference designators",
                     resize: Optional[Tuple[float, float, float]] = None,
                     also_changed: Iterable[str] = ()) -> int:
    """Write results back as ONE undo step. Returns the number of footprints changed.

    `resize` (width, height, thickness mm) is applied to every processed
    reference (placed or not), in the same commit.
    """
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer as L
    from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment

    changed: Dict[str, object] = {}
    for pl in placements:
        fp = footprints.get(pl.uid)
        part = parts.get(pl.ref)
        if fp is None or part is None:
            continue
        field = fp.reference_field
        text = field.text
        touched = False
        if resize is not None:
            set_text_size(text.attributes, resize)
            touched = True
        if pl.ok:
            text.position = Vector2.from_xy_mm(*pl.anchor)
            text.attributes.angle = pl.angle
            if cfg.normalize_justify:
                text.attributes.horizontal_alignment = HorizontalAlignment.HA_CENTER
                text.attributes.vertical_alignment = VerticalAlignment.VA_CENTER
            touched = True
        elif (pl.action or cfg.on_fail) == "hide":
            field.visible = False
            touched = True
        if touched:
            changed[pl.uid] = fp

    for uid in also_changed:            # e.g. restored references that couldn't be placed
        if uid not in changed and uid in footprints:
            changed[uid] = footprints[uid]

    return _commit(board, list(changed.values()), message)


class FootprintSelector:
    """Select footprints in the PCB editor by uid (for showing what blocks a ref),
    and bring them into view."""

    # tried in order; KiCad doesn't guarantee action names across versions
    FOCUS_ACTIONS = ("common.Control.zoomFitSelection", "common.Control.centerSelection")

    def __init__(self, board, kicad=None):
        self.board = board
        self.kicad = kicad
        self._fps = None

    def footprints(self) -> Dict[str, object]:
        if self._fps is None:
            self._fps = {fp.id.value: fp for fp in self.board.get_footprints()}
        return self._fps

    def select(self, uids, focus: bool = False) -> int:
        fps = self.footprints()
        items = [fps[u] for u in uids if u in fps]
        self.board.clear_selection()
        if items:
            self.board.add_to_selection(items)
            if focus:
                self.focus()
        return len(items)

    def focus(self) -> bool:
        """Zoom the editor to the current selection. False if no action worked."""
        if self.kicad is None:
            return False
        for name in self.FOCUS_ACTIONS:
            try:
                status = self.kicad.run_action(name)
            except Exception as e:
                log.debug("run_action %s failed: %s", name, e)
                continue
            log.debug("run_action %s -> %s", name, status)
            if getattr(status, "status", status) in (1, "RAS_OK") or "OK" in str(status):
                return True
        log.warning("could not zoom to the selection (none of %s worked)", ", ".join(self.FOCUS_ACTIONS))
        return False
