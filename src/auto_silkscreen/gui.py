"""Settings dialog (wxPython).

KiCad creates plugin environments with --system-site-packages, so the
wxPython that ships with KiCad is importable here without extra installs.

The dialog is generated from the FIELDS table: to expose a new config option,
add a FieldSpec (dotted keys reach into dict fields, e.g. "clearance.pad").
"""

from __future__ import annotations

import copy
import logging
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import wx

from .config import PlacerConfig
from .i18n import N_, available, scope_name, tr
from .settings_store import SettingsStore

log = logging.getLogger("auto_silkscreen")

HEADER = ""                  # above the pages, next to "Save to"
GENERAL, SPACING, FONT, ADVANCED = N_("General"), N_("Spacing"), N_("Text"), N_("Advanced")


@dataclass
class FieldSpec:
    """One setting. The texts are English here and translated when shown."""
    key: str
    label: str
    kind: str                      # bool | float | choice | multi | order
    page: str
    group: str = ""
    help: str = ""
    choices: Sequence[Tuple[Any, str]] = ()
    rng: Tuple[float, float, float] = (0.0, 10.0, 0.05)
    digits: int = 2
    inline_help: bool = False


DIRECTION_CHOICES = [("top", "Above"), ("left", "Left"), ("right", "Right"), ("bottom", "Below"),
                     ("top_left", "Above left"), ("top_right", "Above right"),
                     ("bottom_left", "Below left"), ("bottom_right", "Below right")]

CLEAR = (-1.0, 5.0, 0.05)

