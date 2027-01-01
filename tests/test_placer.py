"""Run with:  python -m pytest -q tests"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from auto_silkscreen import PlacerConfig, run  # noqa: E402
from auto_silkscreen.geometry import Rect, is_vertical  # noqa: E402
from auto_silkscreen.model import BoardModel, Side  # noqa: E402
from synth_board import Builder, make_board  # noqa: E402


def by_ref(result):
    return {p.ref: p for p in result.placements}


# ---------------------------------------------------------------------------
# Algorithm on synthetic boards
# ---------------------------------------------------------------------------

def test_demo_board_places_everything_without_overlap():
    res = run(make_board(), PlacerConfig())
    assert res.violations == []
    assert not res.failed, res.report()


def test_isolated_part_goes_on_top_centered():
    res = run(make_board(), PlacerConfig())
    d1 = by_ref(res)["D1"]
    part = make_board().part_by_ref("D1")
    assert d1.direction == "top"
    assert d1.rect.y1 <= part.courtyard.y0          # above the courtyard
    assert abs(d1.rect.cx - part.courtyard.cx) < 1e-6


def test_horizontal_only_never_rotates():
    cfg = PlacerConfig(orientation="horizontal")
    res = run(make_board(), cfg)
    assert res.violations == []
    assert all(not is_vertical(p.angle) for p in res.placed)


def test_direction_order_is_respected():
    cfg = PlacerConfig(directions=["bottom", "top"])
    res = run(make_board(), cfg)
    assert by_ref(res)["D1"].direction == "bottom"


def test_selection_only_moves_selected_and_respects_fixed_refs():
    board = make_board()
    only = {board.part_by_ref("C1").uid}
    res = run(board, PlacerConfig(), only_uids=only)
    assert [p.ref for p in res.placements] == ["C1"]
    assert res.violations == []


def test_keep_existing_if_valid():
    board = make_board()
    first = run(board, PlacerConfig())
    # feed the result back as the "current" positions, then re-run incrementally
    for pl in first.placed:
        board.part_by_ref(pl.ref).text_rect = pl.rect
        board.part_by_ref(pl.ref).text_angle = pl.angle
    cfg = PlacerConfig(strategy_options={"keep_existing_if_valid": True})
    second = run(board, cfg)
    assert all(p.direction == "existing" for p in second.placed)


def test_bottom_side_ignores_top_smd_pads():
    b = Builder(10, 10)
    b.chip("C1", 5, 5, 0, "0805", side=Side.TOP)
    b.chip("C2", 5, 5, 0, "0805", side=Side.BOTTOM)   # same spot, other side
    res = run(b.build(), PlacerConfig())
    assert res.violations == [] and not res.failed


def test_unplaceable_part_is_reported():
    b = Builder(4, 2.2)                     # board barely larger than the part
    b.chip("R1", 2, 1.1, 0, "0603")
    res = run(b.build(), PlacerConfig())
    assert len(res.failed) == 1
    assert "outside_board" in res.failed[0].note or "edge" in res.failed[0].note


def test_parts_that_share_a_designator_are_skipped():
    """Both got the position of one of them."""
    def board(names, hidden=False):
        b = Builder(40, 30)
        for name, x, y in zip(names, (10, 20, 30), (10, 10, 20)):
            b.chip(name, x, y)
        for i, p in enumerate(b.parts):
            p.uid = f"uid-{i}"
            p.visible = not (hidden and p.ref == "X")
        return b.build()
    m = board(["R1", "X", "X"])
    for only, placed, skipped in ((None, ["R1"], 2), ({"uid-1"}, [], 1), ({"uid-0"}, ["R1"], 0)):
        res = run(m, PlacerConfig(), only)
        assert [p.ref for p in res.placements if p.ok] == placed and not res.failed and not res.violations
        assert res.skipped == ["X (designator used more than once)"] * skipped
        assert res.duplicates == ({"X": 2} if skipped else {})
        assert ("X (2 parts)" in res.report()) == bool(skipped)
    assert run(board(["R1", "X", "X"], hidden=True), PlacerConfig()).duplicates == {}     # not placed anyway
    assert len(run(board(["R1", "X", "Y"]), PlacerConfig()).placed) == 3


def test_dense_grid_performance_and_validity():
    b = Builder(60, 60)
    n = 0
    for i in range(18):
        for j in range(18):
            b.chip(f"C{n}", 3 + i * 3.0, 3 + j * 3.0, 90 * ((i + j) % 2))
            n += 1
    t = time.perf_counter()
    res = run(b.build(), PlacerConfig())
    dt = time.perf_counter() - t
    assert res.violations == []
    assert len(res.placed) / len(res.placements) > 0.9, res.report()
    assert dt < 30


def test_snapshot_roundtrip(tmp_path):
    board = make_board()
    p = tmp_path / "b.json"
    board.to_json(p)
    again = BoardModel.from_json(p)
    assert len(again.parts) == len(board.parts)
    assert len(again.obstacles) == len(board.obstacles)
    r1 = [(x.ref, [round(v, 4) for v in x.rect.to_list()]) for x in run(board, PlacerConfig()).placements]
    r2 = [(x.ref, [round(v, 4) for v in x.rect.to_list()]) for x in run(again, PlacerConfig()).placements]
    assert r1 == r2


def test_config_rejects_typos():
    with pytest.raises(ValueError):
        PlacerConfig.from_dict({"orientaton": "auto"})
    cfg = PlacerConfig.from_dict({"clearance": {"pad": 0.3}})
    assert cfg.clearance["pad"] == 0.3 and cfg.clearance["via"] == 0.10


def test_rect_basics():
    a = Rect(0, 0, 1, 1)
    assert not a.intersects(Rect(1, 0, 2, 1))           # touching is fine
    assert a.intersects(Rect(1.05, 0, 2, 1), 0.1)       # closer than clearance
    assert a.contains(Rect(0.2, 0.2, 0.8, 0.8))


def test_bogus_and_huge_obstacles_do_not_hang():
    from auto_silkscreen.model import Obstacle, ObstacleKind
    from auto_silkscreen.spatial import GridIndex
    b = Builder(40, 30)
    b.chip("R1", 10, 10, 0, "0603")
    b.chip("R2", 20, 10, 0, "0603")
    b.obs.append(Obstacle(Rect(-2147.0, -2147.0, 2147.0, 2147.0), ObstacleKind.PAD))   # bogus API box
    b.obs.append(Obstacle(Rect(float("nan"), 0, 1, 1), ObstacleKind.SILK))
    b.obs.append(Obstacle(Rect(0, 0, 39, 29), ObstacleKind.COURTYARD, Side.TOP, "ENCL"))  # enclosure
    t = time.perf_counter()
    res = run(b.build(), PlacerConfig())
    assert time.perf_counter() - t < 5
    assert not res.failed and res.violations == []
    # the grid keeps oversize items out of the cell table
    g = GridIndex(2.0)
    g.insert(Rect(0, 0, 500, 500), "big")
    assert g.big_count == 1 and [i for _, i in g.query(Rect(10, 10, 11, 11))] == ["big"]


@pytest.mark.parametrize("avoid", [True, False])
def test_avoid_vias_switch(avoid):
    b = Builder(20, 20)
    b.chip("R1", 10, 10, 0, "0603")
    b.via(10, 8.6, 0.5)                       # right where the "top" label would go
    res = run(b.build(), PlacerConfig(avoid_vias=avoid, orientation="horizontal"))
    pl = res.placements[0]
    via = Rect.from_center(10, 8.6, 0.5, 0.5)
    assert res.violations == [] and pl.ok
    if avoid:
        assert not pl.rect.intersects(via, 0.1)
    else:
        assert pl.direction == "top" and pl.rect.intersects(via)


def test_config_layers_merge():
    cfg = PlacerConfig.from_layers([{"orientation": "horizontal", "clearance": {"pad": 0.3}},
                                    {"avoid_vias": False, "clearance": {"via": 0.2}}])
    assert cfg.orientation == "horizontal" and cfg.avoid_vias is False
    assert cfg.clearance["pad"] == 0.3 and cfg.clearance["via"] == 0.2 and cfg.clearance["silk"] == 0.15
    assert "via" in cfg.ignored_kinds


def test_follow_vertical_part_gets_vertical_label_on_long_side():
    b = Builder(20, 20)
    b.chip("R1", 10, 10, 90, "0603")                  # rotated -> vertical
    b.chip("R2", 5, 5, 0, "0603")                     # horizontal
    res = run(b.build(), PlacerConfig())               # default orientation = follow
    pl = by_ref(res)
    assert is_vertical(pl["R1"].angle) and pl["R1"].direction == "left"
    assert not is_vertical(pl["R2"].angle) and pl["R2"].direction == "top"


def test_follow_without_rotating_directions():
    b = Builder(20, 20)
    b.chip("R1", 10, 10, 270, "0603")
    res = run(b.build(), PlacerConfig(rotate_directions=False))
    assert is_vertical(res.placements[0].angle) and res.placements[0].direction == "top"


def test_follow_aligns_labels_with_vertical_parts():
    def board():
        b = Builder(40, 14)
        for i in range(16):                            # vertical 0603s, 2.2 mm pitch
            b.chip(f"R{i}", 3 + i * 2.2, 7, 90, "0603")
        return b.build()
    follow = run(board(), PlacerConfig(orientation="follow"))
    old = run(board(), PlacerConfig(orientation="auto"))
    assert follow.violations == [] and not follow.failed
    assert all(is_vertical(p.angle) for p in follow.placed)       # parallel to the parts
    assert sum(is_vertical(p.angle) for p in old.placed) < len(old.placed) / 2   # old: mostly horizontal


def test_unplaceable_ref_kept_in_place_is_respected():
    """B can't be placed and keeps its current spot, which happens to be A's
    favourite spot. A must not end up on top of it."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(40, 20)
    b.chip("A1", 10, 10, 0, "0805")                          # bigger -> placed first
    b.chip("B1", 30, 10, 0, "0402")
    b.obs.append(Obstacle(Rect(25, 5, 35, 15), ObstacleKind.SILK, Side.TOP))   # B1 boxed in
    m = b.build()
    first_try = run(make_copy(m), PlacerConfig(orientation="horizontal", far_search=False))
    spot = by_ref(first_try)["A1"].rect                      # where A1 goes without B1's text
    m.part_by_ref("B1").text_rect = Rect.from_center(spot.cx, spot.cy, 1.2, 0.95)

    res = run(m, PlacerConfig(orientation="horizontal", far_search=False, relax_on_fail=False,
                              legibility=False))
    pl = by_ref(res)
    assert not pl["B1"].ok and pl["A1"].ok
    assert not pl["A1"].rect.intersects(m.part_by_ref("B1").text_rect, 0.15)
    assert res.violations == []


