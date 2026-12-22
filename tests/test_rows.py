"""Rows placed as strips, text direction by body shape, and the cost of squeezed positions."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from auto_silkscreen import PlacerConfig, run  # noqa: E402
from auto_silkscreen.geometry import Rect, is_vertical  # noqa: E402
from auto_silkscreen.model import BoardModel, Obstacle, ObstacleKind, Side  # noqa: E402
from auto_silkscreen.rows import SNAP, find_rows, spread  # noqa: E402
from auto_silkscreen.spatial import GridIndex  # noqa: E402
from auto_silkscreen.strategies import CollisionChecker, LegibilityChecker, PlacementContext  # noqa: E402
from auto_silkscreen.strategies.rule_based import RingCandidateGenerator, body_shape, gap_cost  # noqa: E402
from synth_board import Builder, make_board  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"

# the settings the boards of the fixtures are used with
TIGHT = dict(directions=["top", "left", "right", "bottom", "top_left", "top_right", "bottom_left", "bottom_right"],
             gap=0.0, max_gap=5.0, far_max_gap=5.0, max_slide=5.0, avoid_vias=False,
             clearance={"pad": 0.0, "silk": 0.0, "ref": 0.0, "mask": 0.0})


def by_ref(result):
    return {p.ref: p for p in result.placements}


def block(b, *rects):
    for r in rects:
        b.obs.append(Obstacle(r, ObstacleKind.SILK, Side.TOP, "X"))


def add_part(b, ref, x, y, w, h, rot=0):
    """A part with a w × h courtyard, whatever its rotation."""
    b._part(ref, Side.TOP, (x, y), rot, Rect.from_center(x, y, w, h), [Rect.from_center(x, y, w * 0.6, h * 0.6)])


def placement_context(model, cfg):
    index = GridIndex()
    for ob in model.obstacles:
        index.insert(ob.rect, ob)
    return PlacementContext(model, cfg, index, CollisionChecker(model, cfg, index),
                            legibility=LegibilityChecker(model, cfg, index))


# ---------------------------------------------------------------------------
# Text direction
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rot", [0, 90, 180, -90])
def test_text_follows_the_shape_of_the_body_not_the_rotation(rot):
    """Many footprints are drawn upright, so the rotation says nothing."""
    b = Builder(60, 30)
    add_part(b, "R1", 10, 15, 1.5, 3.0, rot)
    add_part(b, "R2", 25, 15, 3.0, 1.5, rot)
    add_part(b, "U1", 45, 15, 3.4, 3.05, rot)
    m = b.build()
    assert [body_shape(p, 1.3) for p in m.parts] == ["tall", "wide", "square"]
    pl = by_ref(run(m, PlacerConfig()))
    assert is_vertical(pl["R1"].angle) and pl["R1"].direction == "left"     # along the long side
    assert not is_vertical(pl["R2"].angle) and pl["R2"].direction == "top"
    assert not is_vertical(pl["U1"].angle) and pl["U1"].direction == "top"


def test_square_part_turns_its_text_only_when_horizontal_costs_much_more():
    def board():
        b = Builder(40, 40)
        add_part(b, "U1", 20, 20, 3.4, 3.05, -90)
        # above, below and right of U1 closed; left of it a slot for vertical text
        block(b, Rect(10, 10, 30, 18.4), Rect(10, 21.6, 30, 30), Rect(21.8, 18.4, 30, 21.6), Rect(10, 18.4, 17.1, 21.6))
        return b.build()

    pl = by_ref(run(board(), PlacerConfig(far_search=False, relax_on_fail=False)))["U1"]
    assert pl.ok and is_vertical(pl.angle)                       # nothing else fits
    pl = by_ref(run(board(), PlacerConfig(far_search=False, relax_on_fail=False, orientation="horizontal")))["U1"]
    assert not pl.ok


# ---------------------------------------------------------------------------
# Finding rows
# ---------------------------------------------------------------------------

def test_find_rows_takes_similar_parts_side_by_side_in_order():
    b = Builder(80, 40)
    for ref, x in (("R3", 14.0), ("R1", 10.0), ("R2", 12.0), ("R9", 20.0)):   # R9 is too far away
        b.chip(ref, x, 10, 90, "0603")
    b.chip("C1", 16.0, 10, 0, "0603")                                         # lies across
    b.chip("C5", 16.0, 13, 0, "0603", side=Side.BOTTOM)
    for ref, y in (("C2", 20.0), ("C3", 21.8)):                               # stacked
        b.chip(ref, 40, y, 0, "0603")
    add_part(b, "U1", 40, 24.5, 3.0, 3.0)                                     # square: never in a row
    assert find_rows(b.build().parts, 1.3) == [("x", ["R1", "R2", "R3"]), ("y", ["C2", "C3"])]


def test_spread_keeps_order_and_distance_and_moves_as_little_as_possible():
    assert spread([0.0, 5.0, 10.0], [1.0, 1.0]) == [0.0, 5.0, 10.0]           # room enough: nothing moves
    assert spread([0.0, 1.0, 2.0], [2.0, 2.0]) == pytest.approx([-1.0, 1.0, 3.0])
    assert spread([0.0, 0.5, 9.0], [2.0, 2.0]) == pytest.approx([-0.75, 1.25, 9.0])


# ---------------------------------------------------------------------------
# The three kinds of strips
# ---------------------------------------------------------------------------

def test_labels_of_a_row_are_in_line_on_one_side():
    b = Builder(60, 40)
    refs = [f"R{i}" for i in range(1, 7)]
    for i, ref in enumerate(refs):
        b.chip(ref, 20 + 1.8 * i, 20, 90, "0603")
    block(b, Rect(21.4, 17.2, 27.6, 18.6))            # no room above R2 to R5
    res = run(b.build(), PlacerConfig())
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    assert {pl[r].direction for r in refs} == {"row bottom"} and pl["R1"].group == tuple(refs)
    assert len({round(pl[r].rect.cy, 6) for r in refs}) == 1 and all(is_vertical(pl[r].angle) for r in refs)
    xs = [pl[r].rect.cx for r in refs]
    assert xs == sorted(xs)

    off = by_ref(run(b.build(), PlacerConfig(place_rows=False, align_labels=False)))
    assert not any(p.group for p in off.values())
    assert len({pl.direction for pl in off.values()}) > 1                     # one by one: not all below


def _pair_with_closed_sides():
    """R93 R95 side by side with no room above, below and to the right, like
    between two ICs. Left of them it is free."""
    b = Builder(50, 30)
    b.chip("R93", 25.0, 15, 0, "0603")
    b.chip("R95", 28.2, 15, 0, "0603")
    block(b, Rect(23.4, 8, 40, 14.2), Rect(23.4, 15.8, 40, 22), Rect(29.8, 14.2, 40, 15.8))
    return b


def test_row_without_room_beside_it_goes_beyond_its_end_in_order():
    m = _pair_with_closed_sides().build()
    res = run(m, PlacerConfig())
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    assert pl["R93"].direction == pl["R95"].direction == "row end left"
    assert pl["R93"].rect.x1 < pl["R95"].rect.x0 and pl["R95"].rect.x1 <= m.part_by_ref("R93").courtyard.x0 + 0.25
    assert pl["R93"].rect.cy == pytest.approx(pl["R95"].rect.cy)


def test_row_that_is_closed_in_goes_to_a_free_area_together():
    b = _pair_with_closed_sides()
    block(b, Rect(20.0, 8, 23.3, 22))                 # the left end as well
    m = b.build()
    res = run(m, PlacerConfig(group_far=False))
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    assert pl["R93"].direction == pl["R95"].direction == "row away left"
    assert pl["R93"].rect.cy == pytest.approx(pl["R95"].rect.cy) and pl["R93"].rect.x1 < pl["R95"].rect.x0
    assert 0 < pl["R93"].group_gap <= PlacerConfig().group_max_gap
    # ... but not further than allowed
    res = run(b.build(), PlacerConfig(group_far=False, far_search=False, group_max_gap=2.0))
    assert not any(p.group for p in res.placements) and res.violations == []


def _row_with_two_parts_closed_in():
    """R1 ... R6 side by side. There is room above R3 to R6 only, and beyond the right end."""
    b = Builder(60, 30)
    for i in range(6):
        b.chip(f"R{i + 1}", 20 + 1.7 * i, 15, 90, "0603")
    block(b, Rect(0, 0, 60, 11.4), Rect(0, 11.4, 22.5, 13.4), Rect(0, 11.4, 19.1, 30), Rect(0, 16.6, 34, 30),
          Rect(29.4, 11.4, 60, 13.9))
    return b


def test_whole_row_goes_to_its_end_if_a_part_of_it_finds_no_spot():
    m = _row_with_two_parts_closed_in().build()
    res = run(m, PlacerConfig())
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    rects = [pl[f"R{i}"].rect for i in range(1, 7)]
    assert {p.direction for p in res.placements} == {"row end right"}
    assert all(a.x1 < b.x0 for a, b in zip(rects, rects[1:])) and len({round(r.cy, 3) for r in rects}) == 1
    assert rects[0].x0 - m.part_by_ref("R6").courtyard.x1 < 0.5


def test_labels_make_room_for_a_row_that_goes_to_its_end():
    """D1 ... D3 have their labels on the left, where the row's labels need the space next to D1."""
    b = _row_with_two_parts_closed_in()
    for i in range(3):
        b.chip(f"D{i + 1}", 38, 15.2 + 1.7 * i, 0, "0603")
    stay = by_ref(run(b.build(), PlacerConfig(push_away=False)))
    assert not stay["R1"].ok and stay["R3"].direction == "row top" and stay["D1"].direction == "row left"
    res = run(b.build(), PlacerConfig())
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    assert {pl[f"R{i}"].direction for i in range(1, 7)} == {"row end right"}
    assert pl["D1"].direction == "moved right"                         # only the one that is in the way
    assert pl["D2"].rect == stay["D2"].rect and pl["D3"].rect == stay["D3"].rect
    assert pl["D2"].group == pl["D3"].group == ("D2", "D3")


