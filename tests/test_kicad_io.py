"""Exercise kicad_io against real kipy objects with a fake board/client.

This doesn't talk to KiCad; it checks that we read/write the kipy data model
correctly (attribute names, units, sides, commit handling).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

kipy = pytest.importorskip("kipy")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from kipy.board_types import BoardRectangle, BoardSegment, FootprintInstance, Pad, Via  # noqa: E402
from kipy.geometry import Box2, Vector2  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer as L, PadType  # noqa: E402
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment  # noqa: E402

from auto_silkscreen import PlacerConfig, run  # noqa: E402
from auto_silkscreen.kicad_io import KiCadReader, apply_placements  # noqa: E402
from auto_silkscreen.model import ObstacleKind, Side  # noqa: E402

mm = Vector2.from_xy_mm


def make_chip(ref, x, y, layer=L.BL_F_Cu, uid=None):
    fp = FootprintInstance()
    fp.id.value = uid or f"uid-{ref}"
    fp.layer = layer
    fp.position = mm(x, y)
    f = fp.reference_field
    f.name = "Reference"
    f.text.value = ref
    f.text.position = mm(x, y)
    f.layer = L.BL_B_SilkS if layer == L.BL_B_Cu else L.BL_F_SilkS
    f.visible = True
    f.text.attributes.size = mm(0.8, 0.8)
    f.text.attributes.stroke_width = 150_000
    f.text.attributes.horizontal_alignment = HorizontalAlignment.HA_LEFT

    crt = BoardRectangle()
    crt.layer = L.BL_B_CrtYd if layer == L.BL_B_Cu else L.BL_F_CrtYd
    crt.top_left = mm(x - 1.5, y - 0.75)
    crt.bottom_right = mm(x + 1.5, y + 0.75)
    crt.attributes.stroke.width = 50_000
    fp.definition.add_item(crt)

    cu = L.BL_B_Cu if layer == L.BL_B_Cu else L.BL_F_Cu
    for dx in (-0.8, 0.8):
        p = Pad()
        p.position = mm(x + dx, y)
        p.pad_type = PadType.PT_SMD
        p.padstack.layers = [cu]
        p.padstack.copper_layers[0].size = mm(0.8, 0.9)
        fp.definition.add_item(p)
    return fp


class FakeBoard:
    name = "fake.kicad_pcb"

    def __init__(self, fps, vias=(), shapes=()):
        self.fps, self.vias, self.shapes = list(fps), list(vias), list(shapes)
        self.updated, self.commits, self.dropped = [], [], 0

    def get_footprints(self): return self.fps
    def get_vias(self): return self.vias
    def get_shapes(self): return self.shapes
    def get_text(self): return []

    def get_item_bounding_box(self, items, include_text=False):
        raise RuntimeError("not available in fake")   # forces geometric fallback

    def begin_commit(self): return "c1"
    def push_commit(self, c, msg=""): self.commits.append(msg)
    def drop_commit(self, c): self.dropped += 1
    def update_items(self, items): self.updated.extend(items)


class FakeKiCad:
    """get_text_extents: monospace estimate at origin, honouring HA_LEFT."""
    def get_text_extents(self, text):
        a = text.attributes
        w = len(text.value) * a.size.x * 0.9 + a.stroke_width
        h = a.size.y + a.stroke_width
        x0 = 0 if a.horizontal_alignment == HorizontalAlignment.HA_LEFT else -w // 2
        return Box2.from_xywh(int(x0), int(-h // 2), int(w), int(h))


def board_with_edges(fps, vias=()):
    shapes = []
    pts = [(0, 0), (20, 0), (20, 15), (0, 15)]
    for a, b in zip(pts, pts[1:] + pts[:1]):
        s = BoardSegment()
        s.layer = L.BL_Edge_Cuts
        s.start, s.end = mm(*a), mm(*b)
        s.attributes.stroke.width = 100_000
        shapes.append(s)
    return FakeBoard(fps, vias, shapes)


def test_reader_builds_model():
    fps = [make_chip("R1", 5, 5), make_chip("C1", 12, 5, L.BL_B_Cu)]
    v = Via()
    v.position = mm(5, 3.5)
    v.diameter = 600_000
    board = board_with_edges(fps, [v])
    reader = KiCadReader(FakeKiCad(), board, PlacerConfig())
    model = reader.read()

    r1 = model.part_by_ref("R1")
    assert r1.side == Side.TOP and model.part_by_ref("C1").side == Side.BOTTOM
    assert r1.courtyard.w == pytest.approx(3.05, abs=0.01)     # 3.0 + stroke
    # centre-justified measurement: offset ~0 even though the field is HA_LEFT
    assert r1.text_offset[0] == pytest.approx(0.0, abs=1e-6)
    # current rect honours HA_LEFT: text starts at the anchor
    assert r1.text_rect.x0 == pytest.approx(5.0, abs=1e-6)
    kinds = {o.kind for o in model.obstacles}
    assert {ObstacleKind.PAD, ObstacleKind.VIA, ObstacleKind.COURTYARD, ObstacleKind.EDGE} <= kinds
    assert model.outline.w == pytest.approx(20.1, abs=0.01)
    pads = [o for o in model.obstacles if o.kind == ObstacleKind.PAD]
    assert {o.side for o in pads} == {Side.TOP, Side.BOTTOM}


def test_apply_writes_one_commit_and_centres_text():
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 7)]
    board = board_with_edges(fps)
    cfg = PlacerConfig()
    reader = KiCadReader(FakeKiCad(), board, cfg)
    model = reader.read()
    res = run(model, cfg)
    assert res.violations == [] and not res.failed

    n = apply_placements(board, reader.footprints, {p.ref: p for p in model.parts},
                         res.placements, cfg)
    assert n == 2 and len(board.commits) == 1 and board.dropped == 0
    pl = {p.ref: p for p in res.placements}["R1"]
    t = fps[0].reference_field.text
    assert t.position.x / 1e6 == pytest.approx(pl.anchor[0], abs=1e-6)
    assert t.position.y / 1e6 == pytest.approx(pl.anchor[1], abs=1e-6)
    assert t.attributes.horizontal_alignment == HorizontalAlignment.HA_CENTER
    t2 = fps[1].reference_field.text              # stacked: both on the same side, each next to its part
    assert t.position.x == t2.position.x and t.position.y / 1e6 == 5 and t2.position.y / 1e6 == 7


def test_apply_on_fail_hide():
    fp = make_chip("R1", 1.6, 0.85)                 # jammed into the board corner
    board = FakeBoard([fp], shapes=board_with_edges([]).shapes)
    cfg = PlacerConfig(on_fail="hide")
    reader = KiCadReader(FakeKiCad(), board, cfg)
    model = reader.read()
    model.outline = model.part_by_ref("R1").courtyard.inflate(0.4)   # no room at all
    res = run(model, cfg)
    assert res.failed
    apply_placements(board, reader.footprints, {p.ref: p for p in model.parts}, res.placements, cfg)
    assert fp.reference_field.visible is False


def test_text_measure_fallback_without_client():
    fps = [make_chip("R100", 5, 5)]
    reader = KiCadReader(None, board_with_edges(fps), PlacerConfig())
    model = reader.read()
    p = model.part_by_ref("R100")
    assert reader.measurer.fallbacks > 0
    assert 2.5 < p.text_w < 3.5 and 0.8 < p.text_h < 1.1


# ---------------------------------------------------------------------------
# Selection + full plugin-mode run through the CLI with a fake KiCad
# ---------------------------------------------------------------------------

from kipy.board_types import Field  # noqa: E402

from auto_silkscreen import cli  # noqa: E402
from auto_silkscreen import kicad_io  # noqa: E402


class SelBoard(FakeBoard):
    def __init__(self, *a, selection=(), **kw):
        super().__init__(*a, **kw)
        self.selection = list(selection)

    def get_selection(self, types=None):
        return self.selection


def _field_copy(fp, with_parent):
    f = Field(proto=fp.reference_field.proto)       # what get_selection returns for a ref text
    if with_parent:
        f.text._proto.parent.value = fp.id.value
    return f


@pytest.mark.parametrize("with_parent", [True, False])
def test_selecting_reference_text_maps_to_footprint(with_parent):
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = SelBoard(fps, shapes=board_with_edges([]).shapes,
                     selection=[_field_copy(fps[1], with_parent)])
    reader = KiCadReader(FakeKiCad(), board, PlacerConfig())
    reader.read()
    for footprints in (reader.footprints, None):                    # None: asks KiCad for them
        uids, kinds = kicad_io.selected_footprint_uids(board, footprints)
        assert uids == {"uid-R2"} and kinds == {"Field": 1}


def _live_board(selected, fps=()):
    """kipy's own Board, with a KiCad that has `selected` (kipy objects) selected
    and the footprints `fps` on the board."""
    from kipy.board import Board
    from kipy.proto.common.types import base_types_pb2 as bt

    class Client:
        def send(self, cmd, resp_type):
            r = resp_type()
            for item in {"GetSelection": selected, "GetItems": fps}[type(cmd).__name__]:
                r.items.add().Pack(item.proto)
            return r
    return Board(Client(), bt.DocumentSpecifier())


def test_selected_texts_and_pads_count_as_their_footprint():
    """kipy 0.9.3 can't read a selection with a reference in it: selecting only
    references looked like an empty selection, and the whole board was processed."""
    from kipy.board_types import BoardText
    from auto_silkscreen import menu
    fps = [make_chip(f"R{i}", 5, 4 * i) for i in range(1, 6)]
    value = Field(proto=fps[1].value_field.proto)
    value.text._proto.parent.value = fps[1].id.value
    text, pad = BoardText(), Pad(proto=fps[3].definition.pads[0].proto)
    text._proto.parent.value = fps[2].id.value
    pad._proto.parent.value = fps[3].id.value
    selected = [_field_copy(fps[0], True), value, text, pad, fps[4]]

    for n, item in enumerate(selected):
        uids, _ = kicad_io.selected_footprint_uids(_live_board([item], fps))
        assert uids == {fps[n].id.value}
    board = _live_board(selected + selected[:1], fps)               # a part and its reference count once
    uids, kinds = kicad_io.selected_footprint_uids(board)
    assert uids == {fp.id.value for fp in fps}
    assert kinds == {"Field": 3, "BoardText": 1, "Pad": 1, "FootprintInstance": 1}
    assert menu.selection_summary(board) == (5, "Selected: 5 → only these are processed")
    assert menu.selection_summary(_live_board([])) == (0, "Nothing selected → whole board")


def _plugin_env(monkeypatch, tmp_path, board):
    class K(FakeKiCad):
        def get_board(self):
            return board
    monkeypatch.setattr(kicad_io, "connect", lambda *a, **k: K())
    monkeypatch.setattr(cli, "PLUGIN_MODE", True)
    monkeypatch.setattr(cli, "PLUGIN_ROOT", tmp_path)
    monkeypatch.setenv("AUTO_SILKSCREEN_NO_DIALOG", "1")


def test_plugin_run_selected_field_moves_only_that_ref(monkeypatch, tmp_path):
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    before_r1 = fps[0].reference_field.text.position.y
    board = SelBoard(fps, shapes=board_with_edges([]).shapes,
                     selection=[_field_copy(fps[1], False)])
    _plugin_env(monkeypatch, tmp_path, board)
    assert cli.main(["--kicad-added-arg"]) == 0
    logtxt = (tmp_path / "last_run.log").read_text("utf-8")
    assert "selection:" in logtxt and "R2" in logtxt and "updated 1 references" in logtxt
    assert (tmp_path / "last_board.json").exists()
    assert fps[0].reference_field.text.position.y == before_r1          # R1 untouched
    assert fps[1].reference_field.text.position.y / 1e6 < 9 - 0.75       # R2 moved above


def _board_text(parent, value="REV A"):
    from kipy.board_types import BoardText
    text = BoardText()
    text.value = value
    if parent:
        text._proto.parent.value = parent
    return text


# KiCad gives the board as the parent of its own texts, before 10.0.6 it gave none
@pytest.mark.parametrize("parent", ["", "uid-of-the-board"])
def test_a_text_of_the_board_is_not_a_part(monkeypatch, tmp_path, parent):
    """The menu said "Selected: 1", then nothing or the whole board was processed."""
    from auto_silkscreen import menu
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    text = _board_text(parent)
    live = _live_board([text], fps)
    assert kicad_io.selected_footprint_uids(live) == (set(), {"BoardText": 1})
    assert menu.selection_summary(live) == (0, "No part in the selection → nothing to process")
    assert menu.selection_summary(_live_board([text, fps[0]], fps))[0] == 1
    if parent:                                                      # the same text as a reference is no reference
        assert kicad_io.selected_footprint_uids(_live_board([_board_text(parent, "R1")], fps))[0] == set()

    fps[1].reference_field.visible = False                          # something to restore
    board = SelBoard(fps, shapes=board_with_edges([]).shapes, selection=[text])
    _plugin_env(monkeypatch, tmp_path, board)
    said = []
    monkeypatch.setattr(cli, "_notify", lambda title, message, error=False: said.append(message))
    assert cli.main([]) == 2 and cli.restore_main(["--no-dialog"]) == 2
    assert board.updated == [] and board.commits == []
    assert len(said) == 2 and all("no part in the selection" in m for m in said)
    for name in ("last_run.log", "last_restore.log"):
        assert "no part in the selection" in (tmp_path / name).read_text("utf-8")
    assert cli.main(["--all"]) == 0 and len(board.updated) == 1     # R1; R2 is hidden


def test_an_unreadable_selection_is_not_an_empty_one(monkeypatch, tmp_path):
    from auto_silkscreen import menu
    from kipy.proto.common.types.enums_pb2 import KiCadObjectType as K
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = SelBoard(fps, shapes=board_with_edges([]).shapes)

    def get_selection(types):
        if K.KOT_PCB_FIELD in types:
            raise AssertionError                                    # like kipy 0.9.3, no message
        return board.selection
    board.get_selection = get_selection
    _plugin_env(monkeypatch, tmp_path, board)
    assert menu.selection_summary(board) == (0, "Could not read the selection")
    assert cli.main([]) == 3 and board.updated == []
    assert "could not be read, so nothing was changed" in (tmp_path / "last_run.log").read_text("utf-8")
    board.selection = [fps[1]]                                      # parts themselves can still be read
    assert cli.main([]) == 0 and [fp.id.value for fp in board.updated] == ["uid-R2"]


def test_parts_with_the_same_designator_are_reported_and_not_moved(monkeypatch, tmp_path):
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9), make_chip("R2", 14, 9)]
    fps[2].id.value = "uid-other-R2"
    before = [(fp.reference_field.text.position.x, fp.reference_field.text.position.y) for fp in fps]
    board = SelBoard(fps, shapes=board_with_edges([]).shapes)
    _plugin_env(monkeypatch, tmp_path, board)
    said = []
    monkeypatch.setattr(cli, "_notify", lambda title, message, error=False: said.append(message))
    assert cli.main([]) == 0
    assert [fp.id.value for fp in board.updated] == ["uid-R1"]
    after = [(fp.reference_field.text.position.x, fp.reference_field.text.position.y) for fp in fps]
    assert after[0] != before[0] and after[1:] == before[1:]
    assert "more than one part has this reference (1): R2 ×2" in said[0]
    assert "designator used more than once: R2 (2 parts)" in (tmp_path / "last_run.log").read_text("utf-8")

    fps[2].reference_field.visible = False                          # shown again, but not placed
    assert cli.restore_main(["--no-dialog"]) == 0
    assert fps[2].reference_field.visible and "R2 ×2" in said[1]
    assert (fps[2].reference_field.text.position.x, fps[2].reference_field.text.position.y) == before[2]


def test_pads_belong_to_their_own_part_if_designators_repeat():
    """The pads of both parts together gave one courtyard across the board."""
    fps = [make_chip("R2", 3, 5), make_chip("R2", 17, 5)]
    fps[1].id.value = "uid-other-R2"
    for fp in fps:
        fp.definition.items = fp.definition.pads                    # no courtyard: made from the pads
    model = KiCadReader(FakeKiCad(), board_with_edges(fps), PlacerConfig()).read()
    assert [p.meta["courtyard_source"] for p in model.parts] == ["pads", "pads"]
    assert [round(p.courtyard.cx) for p in model.parts] == [3, 17] and all(p.courtyard.w < 4 for p in model.parts)


def test_plugin_run_logs_exceptions(monkeypatch, tmp_path):
    fps = [make_chip("R1", 5, 5)]
    board = SelBoard(fps, shapes=board_with_edges([]).shapes)
    _plugin_env(monkeypatch, tmp_path, board)

    def boom(*a, **k):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(cli, "run", boom)
    assert cli.main([]) == 3
    logtxt = (tmp_path / "last_run.log").read_text("utf-8")
    assert "FAILED: synthetic failure" in logtxt and "Traceback" in logtxt


def test_empty_selection_is_reported(monkeypatch, tmp_path):
    board = SelBoard([make_chip("R1", 5, 5)], shapes=board_with_edges([]).shapes)
    _plugin_env(monkeypatch, tmp_path, board)
    assert cli.main(["--selection"]) == 2
    assert "Nothing is selected" in (tmp_path / "last_run.log").read_text("utf-8")


def test_project_config_overrides_plugin_config(monkeypatch, tmp_path):
    import json
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "auto_silkscreen.json").write_text(json.dumps({"avoid_vias": False}), "utf-8-sig")
    (tmp_path / "config.json").write_text(json.dumps({"orientation": "horizontal"}), "utf-8")

    fp = make_chip("R1", 5, 5)
    v = Via()
    v.position = mm(5, 3.6)                    # where the top label would go
    v.diameter = 500_000
    board = SelBoard([fp], [v], shapes=board_with_edges([]).shapes)
    board.get_project = lambda: type("P", (), {"path": str(proj)})()
    _plugin_env(monkeypatch, tmp_path, board)

    assert cli.main([]) == 0
    logtxt = (tmp_path / "last_run.log").read_text("utf-8")
    assert "auto_silkscreen.json" in logtxt and "config.json" in logtxt
    assert "avoid_vias=False orientation=horizontal" in logtxt
    y = fp.reference_field.text.position.y / 1e6
    assert y < 5 - 0.75 and abs(y - 3.6) < 0.8      # label went on top, over the via


# ---------------------------------------------------------------------------
# Reference text size
# ---------------------------------------------------------------------------

def _size(fp):
    a = fp.reference_field.text.attributes
    return (a.size.x / 1e6, a.size.y / 1e6, a.stroke_width / 1e6)



def test_resize_on_place_measures_new_size_and_writes_it():
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = board_with_edges(fps)
    cfg = PlacerConfig(resize_on_place=True, ref_text_height=1.2, ref_text_width=1.2,
                       ref_text_thickness=0.2)
    reader = KiCadReader(FakeKiCad(), board, cfg)
    model = reader.read()
    small = KiCadReader(FakeKiCad(), board_with_edges([make_chip("R1", 5, 5)]), PlacerConfig()).read()
    assert model.part_by_ref("R1").text_h > small.part_by_ref("R1").text_h + 0.3
    res = run(model, cfg, {"uid-R1"})
    n = apply_placements(board, reader.footprints, {p.ref: p for p in model.parts}, res.placements,
                         cfg, resize=cfg.ref_text_size)
    assert n == 1 and len(board.commits) == 1
    assert _size(fps[0]) == pytest.approx((1.2, 1.2, 0.2))
    assert _size(fps[1]) == pytest.approx((0.8, 0.8, 0.15))



def test_no_selection_means_whole_board(monkeypatch, tmp_path):
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = SelBoard(fps, shapes=board_with_edges([]).shapes)          # nothing selected
    _plugin_env(monkeypatch, tmp_path, board)
    assert cli.main([]) == 0
    log = (tmp_path / "last_run.log").read_text("utf-8")
    assert "scope: whole board" in log and "updated 2 references" in log


def test_all_flag_ignores_selection(monkeypatch, tmp_path):
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = SelBoard(fps, shapes=board_with_edges([]).shapes, selection=[_field_copy(fps[1], False)])
    _plugin_env(monkeypatch, tmp_path, board)
    assert cli.main(["--all"]) == 0
    assert "updated 2 references" in (tmp_path / "last_run.log").read_text("utf-8")



def test_menu_dispatches_choice(monkeypatch, tmp_path):
    from auto_silkscreen import menu
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = SelBoard(fps, shapes=board_with_edges([]).shapes, selection=[_field_copy(fps[0], True)])
    _plugin_env(monkeypatch, tmp_path, board)
    seen = {}

    def fake_choose(header, root):
        seen["header"] = header
        return "place"
    monkeypatch.setattr(menu, "choose", fake_choose)
    assert cli.menu_main_entry([]) == 0
    assert "Selected: 1" in seen["header"]
    log = (tmp_path / "last_run.log").read_text("utf-8")
    assert "updated 1 references" in log                        # only the selected one

    monkeypatch.setattr(menu, "choose", lambda h, r: None)       # menu dismissed
    assert cli.menu_main_entry([]) == 0



# ---------------------------------------------------------------------------
# Solder mask expansion around pads
# ---------------------------------------------------------------------------

def _pad_rects(model, ref):
    return sorted((o.rect for o in model.obstacles if o.kind == ObstacleKind.PAD and o.owner == ref),
                  key=lambda r: r.x0)


def test_pads_grow_by_board_mask_expansion():
    fps = [make_chip("R1", 5, 5)]
    board = board_with_edges(fps)
    board.get_as_string = lambda: "(kicad_pcb (setup (pad_to_mask_clearance 0.1) (x 1)))"
    model = KiCadReader(FakeKiCad(), board, PlacerConfig()).read()
    r = _pad_rects(model, "R1")[0]
    assert r.w == pytest.approx(0.9 * 1.42 + 0.2, abs=1e-6)        # fallback copper box + 2 x 0.1

    off = KiCadReader(FakeKiCad(), board, PlacerConfig(pad_include_mask=False)).read()
    assert _pad_rects(off, "R1")[0].w == pytest.approx(0.9 * 1.42, abs=1e-6)


def test_mask_override_order_and_tented_pads():
    from kipy.proto.board.board_types_pb2 import SolderMaskMode
    fp = make_chip("R1", 5, 5)
    pads = list(fp.definition.pads)
    pads[0].padstack.front_outer_layers.solder_mask_settings.solder_mask_margin = 300_000   # own 0.3
    for o in (pads[1].padstack.front_outer_layers, pads[1].padstack.back_outer_layers):
        o.solder_mask_mode = SolderMaskMode.SMM_MASKED                                      # tented
    board = board_with_edges([fp])
    board.get_as_string = lambda: "(setup (pad_to_mask_clearance 0.05))"
    model = KiCadReader(FakeKiCad(), board, PlacerConfig()).read()
    left, right = _pad_rects(model, "R1")
    copper = 0.9 * 1.42
    assert left.w == pytest.approx(copper + 0.6, abs=1e-6)            # pad override wins
    assert right.w == pytest.approx(copper, abs=1e-6)                 # tented: copper only

    model = KiCadReader(FakeKiCad(), board, PlacerConfig(mask_expansion_min=0.4)).read()
    left, right = _pad_rects(model, "R1")
    assert left.w == pytest.approx(copper + 0.8, abs=1e-6)            # at least 0.4 per side
    assert right.w == pytest.approx(copper, abs=1e-6)                 # tented stays copper


def test_unreadable_board_mask_falls_back_to_zero():
    fps = [make_chip("R1", 5, 5)]
    board = board_with_edges(fps)                                     # no get_as_string
    model = KiCadReader(FakeKiCad(), board, PlacerConfig()).read()
    assert _pad_rects(model, "R1")[0].w == pytest.approx(0.9 * 1.42, abs=1e-6)


# ---------------------------------------------------------------------------
# Text measured by glyph strokes (ink), not KiCad's layout box
# ---------------------------------------------------------------------------

from kipy.common_types import CompoundShape  # noqa: E402
from kipy.proto.common.types import base_types_pb2  # noqa: E402


class InkKiCad(FakeKiCad):
    """get_text_as_shapes: one stroke per char, 0.7*size wide, cap height = size,
    anchored like KiCad (HA_LEFT starts at x=0, centred otherwise)."""
    def get_text_as_shapes(self, texts):
        texts = texts if isinstance(texts, list) else [texts]
        out = []
        for t in texts:
            a = t.attributes
            sx, sy, pen = a.size.x, a.size.y, a.stroke_width
            n = len(t.value)
            adv = int(sx * 0.9)
            total = n * adv - (adv - int(sx * 0.7))
            x0 = 0 if a.horizontal_alignment == HorizontalAlignment.HA_LEFT else -total // 2
            proto = base_types_pb2.CompoundShape()
            for i in range(n):
                g = proto.shapes.add()
                g.attributes.stroke.width.value_nm = pen
                g.segment.start.x_nm = x0 + i * adv
                g.segment.start.y_nm = -sy // 2
                g.segment.end.x_nm = x0 + i * adv + int(sx * 0.7)
                g.segment.end.y_nm = sy // 2
            out.append(CompoundShape(proto))
        return out


def test_text_measured_by_ink_not_layout_box():
    fps = [make_chip("C29", 5, 5)]
    board = board_with_edges(fps)
    ink = KiCadReader(InkKiCad(), board, PlacerConfig())
    p = ink.read().part_by_ref("C29")
    assert ink.measurer.layout_box == 0
    # 0.8 mm font, 0.15 stroke: ink height = 0.8 + 0.15
    assert p.text_h == pytest.approx(0.95, abs=1e-6)
    assert p.text_w == pytest.approx(2 * 0.72 + 0.56 + 0.15, abs=1e-6)
    assert p.text_offset[0] == pytest.approx(0.0, abs=1e-6)         # centred for placement
    # current position honours HA_LEFT: ink starts (pen/2) left of the anchor
    assert p.text_rect.x0 == pytest.approx(5.0 - 0.075, abs=1e-6)


def test_layout_box_is_only_a_fallback():
    fps = [make_chip("C29", 5, 5)]
    r = KiCadReader(FakeKiCad(), board_with_edges(fps), PlacerConfig())
    r.read()
    assert r.measurer.layout_box > 0                                  # no get_text_as_shapes


# ---------------------------------------------------------------------------
# Only pads with a solder mask opening are avoided
# ---------------------------------------------------------------------------

def _with_mask(fp, mask=True):
    for p in fp.definition.pads:
        p.padstack.layers = [L.BL_F_Cu, L.BL_F_Paste, L.BL_F_Mask] if mask else [L.BL_F_Cu]
    return fp


def test_pads_without_mask_opening_are_not_obstacles():
    r1 = _with_mask(make_chip("R1", 5, 5), mask=True)
    nt = _with_mask(make_chip("NT1", 12, 5), mask=False)          # net tie: copper only
    model = KiCadReader(InkKiCad(), board_with_edges([r1, nt]), PlacerConfig()).read()
    kinds = {(o.kind, o.owner) for o in model.obstacles}
    assert (ObstacleKind.PAD, "R1") in kinds and (ObstacleKind.COURTYARD, "R1") in kinds
    assert (ObstacleKind.PAD, "NT1") not in kinds                  # covered by mask
    assert (ObstacleKind.COURTYARD, "NT1") not in kinds            # all pads covered -> body ignored
    assert model.part_by_ref("NT1").meta.get("courtyard_ignored")

    off = KiCadReader(InkKiCad(), board_with_edges([_with_mask(make_chip("NT1", 12, 5), False),
                                                    _with_mask(make_chip("R1", 5, 5))]),
                      PlacerConfig(pad_include_mask=False)).read()
    assert (ObstacleKind.PAD, "NT1") in {(o.kind, o.owner) for o in off.obstacles}


def test_forced_tented_pad_is_skipped_and_mixed_footprint_keeps_courtyard():
    from kipy.proto.board.board_types_pb2 import SolderMaskMode
    fp = _with_mask(make_chip("Q1", 5, 5))
    pads = list(fp.definition.pads)
    pads[1].padstack.front_outer_layers.solder_mask_mode = SolderMaskMode.SMM_MASKED
    model = KiCadReader(InkKiCad(), board_with_edges([fp]), PlacerConfig()).read()
    pad_obs = [o for o in model.obstacles if o.kind == ObstacleKind.PAD and o.owner == "Q1"]
    assert len(pad_obs) == 1                                       # the tented one is skipped
    assert any(o.kind == ObstacleKind.COURTYARD and o.owner == "Q1" for o in model.obstacles)


def test_tht_pad_opening_on_one_side_only():
    from kipy.proto.board.board_types_pb2 import PadType
    fp = make_chip("J1", 5, 5)
    for p in fp.definition.pads:
        p.pad_type = PadType.PT_PTH
        p.padstack.layers = [L.BL_F_Cu, L.BL_B_Cu, L.BL_F_Mask]   # back side tented
    model = KiCadReader(InkKiCad(), board_with_edges([fp]), PlacerConfig()).read()
    sides = {o.side for o in model.obstacles if o.kind == ObstacleKind.PAD}
    assert sides == {Side.TOP}


def test_courtyard_intrusion_default_allows_a_little_overlap():
    from auto_silkscreen.geometry import Rect
    from auto_silkscreen.strategies.base import CollisionChecker
    from auto_silkscreen.model import BoardModel, Obstacle
    crt = Rect(0, 0, 2, 1)
    m = BoardModel(parts=[], obstacles=[Obstacle(crt, ObstacleKind.COURTYARD, Side.TOP, "X")])
    from auto_silkscreen.spatial import GridIndex
    idx = GridIndex(); idx.insert(crt, m.obstacles[0])
    chk = CollisionChecker(m, PlacerConfig(), idx)
    assert chk.check(Rect(-1, 0.8, 1, 1.8), Side.TOP) is None        # 0.2 mm into the courtyard: ok
    assert chk.check(Rect(-1, 0.6, 1, 1.6), Side.TOP) == "courtyard"  # 0.4 mm: too far


# ---------------------------------------------------------------------------
# Restore hidden / moved references
# ---------------------------------------------------------------------------

def _restore_board():
    ok = _with_mask(make_chip("R1", 5, 5))
    hid = _with_mask(make_chip("R2", 5, 9)); hid.reference_field.visible = False
    fab = _with_mask(make_chip("C1", 12, 5)); fab.reference_field.layer = L.BL_F_Fab
    nt = _with_mask(make_chip("NT1", 12, 9), mask=False); nt.reference_field.visible = False
    bot = _with_mask(make_chip("C2", 15, 12, L.BL_B_Cu)); bot.reference_field.layer = L.BL_F_SilkS  # wrong side
    return [ok, hid, fab, nt, bot]


def test_find_references_to_restore():
    fps = _restore_board()
    items, _ = kicad_io.find_references_to_restore(board_with_edges(fps))
    got = {it.ref: it for it in items}
    assert set(got) == {"R2", "C1", "NT1", "C2"}                    # R1 is fine
    assert got["R2"].hidden and not got["R2"].layer
    assert got["C1"].layer and not got["C1"].hidden
    assert got["C2"].layer                                         # top silk on a bottom part
    assert got["NT1"].all_pads_masked and not got["R2"].all_pads_masked


def test_restore_without_placing(monkeypatch, tmp_path):
    fps = _restore_board()
    board = SelBoard(fps, shapes=board_with_edges([]).shapes)
    _plugin_env(monkeypatch, tmp_path, board)
    assert cli.restore_main(["--no-dialog", "--no-place"]) == 0
    by = {fp.reference_field.text.value: fp.reference_field for fp in fps}
    assert by["R2"].visible and by["C1"].layer == L.BL_F_SilkS and by["C2"].layer == L.BL_B_SilkS
    assert by["NT1"].visible is False                              # net tie left alone by default
    assert len(board.commits) == 1


def test_restore_and_place_is_one_undo_step(monkeypatch, tmp_path):
    fps = _restore_board()
    hid = fps[1]
    old = hid.reference_field.text.position.y
    board = SelBoard(fps, shapes=board_with_edges([]).shapes)
    _plugin_env(monkeypatch, tmp_path, board)
    assert cli.restore_main(["--no-dialog", "--include-masked"]) == 0
    assert len(board.commits) == 1 and "Show and place" in board.commits[0]
    f = hid.reference_field
    assert f.visible and f.layer == L.BL_F_SilkS
    assert f.text.position.y != old                                # re-placed next to R2
    assert fps[3].reference_field.visible                          # net tie included on request


def test_restore_nothing_to_do(monkeypatch, tmp_path):
    board = SelBoard([make_chip("R1", 5, 5)], shapes=board_with_edges([]).shapes)
    _plugin_env(monkeypatch, tmp_path, board)
    assert cli.restore_main(["--no-dialog"]) == 0 and board.commits == []


def test_footprint_selector_selects_by_uid():
    from types import SimpleNamespace as NS
    from auto_silkscreen.kicad_io import FootprintSelector

    class Board:
        def __init__(self):
            self.fps = [NS(id=NS(value=u)) for u in ("a", "b", "c")]
            self.selected = ["x"]

        def get_footprints(self):
            return self.fps

        def clear_selection(self):
            self.selected = []

        def add_to_selection(self, items):
            self.selected += [i.id.value for i in items]

    b = Board()
    s = FootprintSelector(b)
    assert s.select(["c", "a", "gone"]) == 2 and b.selected == ["c", "a"]
    assert s.select([]) == 0 and b.selected == []


def test_footprint_selector_zooms_to_selection_with_fallback():
    from types import SimpleNamespace as NS
    from auto_silkscreen.kicad_io import FootprintSelector

    class Board:
        fps = [NS(id=NS(value="a"))]
        def get_footprints(self): return self.fps
        def clear_selection(self): pass
        def add_to_selection(self, items): pass

    class KiCad:
        def __init__(self, ok_actions): self.ok, self.ran = ok_actions, []
        def run_action(self, name):
            self.ran.append(name)
            if name not in self.ok:
                raise RuntimeError("unknown action")
            return 1                                              # RAS_OK

    k = KiCad({"common.Control.zoomFitSelection"})
    assert FootprintSelector(Board(), k).select(["a"], focus=True) == 1
    assert k.ran == ["common.Control.zoomFitSelection"]
    k = KiCad({"common.Control.centerSelection"})                 # zoom action missing: pan instead
    assert FootprintSelector(Board(), k).select(["a"], focus=True) == 1
    assert k.ran == list(FootprintSelector.FOCUS_ACTIONS)
    k = KiCad(set())
    assert FootprintSelector(Board(), k).select(["a"], focus=True) == 1       # never raises
    k = KiCad({"common.Control.zoomFitSelection"})
    FootprintSelector(Board(), k).select(["a"])                    # no focus unless asked
    assert k.ran == []


def test_commits_name_the_document_for_multi_editor_sessions():
    """KiCad 10 rejects BeginCommit/EndCommit without a document when the
    schematic editor is open too; kipy 0.8 has no field for it, so the
    header goes in as an extra field 1 (Begin) / 4 (End)."""
    pytest.importorskip("kipy")
    from types import SimpleNamespace as NS
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    from kipy.proto.common.types import base_types_pb2 as bt
    from auto_silkscreen import kicad_io

    doc = bt.DocumentSpecifier()
    doc.type = bt.DocumentType.DOCTYPE_PCB
    doc.board_filename = "AFCI_X00.kicad_pcb"
    sent = []

    class Client:
        def send(self, cmd, resp):
            sent.append(cmd.SerializeToString())
            r = resp()
            if hasattr(r, "id"):
                r.id.value = "abc"
            return r

    board = NS(_doc=doc, _kicad=Client(), updated=[],
               update_items=lambda items: None)
    changed = kicad_io._commit(board, [object()], "Place refs")
    assert changed == 1 and len(sent) == 2

    # decode with the server-side schema (BeginCommit.header = 1, EndCommit.header = 4)
    fd = descriptor_pb2.FileDescriptorProto(name="t_commit.proto", package="t_commit", syntax="proto3")
    fd.dependency.extend(["common/types/base_types.proto", "common/commands/editor_commands.proto"])
    hdr = ".kiapi.common.types.ItemHeader"
    msg = fd.message_type.add(name="B")
    msg.field.add(name="header", number=1, type=11, label=1, type_name=hdr)
    msg = fd.message_type.add(name="E")
    for n, num, t, tn in (("id", 1, 11, ".kiapi.common.types.KIID"), ("message", 3, 9, None), ("header", 4, 11, hdr)):
        f = msg.field.add(name=n, number=num, type=t, label=1)
        if tn:
            f.type_name = tn
    pool = descriptor_pool.Default()
    pool.Add(fd)
    B = message_factory.GetMessageClass(pool.FindMessageTypeByName("t_commit.B"))
    E = message_factory.GetMessageClass(pool.FindMessageTypeByName("t_commit.E"))
    assert B.FromString(sent[0]).header.document.board_filename == "AFCI_X00.kicad_pcb"
    end = E.FromString(sent[1])
    assert end.header.document.board_filename == "AFCI_X00.kicad_pcb"
    assert end.message == "Place refs" and end.id.value == "abc"


def test_failed_whole_footprint_update_is_closed_not_dropped():
    """KiCad 10.0.9 crashes when a commit with many whole footprints is dropped,
    so what it already took stays and the user is pointed to undo."""
    pytest.importorskip("kipy")
    from types import SimpleNamespace as NS
    from kipy.proto.common.types import base_types_pb2 as bt
    from auto_silkscreen import kicad_io
    sent = []

    class Client:
        def send(self, cmd, resp):
            sent.append(type(cmd).__name__ + (":drop" if getattr(cmd, "action", 0) == 2 else ""))
            r = resp()
            if hasattr(r, "id"):
                r.id.value = "abc"
            return r

    def boom(items):
        raise RuntimeError("update failed")

    board = NS(_doc=bt.DocumentSpecifier(), _kicad=Client(), update_items=boom)
    with pytest.raises(RuntimeError, match="Ctrl.Z.*update failed"):
        kicad_io._commit(board, [object()], "x")
    assert sent == ["BeginCommit", "EndCommit"]



def _resize_all(board, by_uid):
    items = list(by_uid.values())
    for fp in items:
        fp.reference_field.text.attributes.size = mm(1.0, 1.0)
    return kicad_io._commit(board, items, "test write")


def _with_unknown_item(fp, type_name, value):
    """`fp` as KiCad would send it, with one more child of a type kipy doesn't know."""
    from kipy.proto.board import board_types_pb2
    proto = board_types_pb2.FootprintInstance()
    proto.CopyFrom(fp.proto)
    proto.definition.items.add(type_url=f"type.googleapis.com/{type_name}", value=value)
    return proto