def test_validate_reports_overlap_with_kept_ref():
    from auto_silkscreen.engine import validate
    from auto_silkscreen.model import Placement
    b = Builder(20, 20)
    b.chip("A1", 10, 10, 0, "0805")
    b.chip("B1", 5, 5, 0, "0402")
    m = b.build()
    a_rect = Rect.from_center(10, 8.3, 1.5, 0.95)
    m.part_by_ref("B1").text_rect = a_rect
    pls = [Placement("A1", "uid-A1", True, a_rect, 0.0, (10, 8.3), "top"),
           Placement("B1", "uid-B1", False, note="x")]
    assert any("A1" in v for v in validate(m, PlacerConfig(), pls, []))


def test_new_overlaps_only_reports_new_ones():
    from auto_silkscreen.engine import new_overlaps
    b = Builder(20, 20)
    b.chip("R1", 10, 10, 0, "0603")
    b.chip("R2", 10, 12.2, 0, "0603")
    m = b.build()
    m.part_by_ref("R1").text_rect = Rect.from_center(10, 8.6, 1.4, 0.9)    # above R1, clear
    m.part_by_ref("R2").text_rect = Rect.from_center(14, 12.2, 1.4, 0.9)   # beside R2, clear
    assert new_overlaps(m, PlacerConfig(), {"R1": m.part_by_ref("R1").text_rect}) == []
    grown = Rect.from_center(10, 8.6, 4.0, 2.6)                            # big text hits R1's pads
    msgs = new_overlaps(m, PlacerConfig(), {"R1": grown})
    assert msgs and msgs[0].startswith("R1") and "pad" in msgs[0]