def test_row_with_its_labels_in_many_places_is_put_together():
    """R1 and R2 could go to a free area on their own; then the labels of six equal
    parts would be in three places."""
    b = _row_with_two_parts_closed_in()
    b.obs = [o for o in b.obs if o.rect != Rect(0, 11.4, 19.1, 30)]        # room at the left end, a bit away
    block(b, Rect(0, 11.4, 5, 30), Rect(15.5, 11.4, 19.1, 30), Rect(5, 16.6, 15.5, 30),
          Rect(26.3, 11.4, 29.4, 13.4))                                    # and nothing above R5 and R6
    res = run(b.build(), PlacerConfig())
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    assert {pl[f"R{i}"].direction for i in range(1, 7)} == {"row end right"}


def test_short_strip_makes_way_for_a_label_that_is_far_from_its_part():
    """The labels of C1 and C2 fit above them or beyond their left end. The only
    room next to X1 is where C2's label is."""
    def board(with_x):
        b = Builder(60, 40)
        b.chip("C1", 20, 20, 90, "0603")
        b.chip("C2", 21.7, 20, 90, "0603")
        if with_x:
            b.chip("X1", 21.7, 14.8, 90, "0603")
        block(b, Rect(0, 0, 60, 13.2), Rect(0, 13.2, 20.7, 16.4), Rect(0, 16.4, 19.2, 18.7), Rect(22.7, 13.2, 60, 30), Rect(0, 21.6, 60, 23.5))
        return b.build()
    alone = by_ref(run(board(False), PlacerConfig()))
    assert alone["C1"].ok and alone["C2"].ok
    res = run(board(True), PlacerConfig())
    pl = by_ref(res)
    x1 = next(p for p in board(True).parts if p.ref == "X1")
    assert res.violations == [] and not res.failed
    assert pl["X1"].rect.gap_to(x1.courtyard) < 0.3
    assert pl["C1"].direction == pl["C2"].direction == "row end left"