def test_item_types_newer_than_kipy_are_kept_as_is():
    """KiCad 10.0.7+ sends ReferencePoint inside footprints; kipy 0.8 raised
    NotImplementedError and the whole board was unreadable."""
    from kipy.proto.common.types import base_types_pb2 as bt
    value = bt.KIID(value="point-1").SerializeToString()
    proto = _with_unknown_item(make_chip("R1", 5, 5), "kiapi.board.types.AutoSilkscreenTestItem", value)

    kicad_io.tolerate_unknown_items()
    kicad_io.tolerate_unknown_items()                              # harmless when repeated
    fp = FootprintInstance(proto=proto)
    model = KiCadReader(FakeKiCad(), board_with_edges([fp]), PlacerConfig()).read()
    assert model.part_by_ref("R1").courtyard.w == pytest.approx(3.05, abs=0.01)

    # written back as a whole footprint, the item is still there, unchanged
    sent = [i for i in fp.proto.definition.items if i.type_url.endswith("AutoSilkscreenTestItem")]
    assert [i.value for i in sent] == [value]
    assert len(fp.proto.definition.items) == len(proto.definition.items)


def test_write_back_check_covers_unknown_items():
    from kipy.proto.common.types import base_types_pb2 as bt
    kicad_io.tolerate_unknown_items()
    fps = [FootprintInstance(proto=_with_unknown_item(
        make_chip("R1", 5, 5), "kiapi.board.types.AutoSilkscreenTestItem",
        bt.KIID(value=v).SerializeToString())) for v in ("a", "b")]
    before = kicad_io._snapshot(fps[:1])
    assert list(before) == ["uid-R1"]                              # the snapshot isn't cut short
    assert kicad_io._collateral(board_with_edges(fps[:1]), before) == {}
    ref, diffs = kicad_io._collateral(board_with_edges(fps[1:]), before)["uid-R1"]
    assert ref == "R1" and len(diffs) == 1 and "__unknown_items__" in diffs[0]