def make_copy(m):
    import copy
    return copy.deepcopy(m)


def _blocked_horizontal_board():
    """R1 (horizontal 0603): a vertical label fits on top, a horizontal one doesn't."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(30, 30)
    b.chip("R1", 15, 15, 0, "0603")
    c = b.parts[0].courtyard
    # two posts above R1, 1.5 mm apart: room for a vertical label, not a horizontal one
    for x in (c.cx - 1.5, c.cx + 1.5):
        b.obs.append(Obstacle(Rect(x - 0.75, c.y0 - 4, x + 0.75, c.y0 - 0.1), ObstacleKind.SILK, Side.TOP))
    return b


def test_follow_horizontal_part_never_gets_vertical_label():
    res = run(_blocked_horizontal_board().build(), PlacerConfig())
    pl = res.placements[0]
    assert pl.ok and not is_vertical(pl.angle) and pl.direction != "top"


def test_follow_strict_fails_instead_of_rotating_and_fallback_is_last_resort():
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = _blocked_horizontal_board()
    c = b.parts[0].courtyard
    for r in (Rect(c.x0 - 6, c.y0 - 4, c.x0 - 0.05, c.y1 + 4), Rect(c.x1 + 0.05, c.y0 - 4, c.x1 + 6, c.y1 + 4),
              Rect(c.x0 - 6, c.y1 + 0.05, c.x1 + 6, c.y1 + 6)):
        b.obs.append(Obstacle(r, ObstacleKind.SILK, Side.TOP))       # left, right, bottom blocked
    strict = run(b.build(), PlacerConfig(far_max_gap=3.0))           # doesn't get past the obstacles
    assert not strict.placements[0].ok
    loose = run(b.build(), PlacerConfig(far_max_gap=3.0, follow_fallback=True))
    pl = loose.placements[0]
    assert pl.ok and is_vertical(pl.angle) and pl.direction == "top"


def test_partial_clearance_in_constructor_keeps_defaults():
    cfg = PlacerConfig(clearance={"courtyard": -0.2})
    assert cfg.clearance["pad"] == 0.05 and cfg.clearance["courtyard"] == -0.2
    cfg = PlacerConfig(clearance={k: -0.1 for k in PlacerConfig().clearance})
    from auto_silkscreen.strategies.base import CollisionChecker
    assert CollisionChecker(None, cfg, None)._reach > 0          # never a negative query radius


def test_far_search_places_boxed_in_part_without_moving_others():
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(40, 30)
    b.chip("R1", 20, 15, 0, "0603")
    b.chip("R2", 30, 15, 0, "0603")
    c = b.parts[0].courtyard
    b.obs.append(Obstacle(c.inflate(1.4), ObstacleKind.SILK, Side.TOP, "X"))   # nothing within 1.5 mm
    off = run(b.build(), PlacerConfig(far_search=False))
    assert not by_ref(off)["R1"].ok
    on = run(b.build(), PlacerConfig())
    pl = by_ref(on)
    assert pl["R1"].ok and pl["R1"].direction.startswith("far")
    assert pl["R2"].direction == "top" and on.violations == []    # unaffected neighbour


def test_no_overlap_left_when_rip_up_runs_out(monkeypatch):
    """Out of rip-up rounds: the conflicting ref is given up on (stays where
    it was) rather than left overlapping."""
    import auto_silkscreen.engine as eng
    from auto_silkscreen.model import Obstacle, ObstacleKind
    monkeypatch.setattr(eng, "MAX_RIPUP_ROUNDS", 1)
    b = Builder(40, 20)
    b.chip("A1", 10, 10, 0, "0805")
    b.chip("B1", 30, 10, 0, "0402")
    b.obs.append(Obstacle(Rect(25, 5, 35, 15), ObstacleKind.SILK, Side.TOP))
    m = b.build()
    spot = by_ref(run(make_copy(m), PlacerConfig(orientation="horizontal", far_search=False)))["A1"].rect
    m.part_by_ref("B1").text_rect = Rect.from_center(spot.cx, spot.cy, 1.2, 0.95)
    res = run(m, PlacerConfig(orientation="horizontal", far_search=False, relax_on_fail=False,
                              legibility=False))
    pl = by_ref(res)
    assert res.violations == []
    assert not pl["A1"].ok and "could not be placed" in pl["A1"].note


def _stacked_pair():
    """Two 0603s stacked with no room between them, sides blocked: labels can
    only go above the pair or below it. R2 is the upper one."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(30, 30)
    b.chip("R2", 15, 13.3, 0, "0603")       # upper
    b.chip("R1", 15, 14.8, 0, "0603")       # lower
    for x0, x1 in ((5, 13.4), (16.6, 25)):
        b.obs.append(Obstacle(Rect(x0, 5, x1, 25), ObstacleKind.SILK, Side.TOP))
    return b.build()