def test_row_stays_as_it_is_if_somebody_would_lose_the_spot():
    b = _row_with_two_parts_closed_in()
    for i in range(3):
        b.chip(f"D{i + 1}", 38, 15.2 + 1.7 * i, 0, "0603")
    block(b, Rect(39.6, 12, 60, 30))                                   # D1's label can't change sides
    cfg = dict(far_search=False, relax_on_fail=False)
    got, before = by_ref(run(b.build(), PlacerConfig(**cfg))), by_ref(run(b.build(), PlacerConfig(push_away=False, **cfg)))
    assert not got["R1"].ok and {r: p.rect for r, p in got.items()} == {r: p.rect for r, p in before.items()}


def test_relaxed_label_survives_when_another_one_stays_in_place():
    """R1 fits with the relaxed clearances only. R2 finds nothing and keeps its old
    spot; that must not make R1 give up its own."""
    b = Builder(60, 30)
    b.chip("R1", 15, 15, 0, "0603")
    top = b.parts[0].courtyard.y0 - 0.02
    block(b, Rect(3, 3, 27, top - 1.15), Rect(3, top, 27, top + 0.01), Rect(3, top, 13.4, 27),   # 1.15 mm for 0.95
          Rect(16.6, top, 27, 27), Rect(3, 15.9, 27, 27))
    b.chip("R2", 45, 15, 0, "0603")
    block(b, Rect(35, 3, 58, 14.2), Rect(35, 15.8, 58, 27), Rect(35, 3, 43.4, 27), Rect(46.6, 3, 58, 27))
    res = run(b.build(), PlacerConfig())
    pl = by_ref(res)
    assert res.violations == [] and not pl["R2"].ok and pl["R2"].action == ""
    assert pl["R1"].ok and pl["R1"].direction.startswith("relaxed")