def test_dict_diff_lists_paths():
    a = {"x": 1, "y": {"z": [1, 2]}, "gone": 5}
    b = {"x": 1, "y": {"z": [1, 3]}, "new": 7}
    assert kicad_io.dict_diff(a, b) == ["gone: 5 -> None", "new: None -> 7", "y.z[1]: 2 -> 3"]


def test_write_back_check_logs_changes_outside_the_reference_field(caplog, monkeypatch):
    import logging
    monkeypatch.setattr(kicad_io, "PROTECT_FOOTPRINTS", False)
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = board_with_edges(fps)
    by_uid = {fp.id.value: fp for fp in fps}
    original_update = board.update_items

    def lossy_update(items):                 # a server that also alters the footprint's description
        original_update(items)
        for fp in items:
            if fp.reference_field.text.value == "R2":
                fp.proto.description_field.text.text.text = "changed by the server"
    board.update_items = lossy_update
    with caplog.at_level(logging.INFO, logger="auto_silkscreen"):
        _resize_all(board, by_uid)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "footprint R2: other data changed" in text and "description" in text
    assert "footprint R1" not in text


def _add_polygon(fp, points, closed=True):
    """Silkscreen polygon, as KiCad sends it (points in mm)."""
    from google.protobuf.any_pb2 import Any
    from kipy.proto.board import board_types_pb2
    shape = board_types_pb2.BoardGraphicShape()
    shape.layer = L.BL_F_SilkS
    outline = shape.shape.polygon.polygons.add().outline
    for x, y in points:
        node = outline.nodes.add()
        node.point.x_nm, node.point.y_nm = int(x * 1e6), int(y * 1e6)
    outline.closed = closed
    proto = board_types_pb2.FootprintInstance()
    proto.CopyFrom(fp.proto)
    item = Any()
    item.Pack(shape)
    proto.definition.items.append(item)
    return FootprintInstance(proto=proto)