def test_stacked_parts_labels_keep_their_order():
    res = run(_stacked_pair(), PlacerConfig(order="ref"))          # lower part (R1) goes first
    pl = by_ref(res)
    assert pl["R1"].ok and pl["R2"].ok and res.violations == []
    assert pl["R2"].rect.cy < pl["R1"].rect.cy                    # upper part's label stays above


FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.parametrize("legibility", [False, True])
def test_real_board_c122_r149_labels_follow_part_order(legibility):
    """Crop of the AFCI_X00 board: C122 sits above R149. Their labels used to
    come out swapped (C122's below R149) without the legibility rules."""
    m = BoardModel.from_json(FIXTURES / "c122_r149.json")
    res = run(m, PlacerConfig(avoid_vias=False, legibility=legibility, push_away=False, group_far=False, align_labels=False))
    pl = by_ref(res)
    c122, r149 = pl["C122"], pl["R149"]
    assert c122.ok and r149.ok
    assert c122.rect.cy < r149.rect.cy
    if legibility:
        assert res.violations == []


def test_label_closer_to_a_neighbour_is_rejected():
    from auto_silkscreen.strategies.base import LegibilityChecker
    from auto_silkscreen.spatial import GridIndex
    m = _stacked_pair()
    leg = LegibilityChecker(m, PlacerConfig(), GridIndex())
    r1, r2 = m.part_by_ref("R1"), m.part_by_ref("R2")
    above_r2 = Rect.from_center(r2.courtyard.cx, r2.courtyard.y0 - 0.6, 1.5, 0.9)
    assert leg.check(r2, above_r2) is None                         # right next to its own part
    assert leg.check(r1, above_r2) == "ambiguous"                  # R1's label on top of R2



def test_misleading_old_spot_is_not_kept_and_does_not_push_neighbours():
    """B1 can't be placed; its old label sits far away, next to A1. Keeping it
    would push A1 off its spot and leave a label that reads as A1's."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(40, 20)
    b.chip("A1", 10, 10, 0, "0805")
    b.chip("B1", 30, 10, 0, "0402")
    b.obs.append(Obstacle(Rect(25, 5, 35, 15), ObstacleKind.SILK, Side.TOP))
    m = b.build()
    cfg = PlacerConfig(orientation="horizontal", assoc_labelled_neighbour=False, far_max_gap=3.0)   # B1 stays boxed in
    spot = by_ref(run(make_copy(m), cfg))["A1"].rect
    m.part_by_ref("B1").text_rect = Rect.from_center(spot.cx, spot.cy, 1.2, 0.95)
    res = run(m, cfg)
    pl = by_ref(res)
    assert not pl["B1"].ok and pl["B1"].action == "keep_misleading"   # stays where it was
    old = m.part_by_ref("B1").text_rect
    assert pl["A1"].ok and not pl["A1"].rect.intersects(old)     # A1 moved off it (room enough)
    assert res.violations == []


def test_real_board_tp3_moves_off_tp4_old_label():
    """Crop of the AFCI_X00 board. TP4 is boxed in by R74, C38 and TP3, so (without
    the search further away) it keeps its old (misleading) label, which sat right where TP3's label went.
    TP3's label has to make way instead of printing on top of it."""
    m = BoardModel.from_json(FIXTURES / "tp3_tp4.json")
    sel = {p.uid for p in m.parts if p.ref in ("C38", "R74", "TP3", "TP4")}
    res = run(m, PlacerConfig(gap=0.0, max_gap=5.0, avoid_vias=False, push_away=False, far_search=False, assoc_labelled_neighbour=False), sel)
    pl = by_ref(res)
    assert pl["TP4"].action == "keep_misleading"
    tp4_old = m.part_by_ref("TP4").text_rect
    for ref in ("C38", "R74", "TP3"):
        assert pl[ref].ok and not pl[ref].rect.intersects(tp4_old), ref
    assert res.violations == []


def test_unplaced_ref_reports_who_blocks_it(tmp_path):
    m = BoardModel.from_json(FIXTURES / "tp3_tp4.json")
    sel = {p.uid for p in m.parts if p.ref in ("C38", "R74", "TP3", "TP4")}
    res = run(m, PlacerConfig(gap=0.0, max_gap=5.0, avoid_vias=False, push_away=False, far_search=False, assoc_labelled_neighbour=False), sel)
    tp4 = by_ref(res)["TP4"]
    owners = [b["owner"] for b in tp4.blockers]
    assert {"R74", "C38", "TP3"} <= set(owners[:5])               # the three neighbours
    assert all(b["n"] > 0 and b["kinds"] for b in tp4.blockers)
    assert "mainly blocked by" in tp4.note and "R74" in tp4.note

    import json
    from auto_silkscreen.cli import write_failure_report
    path = tmp_path / "last_failures.json"
    write_failure_report(path, m, res.placements, 4)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["selected"] == 4
    item = data["items"][0]
    assert item["ref"] == "TP4" and item["action"] == "keep_misleading"
    r74 = next(b for b in item["blockers"] if b["owner"] == "R74")
    assert r74["uid"] == m.part_by_ref("R74").uid                 # so the dialog can select it