def test_real_board_r93_r95_and_the_ics_around_them():
    """Crop of the AFCI_X00 board. R93 and R95 lie between U41 and U42 with no
    room beside them. By hand, their labels went left, one after the other,
    and those of the SOT-23-6 parts were set horizontally."""
    m = BoardModel.from_json(FIXTURES / "row_r93_r95.json")
    res = run(m, PlacerConfig(**TIGHT))
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    assert pl["R93"].direction == pl["R95"].direction == "row end left"
    for ref in ("R93", "R95", "U41", "U42"):
        by_hand = m.part_by_ref(ref).text_rect
        assert not is_vertical(pl[ref].angle)
        assert abs(pl[ref].rect.cx - by_hand.cx) < 1 and abs(pl[ref].rect.cy - by_hand.cy) < 1, ref


def test_real_board_c36_to_r54_form_one_column_in_a_gap_barely_wider_than_the_text():
    """Crop of the AFCI_X00 board. Between the pads of U2 and C54 there is
    0.014 mm more room than C54's text needs, which positions in steps of
    0.05 mm miss. C54 then ended up behind C36's label on the other side."""
    m = BoardModel.from_json(FIXTURES / "row_c36_r54.json")
    res = run(m, PlacerConfig(**TIGHT))
    pl = by_ref(res)
    assert res.violations == [] and not res.failed
    column = ("C36", "C54", "C26", "R54")
    assert {pl[r].direction for r in column} == {"row left"} and set(pl["C36"].group) >= set(column)
    xs, ys = [pl[r].rect.cx for r in column], [pl[r].rect.cy for r in column]
    assert max(xs) - min(xs) <= 0.1 and ys == sorted(ys)
    assert {pl[r].direction for r in ("R96", "R34", "R27", "C33")} == {"row right"}


def test_strip_label_leaves_the_line_by_a_hair_if_that_makes_it_fit():
    def board(room):
        """A column with labels on the left, where the space for R2's label
        is `room` wider than its text."""
        b = Builder(40, 30)
        for i, ref in enumerate(("R1", "R2", "R3")):
            b.chip(ref, 20, 10 + 1.6 * i, 0, "0603")
        c = b.parts[1].courtyard
        block(b, Rect(c.x1 + 0.1, 5, c.x1 + 8, 18), Rect(c.x0 - 8, 5, c.x0 - 3, 18),       # right side closed
              Rect(c.x0 - 3, c.cy - 0.3, c.x0 - 0.02 - 1.59 - room, c.cy + 0.3),         # both ends of R2's space
              Rect(c.x0 - 0.02, c.cy - 0.3, c.x0 - 0.01, c.cy + 0.3))
        return b.build()
    cfg = dict(TIGHT, clearance=dict(TIGHT["clearance"], courtyard=0.0), directions=["left", "right"], far_search=False)
    m = board(0.01)
    pl = by_ref(run(m, PlacerConfig(**cfg)))
    assert {p.direction for p in pl.values()} == {"row left"}
    assert 0 < abs(pl["R2"].rect.cx - pl["R1"].rect.cx) <= SNAP + 1e-9
    assert pl["R1"].rect.cx == pytest.approx(pl["R3"].rect.cx)