TRIANGLE = [(4, 4), (5, 4), (5, 5)]


@pytest.mark.parametrize("points, closed, loses", [
    (TRIANGLE, True, False),
    (TRIANGLE + TRIANGLE[:1], True, True),                 # closing point repeated (U15, U16, U18)
    (TRIANGLE + TRIANGLE[:1], False, False),               # an open line may end where it starts
    (TRIANGLE + TRIANGLE[-1:], True, True),                # same point twice in a row
])
def test_polygons_kicad_would_simplify_are_recognised(points, closed, loses):
    assert kicad_io._loses_points(_add_polygon(make_chip("R1", 5, 5), points, closed)) is loses


def test_whole_footprint_write_leaves_out_footprints_that_would_change(monkeypatch):
    """Fallback path: decided before sending, without a trial commit."""
    monkeypatch.setattr(kicad_io, "PROTECT_FOOTPRINTS", True)
    fps = [make_chip("R1", 5, 5), _add_polygon(make_chip("R2", 5, 9), TRIANGLE + TRIANGLE[:1])]
    board = board_with_edges(fps)
    n = _resize_all(board, {fp.id.value: fp for fp in fps})
    assert n == 1 and [fp.reference_field.text.value for fp in board.updated] == ["R1"]
    assert board.dropped == 0 and len(board.commits) == 1
    assert kicad_io.WRITE_REPORT["lossy"] == ["R2"] and "R2" in kicad_io.write_warning()

    monkeypatch.setattr(kicad_io, "PROTECT_FOOTPRINTS", False)     # switched off: written anyway
    board.updated.clear()
    assert _resize_all(board, {fp.id.value: fp for fp in fps}) == 2 and len(board.updated) == 2