def test_push_away_moves_neighbour_labels_to_place_boxed_in_ref():
    """TP4 is boxed in by the labels of R74, C38 and TP3. Pushing one of them
    out of the way places it; nothing is moved that wasn't part of the run."""
    m = BoardModel.from_json(FIXTURES / "tp3_tp4.json")
    cfg = PlacerConfig(gap=0.0, max_gap=5.0, avoid_vias=False, far_search=False, assoc_labelled_neighbour=False)
    sel = {p.uid for p in m.parts if p.ref in ("C38", "R74", "TP3", "TP4")}
    off = run(make_copy(m), PlacerConfig(gap=0.0, max_gap=5.0, avoid_vias=False, push_away=False, far_search=False, assoc_labelled_neighbour=False), sel)
    assert not by_ref(off)["TP4"].ok
    res = run(m, cfg, sel)
    pl = by_ref(res)
    assert all(p.ok for p in res.placements) and res.violations == []
    assert pl["TP4"].direction.startswith("pushed")
    assert any(pl[r].rect != by_ref(off)[r].rect for r in ("C38", "R74", "TP3"))
    # selecting only TP4: the others' labels are not part of the run and stay put
    m2 = BoardModel.from_json(FIXTURES / "tp3_tp4.json")
    only = run(m2, cfg, {m2.part_by_ref("TP4").uid})
    assert not by_ref(only)["TP4"].ok
    assert "blocked" in by_ref(only)["TP4"].note


def test_local_repair_moves_a_neighbour_to_make_room():
    """R1 is placed first and takes the only spot R2 could use; R1 has another
    spot. Local repair lets R2 choose first and R1 moves."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(40, 30)
    b.chip("R2", 20, 15, 0, "0603")
    b.chip("R1", 20, 12.2, 0, "0603")
    a = b.parts[0].courtyard
    # R2: only its top is free (towards B1); bottom, left and right are blocked
    for r in (Rect(a.x0 - 8, a.y1 + 0.05, a.x1 + 8, a.y1 + 8),
              Rect(a.x0 - 8, a.y0 - 0.5, a.x0 - 0.05, a.y1 + 8),
              Rect(a.x1 + 0.05, a.y0 - 0.5, a.x1 + 8, a.y1 + 8)):
        b.obs.append(Obstacle(r, ObstacleKind.SILK, Side.TOP, "X"))
    r1 = b.parts[1].courtyard                       # R1: top blocked, so it prefers the gap below
    b.obs.append(Obstacle(Rect(r1.x0 - 8, r1.y0 - 8, r1.x1 + 8, r1.y0 - 0.05), ObstacleKind.SILK, Side.TOP, "X"))
    m = b.build()
    cfg = dict(order="ref", directions=["top", "bottom", "left", "right"],
               far_search=False, relax_on_fail=False, legibility=False)
    off = by_ref(run(make_copy(m), PlacerConfig(local_repair=False, push_away=False, **cfg)))
    on_res = run(m, PlacerConfig(push_away=False, **cfg))
    on = by_ref(on_res)
    assert off["R1"].ok and not off["R2"].ok                       # greedy: R1 took R2's spot
    assert on["R2"].ok and on["R1"].ok and on_res.violations == []
    assert on["R1"].rect != off["R1"].rect                         # R1 made room


def _labelled_pair(with_label: bool):
    """R1 and R2 side by side. A label for R1 sits 3 mm to the right of R1,
    0.5 mm from R2: nearer to R2, so normally it reads as R2's."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(40, 20)
    b.chip("R1", 10, 10, 0, "0603")
    b.chip("R2", 15, 10, 0, "0603")
    m = b.build()
    r2 = m.part_by_ref("R2")
    index = None
    from auto_silkscreen.spatial import GridIndex
    index = GridIndex()
    if with_label:                                   # R2's own label, right below R2
        lab = Rect.from_center(r2.courtyard.cx, r2.courtyard.y1 + 0.15 + 0.475, 1.6, 0.95)
        index.insert(lab, Obstacle(lab, ObstacleKind.REF, Side.TOP, "R2"))
    return m, index, Rect.from_center(r2.courtyard.x1 + 0.5 + 0.8, 8.0, 1.6, 0.95)


def test_neighbour_with_own_label_does_not_claim_nearer_labels():
    from auto_silkscreen.strategies.base import LegibilityChecker
    for flag, with_label, expected in ((True, False, "ambiguous"), (True, True, None),
                                       (False, True, "ambiguous")):
        m, index, rect = _labelled_pair(with_label)
        r1 = m.part_by_ref("R1")
        # make the candidate clearly nearer to R2 than to R1
        rect = Rect.from_center(m.part_by_ref("R2").courtyard.x1 + 1.2, 10.0, 1.6, 0.95)
        leg = LegibilityChecker(m, PlacerConfig(assoc_labelled_neighbour=flag), index)
        assert leg.check(r1, rect) == expected, (flag, with_label)


def test_labelled_neighbour_rule_places_boxed_in_refs_on_real_board():
    m = BoardModel.from_json(FIXTURES / "tp3_tp4.json")
    sel = {p.uid for p in m.parts if p.ref in ("C38", "R74", "TP3", "TP4")}
    res = run(m, PlacerConfig(gap=0.0, max_gap=5.0, avoid_vias=False, push_away=False), sel)
    assert all(p.ok for p in res.placements) and res.violations == []