def test_row_is_split_where_the_parts_change_not_inside_a_uniform_run():
    from auto_silkscreen.rows import alike
    b = Builder(40, 40)
    b.chip("C1", 20, 10, 0, "0805")
    b.chip("C2", 20, 11.7, 0, "0603")
    b.chip("C3", 20, 13.2, 0, "0603")
    b.chip("C4", 20, 16.0, 0, "0603")
    b.chip("C5", 20.3, 17.5, 0, "0603")
    p = b.parts
    assert [alike(a, c, "y") for a, c in zip(p, p[1:])] == [False, True, False, False]     # size, -, distance, offset


def test_free_shift_finds_the_smallest_shift_into_a_narrow_gap():
    b = Builder(40, 30)
    block(b, Rect(10, 10, 12, 20), Rect(14.006, 10, 16, 20))                  # 2.006 mm in between
    cfg = PlacerConfig(clearance={"silk": 0.0})
    shift = placement_context(b.build(), cfg).checker.free_shift
    label = Rect.from_center(13.03, 15, 2.0, 1.0)
    s = shift(label, Side.TOP, "x", 0.05)
    assert s == pytest.approx(-0.027) and shift(label, Side.TOP, "x", 0.01) is None  # to the middle of the gap
    assert shift(Rect.from_center(9.02, 15, 2.0, 1.0), Side.TOP, "x", 0.05) == pytest.approx(-0.025)   # not touching
    assert shift(label.translate(s, 0), Side.TOP, "x", 0.05) == 0.0           # free where it is
    assert shift(label, Side.TOP, "y", 0.05) is None and shift(label, Side.BOTTOM, "x", 0.05) == 0.0
    assert shift(Rect.from_center(13, 15, 2.1, 1.0), Side.TOP, "x", 0.5) is None     # too wide


def test_second_look_puts_a_poorly_placed_label_into_a_narrow_gap(monkeypatch):
    """R1's label fits above it, but between the positions that are tried first."""
    from auto_silkscreen import engine

    def label():
        b = Builder(40, 30)
        b.chip("R1", 20, 15, 0, "0603")
        top = b.parts[0].courtyard.y0 - 0.02
        block(b, Rect(10, top - 0.96 - 3, 30, top - 0.96), Rect(10, top, 30, top + 0.01))      # 0.96 mm for 0.95
        res = run(b.build(), PlacerConfig(**dict(TIGHT, w_direction=3.0)))
        assert res.violations == []
        return by_ref(res)["R1"]
    assert label().direction == "top"
    monkeypatch.setattr(engine, "second_look", lambda ctx, strategy, parts, placements: placements)
    assert label().direction == "left"


def test_rows_are_left_alone_when_only_problems_are_to_be_fixed():
    m = make_board()
    first = by_ref(run(m, PlacerConfig(place_rows=False)))
    for p in m.parts:
        p.text_rect, p.text_angle = first[p.ref].rect, first[p.ref].angle
    res = run(m, PlacerConfig(align_labels=False, strategy_options={"keep_existing_if_valid": True}))
    assert res.violations == [] and not any(p.group for p in res.placements)
    assert all(p.rect == first[p.ref].rect for p in res.placements)


@pytest.mark.parametrize("name, kw", [
    (name, kw) for names, kw in ((("c122_r149", "group_r125", "row_c36_r54", "row_r93_r95", "tp3_tp4"), {}),
                                 (("c122_r149", "group_r125", "row_r93_r95", "tp3_tp4"), TIGHT),
                                 (("c122_r149", "row_r93_r95"), dict(TIGHT, order="constrained")),
                                 (("group_r125", "tp3_tp4"), dict(orientation="auto"))) for name in names])
def test_real_boards_stay_valid(name, kw):
    res = run(BoardModel.from_json(FIXTURES / f"{name}.json"), PlacerConfig(**kw))
    assert res.violations == []


# ---------------------------------------------------------------------------
# Costs
# ---------------------------------------------------------------------------

