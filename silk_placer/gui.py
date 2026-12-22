"""Settings dialog (wxPython).

KiCad creates plugin environments with --system-site-packages, so the
wxPython that ships with KiCad is importable here without extra installs.

The dialog is generated from the FIELDS table: to expose a new config option,
add a FieldSpec (dotted keys reach into dict fields, e.g. "clearance.pad").
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import wx

from .config import PlacerConfig
from .settings_store import SettingsStore

log = logging.getLogger("silk_placer")

GENERAL, SPACING, FONT, ADVANCED = "常规", "间距", "字体", "高级"


@dataclass
class FieldSpec:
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


DIRECTION_CHOICES = [("top", "上"), ("left", "左"), ("right", "右"), ("bottom", "下"),
                     ("top_left", "左上"), ("top_right", "右上"),
                     ("bottom_left", "左下"), ("bottom_right", "右下")]

CLEAR = (-1.0, 5.0, 0.05)

FIELDS: List[FieldSpec] = [
    # ---- 常规 --------------------------------------------------------------
    FieldSpec("avoid_vias", "避让过孔", "bool", GENERAL, "避让",
              "关闭后位号可以压在过孔上，适用于塞孔、树脂填充或过孔盖油的工艺。", inline_help=True),
    FieldSpec("pad_include_mask", "焊盘按阻焊开窗计算", "bool", GENERAL, "避让",
              "只避让有阻焊开窗的焊盘，范围包含阻焊扩展；盖油（没有开窗）的焊盘当作走线处理，不避让。"
              "焊盘全部盖油的封装（如 net tie），courtyard 也不避让。"),
    FieldSpec("sides", "处理哪一面", "multi", GENERAL, "摆放",
              choices=[("top", "顶层"), ("bottom", "底层")]),
    FieldSpec("directions", "方向优先级", "order", GENERAL, "摆放",
              "勾选的方向参与摆放，越靠上越优先。", choices=DIRECTION_CHOICES),
    FieldSpec("orientation", "文字方向", "choice", GENERAL, "摆放",
              "跟随器件：横放器件的位号水平，竖放器件的位号竖排。",
              choices=[("follow", "跟随器件方向（推荐）"),
                       ("auto", "水平优先，放不下再竖排"),
                       ("horizontal", "只用水平"), ("keep", "保持原来的角度")]),
    FieldSpec("follow_fallback", "放不下时允许改用另一方向", "bool", GENERAL, "摆放",
              "仅「跟随器件方向」时有效。默认不允许：横放器件的位号永远水平，竖放的永远竖排；"
              "勾选后，同方向所有位置都放不下时才试另一方向。"),
    FieldSpec("rotate_directions", "竖放器件的方向优先级跟着转", "bool", GENERAL, "摆放",
              "仅「跟随器件方向」时有效：竖放器件的上/左/右/下按转过 90° 理解，"
              "例如「上」优先变成「左」，位号贴着器件的长边。"),
    FieldSpec("on_fail", "放不下时", "choice", GENERAL, "摆放",
              choices=[("keep", "保持原位置"), ("hide", "隐藏位号")]),
    FieldSpec("strategy_options.keep_existing_if_valid", "已经合规的位号不移动", "bool", GENERAL,
              "处理范围", "只修有问题的位号，适合在已经摆过的板子上补跑。"),
    FieldSpec("skip_hidden", "跳过已隐藏的位号", "bool", GENERAL, "处理范围"),
    FieldSpec("gap", "离 courtyard 的起始间距", "float", SPACING, "位号位置 (mm)", rng=(0.0, 5.0, 0.05)),
    FieldSpec("gap_step", "每圈向外增加", "float", SPACING, "位号位置 (mm)", rng=(0.05, 2.0, 0.05)),
    FieldSpec("max_gap", "最远间距", "float", SPACING, "位号位置 (mm)", rng=(0.0, 10.0, 0.1)),
    FieldSpec("slide_step", "沿边滑动步长", "float", SPACING, "位号位置 (mm)", rng=(0.05, 2.0, 0.05)),
    FieldSpec("max_slide", "最大滑动距离", "float", SPACING, "位号位置 (mm)",
              "大元件沿边滑动的上限，也决定了计算量。", rng=(0.0, 20.0, 0.5)),
    FieldSpec("far_search", "放不下时再到远处找一轮", "bool", SPACING, "位号位置 (mm)",
              "所有元件摆完后，只对没摆上的元件再搜索一次：更远、加上四个角、不限制滑动。"
              "正常元件不受影响，仍然紧贴器件。"),
    FieldSpec("far_max_gap", "远处搜索的最远间距", "float", SPACING, "位号位置 (mm)", rng=(0.5, 10.0, 0.5)),
    FieldSpec("clearance.pad", "焊盘", "float", SPACING, "到障碍物的最小间距 (mm)",
              "勾选「焊盘按阻焊开窗计算」时，这是到阻焊开窗边缘的距离。", rng=CLEAR),
    FieldSpec("mask_expansion_min", "阻焊扩展至少按", "float", SPACING, "到障碍物的最小间距 (mm)",
              "设计里阻焊扩展为 0、由板厂自行外扩时，可以填板厂的外扩量（常见 0.05）。", rng=(0.0, 0.5, 0.01)),
    FieldSpec("clearance.via", "过孔", "float", SPACING, "到障碍物的最小间距 (mm)",
              "关闭「避让过孔」时此项不起作用。", rng=CLEAR),
    FieldSpec("clearance.courtyard", "Courtyard（负数=允许侵入）", "float", SPACING, "到障碍物的最小间距 (mm)",
              "负数表示允许位号压进 courtyard 这么多，例如 -0.25 = 最多侵入 0.25 mm。", rng=CLEAR),
    FieldSpec("clearance.silk", "其他丝印", "float", SPACING, "到障碍物的最小间距 (mm)", rng=CLEAR),
    FieldSpec("clearance.ref", "其他位号", "float", SPACING, "到障碍物的最小间距 (mm)", rng=CLEAR),
    FieldSpec("clearance.mask", "阻焊开窗", "float", SPACING, "到障碍物的最小间距 (mm)", rng=CLEAR),
    FieldSpec("clearance.edge", "板框", "float", SPACING, "到障碍物的最小间距 (mm)", rng=CLEAR),

    # ---- 字体 --------------------------------------------------------------
    FieldSpec("ref_text_height", "字高", "float", FONT, "位号字体 (mm)", rng=(0.2, 5.0, 0.05)),
    FieldSpec("ref_text_width", "字宽", "float", FONT, "位号字体 (mm)", rng=(0.2, 5.0, 0.05)),
    FieldSpec("ref_text_thickness", "线宽", "float", FONT, "位号字体 (mm)",
              "请按板厂的丝印最小线宽设置。", rng=(0.02, 1.0, 0.01)),
    FieldSpec("resize_on_place", "自动摆放时统一为此字体", "bool", FONT, "位号字体 (mm)",
              "勾选后，摆放按钮会先把位号改成上面的字体，再按新尺寸摆放（同一个撤销步骤）。"
              "也可以用工具栏上的「统一位号字体」单独调整。", inline_help=True),

    # ---- 高级 --------------------------------------------------------------
    FieldSpec("legibility", "防止位号归属混淆", "bool", ADVANCED, "算法",
              "位号必须离自己的器件最近；上下（左右）相邻的器件，位号的上下（左右）顺序必须和器件一致。"
              "宁可摆不上，也不摆到会让人误读的位置。"),
    FieldSpec("assoc_tolerance", "就近判断的容差 (mm)", "float", ADVANCED, "算法",
              "位号离别的器件比离自己的器件近超过这个值，才判为归属不清。", rng=(0.0, 1.0, 0.05)),
    FieldSpec("order", "处理顺序", "choice", ADVANCED, "算法",
              "先处理的元件先占好位置。", choices=[("area_desc", "大元件优先"), ("area_asc", "小元件优先"),
                                                   ("position", "从左上到右下"), ("ref", "按位号排序"),
                                                   ("constrained", "空间最少的先放")]),
    FieldSpec("vertical_angle", "竖排文字角度", "choice", ADVANCED, "算法",
              choices=[(90.0, "90°（从下往上读）"), (270.0, "270°（从上往下读）")]),
    FieldSpec("max_courtyard_ratio", "超大 courtyard 阈值", "float", ADVANCED, "算法",
              "courtyard 超过板面积这个比例的元件（外壳、屏蔽罩）不当作障碍物。", rng=(0.05, 1.0, 0.05)),
    FieldSpec("w_direction", "方向每降一级", "float", ADVANCED, "代价权重（越小越优先）",
              "方向优先级每往后一位增加的代价。", rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_gap", "每多离开 1 mm", "float", ADVANCED, "代价权重（越小越优先）",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_slide", "每滑动 1 mm", "float", ADVANCED, "代价权重（越小越优先）",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_vertical", "竖排额外代价（水平优先模式）", "float", ADVANCED, "代价权重（越小越优先）",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("w_relpos", "位号与邻居位号的相对位置颠倒（每处）", "float", ADVANCED, "代价权重（越小越优先）",
              "离器件较远的位号：如果某邻居在它的右边，但那个邻居的位号却在它的左边，就算一处颠倒，"
              "权重越大越倾向于选相对位置和器件一致的位置。0 = 不考虑。",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("refine_relpos", "摆完后按邻居位号重新微调远处的位号", "bool", ADVANCED, "其他",
              "离器件较远的位号是在邻居还没摆好时选的位置；全部摆完后，让它们再选一次，"
              "只在相对位置更一致、而且不会离得更远太多时才换。"),
    FieldSpec("protect_footprints", "不写入会被 KiCad 改动其他内容的封装", "bool", ADVANCED, "其他",
              "通常只写入位号字段，封装的其他内容不受影响。KiCad 不接受单独写字段时才会重写整个封装，"
              "这时带重复点的多边形会被规整，之后可能提示“与库不一致”。"
              "开启时，这类封装会被跳过（位号保持原样）并在结果里列出；关闭则照常写入。"),
    FieldSpec("edge_piece_len", "板框离散段长 (mm)", "float", ADVANCED, "几何",
              rng=(0.2, 5.0, 0.1), digits=1),
    FieldSpec("normalize_justify", "移动后改为居中对齐", "bool", ADVANCED, "其他",
              "推荐保持勾选，位置计算按居中对齐最准确。"),

    # ---- 间距 --------------------------------------------------------------
    FieldSpec("skip_locked", "跳过锁定的封装", "bool", ADVANCED, "其他"),
    FieldSpec("local_repair", "挪动邻近位号腾出空间", "bool", ADVANCED, "放不下时",
              "放不下的位号，把附近本次摆放的位号先拿起来，让它先选位置，再把邻居重新摆一遍；"
              "邻居也都能摆下才采用，否则恢复原样。"),
    FieldSpec("assoc_labelled_neighbour", "已有自己位号的邻居不抢位号", "bool", ADVANCED, "放不下时",
              "位号离别的器件比离自己的器件更近时，默认认为会被读成别人的。"
              "勾选后，如果那个邻居自己的位号已经紧贴着它，就不算“更近”，这样被密集器件包围的位号可以放到远处的空地。"
              "取消勾选则严格按距离判断。"),
    FieldSpec("align_labels", "同一排的器件，位号摆在同一侧", "bool", ADVANCED, "放不下时",
              "并排（或上下叠放）的几个器件，位号尽量都在同一侧（都在上方或都在下方）。"
              "和同排不一致的位号会改放到同排使用的那一侧，挡路的位号（本次范围内的）会让开。"),
    FieldSpec("align_extra_cost", "为了对齐，代价最多增加", "float", ADVANCED, "放不下时",
              "代价单位同上（每换一个方向优先级约 1）。超过就不对齐。",
              rng=(0.0, 10.0, 0.1), digits=1),
    FieldSpec("group_far", "挨在一起放不下的位号，成组摆到一块空地", "bool", ADVANCED, "放不下时",
              "几个紧挨着的器件都放不下时，在附近找一块够大的空地，把它们的位号按器件的相对位置排成一组摆在一起，"
              "而不是各自散落在不同的地方。"),
    FieldSpec("group_companions", "成组时带上夹在中间、本来放得下的器件", "bool", ADVANCED, "放不下时",
              "一组里夹着的、本来能就近放下位号的小器件（比如 2×2 排列缺的那一个）一起挪过去，整体更整齐。"),
    FieldSpec("group_max_gap", "成组摆放最远离开器件 (mm)", "float", ADVANCED, "放不下时",
              rng=(1.0, 20.0, 0.5), digits=1),
    FieldSpec("push_away", "挪开遮挡的位号，放到更远处", "bool", ADVANCED, "放不下时",
              "放不下、而且只被其他位号挡住的位号：选一个遮挡最少的位置，把挡住它的位号挪到更远的空位；"
              "挪不开就恢复原样。只挪动本次参与摆放的位号。"),
    FieldSpec("relax_on_fail", "放宽间距再试一轮", "bool", ADVANCED, "放不下时",
              "所有轮次都放不下的位号，courtyard 允许侵入 0.35 mm、丝印/位号间距放宽到 0.08 mm 再试一次；"
              "焊盘、过孔、板框和归属规则不放宽。"),
    FieldSpec("on_fail_misleading", "原位置会造成误读时", "choice", ADVANCED, "放不下时",
              "「放不下时：保持原位置」的位号，如果原位置离别的器件更近（比如上次运行留下的交叉位置），"
              "保留它会误导，也会挤走摆对了的邻居。",
              choices=[("keep", "保持原位，不挤走其他位号，结果里提示手动调整"), ("hide", "隐藏位号")]),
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


def wrap_text(win: wx.Window, text: str, max_px: int) -> str:
    """Line-wrap by measured width. wx's Wrap() only breaks at spaces, which
    never happens inside a Chinese sentence."""
    lines, line = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(line)
            line = ""
            continue
        if line and win.GetTextExtent(line + ch).width > max_px:
            # don't start a line with closing punctuation
            if ch in "，。、；：）」』！？,.;:)":
                line += ch
                continue
            lines.append(line)
            line = ch.lstrip() if ch == " " else ch
        else:
            line += ch
    lines.append(line)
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
        self._labels = dict(choices)
        self._order: List[Any] = [v for v, _ in choices]
        self.list = wx.CheckListBox(self, size=self.FromDIP(wx.Size(150, 150)))
        up = wx.Button(self, label="上移")
        down = wx.Button(self, label="下移")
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
        self.boxes = [(v, wx.CheckBox(self, label=lbl)) for v, lbl in choices]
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
        super().__init__(parent, title="Silk Placer 设置",
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.store = store
        self.has_project = store.project_file is not None
        self.source = store.effective()          # keeps keys the dialog doesn't show
        self.controls: Dict[str, wx.Window] = {}
        pad = self.FromDIP(8)

        # where to save
        proj_label = f"当前工程（{project_name}）" if project_name else "当前工程"
        self.scope = wx.RadioBox(self, label="保存到", choices=[proj_label, "所有工程（插件默认值）"],
                                 majorDimension=2, style=wx.RA_SPECIFY_COLS)
        if not self.has_project:
            self.scope.EnableItem(0, False)
            self.scope.SetSelection(1)
        self.scope.Bind(wx.EVT_RADIOBOX, lambda e: self._update_path())
        self.path_text = wx.StaticText(self, label="")
        self.path_text.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

        # pages
        nb = wx.Notebook(self)
        for page in (GENERAL, SPACING, FONT, ADVANCED):
            nb.AddPage(self._build_page(nb, page), page)

        # buttons
        reset = wx.Button(self, label="恢复默认")
        reset.SetToolTip("恢复成上一层的设置：工程 → 插件默认值；插件默认值 → 内置默认值")
        reset.Bind(wx.EVT_BUTTON, self._on_reset)
        cancel = wx.Button(self, wx.ID_CANCEL, "取消")
        save = wx.Button(self, wx.ID_OK, "保存")
        save.SetDefault()
        save.Bind(wx.EVT_BUTTON, self._on_save)
        bar = wx.BoxSizer(wx.HORIZONTAL)
        bar.Add(reset)
        bar.AddStretchSpacer()
        bar.Add(cancel, 0, wx.RIGHT, pad)
        bar.Add(save)

        note = wx.StaticText(self, label="工程设置覆盖插件默认值；文件里只保存与上一层不同的项。")
        note.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(self.scope, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, pad)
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
                box = wx.StaticBoxSizer(wx.VERTICAL, panel, spec.group)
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
        label = wx.StaticText(parent, label="" if spec.kind == "bool" else spec.label + "：")
        if spec.kind == "bool":
            ctrl = wx.CheckBox(parent, label=spec.label)
        elif spec.kind == "float":
            lo, hi, inc = spec.rng
            ctrl = wx.SpinCtrlDouble(parent, min=lo, max=hi, inc=inc)
            ctrl.SetDigits(spec.digits)
            # native best size: narrow arrows on Windows/macOS, wide +/- on GTK
            ctrl.SetMinSize(wx.Size(max(ctrl.GetBestSize().width, self.FromDIP(100)), -1))
        elif spec.kind == "choice":
            ctrl = wx.Choice(parent, choices=[lbl for _, lbl in spec.choices])
        elif spec.kind == "multi":
            ctrl = MultiCheck(parent, spec.choices)
        elif spec.kind == "order":
            ctrl = OrderList(parent, spec.choices)
        else:
            raise ValueError(spec.kind)
        if spec.help:
            ctrl.SetToolTip(spec.help)
            label.SetToolTip(spec.help)
        grid.Add(label, 0, wx.ALIGN_CENTER_VERTICAL if spec.kind != "order" else wx.TOP)
        if spec.inline_help and spec.help:
            col = wx.BoxSizer(wx.VERTICAL)
            col.Add(ctrl)
            hint = wx.StaticText(parent, label="")
            hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
            hint.SetLabel(wrap_text(hint, spec.help, self.FromDIP(360)))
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
        self.path_text.SetLabel(f"文件：{p}")
        self.Layout()

    # -- events --------------------------------------------------------------
    def _on_reset(self, _evt) -> None:
        self.source = self.store.base_for(self.scope_name())
        self.load(self.source)

    def _on_save(self, _evt) -> None:
        cfg = self.collect()
        problems = []
        if not cfg.sides:
            problems.append("至少选择一面（顶层或底层）。")
        if not cfg.directions:
            problems.append("至少勾选一个摆放方向。")
        if cfg.max_gap < cfg.gap:
            problems.append("最远间距不能小于起始间距。")
        if problems:
            wx.MessageBox("\n".join(problems), "Silk Placer", wx.OK | wx.ICON_WARNING, self)
            return
        try:
            path, diff = self.store.save(self.scope_name(), cfg)
        except Exception as e:
            log.exception("save failed")
            wx.MessageBox(f"保存失败：{e}", "Silk Placer", wx.OK | wx.ICON_ERROR, self)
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
# Restore dialog ("还原位号丝印")
# ---------------------------------------------------------------------------

class RestoreDialog(wx.Dialog):
    """Pick which hidden / moved references to bring back to the silkscreen."""

    def __init__(self, parent, items, scope_text: str = "全板"):
        super().__init__(parent, title="还原位号丝印", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.items = list(items)
        pad = self.FromDIP(8)
        grey = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)

        n_hidden = sum(1 for it in self.items if it.hidden)
        n_layer = sum(1 for it in self.items if it.layer)
        head = wx.StaticText(self, label=f"范围：{scope_text}。找到 {len(self.items)} 个不在丝印上的位号"
                                         f"（已隐藏 {n_hidden}，在其他层 {n_layer}）。")
        self.list = wx.CheckListBox(self, choices=[f"{it.ref}　—　{it.problem}"
                                                   + ("　（焊盘全部盖油）" if it.all_pads_masked else "")
                                                   for it in self.items])
        self.list.SetMinSize(self.FromDIP(wx.Size(380, 260)))

        all_btn = wx.Button(self, label="全选")
        none_btn = wx.Button(self, label="全不选")
        all_btn.Bind(wx.EVT_BUTTON, lambda e: self._set_all(True))
        none_btn.Bind(wx.EVT_BUTTON, lambda e: self._set_all(False))
        btns = wx.BoxSizer(wx.HORIZONTAL)
        btns.Add(all_btn, 0, wx.RIGHT, self.FromDIP(6))
        btns.Add(none_btn)

        n_masked = sum(1 for it in self.items if it.all_pads_masked)
        self.skip_masked = wx.CheckBox(self, label=f"排除焊盘全部盖油的器件，如 net tie（{n_masked} 个）")
        self.skip_masked.SetValue(True)
        self.skip_masked.Enable(n_masked > 0)
        self.skip_masked.Bind(wx.EVT_CHECKBOX, lambda e: self._apply_skip())
        self.place = wx.CheckBox(self, label="还原后自动摆放这些位号（同一个撤销步骤）")
        self.place.SetValue(True)
        hint = wx.StaticText(self, label="")
        hint.SetForegroundColour(grey)
        hint.SetLabel(wrap_text(hint, "还原 = 设为可见，并移回所在面的丝印层（F.Silkscreen / B.Silkscreen）。"
                                      "不勾自动摆放时，位号留在原来的坐标上。", self.FromDIP(380)))

        self.count = wx.StaticText(self, label="")
        cancel = wx.Button(self, wx.ID_CANCEL, "取消")
        self.ok = wx.Button(self, wx.ID_OK, "还原")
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
        self.count.SetLabel(f"将还原 {n} 个位号")
        self.ok.Enable(n > 0)
        self.Layout()

    def chosen(self):
        return [it for i, it in enumerate(self.items) if self.list.IsChecked(i)]


def run_restore_dialog(items, scope_text: str = "全板"):
    app = ensure_app()
    dlg = RestoreDialog(None, items, scope_text)
    result = dlg.ShowModal()
    out = (dlg.chosen(), dlg.place.GetValue()) if result == wx.ID_OK else None
    dlg.Destroy()
    del app
    return out


# ---------------------------------------------------------------------------
# 放不下的位号: who blocks each unplaced reference
# ---------------------------------------------------------------------------

STATUS_ZH = {"keep_misleading": "⚠ 原位置会误读", "hide": "已隐藏", "": "保持原位置"}


class FailuresDialog(wx.Dialog):
    """Unplaced references from the last run. Picking one selects it (and,
    optionally, the footprints that block it) in the PCB editor, so they can
    be found on the board. Not modal for KiCad: the editor stays usable."""

    MAX_BLOCKERS = 6      # select only the main blockers; the rest is listed in the text

    def __init__(self, parent, data: dict, selector):
        super().__init__(parent, title="放不下的位号",
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.STAY_ON_TOP)
        from .engine import KIND_ZH_SHORT
        self.kind_zh = KIND_ZH_SHORT
        self.items = list(data.get("items", []))
        self.selector = selector
        pad = self.FromDIP(8)
        grey = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)

        head = wx.StaticText(self, label=f"上次摆放：{data.get('time', '')}　范围：{data.get('scope', '')}　"
                                         f"放不下 {len(self.items)} 个")
        self.list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        self.list.InsertColumn(0, "位号")
        self.list.InsertColumn(1, "处理")
        self.list.InsertColumn(2, "主要挡住它的")
        for i, it in enumerate(self.items):
            self.list.InsertItem(i, it["ref"])
            self.list.SetItem(i, 1, STATUS_ZH.get(it.get("action", ""), it.get("action", "")))
            self.list.SetItem(i, 2, "、".join(b["owner"] for b in it.get("blockers", [])[:4]))
        for col, w in ((0, 70), (1, 110), (2, 260)):
            self.list.SetColumnWidth(col, self.FromDIP(w))
        self.list.SetMinSize(self.FromDIP(wx.Size(460, 220)))

        self.detail = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_READONLY)
        self.detail.SetMinSize(self.FromDIP(wx.Size(460, 150)))
        self.with_blockers = wx.CheckBox(self, label="同时选中挡住它的器件")
        self.with_blockers.SetValue(True)
        self.with_blockers.Bind(wx.EVT_CHECKBOX, lambda e: self._select_current())
        self.zoom = wx.CheckBox(self, label="自动缩放到选中的器件")
        self.zoom.SetValue(True)
        hint = wx.StaticText(self, label="")
        hint.SetForegroundColour(grey)
        hint.SetLabel(wrap_text(hint, "点一行，PCB 编辑器会选中这个器件和挡住它最多的几个器件（高亮），并自动缩放到它们所在的位置。"
                                      "数字 = 被它挡住的候选位置个数（每个位号会试几百到几千个位置）；"
                                      "「位号」指那个器件的位号文字，「自身」是器件自己的丝印。"
                                      "板子改动后请重新摆放，列表才会更新。", self.FromDIP(460)))

        sel_all = wx.Button(self, label="选中全部放不下的")
        sel_all.Bind(wx.EVT_BUTTON, self._select_all)
        close = wx.Button(self, wx.ID_CANCEL, "关闭")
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

    def describe(self, it: dict) -> str:
        lines = [f"{it['ref']}：{STATUS_ZH.get(it.get('action', ''), '')}"]
        for b in it.get("blockers", []):
            kinds = "，".join(f"{self.kind_zh.get(k, k)} {n}" for k, n in b["kinds"].items())
            lines.append(f"  {b['owner']}：挡住 {b['n']} 个位置（{kinds}）")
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
            self.status.SetLabel(f"已在板上选中 {n} 个器件")
        except Exception as e:
            log.warning("selection failed: %s", e)
            self.status.SetLabel(f"选中失败：{e}")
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
    """wx progress dialog fed by silk_placer.progress. Cancel raises
    progress.Cancelled out of the next update (nothing is written to the
    board before the run has finished)."""

    RANGE = 1000

    def __init__(self, title: str = "Silk Placer", message: str = "正在准备…"):
        from . import progress
        self._cancelled_exc = progress.Cancelled
        self.app = ensure_app()
        self.dlg = wx.ProgressDialog(
            title, message + "\n" + " " * 70, maximum=self.RANGE, parent=None,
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