FIELDS: List[FieldSpec] = [
    FieldSpec("language", "Language", "choice", HEADER, "",
              "Applies to all projects, from the next time an Auto Silkscreen window opens.",
              choices=list(available().items())),
    # ---- General -----------------------------------------------------------
    FieldSpec("avoid_vias", "Avoid vias", "bool", GENERAL, "Obstacles",
              "When off, references may sit on top of vias. For boards with plugged, filled or tented vias.",
              inline_help=True),
    FieldSpec("pad_include_mask", "Measure pads by their solder mask opening", "bool", GENERAL, "Obstacles",
              "Only pads with a solder mask opening are avoided, including the mask expansion. Pads covered by "
              "solder mask count as tracks and are not avoided. If all pads of a footprint are covered (a net "
              "tie, say), its courtyard isn't avoided either."),
    FieldSpec("sides", "Board sides", "multi", GENERAL, "Placement",
              choices=[("top", "Top"), ("bottom", "Bottom")]),
    FieldSpec("directions", "Direction priority", "order", GENERAL, "Placement",
              "Checked directions are used. The higher in the list, the more preferred.",
              choices=DIRECTION_CHOICES),
    FieldSpec("orientation", "Text direction", "choice", GENERAL, "Placement",
              "Follow the part: the text runs along the long side of the part. Parts that are about square "
              "(SOT-23-6, many ICs) get horizontal text, which is easier to read.",
              choices=[("follow", "Follow the part (recommended)"),
                       ("auto", "Horizontal first, vertical if it doesn't fit"),
                       ("horizontal", "Horizontal only"), ("keep", "Keep the current angle")]),
    FieldSpec("follow_fallback", "Allow the other text direction if nothing fits", "bool", GENERAL, "Placement",
              "Only with “Follow the part”. Off by default: the text of long parts always runs along their "
              "long side. When on, the other direction is tried once nothing fits in that direction."),
    FieldSpec("rotate_directions", "Turn the direction priority for vertical parts", "bool", GENERAL, "Placement",
              "Only with “Follow the part”: for vertical parts, above/left/right/below are turned by 90°. "
              "“Above” first becomes “left” first, so the reference sits along the long side."),
    FieldSpec("on_fail", "If nothing fits", "choice", GENERAL, "Placement",
              choices=[("keep", "Keep the current position"), ("hide", "Hide the reference")]),
    FieldSpec("strategy_options.keep_existing_if_valid", "Leave references that are already fine", "bool", GENERAL,
              "Which references", "Only fixes references with a problem. Useful for another pass on a board "
              "that is already done."),
    FieldSpec("skip_hidden", "Skip hidden references", "bool", GENERAL, "Which references"),

    # ---- Spacing -----------------------------------------------------------
    FieldSpec("gap", "First distance from the courtyard", "float", SPACING, "Reference position (mm)",
              rng=(0.0, 5.0, 0.05)),
    FieldSpec("gap_step", "Distance step", "float", SPACING, "Reference position (mm)", rng=(0.05, 2.0, 0.05)),
    FieldSpec("max_gap", "Largest distance", "float", SPACING, "Reference position (mm)", rng=(0.0, 10.0, 0.1)),
    FieldSpec("slide_step", "Sliding step along the edge", "float", SPACING, "Reference position (mm)",
              rng=(0.05, 2.0, 0.05)),
    FieldSpec("max_slide", "Largest slide", "float", SPACING, "Reference position (mm)",
              "Limit for sliding along the edge of large parts. It also determines how long a run takes.",
              rng=(0.0, 20.0, 0.5)),
    FieldSpec("far_search", "Search further away if nothing fits", "bool", SPACING, "Reference position (mm)",
              "Once all parts are done, references without a position get another search: further out, with the "
              "four corners, and without the sliding limit. The others are not affected and stay close to "
              "their parts."),
    FieldSpec("far_max_gap", "Largest distance of that search", "float", SPACING, "Reference position (mm)",
              rng=(0.5, 10.0, 0.5)),
    FieldSpec("clearance.pad", "Pads", "float", SPACING, "Minimum distance to obstacles (mm)",
              "With “Measure pads by their solder mask opening” on, this is the distance to the edge of the "
              "opening.", rng=CLEAR),
    FieldSpec("mask_expansion_min", "Assume at least this mask expansion", "float", SPACING,
              "Minimum distance to obstacles (mm)",
              "If the design has no mask expansion because the board house adds its own, enter their value "
              "(often 0.05).", rng=(0.0, 0.5, 0.01)),
    FieldSpec("clearance.via", "Vias", "float", SPACING, "Minimum distance to obstacles (mm)",
              "Has no effect when “Avoid vias” is off.", rng=CLEAR),
    FieldSpec("clearance.courtyard", "Courtyards (negative = may overlap)", "float", SPACING,
              "Minimum distance to obstacles (mm)",
              "A negative value lets a reference reach that far into a courtyard, its own part's included: "
              "-0.25 means at most 0.25 mm.",
              rng=CLEAR),
    FieldSpec("clearance.silk", "Other silkscreen", "float", SPACING, "Minimum distance to obstacles (mm)", rng=CLEAR),
    FieldSpec("clearance.ref", "Other references", "float", SPACING, "Minimum distance to obstacles (mm)", rng=CLEAR),
    FieldSpec("clearance.mask", "Solder mask openings", "float", SPACING, "Minimum distance to obstacles (mm)",
              rng=CLEAR),
    FieldSpec("clearance.edge", "Board edge", "float", SPACING, "Minimum distance to obstacles (mm)", rng=CLEAR),

    # ---- Text --------------------------------------------------------------
    FieldSpec("ref_text_height", "Height", "float", FONT, "Reference text (mm)", rng=(0.2, 5.0, 0.05)),
    FieldSpec("ref_text_width", "Width", "float", FONT, "Reference text (mm)", rng=(0.2, 5.0, 0.05)),
    FieldSpec("ref_text_thickness", "Line width", "float", FONT, "Reference text (mm)",
              "Follow your board house's minimum silkscreen line width.", rng=(0.02, 1.0, 0.01)),
    FieldSpec("resize_on_place", "Apply this size when placing", "bool", FONT, "Reference text (mm)",
              "References are first set to the size above and then placed with it, in the same undo step.",
              inline_help=True),

    # ---- Advanced ----------------------------------------------------------
    FieldSpec("place_rows", "Place references of parts in a row together", "bool", ADVANCED, "Algorithm",
              "References of similar parts side by side (or stacked) are placed as a unit, in the order of the "
              "parts: all on one side and in line; if there is no room, one after the other beyond an end of the "
              "row; otherwise together in a free area nearby. Has no effect with “Leave references that are "
              "already fine”."),
    FieldSpec("legibility", "Prevent mix-ups between parts", "bool", ADVANCED, "Algorithm",
              "A reference must be nearer to its own part than to any other, and references of parts above or "
              "beside each other must be in the same order as the parts. Better no position than one that gets "
              "misread."),
    FieldSpec("assoc_tolerance", "Tolerance for “nearest part” (mm)", "float", ADVANCED, "Algorithm",
              "A reference counts as unclear when it is closer to another part than to its own by more than this.",
              rng=(0.0, 1.0, 0.05)),
    FieldSpec("order", "Processing order", "choice", ADVANCED, "Algorithm",
              "Parts processed first get the best positions.",
              choices=[("area_desc", "Largest parts first"), ("area_asc", "Smallest parts first"),
                       ("position", "Top left to bottom right"), ("ref", "By reference"),
                       ("constrained", "Least free space first")]),
    FieldSpec("vertical_angle", "Angle of vertical text", "choice", ADVANCED, "Algorithm",
              choices=[(90.0, "90° (reads bottom to top)"), (270.0, "270° (reads top to bottom)")]),
    FieldSpec("max_courtyard_ratio", "Oversized courtyard limit", "float", ADVANCED, "Algorithm",
              "Parts whose courtyard covers more than this share of the board (enclosures, shields) are not "
              "treated as obstacles.", rng=(0.05, 1.0, 0.05)),
    FieldSpec("w_direction", "Per step down in direction priority", "float", ADVANCED,
              "Cost weights (the lowest cost wins)",
              "Cost added for each step down in the direction priority.", rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_gap", "Per mm of extra distance", "float", ADVANCED, "Cost weights (the lowest cost wins)",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_slide", "Per mm of sliding", "float", ADVANCED, "Cost weights (the lowest cost wins)",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_vertical", "Vertical text (with “Horizontal first”)", "float", ADVANCED,
              "Cost weights (the lowest cost wins)", rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_square_vertical", "Vertical text on square parts", "float", ADVANCED,
              "Cost weights (the lowest cost wins)",
              "Only with “Follow the part”: parts that are about square get vertical text only if every horizontal "
              "position costs this much more.", rng=(0.0, 20.0, 0.5), digits=1),
    FieldSpec("w_near", "Squeezed against another part", "float", ADVANCED, "Cost weights (the lowest cost wins)",
              "For positions that are allowed, but where the reference sits right against another part or "
              "another reference and is easily misread. The higher the weight, the more they are avoided.",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_relpos", "Per swap with a neighbour's reference", "float", ADVANCED,
              "Cost weights (the lowest cost wins)",
              "For references further away from their part: if a neighbour is on the right but its reference is "
              "on the left, that counts as one swap. The higher the weight, the more the references follow the "
              "arrangement of the parts. 0 = ignored.",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("refine_relpos", "Fine-tune far references once their neighbours are placed", "bool", ADVANCED, "Other",
              "References further away got their position before their neighbours had one. Once everything is "
              "placed, they choose again, but only move if they then follow the arrangement of the parts better "
              "and don't end up much further out."),
    FieldSpec("protect_footprints", "Skip footprints KiCad would change beyond the reference", "bool", ADVANCED,
              "Other",
              "Normally only the reference field is written and the rest of the footprint stays as it is. Only if "
              "KiCad refuses that, the whole footprint is rewritten. Polygons with repeated points are then "
              "simplified, and KiCad may report that the footprint doesn't match the library. When on, such "
              "footprints are skipped (the reference stays as it is) and listed in the result. When off, they "
              "are written anyway."),
    FieldSpec("edge_piece_len", "Board edge segment length (mm)", "float", ADVANCED, "Geometry",
              rng=(0.2, 5.0, 0.1), digits=1),
    FieldSpec("normalize_justify", "Centre-justify moved references", "bool", ADVANCED, "Other",
              "Recommended: positions are calculated for centred text."),
    FieldSpec("skip_locked", "Skip locked footprints", "bool", ADVANCED, "Other"),
    FieldSpec("local_repair", "Move nearby references to make room", "bool", ADVANCED, "If nothing fits",
              "For a reference that doesn't fit, nearby references from the same run are lifted, it chooses its "
              "position first, and the neighbours are placed again. Only used if they all fit; otherwise "
              "everything is put back."),
    FieldSpec("assoc_labelled_neighbour", "Neighbours with their own reference don't claim others", "bool", ADVANCED,
              "If nothing fits",
              "A reference that is closer to another part than to its own normally counts as misleading. When on, "
              "it doesn't if that neighbour has its own reference right next to it, so references of crowded "
              "parts can go to free space further away. When off, only the distance counts."),
    FieldSpec("align_labels", "Same side for parts in a row", "bool", ADVANCED, "If nothing fits",
              "References of parts side by side (or stacked) go on the same side where possible: all above, or "
              "all below. A reference that differs from its row moves to the side the row uses, and references in "
              "the way (from the same run) make room."),
    FieldSpec("align_extra_cost", "Highest extra cost for that", "float", ADVANCED, "If nothing fits",
              "In the cost units above (one step in direction priority is about 1). Beyond this, the reference "
              "is not aligned.",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("group_far", "Place references of adjacent parts as a group", "bool", ADVANCED, "If nothing fits",
              "If several parts right next to each other have no room, their references go to one free area "
              "nearby, arranged like the parts, instead of being scattered."),
    FieldSpec("group_companions", "Include parts in between that would fit", "bool", ADVANCED, "If nothing fits",
              "Small parts inside such a group whose references would fit on their own (the missing one of a 2×2 "
              "arrangement, say) come along, which looks tidier."),
    FieldSpec("group_max_gap", "Largest distance of a group (mm)", "float", ADVANCED, "If nothing fits",
              "Also applies to the references of a row that are placed together.",
              rng=(1.0, 20.0, 0.5), digits=1),
    FieldSpec("compact_crowded", "Rearrange crowded areas", "bool", ADVANCED, "If nothing fits",
              "Where references ended up far from their parts or found no position, the references around them are "
              "taken up as well and arranged anew. They may then be stacked next to the parts, in the order of the "
              "parts. Only used if the result is clearly better. Takes a few seconds on large boards."),
    FieldSpec("push_away", "Push blocking references further away", "bool", ADVANCED, "If nothing fits",
              "For a reference that only other references block: the position with the fewest of them is chosen, "
              "and they move to free spots further out. If that fails, everything is put back. Only moves "
              "references from the same run."),
    FieldSpec("relax_on_fail", "Try again with smaller clearances", "bool", ADVANCED, "If nothing fits",
              "References still without a position are tried once more with up to 0.35 mm of courtyard overlap "
              "and 0.08 mm to silkscreen and other references. Pads, vias, the board edge and the rules against "
              "mix-ups are not relaxed."),
    FieldSpec("on_fail_misleading", "If the current position is misleading", "choice", ADVANCED, "If nothing fits",
              "For references that keep their position because nothing fits: if it is closer to another part "
              "(crossed positions from an earlier run, say), keeping it misleads, and it would push out "
              "neighbours that are placed correctly.",
              choices=[("keep", "Keep it, don't push others out, list it in the result"),
                       ("hide", "Hide the reference")]),
]


# ---------------------------------------------------------------------------
# dotted-key access into a PlacerConfig
# ---------------------------------------------------------------------------

def get_value(cfg: PlacerConfig, key: str, default: Any = None) -> Any:
    head, _, rest = key.partition(".")
    v = getattr(cfg, head)
    return v.get(rest, default) if rest else v


def set_value(cfg: PlacerConfig, key: str, value: Any) -> None:
    head, _, rest = key.partition(".")
    if rest:
        d = dict(getattr(cfg, head))
        d[rest] = value
        setattr(cfg, head, d)
    else:
        setattr(cfg, head, value)


_CJK = "\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef"
_CLOSING = set("，。、；：）」』！？”’,.;:!?)")


def wrap_text(win: wx.Window, text: str, max_px: int) -> str:
    """Line-wrap by measured width: between words, or anywhere in Chinese text
    (wx's Wrap() only breaks at spaces, which Chinese sentences don't have)."""
    lines = []
    for para in text.split("\n"):
        line = ""
        for piece in re.findall(rf"[{_CJK}]|[^\s{_CJK}]+|\s+", para):
            too_long = line and win.GetTextExtent(line + piece.rstrip()).width > max_px
            if too_long and piece not in _CLOSING:       # no line starts with closing punctuation
                lines.append(line.rstrip())
                line = piece.lstrip()
            else:
                line += piece
        lines.append(line.rstrip())
    return "\n".join(lines)


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            return round(float(a), 4) == round(float(b), 4)
        except (TypeError, ValueError):
            return False
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return list(a) == list(b)
    return a == b


# ---------------------------------------------------------------------------
# widgets
# ---------------------------------------------------------------------------

class OrderList(wx.Panel):
    """Checkable list with move up/down buttons."""

    def __init__(self, parent, choices: Sequence[Tuple[Any, str]]):
        super().__init__(parent)
        self._labels = {v: tr(lbl) for v, lbl in choices}
        self._order: List[Any] = [v for v, _ in choices]
        self.list = wx.CheckListBox(self, size=self.FromDIP(wx.Size(150, 150)))
        up = wx.Button(self, label=tr("Move up"))
        down = wx.Button(self, label=tr("Move down"))
        up.Bind(wx.EVT_BUTTON, lambda e: self._move(-1))
        down.Bind(wx.EVT_BUTTON, lambda e: self._move(1))
        btns = wx.BoxSizer(wx.VERTICAL)
        btns.Add(up, 0, wx.BOTTOM, self.FromDIP(4))
        btns.Add(down)
        s = wx.BoxSizer(wx.HORIZONTAL)
        s.Add(self.list, 1, wx.EXPAND)
        s.Add(btns, 0, wx.LEFT, self.FromDIP(6))
        self.SetSizer(s)

    def set_value(self, enabled: Sequence[Any]) -> None:
        rest = [v for v in self._labels if v not in enabled]
        self._order = list(enabled) + rest
        self.list.Set([self._labels[v] for v in self._order])
        for i, v in enumerate(self._order):
            self.list.Check(i, v in enabled)
        best = self.list.GetBestSize()
        self.list.SetMinSize(wx.Size(self.FromDIP(150), best.height))

    def get_value(self) -> List[Any]:
        return [v for i, v in enumerate(self._order) if self.list.IsChecked(i)]

    def _move(self, delta: int) -> None:
        i = self.list.GetSelection()
        j = i + delta
        if i == wx.NOT_FOUND or not (0 <= j < len(self._order)):
            return
        checked = [self.list.IsChecked(k) for k in range(len(self._order))]
        self._order[i], self._order[j] = self._order[j], self._order[i]
        checked[i], checked[j] = checked[j], checked[i]
        self.list.Set([self._labels[v] for v in self._order])
        for k, c in enumerate(checked):
            self.list.Check(k, c)
        self.list.SetSelection(j)


class MultiCheck(wx.Panel):
    def __init__(self, parent, choices: Sequence[Tuple[Any, str]]):
        super().__init__(parent)
        self.boxes = [(v, wx.CheckBox(self, label=tr(lbl))) for v, lbl in choices]
        s = wx.BoxSizer(wx.HORIZONTAL)
        for _, cb in self.boxes:
            s.Add(cb, 0, wx.RIGHT, self.FromDIP(16))
        self.SetSizer(s)

    def set_value(self, values: Sequence[Any]) -> None:
        for v, cb in self.boxes:
            cb.SetValue(v in values)

    def get_value(self) -> List[Any]:
        return [v for v, cb in self.boxes if cb.GetValue()]


# ---------------------------------------------------------------------------
# dialog
# ---------------------------------------------------------------------------

class SettingsDialog(wx.Dialog):
    def __init__(self, parent, store: SettingsStore, project_name: Optional[str] = None):
        super().__init__(parent, title=tr("Auto Silkscreen settings"),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.store = store
        self.has_project = store.project_file is not None
        self.source = store.effective()          # keeps keys the dialog doesn't show
        self.controls: Dict[str, wx.Window] = {}
        pad = self.FromDIP(8)

        # where to save
        proj_label = tr("This project ({name})", name=project_name) if project_name else tr("This project")
        self.scope = wx.RadioBox(self, label=tr("Save to"),
                                 choices=[proj_label, tr("All projects (plugin defaults)")],
                                 majorDimension=2, style=wx.RA_SPECIFY_COLS)
        if not self.has_project:
            self.scope.EnableItem(0, False)
            self.scope.SetSelection(1)
        self.scope.Bind(wx.EVT_RADIOBOX, lambda e: self._update_path())
        header = wx.FlexGridSizer(2, 0, self.FromDIP(6))
        for spec in (f for f in FIELDS if f.page == HEADER):
            self._add_field(self, header, spec)
        top = wx.BoxSizer(wx.HORIZONTAL)
        top.Add(self.scope, 1, wx.EXPAND)
        top.Add(header, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 2 * pad)
        self.path_text = wx.StaticText(self, label="")
        self.path_text.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

        # pages
        nb = wx.Notebook(self)
        for page in (GENERAL, SPACING, FONT, ADVANCED):
            nb.AddPage(self._build_page(nb, page), tr(page))

        # buttons
        reset = wx.Button(self, label=tr("Restore defaults"))
        reset.SetToolTip(tr("Go back to the settings below: project → plugin defaults, "
                            "plugin defaults → built-in defaults"))
        reset.Bind(wx.EVT_BUTTON, self._on_reset)
        cancel = wx.Button(self, wx.ID_CANCEL, tr("Cancel"))
        save = wx.Button(self, wx.ID_OK, tr("Save"))
        save.SetDefault()
        save.Bind(wx.EVT_BUTTON, self._on_save)
        bar = wx.BoxSizer(wx.HORIZONTAL)
        bar.Add(reset)
        bar.AddStretchSpacer()
        bar.Add(cancel, 0, wx.RIGHT, pad)
        bar.Add(save)

        note = wx.StaticText(self, label=tr("Project settings override the plugin defaults. The files only store what differs."))
        note.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(top, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, pad)
        root.Add(self.path_text, 0, wx.LEFT | wx.RIGHT | wx.TOP, pad)
        root.Add(nb, 1, wx.EXPAND | wx.ALL, pad)
        root.Add(note, 0, wx.LEFT | wx.RIGHT, pad)
        root.Add(bar, 0, wx.EXPAND | wx.ALL, pad)
        self.SetSizer(root)

        self.load(self.source)
        self._update_path()
        self._size_pages(nb)
        self.Fit()
        self.SetMinSize(self.GetSize())
        self.CentreOnScreen()

    # -- construction --------------------------------------------------------
    def _size_pages(self, nb: wx.Notebook) -> None:
        """Make the notebook tall enough for its tallest page, but keep the
        dialog on screen (pages scroll if the display is small)."""
        idx = wx.Display.GetFromWindow(self)
        area = wx.Display(idx if idx != wx.NOT_FOUND else 0).GetClientArea()
        max_h = int(area.height * 0.85) - self.FromDIP(230)
        w = h = 0
        for i in range(nb.GetPageCount()):
            best = nb.GetPage(i).GetSizer().CalcMin()
            w, h = max(w, best.width), max(h, best.height)
        sb = wx.SystemSettings.GetMetric(wx.SYS_VSCROLL_X)
        for i in range(nb.GetPageCount()):
            nb.GetPage(i).SetMinSize(wx.Size(w + sb, min(h, max_h)))

    def _build_page(self, parent, page: str) -> wx.Window:
        panel = wx.ScrolledWindow(parent)
        panel.SetScrollRate(0, self.FromDIP(10))
        outer = wx.BoxSizer(wx.VERTICAL)
        groups: Dict[str, Tuple[wx.FlexGridSizer, wx.Window]] = {}
        for spec in (f for f in FIELDS if f.page == page):
            if spec.group not in groups:
                box = wx.StaticBoxSizer(wx.VERTICAL, panel, tr(spec.group))
                grid = wx.FlexGridSizer(2, self.FromDIP(6), self.FromDIP(12))
                grid.AddGrowableCol(1)
                box.Add(grid, 0, wx.EXPAND | wx.ALL, self.FromDIP(6))
                outer.Add(box, 0, wx.EXPAND | wx.ALL, self.FromDIP(6))
                # children of a StaticBoxSizer must be parented to its static box
                groups[spec.group] = (grid, box.GetStaticBox())
            grid, owner = groups[spec.group]
            self._add_field(owner, grid, spec)
        panel.SetSizer(outer)
        return panel

    def _add_field(self, parent, grid: wx.FlexGridSizer, spec: FieldSpec) -> None:
        text, help_text = tr(spec.label), tr(spec.help)
        label = wx.StaticText(parent, label="" if spec.kind == "bool" else tr("{label}:", label=text))
        if spec.kind == "bool":
            ctrl = wx.CheckBox(parent, label=text)
        elif spec.kind == "float":
            lo, hi, inc = spec.rng
            ctrl = wx.SpinCtrlDouble(parent, min=lo, max=hi, inc=inc)
            ctrl.SetDigits(spec.digits)
            # native best size: narrow arrows on Windows/macOS, wide +/- on GTK
            ctrl.SetMinSize(wx.Size(max(ctrl.GetBestSize().width, self.FromDIP(100)), -1))
        elif spec.kind == "choice":
            ctrl = wx.Choice(parent, choices=[tr(lbl) for _, lbl in spec.choices])
        elif spec.kind == "multi":
            ctrl = MultiCheck(parent, spec.choices)
        elif spec.kind == "order":
            ctrl = OrderList(parent, spec.choices)
        else:
            raise ValueError(spec.kind)
        if help_text:
            ctrl.SetToolTip(help_text)
            label.SetToolTip(help_text)
        grid.Add(label, 0, wx.ALIGN_CENTER_VERTICAL if spec.kind != "order" else wx.TOP)
        if spec.inline_help and help_text:
            col = wx.BoxSizer(wx.VERTICAL)
            col.Add(ctrl)
            hint = wx.StaticText(parent, label="")
            hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
            hint.SetLabel(wrap_text(hint, help_text, self.FromDIP(360)))
            col.Add(hint, 0, wx.TOP, self.FromDIP(2))
            grid.Add(col, 0, wx.EXPAND)
        else:
            grid.Add(ctrl, 0, wx.EXPAND if spec.kind in ("order",) else 0)
        self.controls[spec.key] = ctrl

    # -- values --------------------------------------------------------------
    def load(self, cfg: PlacerConfig) -> None:
        for spec in FIELDS:
            ctrl = self.controls[spec.key]
            v = get_value(cfg, spec.key, False if spec.kind == "bool" else None)
            if spec.kind == "bool":
                ctrl.SetValue(bool(v))
            elif spec.kind == "float":
                ctrl.SetValue(float(v))
            elif spec.kind == "choice":
                values = [c for c, _ in spec.choices]
                ctrl.SetSelection(values.index(v) if v in values else 0)
            else:
                ctrl.set_value(list(v))

    def collect(self) -> PlacerConfig:
        """Current control values applied on top of the loaded config. Values
        that didn't change are left untouched (so no float noise and no new
        keys appear in the saved file)."""
        cfg = copy.deepcopy(self.source)
        missing = object()
        for spec in FIELDS:
            ctrl = self.controls[spec.key]
            if spec.kind in ("bool", "float"):
                v = ctrl.GetValue()
                v = bool(v) if spec.kind == "bool" else round(float(v), 4)
            elif spec.kind == "choice":
                v = spec.choices[max(ctrl.GetSelection(), 0)][0]
            else:
                v = ctrl.get_value()
            cur = get_value(cfg, spec.key, missing)
            if cur is missing:
                cur = False if spec.kind == "bool" else None
            if _same(cur, v):
                continue
            set_value(cfg, spec.key, v)
        return cfg

    def scope_name(self) -> str:
        return "project" if self.scope.GetSelection() == 0 else "plugin"

    def _update_path(self) -> None:
        p = self.store.path(self.scope_name())
        self.path_text.SetLabel(tr("File: {path}", path=p))
        self.Layout()

    # -- events --------------------------------------------------------------
    def _on_reset(self, _evt) -> None:
        language = self.collect().language
        self.source = self.store.base_for(self.scope_name())
        self.source.language = language           # not a placement setting: leave it alone
        self.load(self.source)

    def _on_save(self, _evt) -> None:
        cfg = self.collect()
        problems = []
        if not cfg.sides:
            problems.append(tr("Choose at least one board side."))
        if not cfg.directions:
            problems.append(tr("Check at least one direction."))
        if cfg.max_gap < cfg.gap:
            problems.append(tr("The largest distance can't be smaller than the first distance."))
        if problems:
            wx.MessageBox("\n".join(problems), "Auto Silkscreen", wx.OK | wx.ICON_WARNING, self)
            return
        try:
            path, diff = self.store.save(self.scope_name(), cfg)
        except Exception as e:
            log.exception("save failed")
            wx.MessageBox(tr("Could not save: {error}", error=e), "Auto Silkscreen", wx.OK | wx.ICON_ERROR, self)
            return
        log.info("saved %s: %s", path, diff or "(no overrides, file removed)")
        self.saved = (path, diff)
        if self.IsModal():
            self.EndModal(wx.ID_OK)
        else:
            self.SetReturnCode(wx.ID_OK)
            self.Hide()


def run_settings_dialog(store: SettingsStore, project_name: Optional[str]) -> int:
    app = ensure_app()
    dlg = SettingsDialog(None, store, project_name)
    result = dlg.ShowModal()
    dlg.Destroy()
    del app
    return 0 if result in (wx.ID_OK, wx.ID_CANCEL) else 1


def ensure_app() -> wx.App:
    """The running wx.App (e.g. when launched from the toolbar menu) or a new one."""
    return wx.GetApp() or wx.App(False)


# ---------------------------------------------------------------------------
# Show hidden references
# ---------------------------------------------------------------------------

class RestoreDialog(wx.Dialog):
    """Pick which hidden / moved references to bring back to the silkscreen."""

    def __init__(self, parent, items, scope_text: Optional[str] = None):
        super().__init__(parent, title=tr("Show hidden references"), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.items = list(items)
        pad = self.FromDIP(8)
        grey = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)

        n_hidden = sum(1 for it in self.items if it.hidden)
        n_layer = sum(1 for it in self.items if it.layer)
        head = wx.StaticText(self, label=tr("Scope: {scope}\nReferences not on the silkscreen: {n} "
                                            "(hidden: {hidden}, on another layer: {layer})",
                                            scope=scope_text or scope_name(0), n=len(self.items),
                                            hidden=n_hidden, layer=n_layer))
        masked = "  " + tr("(all pads covered by solder mask)")
        self.list = wx.CheckListBox(self, choices=[f"{it.ref}  –  {it.problem}"
                                                   + (masked if it.all_pads_masked else "")
                                                   for it in self.items])
        self.list.SetMinSize(self.FromDIP(wx.Size(380, 260)))

        all_btn = wx.Button(self, label=tr("Select all"))
        none_btn = wx.Button(self, label=tr("Select none"))
        all_btn.Bind(wx.EVT_BUTTON, lambda e: self._set_all(True))
        none_btn.Bind(wx.EVT_BUTTON, lambda e: self._set_all(False))
        btns = wx.BoxSizer(wx.HORIZONTAL)
        btns.Add(all_btn, 0, wx.RIGHT, self.FromDIP(6))
        btns.Add(none_btn)

        n_masked = sum(1 for it in self.items if it.all_pads_masked)
        self.skip_masked = wx.CheckBox(self, label=tr("Leave out parts with all pads covered by solder mask, "
                                                    "such as net ties ({n})", n=n_masked))
        self.skip_masked.SetValue(True)
        self.skip_masked.Enable(n_masked > 0)
        self.skip_masked.Bind(wx.EVT_CHECKBOX, lambda e: self._apply_skip())
        self.place = wx.CheckBox(self, label=tr("Then place these references automatically (same undo step)"))
        self.place.SetValue(True)
        hint = wx.StaticText(self, label="")
        hint.SetForegroundColour(grey)
        hint.SetLabel(wrap_text(hint, tr("Makes each reference visible and moves it back to the silkscreen of its side "
                                         "(F.Silkscreen / B.Silkscreen). Without automatic placement it stays at its "
                                         "current coordinates.\nThis does not undo automatic placement: use Ctrl+Z "
                                         "for that."), self.FromDIP(380)))

        self.count = wx.StaticText(self, label="")
        cancel = wx.Button(self, wx.ID_CANCEL, tr("Cancel"))
        self.ok = wx.Button(self, wx.ID_OK, tr("Show"))
        self.ok.SetDefault()
        bar = wx.BoxSizer(wx.HORIZONTAL)
        bar.Add(self.count, 0, wx.ALIGN_CENTER_VERTICAL)
        bar.AddStretchSpacer()
        bar.Add(cancel, 0, wx.RIGHT, pad)
        bar.Add(self.ok)

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(head, 0, wx.ALL, pad)
        root.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, pad)
        root.Add(btns, 0, wx.ALL, pad)
        root.Add(self.skip_masked, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, pad)
        root.Add(self.place, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, pad)
        root.Add(hint, 0, wx.LEFT | wx.RIGHT, pad)
        root.Add(bar, 0, wx.EXPAND | wx.ALL, pad)
        self.SetSizer(root)

        self.list.Bind(wx.EVT_CHECKLISTBOX, lambda e: self._update())
        self._set_all(True)
        self._apply_skip()
        self.Fit()
        self.SetMinSize(self.GetSize())
        self.CentreOnScreen()

    def _set_all(self, on: bool) -> None:
        for i in range(len(self.items)):
            self.list.Check(i, on)
        if on:
            self._apply_skip()
        self._update()

    def _apply_skip(self) -> None:
        skip = self.skip_masked.GetValue()
        for i, it in enumerate(self.items):
            if it.all_pads_masked:
                self.list.Check(i, not skip)
        self._update()

    def _update(self) -> None:
        n = len(self.chosen())
        self.count.SetLabel(tr("References to show: {n}", n=n))
        self.ok.Enable(n > 0)
        self.Layout()

    def chosen(self):
        return [it for i, it in enumerate(self.items) if self.list.IsChecked(i)]


def run_restore_dialog(items, scope_text: Optional[str] = None):
    app = ensure_app()
    dlg = RestoreDialog(None, items, scope_text)
    result = dlg.ShowModal()
    out = (dlg.chosen(), dlg.place.GetValue()) if result == wx.ID_OK else None
    dlg.Destroy()
    del app
    return out


# ---------------------------------------------------------------------------
# Unplaced references: who blocks each unplaced reference
# ---------------------------------------------------------------------------

STATUS_LABEL = {"keep_misleading": N_("⚠ Misleading position"), "hide": N_("Hidden"), "": N_("Position kept")}


class FailuresDialog(wx.Dialog):
    """Unplaced references from the last run. Picking one selects it (and,
    optionally, the footprints that block it) in the PCB editor, so they can
    be found on the board. Not modal for KiCad: the editor stays usable."""

    MAX_BLOCKERS = 6      # select only the main blockers; the rest is listed in the text

    def __init__(self, parent, data: dict, selector):
        super().__init__(parent, title=tr("Unplaced references"),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.STAY_ON_TOP)
        self.items = list(data.get("items", []))
        self.selector = selector
        pad = self.FromDIP(8)
        grey = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)

        head = wx.StaticText(self, label=tr("Last run: {time}   Scope: {scope}   Unplaced: {n}",
                                            time=data.get("time", ""), scope=scope_name(data.get("selected", 0)),
                                            n=len(self.items)))
        self.list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        self.list.InsertColumn(0, tr("Reference"))
        self.list.InsertColumn(1, tr("Status"))
        self.list.InsertColumn(2, tr("Mainly blocked by"))
        for i, it in enumerate(self.items):
            self.list.InsertItem(i, it["ref"])
            self.list.SetItem(i, 1, self.status_text(it))
            self.list.SetItem(i, 2, tr(", ").join(tr(b["owner"]) for b in it.get("blockers", [])[:4]))
        for col, w in ((0, 80), (1, 140), (2, 280)):
            self.list.SetColumnWidth(col, self.FromDIP(w))
        self.list.SetMinSize(self.FromDIP(wx.Size(520, 220)))

        self.detail = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_READONLY)
        self.detail.SetMinSize(self.FromDIP(wx.Size(520, 150)))
        self.with_blockers = wx.CheckBox(self, label=tr("Also select the parts that block it"))
        self.with_blockers.SetValue(True)
        self.with_blockers.Bind(wx.EVT_CHECKBOX, lambda e: self._select_current())
        self.zoom = wx.CheckBox(self, label=tr("Zoom to the selection"))
        self.zoom.SetValue(True)
        hint = wx.StaticText(self, label="")
        hint.SetForegroundColour(grey)
        hint.SetLabel(wrap_text(hint, tr("Click a row to select the part and those that block it most in the PCB editor, "
                                         "and to zoom to them. The numbers are blocked candidate positions (a few "
                                         "hundred to a few thousand are tried per reference). “reference” is the "
                                         "reference text of that part, “the part itself” its own silkscreen. After "
                                         "changing the board, run the placement again to update this list."),
                                self.FromDIP(520)))

        sel_all = wx.Button(self, label=tr("Select all unplaced"))
        sel_all.Bind(wx.EVT_BUTTON, self._select_all)
        close = wx.Button(self, wx.ID_CANCEL, tr("Close"))
        self.status = wx.StaticText(self, label="")
        bar = wx.BoxSizer(wx.HORIZONTAL)
        bar.Add(sel_all, 0, wx.RIGHT, pad)
        bar.Add(self.status, 0, wx.ALIGN_CENTER_VERTICAL)
        bar.AddStretchSpacer()
        bar.Add(close)

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(head, 0, wx.ALL, pad)
        root.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, pad)
        root.Add(self.detail, 0, wx.EXPAND | wx.ALL, pad)
        root.Add(self.with_blockers, 0, wx.LEFT | wx.RIGHT, pad)
        root.Add(self.zoom, 0, wx.LEFT | wx.RIGHT | wx.TOP, self.FromDIP(4))
        root.Add(hint, 0, wx.ALL, pad)
        root.Add(bar, 0, wx.EXPAND | wx.ALL, pad)
        self.SetSizer(root)
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, lambda e: self._select_current())
        self.Fit()
        self.SetMinSize(self.GetSize())
        self.CentreOnScreen()

    @staticmethod
    def status_text(it: dict) -> str:
        action = it.get("action", "")
        return tr(STATUS_LABEL.get(action, action))

    def describe(self, it: dict) -> str:
        from .engine import KIND_LABEL
        lines = [tr("{ref}: {status}", ref=it["ref"], status=self.status_text(it))]
        for b in it.get("blockers", []):
            kinds = tr(", ").join(f"{tr(KIND_LABEL.get(k, k))} {n}" for k, n in b["kinds"].items())
            lines.append("  " + tr("{owner}: {n} positions blocked ({kinds})",
                                   owner=tr(b["owner"]), n=b["n"], kinds=kinds))
        if len(lines) == 1:
            lines.append("  " + it.get("note", ""))
        return "\n".join(lines)

    def current(self) -> Optional[dict]:
        i = self.list.GetFirstSelected()
        return self.items[i] if i >= 0 else None

    def _select_current(self) -> None:
        it = self.current()
        if it is None:
            return
        self.detail.SetValue(self.describe(it))
        uids = [it["uid"]]
        if self.with_blockers.GetValue():
            uids += [b["uid"] for b in it.get("blockers", []) if b.get("uid")][:self.MAX_BLOCKERS]
        self._select(uids)

    def _select_all(self, _evt=None) -> None:
        self._select([it["uid"] for it in self.items])

    def _select(self, uids) -> None:
        try:
            n = self.selector.select(uids, focus=self.zoom.GetValue())
            self.status.SetLabel(tr("Selected on the board: {n}", n=n))
        except Exception as e:
            log.warning("selection failed: %s", e)
            self.status.SetLabel(tr("Could not select: {error}", error=e))
        self.Layout()