def _relpos_ctx():
    from auto_silkscreen.model import Obstacle, ObstacleKind
    from auto_silkscreen.spatial import GridIndex
    from auto_silkscreen.strategies.base import CollisionChecker, PlacementContext
    b = Builder(60, 30)
    b.chip("R1", 20, 15, 0, "0603")
    b.chip("R2", 26, 15, 0, "0603")                       # right of R1
    m = b.build()
    index = GridIndex()
    cfg = PlacerConfig()
    label2 = Rect.from_center(26, 18, 1.6, 0.95)           # R2's label, below R2
    index.insert(label2, Obstacle(label2, ObstacleKind.REF, Side.TOP, "R2"))
    return m, PlacementContext(m, cfg, index, CollisionChecker(m, cfg, index))


def test_relative_position_penalty_counts_inverted_axes():
    m, ctx = _relpos_ctx()
    r1 = m.part_by_ref("R1")
    # R2 is 6 mm right of R1 (same height); R2's label is at x=26
    consistent = Rect.from_center(22, 12, 1.6, 0.95)       # R1's label left of R2's label
    inverted_x = Rect.from_center(31, 12, 1.6, 0.95)       # R1's label right of R2's label
    assert ctx.relative_position_penalty(r1, consistent) == 0.0
    assert ctx.relative_position_penalty(r1, inverted_x) > 0.0
    # R2 and R1 have the same y: no y offset between the parts, so y isn't compared
    below = Rect.from_center(22, 25, 1.6, 0.95)
    assert ctx.relative_position_penalty(r1, below) == 0.0
    ctx.cfg.relpos_radius = 3.0                            # R2 is 6 mm away: out of range
    assert ctx.relative_position_penalty(r1, inverted_x) == 0.0


def test_relpos_options_keep_real_boards_valid():
    m = BoardModel.from_json(FIXTURES / "c122_r149.json")
    for kw in (dict(w_relpos=0.0), dict(w_relpos=2.0), dict(w_relpos=2.0, refine_relpos=False)):
        res = run(make_copy(m), PlacerConfig(avoid_vias=False, **kw))
        assert res.violations == [], kw


def test_square_parts_may_use_either_text_direction():
    from auto_silkscreen.strategies.rule_based import RingCandidateGenerator, is_squarish
    b = Builder(20, 20)
    b.chip("R1", 5, 5, 0, "0603")
    m = b.build()
    tp = make_copy(m.part_by_ref("R1"))
    tp.courtyard = Rect.from_center(10, 10, 1.05, 1.05)          # round test point
    gen = RingCandidateGenerator(PlacerConfig())
    assert is_squarish(tp, 1.3) and len(gen.angles_for(tp)) == 2
    assert len(gen.angles_for(m.part_by_ref("R1"))) == 1          # 0603 keeps strict follow
    assert len(RingCandidateGenerator(PlacerConfig(square_ratio=1.0)).angles_for(tp)) == 1


def test_failure_summary_groups_by_action():
    from auto_silkscreen.cli import failure_summary
    from auto_silkscreen.model import Placement
    f = [Placement("TP4", "u", False, note="blocked; old spot is misleading", action="keep_misleading"),
         Placement("R9", "v", False, note="blocked"),
         Placement("C1", "w", False, note="blocked", action="hide")]
    txt = failure_summary(f, PlacerConfig())
    assert "Adjust by hand (1): TP4" in txt and "Position kept (1): R9" in txt and "Hidden (1): C1" in txt
    assert "Fab" not in txt


def test_fab_option_is_gone_but_old_configs_still_load():
    cfg = PlacerConfig.from_dict({"on_fail": "fab", "on_fail_misleading": "fab"})
    assert cfg.on_fail == "keep" and cfg.on_fail_misleading == "keep"


def test_progress_reports_increasing_fractions_and_can_cancel(monkeypatch):
    from auto_silkscreen import progress
    monkeypatch.setattr(progress, "MIN_INTERVAL", 0.0)        # the demo board runs in milliseconds
    seen = []
    progress.set_handler(lambda f, text: seen.append((f, text)))
    try:
        run(make_board(), PlacerConfig())
    finally:
        progress.set_handler(None)
    fracs = [f for f, _ in seen]
    assert fracs and fracs == sorted(fracs)                       # never goes backwards
    assert 0.0 <= fracs[0] and fracs[-1] <= 0.97
    assert any("Placing references" in t for _, t in seen)
    placing = [f for f, t in seen if t.startswith("Placing references")]
    assert len(placing) > 5                                       # per-part updates, not just start/end

    calls = []

    def cancel_after_a_few(f, text):
        calls.append(f)
        if len(calls) > 5:
            raise progress.Cancelled()
    progress.set_handler(cancel_after_a_few)
    try:
        with pytest.raises(progress.Cancelled):
            run(make_board(), PlacerConfig())
    finally:
        progress.set_handler(None)


def test_progress_rounds_fill_the_stage_without_going_back(monkeypatch):
    from auto_silkscreen import progress
    monkeypatch.setattr(progress, "MIN_INTERVAL", 0.0)
    seen = []
    progress.set_handler(lambda f, text: seen.append(f))
    try:
        progress.phase(0.2, 0.8, "x")
        for rnd in range(3):
            for k in range(1, 4):
                progress.step(k, 3, "x", part=rnd, parts=3)
    finally:
        progress.set_handler(None)
    assert seen == sorted(seen) and abs(seen[0] - 0.2) < 1e-9 and abs(seen[-1] - 0.8) < 1e-9


def test_progress_is_silent_without_a_handler():
    from auto_silkscreen import progress
    progress.set_handler(None)
    progress.phase(0.1, 0.2, "x")
    progress.step(1, 2)
    progress.tick(1, 2)
    progress.finish()


# ---------------------------------------------------------------------------
# Group placement: parts that sit together and all found no spot
# ---------------------------------------------------------------------------