class KiCadServer:
    """Answers like KiCad 10: a field is only accepted with its footprint as container."""

    def __init__(self, fps, refuse=()):
        self.stored = {fp.id.value: FootprintInstance(proto=fp.proto) for fp in fps}
        self.refuse, self.log = set(refuse), []

    def send(self, cmd, resp_type):
        from kipy.proto.common.commands.editor_commands_pb2 import ItemStatusCode
        name, r = type(cmd).__name__, resp_type()
        if name == "BeginCommit":
            r.id.value = "c1"
        elif name == "EndCommit":
            name += ":drop" if cmd.action == 2 else ""
        else:
            fp = self.stored.get(cmd.header.container.value)
            for item in cmd.items:
                result = r.updated_items.add()
                if fp is None or fp.reference_field.text.value in self.refuse:
                    result.status.code = ItemStatusCode.ISC_INVALID_TYPE
                    result.status.error_message = "Tried to create an item of type PCB_FIELD_T, which is unhandled"
                else:
                    item.Unpack(fp._proto.reference_field)
                    result.status.code = ItemStatusCode.ISC_OK
        self.log.append(name)
        return r


def _server_board(fps, refuse=()):
    from types import SimpleNamespace as NS
    from kipy.proto.common.types import base_types_pb2 as bt
    server, whole = KiCadServer(fps, refuse), []
    return NS(_doc=bt.DocumentSpecifier(), _kicad=server, whole=whole, update_items=whole.extend,
              get_footprints=lambda: list(server.stored.values()))