def test_near_penalty_counts_parts_and_text_right_next_to_a_label():
    b = Builder(40, 30)
    b.chip("R1", 10, 15, 0, "0603")
    b.chip("R2", 10, 12.2, 0, "0603")
    m = b.build()
    cfg = PlacerConfig()
    ctx = placement_context(m, cfg)
    r1 = m.part_by_ref("R1")
    between = Rect.from_center(10, r1.courtyard.y0 - 0.15 - 0.475, 1.6, 0.95)     # fits, but between R1 and R2
    below = Rect.from_center(10, r1.courtyard.y1 + 0.15 + 0.475, 1.6, 0.95)
    assert ctx.check(r1, between) is None and ctx.check(r1, below) is None
    assert ctx.near_penalty(r1, between) > 0.5 and ctx.near_penalty(r1, below) == 0.0
    assert ctx.near_penalty(r1, between, {"R2"}) == 0.0                           # members of the same strip
    line = Rect.from_center(10, below.cy + 1.1, 1.6, 0.95)                        # another label right below it
    ctx.index.insert(line, Obstacle(line, ObstacleKind.REF, Side.TOP, "R9"))
    assert ctx.near_penalty(r1, below) == pytest.approx(0.4 * cfg.w_near)
    cfg.w_near = 0.0
    assert ctx.near_penalty(r1, between) == 0.0


def test_label_prefers_the_side_away_from_another_part():
    def label(**kw):
        b = Builder(40, 30)
        b.chip("R1", 10, 15, 0, "0603")
        add_part(b, "U1", 10, 10.8, 5, 5.2)           # its label just fits between U1 and R1
        return by_ref(run(b.build(), PlacerConfig(directions=["top", "bottom"], **kw)))["R1"]
    assert label(w_near=0.0).direction == "top"
    assert label(w_near=4.0).direction == "bottom"


def test_label_reaches_into_its_own_courtyard_only_where_space_is_tight():
    def label(**kw):
        b = Builder(40, 30)
        b.chip("R1", 10, 15, 0, "0603")               # courtyard starts at y = 14.27
        if kw:
            block(b, Rect(2, 5, 18, 13.0))            # leaves 1.27 mm, 1.1 mm are needed (0.95 + 0.15 to silkscreen)
        m = b.build()
        pl = by_ref(run(m, PlacerConfig(directions=["top"], far_search=False, relax_on_fail=False, max_slide=0.0, **kw)))["R1"]
        return pl, pl.ok and m.part_by_ref("R1").courtyard.y0 - pl.rect.y1
    assert label()[1] == pytest.approx(PlacerConfig().gap)     # room enough: the usual distance
    assert label(gap=0.3)[1] == pytest.approx(0.15)   # closer than intended rather than not at all
    pl, gap = label(gap=0.0, clearance={"silk": 0.4})
    assert pl.ok and -0.25 <= gap < 0
    assert not label(gap=0.0, clearance={"silk": 0.4, "courtyard": 0.0})[0].ok    # not allowed there


def test_candidates_in_order_are_the_same_as_all_of_them_sorted():
    m = make_board()
    gen = RingCandidateGenerator(PlacerConfig())
    for ref in ("U1", "R10", "D1"):
        part = m.part_by_ref(ref)
        every = sorted((round(c.cost, 9), c.direction, c.rect.to_list()) for c in gen.generate(part))
        ordered = [c for c in gen.in_order(part)]
        assert [c.cost for c in ordered] == sorted(c.cost for c in ordered)
        assert sorted((round(c.cost, 9), c.direction, c.rect.to_list()) for c in ordered) == every
        limited = list(gen.in_order(part, 2.0))
        assert limited and len(limited) == sum(c.cost <= 2.0 for c in ordered)


def test_gap_cost_is_lowest_at_the_intended_distance():
    cfg = PlacerConfig()
    costs = {g: gap_cost(cfg, g) for g in (-0.1, 0.05, cfg.gap, 0.4, 0.9)}
    assert costs[cfg.gap] == 0.0 and costs[0.05] < costs[-0.1] and costs[0.4] < costs[0.9]
    assert min(v for g, v in costs.items() if g != cfg.gap) > 0


def test_grid_index_finds_the_same_as_a_plain_search():
    rnd = random.Random(7)
    def some_rect():
        big = rnd.random() < 0.05
        return Rect.from_center(rnd.uniform(-20, 60), rnd.uniform(-20, 60),
                                rnd.uniform(0.1, 200 if big else 6), rnd.uniform(0.1, 200 if big else 6))
    index, items = GridIndex(), {}
    for i in range(300):
        r = some_rect()
        items[index.insert(r, i)] = (r, i)
    for h in rnd.sample(sorted(items), 100):
        index.remove(h)
        del items[h]
    for _ in range(300):
        q = some_rect()
        assert sorted(i for _, i in index.query(q)) == sorted(i for r, i in items.values() if r.intersects(q))