def _boxed_cluster():
    """C1 C2 / R1 R2 in a tight 2x2 block. A thick ring of silkscreen closes the
    block in, except a pocket next to C2 where only C2's label fits."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(60, 40)
    for ref, x, y in (("C1", 25.0, 19.0), ("C2", 28.2, 19.0), ("R1", 25.0, 20.6), ("R2", 28.2, 20.6)):
        b.chip(ref, x, y, 0, "0603")
    u = Rect.union_all([p.courtyard for p in b.parts])
    t, m = 4.0, 0.1
    slabs = [Rect(u.x0 - m - t, u.y0 - m - t, u.x1 + m + t, u.y0 - m),          # top
             Rect(u.x0 - m - t, u.y1 + m, u.x1 + m + t, u.y1 + m + t),          # bottom
             Rect(u.x0 - m - t, u.y0 - m, u.x0 - m, u.y1 + m),                  # left
             Rect(u.x1 + m, u.y0 - m, u.x1 + m + t, 18.35),                     # right, above the window
             Rect(u.x1 + m, 19.85, u.x1 + m + t, u.y1 + m)]                     # right, below the window
    slabs.append(Rect(u.x1 + m + 1.9, 18.35, u.x1 + m + t, 19.85))                    # closes the window: a pocket
    for r in slabs:
        b.obs.append(Obstacle(r, ObstacleKind.SILK, Side.TOP, "X"))
    return b.build()


# far_max_gap: a single label can't get across the ring of _boxed_cluster
GROUP_CFG = dict(far_search=True, far_max_gap=3.0, push_away=False, relax_on_fail=False, order="ref", w_relpos=0.0)


def test_unplaceable_cluster_gets_one_block_that_mirrors_the_parts_and_takes_the_middle_one_along():
    off = by_ref(run(_boxed_cluster(), PlacerConfig(group_far=False, place_rows=False, **GROUP_CFG)))
    assert not off["R1"].ok and not off["R2"].ok and not off["C1"].ok
    assert off["C2"].ok and off["C2"].direction == "right"          # fits on its own through the window

    res = run(_boxed_cluster(), PlacerConfig(**GROUP_CFG))
    pl = by_ref(res)
    assert res.violations == [] and all(p.ok for p in res.placements), res.report()
    assert all(pl[r].direction.startswith("group") for r in ("C1", "C2", "R1", "R2"))
    assert set(pl["C2"].group) == {"C1", "C2", "R1", "R2"}           # C2 came along
    cx = {r: pl[r].rect.cx for r in pl}
    cy = {r: pl[r].rect.cy for r in pl}
    assert cx["C1"] < cx["C2"] and cx["R1"] < cx["R2"]              # left/right as the parts
    assert cy["C1"] < cy["R1"] and cy["C2"] < cy["R2"]              # above/below as the parts
    block = Rect.union_all([p.rect for p in res.placements])
    assert block.w < 8 and block.h < 5                              # one compact block


def test_group_leaves_a_part_that_fits_on_its_own_when_companions_are_off():
    res = run(_boxed_cluster(), PlacerConfig(group_companions=False, **GROUP_CFG))
    pl = by_ref(res)
    assert res.violations == [] and all(p.ok for p in res.placements)
    assert pl["C2"].direction == "right"
    assert all(pl[r].direction.startswith("group") for r in ("C1", "R1", "R2"))


def test_group_falls_back_to_individual_search_when_there_is_no_area():
    res = run(_boxed_cluster(), PlacerConfig(group_max_gap=2.0, **GROUP_CFG))     # too close to clear the ring
    pl = by_ref(res)
    assert not any(p.direction.startswith("group") for p in res.placements)
    assert not pl["R1"].ok and pl["C2"].ok


def test_real_board_r125_cluster_is_placed_as_one_block():
    """Crop of the AFCI_X00 board: R125, R126, C99 (and C101) sit in a tight
    block, all unplaceable nearby. Their labels used to end up scattered
    around it; now they form one block arranged like the parts."""
    m = BoardModel.from_json(FIXTURES / "group_r125.json")
    res = run(m, PlacerConfig(avoid_vias=False, far_max_gap=5.0))
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    names = ("R125", "R126", "C99", "C101")
    assert all(pl[r].direction.startswith("group") for r in names)
    c = {r: m.part_by_ref(r).courtyard for r in names}
    for a, b in (("R125", "R126"), ("C99", "C101")):                 # left part -> left label
        assert (c[a].cx < c[b].cx) == (pl[a].rect.cx < pl[b].rect.cx)
    for a, b in (("C99", "R125"), ("C101", "R126")):                 # upper part -> upper label
        assert (c[a].cy < c[b].cy) == (pl[a].rect.cy < pl[b].rect.cy)
    block = Rect.union_all([pl[r].rect for r in names])
    assert block.w < 8 and block.h < 5


# ---------------------------------------------------------------------------
# Labels of parts in a row go to the same side
# ---------------------------------------------------------------------------

def _row_of_three():
    """R1 R2 R3 stand side by side. R1 and R2 can only have their labels below
    (above and left are blocked), R3 would rather go above (left and right are
    blocked). C1's label sits under R3 and R3 cannot slide away from it."""
    from auto_silkscreen.model import Obstacle, ObstacleKind
    b = Builder(60, 40)
    b.chip("C1", 25.0, 19.4, 0, "0603")
    for ref, x in (("R1", 20.0), ("R2", 22.0), ("R3", 24.0)):
        b.chip(ref, x, 15, 90, "0603")
    for r in (Rect(14, 8, 23.2, 13.4), Rect(14, 13.0, 19.2, 22), Rect(22.55, 16.5, 23.0, 18.4),
              Rect(24.9, 8, 32, 16.2)):
        b.obs.append(Obstacle(r, ObstacleKind.SILK, Side.TOP, "X"))
    return b.build()