def test_only_the_reference_fields_are_written():
    fps = [make_chip("R1", 5, 5), _add_polygon(make_chip("R2", 5, 9), TRIANGLE + TRIANGLE[:1])]
    board = _server_board(fps)
    before = kicad_io._snapshot(board.get_footprints())
    assert _resize_all(board, {fp.id.value: fp for fp in fps}) == 2
    assert board.whole == []                                        # no footprint was sent
    assert board._kicad.log == ["BeginCommit", "UpdateItems", "UpdateItems", "EndCommit"]
    assert all(fp.reference_field.text.attributes.size.x == 1_000_000 for fp in board.get_footprints())
    assert kicad_io._collateral(board, before) == {}
    assert kicad_io.WRITE_REPORT == {"lossy": [], "altered": []}


def test_refused_field_falls_back_to_whole_footprints():
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = _server_board(fps, refuse=["R2"])
    assert _resize_all(board, {fp.id.value: fp for fp in fps}) == 2
    assert len(board.whole) == 2
    assert board._kicad.log == ["BeginCommit", "UpdateItems", "UpdateItems", "EndCommit:drop",
                                "BeginCommit", "EndCommit"]

@pytest.mark.parametrize("silent, log", [
    ("UpdateItems", ["BeginCommit", "EndCommit"]),                  # what KiCad took is kept, undo removes it
    ("EndCommit", ["BeginCommit", "UpdateItems", "UpdateItems"]),
    ("BeginCommit", []),
])
def test_no_answer_never_leads_to_a_second_write(silent, log):
    """A timeout says nothing about what KiCad did or will still do."""
    from kipy.errors import ConnectionError as NoConnection
    fps = [make_chip("R1", 5, 5), make_chip("R2", 5, 9)]
    board = _server_board(fps)
    answer = board._kicad.send

    def send(cmd, resp_type):
        if type(cmd).__name__ == silent:
            raise NoConnection("Timed out")
        return answer(cmd, resp_type)
    board._kicad.send = send
    with pytest.raises(RuntimeError, match="Ctrl.Z.*Timed out"):
        _resize_all(board, {fp.id.value: fp for fp in fps})
    assert board.whole == [] and board._kicad.log == log


def test_slow_answers_are_waited_for():
    """Closing a commit on a real board took KiCad longer than kipy's 2 s."""
    import threading
    import time
    import uuid
    pynng = pytest.importorskip("pynng")
    from kipy.proto.common import ApiResponse, ApiStatusCode
    from google.protobuf.empty_pb2 import Empty
    address = f"ipc://auto-silkscreen-test-{uuid.uuid4().hex}" if sys.platform == "win32" \
        else f"ipc:///tmp/auto-silkscreen-test-{uuid.uuid4().hex}"
    with pynng.Rep0(listen=address, recv_timeout=5000, send_timeout=5000) as server:
        def serve():
            server.recv()
            time.sleep(2.5)
            reply = ApiResponse()
            reply.status.status = ApiStatusCode.AS_OK
            reply.message.Pack(Empty())
            server.send(reply.SerializeToString())
        thread = threading.Thread(target=serve)
        thread.start()
        kicad_io.connect(address).ping()
        thread.join()