def run_failures_dialog(data: dict, selector) -> int:
    app = ensure_app()
    dlg = FailuresDialog(None, data, selector)
    dlg.ShowModal()
    dlg.Destroy()
    del app
    return 0


# ---------------------------------------------------------------------------
# Progress window for long runs
# ---------------------------------------------------------------------------

class ProgressWindow:
    """wx progress dialog fed by auto_silkscreen.progress. Cancel raises
    progress.Cancelled out of the next update (nothing is written to the
    board before the run has finished)."""

    RANGE = 1000
    MAX_PUMP = 0.2          # s; macOS: a steady stream of events must not hold up the run

    def __init__(self, title: str = "Auto Silkscreen", message: Optional[str] = None):
        from . import progress
        self._cancelled_exc = progress.Cancelled
        self.app = ensure_app()
        self.dlg = wx.ProgressDialog(
            title, (message or tr("Preparing…")) + "\n" + " " * 70, maximum=self.RANGE, parent=None,
            style=wx.PD_APP_MODAL | wx.PD_CAN_ABORT | wx.PD_ELAPSED_TIME | wx.PD_SMOOTH)
        self.dlg.CentreOnScreen()
        self._text = ""
        self._closed = False
        # The plugin process never runs wx's main loop, and the dialog only
        # repaints while an event loop is active: run our own and pump it by hand.
        self.loop = wx.GUIEventLoop()
        self._activator = wx.EventLoopActivator(self.loop)
        self._pump()

    def _pump(self) -> None:
        if sys.platform == "darwin":
            # Pending() is always True there, and Dispatch() waits a second for
            # an event. DispatchTimeout(0) returns 1 as long as it finds one.
            end = time.monotonic() + self.MAX_PUMP
            while self.loop.DispatchTimeout(0) == 1 and time.monotonic() < end:
                pass
        else:
            while self.loop.Pending():
                self.loop.Dispatch()
        self.app.ProcessPendingEvents()

    def update(self, frac: float, text: str) -> None:
        if self._closed:
            return
        label = text if text else self._text
        self._text = label
        res = self.dlg.Update(int(frac * self.RANGE), f"{label}\n{frac * 100:3.0f}%")
        self._pump()
        cont = res[0] if isinstance(res, tuple) else res
        if not cont or self.dlg.WasCancelled():
            raise self._cancelled_exc()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.dlg.Destroy()
            self._pump()
        except Exception:
            pass
        self._activator = None            # deactivates our loop
