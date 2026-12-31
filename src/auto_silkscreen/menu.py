"""Toolbar menu: one button that pops up a menu at the mouse position.

KiCad's plugin.json has no menus or dropdowns for IPC plugins (only one
toolbar button per action), so the menu is drawn by the plugin itself: a tiny
frameless window at the cursor that opens a native popup menu, then runs the
chosen action in this same process.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from .i18n import N_, tr

log = logging.getLogger("auto_silkscreen")

# (id, label, icon: <name>-24.png and <name>-48.png, with <name>-dark-*.png for dark menus)
ITEMS = [
    ("place", N_("Auto-place references"), "icon"),
    ("restore", N_("Show hidden references…"), "icon-restore"),
    ("failures", N_("Unplaced references…"), None),
    None,
    ("settings", N_("Settings…"), "icon-cfg"),
    ("log", N_("Show the last log"), None),
]


def selection_summary(board) -> Tuple[int, str]:
    """(number of selected parts, text) describing what the next action will work on."""
    from .kicad_io import selected_footprint_uids
    try:
        uids, kinds = selected_footprint_uids(board)
    except Exception as e:
        log.warning("could not read selection: %s", e)
        return 0, tr("Could not read the selection")
    if uids:
        return len(uids), tr("Selected: {n} → only these are processed", n=len(uids))
    if kinds:
        return 0, tr("No part in the selection → nothing to process")
    return 0, tr("Nothing selected → whole board")


def menu_icon(plugin_root: Path, name: str):
    """16 px icon, with larger versions for screens scaled to 150% and 200%."""
    import wx
    if wx.SystemSettings.GetAppearance().IsDark():
        name += "-dark"
    return wx.BitmapBundle.FromBitmaps([
        wx.Bitmap(wx.Image(str(plugin_root / f"{name}-{file_size}.png")).Scale(px, px, wx.IMAGE_QUALITY_HIGH))
        for px, file_size in ((16, 24), (24, 24), (32, 48))])


def choose(header: str, plugin_root: Path) -> Optional[str]:
    """Show the popup menu at the mouse; return the chosen item id or None."""
    import wx
    app = wx.GetApp() or wx.App(False)
    pos = wx.GetMousePosition()
    frame = wx.Frame(None, pos=pos, size=wx.Size(1, 1),
                     style=wx.FRAME_NO_TASKBAR | wx.STAY_ON_TOP | wx.BORDER_NONE
                     | wx.FRAME_TOOL_WINDOW)
    frame.Show()
    frame.Raise()
    frame.SetFocus()

    menu = wx.Menu()
    head = menu.Append(wx.ID_ANY, header)
    head.Enable(False)
    menu.AppendSeparator()
    ids = {}
    for entry in ITEMS:
        if entry is None:
            menu.AppendSeparator()
            continue
        key, label, icon = entry
        item = wx.MenuItem(menu, wx.ID_ANY, tr(label))
        if icon:
            item.SetBitmap(menu_icon(plugin_root, icon))
        menu.Append(item)
        ids[item.GetId()] = key
        if key == "log" and not (plugin_root / "last_run.log").exists():
            item.Enable(False)
        if key == "failures" and not (plugin_root / "last_failures.json").exists():
            item.Enable(False)

    chosen: List[str] = []
    frame.Bind(wx.EVT_MENU, lambda e: chosen.append(ids.get(e.GetId(), "")))
    frame.PopupMenu(menu, wx.Point(0, 0))
    menu.Destroy()
    frame.Destroy()
    del app
    return chosen[0] if chosen else None


def open_file(path: Path) -> None:
    import wx
    if not wx.LaunchDefaultApplication(str(path)):
        if hasattr(os, "startfile"):
            os.startfile(str(path))  # type: ignore[attr-defined]


def menu_main(runners: dict, plugin_root: Path, connect: Callable) -> int:
    """`runners` maps item ids to zero-arg callables returning an exit code."""
    header = tr("Could not read the selection")
    try:
        board = connect().get_board()
        _, header = selection_summary(board)
    except Exception as e:
        log.warning("KiCad not reachable for the menu header: %s", e)
    key = choose(header, plugin_root)
    log.info("menu choice: %s", key or "(none)")
    if not key:
        return 0
    if key == "log":
        open_file(plugin_root / "last_run.log")
        return 0
    return runners[key]()