ROW_CFG = dict(place_rows=False, order="ref", far_search=False, push_away=False, relax_on_fail=False, legibility=False, w_relpos=0.0)


def test_label_goes_to_the_side_its_row_uses_and_moves_the_label_in_the_way():
    off = by_ref(run(_row_of_three(), PlacerConfig(align_labels=False, **ROW_CFG)))
    assert off["R1"].rect.cy > 15 and off["R2"].rect.cy > 15 and off["R3"].rect.cy < 15   # R3 above, the others below
    res = run(_row_of_three(), PlacerConfig(**ROW_CFG))
    pl = by_ref(res)
    assert res.violations == [] and all(p.ok for p in res.placements)
    assert pl["R3"].rect.cy > 15 and pl["R3"].direction.startswith("aligned")             # now below, like R1 and R2
    assert pl["C1"].direction.startswith("moved") and pl["C1"].rect != off["C1"].rect      # C1's label made room


def test_alignment_is_given_up_when_it_costs_too_much():
    res = run(_row_of_three(), PlacerConfig(align_extra_cost=0.1, **ROW_CFG))
    assert by_ref(res)["R3"].rect.cy < 15


def test_every_label_is_in_the_index_once_after_each_step(monkeypatch):
    """Aligning a label used to leave its old position behind as an obstacle;
    later on the label seemed to be in conflict with itself and was taken up."""
    from auto_silkscreen import engine
    from auto_silkscreen.model import ObstacleKind
    steps = []

    def checked(name):
        step = getattr(engine, name)

        def wrapper(ctx, *args, **kw):
            out = step(ctx, *args, **kw)
            refs = {pl.ref for pl in out}
            everything = Rect(-1e4, -1e4, 1e4, 1e4)
            found = sorted((ob.owner, r.to_list()) for r, ob in ctx.index.query(everything)
                           if ob.kind == ObstacleKind.REF and ob.owner in refs)
            assert found == sorted((pl.ref, pl.rect.to_list()) for pl in out if pl.ok), name
            steps.append(name)
            return out
        monkeypatch.setattr(engine, name, wrapper)

    names = ("local_repair", "group_far", "far_search", "push_away", "relaxed_pass", "align_labels",
             "refine_relative_positions", "compact")
    for name in names:
        checked(name)
    for kw in (dict(ROW_CFG), dict(ROW_CFG, align_extra_cost=0.1)):          # aligned / given up
        run(_row_of_three(), PlacerConfig(**kw))
    run(BoardModel.from_json(FIXTURES / "group_r125.json"), PlacerConfig(avoid_vias=False, place_rows=False))
    assert set(steps) >= {"align_labels", "refine_relative_positions", "far_search"}


def test_alignment_leaves_a_whole_board_valid():
    m = BoardModel.from_json(FIXTURES / "group_r125.json")
    res = run(m, PlacerConfig(avoid_vias=False, far_max_gap=5.0))
    assert res.violations == [] and not res.failed


# ---------------------------------------------------------------------------
# Crowded areas are arranged anew (compact.py)
# ---------------------------------------------------------------------------

def _crowded():
    """A dense field of chips, upright (|) and lying (-)."""
    b = Builder(20, 20)
    for iy, row in enumerate((
            "C1- R2| C3- C4- C5|",
            "R6- C7- R8| R9| R10-",
            ". C11- R12| R13- R14-",
            "C15- R16- R17- R18| C19-",
            ". . C20| C21| .",
    )):
        for ix, chip in enumerate(row.split()):
            if chip != ".":
                b.chip(chip[:-1], 4 + ix * 2.6, 5 + iy * 2.1, 90 if chip[-1] == "|" else 0, "0402")
    return b.build()


def _distance(board, res):
    return sum(pl.rect.gap_to(board.part_by_ref(pl.ref).courtyard) if pl.ok else 10.0 for pl in res.placements)


def test_crowded_area_is_arranged_anew():
    cfg = dict(place_rows=False)
    m = _crowded()
    off = run(make_copy(m), PlacerConfig(compact_crowded=False, **cfg))
    on = run(m, PlacerConfig(**cfg))
    assert off.violations == [] and on.violations == []
    assert any(pl.direction.startswith("compact") for pl in on.placements)
    assert len(on.failed) <= len(off.failed)
    assert _distance(m, on) < _distance(m, off) - 1.0
    again = run(make_copy(m), PlacerConfig(**cfg))
    assert [(p.ref, p.rect.to_list(), p.angle) for p in again.placements] == \
           [(p.ref, p.rect.to_list(), p.angle) for p in on.placements]


def test_a_tidy_block_is_not_scattered():
    """Breaking up a block is only worth it if its labels end up near their parts."""
    from auto_silkscreen.compact import _Spot, _worth_splitting
    from auto_silkscreen.model import Placement
    parts = _crowded().parts_by_ref()
    a, b = sorted(parts)[:2]

    def label(ref, away):
        c = parts[ref].courtyard
        return Rect(c.x0, c.y0 - away - 1, c.x1, c.y0 - away)
    old = {r: Placement(r, "", True, label(r, 6.0), group=(a, b)) for r in (a, b)}

    def spots(*gaps):
        return {r: _Spot(label(r, g), 0.0, "top", g, 0.0, 0.0, []) for r, g in zip((a, b), gaps)}
    assert _worth_splitting(parts, old, spots(0.5, 3.5))
    assert not _worth_splitting(parts, old, spots(3.2, 2.2))
    assert not _worth_splitting(parts, old, {**spots(0.5, 0.5), b: None})
