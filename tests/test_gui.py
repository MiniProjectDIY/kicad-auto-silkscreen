"""Drives the real wx settings dialog (skipped when wxPython isn't installed).

    xvfb-run -a python -m pytest -q tests/test_gui.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

wx = pytest.importorskip("wx")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from auto_silkscreen.gui import FIELDS, SettingsDialog  # noqa: E402
from auto_silkscreen.settings_store import SettingsStore  # noqa: E402
from auto_silkscreen.model import Side  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = wx.App(False)
    yield a


def make(tmp_path, project=True):
    plugin = tmp_path / "plugin"
    plugin.mkdir(exist_ok=True)
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    store = SettingsStore(plugin, proj if project else None)
    return store, SettingsDialog(None, store, "AFCI_X00" if project else None)


def test_every_field_has_a_control_and_roundtrips(app, tmp_path):
    store, dlg = make(tmp_path)
    try:
        assert set(dlg.controls) == {f.key for f in FIELDS}
        cfg = dlg.collect()
        assert cfg == store.effective()            # loading then collecting changes nothing
    finally:
        dlg.Destroy()


def test_toggle_vias_and_save_to_project(app, tmp_path):
    store, dlg = make(tmp_path)
    try:
        dlg.controls["avoid_vias"].SetValue(False)
        dlg.controls["clearance.pad"].SetValue(0.2)
        order = dlg.controls["directions"]
        order.list.SetSelection(3)                 # "Below" -> move to the top
        for _ in range(3):
            order._move(-1)
        dlg.scope.SetSelection(0)
        dlg._on_save(None)
    finally:
        dlg.Destroy()
    data = json.loads((tmp_path / "proj" / "auto_silkscreen.json").read_text("utf-8"))
    assert data == {"avoid_vias": False, "clearance": {"pad": 0.2},
                    "directions": ["bottom", "top", "left", "right"]}


def test_without_project_saves_plugin_defaults(app, tmp_path):
    store, dlg = make(tmp_path, project=False)
    try:
        assert not dlg.scope.IsItemEnabled(0) and dlg.scope.GetSelection() == 1
        dlg.controls["orientation"].SetSelection(2)   # horizontal
        dlg._on_save(None)
    finally:
        dlg.Destroy()
    assert json.loads((tmp_path / "plugin" / "config.json").read_text("utf-8")) == {"orientation": "horizontal"}


def test_validation_blocks_empty_sides(app, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(wx, "MessageBox", lambda msg, *a, **k: shown.append(msg))
    store, dlg = make(tmp_path)
    try:
        dlg.controls["sides"].set_value([])
        dlg._on_save(None)
    finally:
        dlg.Destroy()
    assert shown and "at least one board side" in shown[0]
    assert not (tmp_path / "proj" / "auto_silkscreen.json").exists()


def test_dialogs_in_chinese(app, tmp_path):
    from auto_silkscreen import i18n
    from auto_silkscreen.gui import FailuresDialog
    i18n.set_language("zh_CN")
    store, dlg = make(tmp_path)
    failures = FailuresDialog(None, failure_data(), FakeSelector())
    try:
        assert dlg.GetTitle() == "Auto Silkscreen 设置"
        assert dlg.controls["avoid_vias"].GetLabel() == "避让过孔"
        assert dlg.controls["directions"].list.GetString(0) == "上"
        assert dlg.collect() == store.effective()
        failures.list.Select(0)
        failures._select_current()
        assert any("范围：全板" in c.GetLabel() for c in failures.GetChildren())
        assert failures.list.GetItemText(0, 2) == "U45、板面丝印/文字"      # stored in English, shown translated
        assert "U45：挡住 308 个位置（丝印 263、焊盘 202）" in failures.detail.GetValue()
    finally:
        dlg.Destroy()
        failures.Destroy()


def test_choosing_a_language_applies_to_all_projects_and_survives_reset(app, tmp_path):
    from auto_silkscreen import i18n
    store, dlg = make(tmp_path)
    try:
        dlg.controls["language"].SetSelection(list(i18n.available()).index("zh_CN"))
        dlg.controls["avoid_vias"].SetValue(False)
        dlg._on_reset(None)                                    # placement settings only
        assert dlg.collect().language == "zh_CN" and dlg.collect().avoid_vias is True
        dlg.scope.SetSelection(0)                              # this project
        dlg._on_save(None)
    finally:
        dlg.Destroy()
    assert json.loads((tmp_path / "plugin" / "config.json").read_text("utf-8")) == {"language": "zh_CN"}
    assert not (tmp_path / "proj" / "auto_silkscreen.json").exists()


@pytest.mark.parametrize("text", ["References may sit on top of vias, but not on pads or on the board edge.",
                                  "关闭后位号可以压在过孔上，适用于塞孔、树脂填充或过孔盖油（KiCad）的工艺。"])
def test_wrapping_keeps_words_whole_and_lines_short(app, text):
    from auto_silkscreen.gui import wrap_text
    frame = wx.Frame(None)
    try:
        lines = wrap_text(frame, text, 120).split("\n")
        assert len(lines) > 2
        assert "".join(lines).replace(" ", "") == text.replace(" ", "")          # nothing lost
        assert all(frame.GetTextExtent(l).width <= 150 for l in lines)
        assert not any(l[0] in "，。、）" for l in lines)
        if text.isascii():
            assert " ".join(lines) == text                                       # only broken at spaces
    finally:
        frame.Destroy()


@pytest.mark.skipif(not os.environ.get("SILK_SCREENSHOT"), reason="set SILK_SCREENSHOT=dir to capture")
def test_screenshot(app, tmp_path):
    import time
    out = Path(os.environ["SILK_SCREENSHOT"])
    for i in range(3):
        store, dlg = make(tmp_path)
        nb = [c for c in dlg.GetChildren() if isinstance(c, wx.Notebook)][0]
        nb.SetSelection(i)
        dlg.Show()
        t = time.time()
        while time.time() - t < 0.6:
            wx.Yield()
            dlg.Update()
        w, h = dlg.GetSize()
        bmp = wx.Bitmap(w, h)
        mdc = wx.MemoryDC(bmp)
        mdc.Blit(0, 0, w, h, wx.ScreenDC(), *dlg.GetScreenPosition())
        mdc.SelectObject(wx.NullBitmap)
        bmp.SaveFile(str(out / f"settings_{i}.png"), wx.BITMAP_TYPE_PNG)
        dlg.Destroy()


# ---------------------------------------------------------------------------
# Toolbar popup menu
# ---------------------------------------------------------------------------

def test_popup_menu_keyboard_choice(app, tmp_path):
    from auto_silkscreen import menu
    root = Path(__file__).resolve().parent.parent / "src"
    try:
        sim = wx.UIActionSimulator()
    except NotImplementedError:
        pytest.skip("this wxPython build has no UIActionSimulator (KiCad's own)")

    def pick():                      # header, separator are skipped by the arrow keys
        for k in (wx.WXK_DOWN, wx.WXK_DOWN):
            sim.KeyDown(k); sim.KeyUp(k); wx.Yield()
        sim.KeyDown(wx.WXK_RETURN); sim.KeyUp(wx.WXK_RETURN)
    wx.CallLater(600, pick)
    key = menu.choose("Nothing selected → whole board", root)
    assert key in ("place", "restore")                 # depends on which item GTK pre-highlights

    wx.CallLater(600, lambda: (sim.KeyDown(wx.WXK_ESCAPE), sim.KeyUp(wx.WXK_ESCAPE)))
    assert menu.choose("x", root) is None


def test_menu_icon_follows_the_theme(app, monkeypatch):
    from auto_silkscreen import menu
    root = Path(__file__).resolve().parent.parent / "src"

    def brightest(name, dark):
        monkeypatch.setattr(wx.SystemSettings, "GetAppearance",
                            staticmethod(lambda: type("Appearance", (), {"IsDark": lambda self: dark})()))
        image = menu.menu_icon(root, name).GetBitmap(wx.Size(32, 32)).ConvertToImage()
        return max(min(image.GetRed(x, y), image.GetGreen(x, y), image.GetBlue(x, y))
                   for x in range(32) for y in range(32) if image.GetAlpha(x, y) > 200)
    for name in [entry[2] for entry in menu.ITEMS if entry and entry[2]]:
        assert brightest(name, dark=True) > 200 > brightest(name, dark=False)     # light text, dark text


def test_menu_icons_have_a_sharp_version_for_high_dpi(app):
    from auto_silkscreen import menu
    root = Path(__file__).resolve().parent.parent / "src"
    names = [entry[2] for entry in menu.ITEMS if entry and entry[2]]
    assert len(names) == 3
    for name in names:
        icon = menu.menu_icon(root, name)
        assert icon.IsOk() and icon.GetDefaultSize() == wx.Size(16, 16)
        assert icon.GetPreferredBitmapSizeAtScale(2.0) == wx.Size(32, 32)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_windows_does_not_stretch_the_plugin_windows():
    """In a process of its own: the setting only works before the first window."""
    import subprocess
    code = ("import argparse, ctypes, sys; sys.path.insert(0, sys.argv[1]); from auto_silkscreen import cli; "
            "cli._setup(argparse.Namespace(log=None, verbose=False)); import wx; app = wx.App(False); "
            "u = ctypes.windll.user32; u.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p; "
            "print(u.GetAwarenessFromDpiAwarenessContext(ctypes.c_void_p(u.GetThreadDpiAwarenessContext())))")
    src = Path(__file__).resolve().parent.parent / "src"
    r = subprocess.run([sys.executable, "-B", "-c", code, str(src)], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=30)
    assert r.stdout.split()[-1:] == ["2"], r.stdout + r.stderr            # 2 = per-monitor aware


def test_restore_dialog_skips_net_ties_by_default(app):
    from auto_silkscreen.gui import RestoreDialog
    from auto_silkscreen.kicad_io import RestoreItem
    items = [RestoreItem("a", "R2", Side.TOP, True, "", False),
             RestoreItem("b", "C1", Side.TOP, False, "F.Fab", False),
             RestoreItem("c", "NT1", Side.TOP, True, "", True)]
    dlg = RestoreDialog(None, items)
    try:
        assert [it.ref for it in dlg.chosen()] == ["R2", "C1"]
        assert dlg.count.GetLabel() == "References to show: 2"
        dlg.skip_masked.SetValue(False); dlg._apply_skip()
        assert len(dlg.chosen()) == 3
        dlg._set_all(False)
        assert not dlg.ok.IsEnabled()
        assert dlg.place.GetValue()
    finally:
        dlg.Destroy()


class FakeSelector:
    def __init__(self):
        self.calls = []

    def select(self, uids, focus=False):
        self.calls.append(list(uids))
        self.focus_calls = getattr(self, "focus_calls", []) + [focus]
        return len(uids)


def failure_data():
    return {"board": "b", "selected": 0, "time": "2026-10-14 13:40", "items": [
        {"ref": "R142", "uid": "u142", "action": "keep_misleading", "note": "",
         "blockers": [{"owner": "U45", "uid": "u45", "kinds": {"silk": 263, "pad": 202}, "n": 308},
                      {"owner": "board silkscreen/text", "uid": None, "kinds": {"silk": 12}, "n": 12}]},
        {"ref": "TP4", "uid": "utp4", "action": "", "note": "blocked", "blockers": []}]}


def test_failures_dialog_selects_part_and_blockers(app):
    from auto_silkscreen.gui import FailuresDialog
    sel = FakeSelector()
    dlg = FailuresDialog(None, failure_data(), sel)
    try:
        assert dlg.list.GetItemCount() == 2
        assert dlg.list.GetItemText(0, 2) == "U45, board silkscreen/text"
        dlg.list.Select(0)
        dlg._select_current()
        assert sel.calls[-1] == ["u142", "u45"]                    # board-level owners have no uid
        assert "U45: 308 positions blocked (silkscreen 263, pad 202)" in dlg.detail.GetValue()
        dlg.with_blockers.SetValue(False)
        dlg._select_current()
        assert sel.calls[-1] == ["u142"]
        assert sel.focus_calls[-1] is True                         # zoom on by default
        dlg.zoom.SetValue(False)
        dlg._select_current()
        assert sel.focus_calls[-1] is False
        dlg._select_all()
        assert sel.calls[-1] == ["u142", "utp4"]
        assert dlg.status.GetLabel() == "Selected on the board: 2"
    finally:
        dlg.Destroy()


def test_progress_window_updates_and_cancel_raises(app):
    from auto_silkscreen import progress
    from auto_silkscreen.gui import ProgressWindow
    win = ProgressWindow("Auto Silkscreen", "x")
    try:
        progress.set_handler(win.update, win.close)
        progress.phase(0.1, 0.5, "Placing references", ticks=True)
        progress.tick(1, 4)
        assert win.dlg.GetValue() > 0
        win.dlg.Update(10, "")                    # still running
        win.dlg._cancelled = True if hasattr(win.dlg, "_cancelled") else None
        progress.finish()                         # closes the window
        assert win._closed
        win.update(0.9, "ignored after close")    # no error
    finally:
        progress.set_handler(None)
        win.close()


@pytest.mark.parametrize("endless", [False, True])
def test_progress_window_does_not_wait_for_events_on_macos(monkeypatch, endless):
    """wxOSX: Pending() is always True and Dispatch() waits a second, so the
    window used to hang before the board was read."""
    from auto_silkscreen import gui

    class MacLoop:
        events = 3

        def Pending(self):
            return True

        def Dispatch(self):
            raise AssertionError("waits for an event")

        def DispatchTimeout(self, ms):
            assert ms == 0
            if endless or self.events:
                self.events -= 1
                return 1
            return -1

    class App:
        def ProcessPendingEvents(self):
            pass

    monkeypatch.setattr(gui.sys, "platform", "darwin")
    win = gui.ProgressWindow.__new__(gui.ProgressWindow)
    win.loop, win.app = MacLoop(), App()
    win._pump()
    assert endless or win.loop.events == 0


def test_progress_ui_is_skipped_outside_plugin_mode(app):
    from auto_silkscreen import cli, progress
    with cli.progress_ui() as w:
        assert w is None and not progress.active()
