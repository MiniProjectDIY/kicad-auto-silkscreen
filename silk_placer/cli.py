"""Command line / plugin entry point.

Live (KiCad running, API server enabled):
    python -m silk_placer                    # all references, applied as one undo step
    python -m silk_placer --selection        # only selected footprints
    python -m silk_placer --dry-run --preview out.svg
    python -m silk_placer --dump board.json  # save a snapshot for offline work

Offline (no KiCad needed):
    python -m silk_placer --from-snapshot board.json --preview out.svg
"""

from __future__ import annotations

import argparse
import contextlib
import json
import copy
import logging
import os
import sys
import time
from pathlib import Path
from typing import List, Optional

from . import __version__, progress
from .config import PlacerConfig, read_json
from .engine import ORDERINGS, run
from .model import BoardModel, Side
from .settings_store import SettingsStore
from .strategies import available_strategies

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("silk_placer")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="silk_placer", description="Auto-place KiCad reference designators")
    ap.add_argument("--config", help="JSON config; replaces the plugin/project config files")
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--selection", dest="scope", action="store_const", const="selection",
                       help="only footprints selected in KiCad (error if nothing is selected)")
    scope.add_argument("--all", dest="scope", action="store_const", const="all",
                       help="whole board, ignore the selection")
    ap.set_defaults(scope="auto")   # auto: selection if anything is selected, else whole board
    ap.add_argument("--dry-run", action="store_true", help="compute and report, don't modify the board")
    ap.add_argument("--from-snapshot", metavar="JSON", help="offline mode: load a saved board snapshot")
    ap.add_argument("--dump", metavar="JSON", help="save the board snapshot read from KiCad")
    ap.add_argument("--preview", metavar="SVG", help="write an SVG preview (bottom side gets _bottom suffix)")
    ap.add_argument("--strategy", choices=available_strategies())
    ap.add_argument("--order", choices=sorted(ORDERINGS))
    ap.add_argument("--orientation", choices=["follow", "auto", "horizontal", "keep"])
    ap.add_argument("--side", choices=["top", "bottom", "both"], help="override config `sides`")
    ap.add_argument("--ignore-vias", action="store_true",
                    help="allow silkscreen over vias (filled/plugged vias); same as avoid_vias=false")
    ap.add_argument("--log", metavar="FILE", help="also log to this file")
    ap.add_argument("--socket", help="IPC socket (default: KICAD_API_SOCKET or KiCad default)")
    ap.add_argument("--token", help="KiCad API token (default: KICAD_API_TOKEN)")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap


PLUGIN_MODE = bool(os.environ.get("KICAD_API_SOCKET"))   # launched by KiCad


def _setup_logging(args) -> None:
    handlers: List[logging.Handler] = []
    log_file = args.log
    # as a plugin, stdout isn't visible: keep a log next to the plugin instead
    if not log_file and PLUGIN_MODE:
        log_file = str(PLUGIN_ROOT / "last_run.log")
    if log_file:
        handlers.append(logging.FileHandler(log_file, mode="w", encoding="utf-8"))
    if not PLUGIN_MODE and sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
                        handlers=handlers, force=True)


def _notify(title: str, message: str, error: bool = False) -> None:
    """Best-effort pop-up when running as a plugin (no console there)."""
    if not PLUGIN_MODE or os.environ.get("SILK_PLACER_NO_DIALOG"):
        return
    try:
        import wx  # bundled with KiCad; plugin venvs see it via --system-site-packages
        app = wx.GetApp() or wx.App(False)
        wx.MessageBox(message, title, wx.OK | (wx.ICON_ERROR if error else wx.ICON_INFORMATION))
        del app
        return
    except Exception as e:
        log.debug("no wx dialog: %s", e)
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        (messagebox.showerror if error else messagebox.showinfo)(title, message, parent=root)
        root.destroy()
    except Exception as e:  # no GUI toolkit / display
        log.debug("no dialog: %s", e)


def _project_dir(board) -> Optional[Path]:
    try:
        path = board.get_project().path
    except Exception as e:
        log.debug("no project path: %s", e)
        return None
    if not path:
        return None
    p = Path(path)
    return p.parent if p.suffix else p


def _load_config(args, project_dir: Optional[Path] = None) -> PlacerConfig:
    """Defaults <- plugin config.json <- project silk_placer.json <- CLI flags.
    `--config FILE` replaces both files."""
    if args.config:
        cfg = PlacerConfig.from_layers([read_json(args.config)])
        sources = [args.config]
    else:
        store = SettingsStore(PLUGIN_ROOT, project_dir)
        cfg = store.effective()
        sources = store.sources()
    if args.strategy:
        cfg.strategy = args.strategy
    if args.order:
        cfg.order = args.order
    if args.orientation:
        cfg.orientation = args.orientation
    if args.side:
        cfg.sides = ["top", "bottom"] if args.side == "both" else [args.side]
    if args.ignore_vias:
        cfg.avoid_vias = False
    cfg.validate()
    log.info("config: %s", ", ".join(sources) or "defaults")
    log.info("        avoid_vias=%s orientation=%s sides=%s", cfg.avoid_vias, cfg.orientation,
             "/".join(cfg.sides))
    return cfg


@contextlib.contextmanager
def progress_ui(title: str = "Silk Placer", message: str = "正在读取板子…"):
    """Progress window while the placer runs (plugin mode only). The window is
    closed when the block ends, or earlier with progress.finish()."""
    from . import progress
    window = None
    if PLUGIN_MODE and not os.environ.get("SILK_PLACER_NO_DIALOG"):
        try:
            from .gui import ProgressWindow
            window = ProgressWindow(title, message)
            progress.set_handler(window.update, window.close)
            progress.report(message, 0.02)
        except Exception as e:           # no wx / no display: run without it
            log.debug("no progress window: %s", e)
            window = None
    try:
        yield window
    finally:
        progress.finish()
        progress.set_handler(None)


def main(argv: Optional[List[str]] = None) -> int:
    # KiCad may append its own arguments after the action's fixed `args`,
    # so unknown arguments are tolerated rather than fatal.
    argv = list(sys.argv[1:] if argv is None else argv)
    args, extra = _parser().parse_known_args(argv)
    _setup_logging(args)
    log.info("silk_placer %s  python %s  args=%s", __version__, sys.version.split()[0], argv)
    log.info("plugin dir: %s", PLUGIN_ROOT)
    if extra:
        log.info("ignoring extra arguments: %s", extra)
    from .progress import Cancelled
    try:
        with progress_ui():
            return _main(args)
    except Cancelled:
        log.info("cancelled by the user; the board was not changed")
        _notify("Silk Placer", "已取消，板子没有改动。")
        return 0
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Silk Placer", f"出错了：{e}\n\n详细信息见 {PLUGIN_ROOT / 'last_run.log'}", error=True)
        return 3


def _main(args) -> int:
    t0 = time.perf_counter()
    live = args.from_snapshot is None
    only = None
    if live:
        from .kicad_io import KiCadReader, apply_placements, connect, selected_footprint_uids
        kicad = connect(args.socket, args.token)
        board = kicad.get_board()
        cfg = _load_config(args, _project_dir(board))
        from . import kicad_io as _kio; _kio.PROTECT_FOOTPRINTS = cfg.protect_footprints
        log.info("reading board ...")
        progress.phase(0.02, 0.06, "读取板子…")
        reader = KiCadReader(kicad, board, cfg)
        model = reader.read()
        log.info("read in %.1fs", time.perf_counter() - t0)
    else:
        cfg = _load_config(args, Path(args.from_snapshot).resolve().parent)
        model = BoardModel.from_json(args.from_snapshot)

    log.info("board: %s  parts=%d  obstacles=%d", model.name or "-", len(model.parts), len(model.obstacles))
    dump = args.dump or (str(PLUGIN_ROOT / "last_board.json") if PLUGIN_MODE else None)
    if dump:
        model.to_json(dump)
        log.info("snapshot written to %s", dump)

    scope_text = "全板"
    if live and args.scope != "all":
        sel, kinds = selected_footprint_uids(board, model.parts)
        names = sorted(p.ref for p in model.parts if p.uid in sel)
        log.info("selection: %s -> %s", kinds or "nothing", ", ".join(names) or "no footprint")
        if sel:
            only = sel
            scope_text = f"选中的 {len(sel)} 个元件"
        elif args.scope == "selection":
            msg = "没有选中任何封装或位号。请选中封装、它的位号文字或焊盘后再运行。"
            log.error(msg)
            _notify("Silk Placer", msg)
            return 2
    log.info("scope: %s", "selection" if only else "whole board")

    result = run(model, cfg, only)
    log.info(result.report())

    if args.preview:
        from .preview import write_svg
        base = Path(args.preview)
        for s in cfg.sides:
            side = Side(s)
            path = base if side == Side.TOP else base.with_name(base.stem + "_bottom" + base.suffix)
            write_svg(path, model, result.placements, side, f"{model.name} – {s}")
            log.info("preview: %s", path)

    n = 0
    if live and not args.dry_run:
        progress.phase(0.97, 1.0, "写入板子…")
        resize = cfg.ref_text_size if cfg.resize_on_place else None
        if resize:
            log.info("resizing placed references to %.2f x %.2f mm, stroke %.2f mm", *resize)
        n = apply_placements(board, reader.footprints, {p.ref: p for p in model.parts},
                             result.placements, cfg, resize=resize)
        log.info("updated %d references (one undo step)", n)
    log.info("total %.1fs", time.perf_counter() - t0)

    progress.finish()                         # close the progress window before the result dialog
    summary = (f"范围：{scope_text}\n摆放成功 {len(result.placed)} 个，失败 {len(result.failed)} 个，"
               f"跳过 {len(result.skipped)} 个；共修改 {n} 个位号。")
    summary += failure_summary(result.failed, cfg)
    if PLUGIN_MODE or args.dump:
        report = Path(args.dump).with_name(FAILURES_FILE) if args.dump else PLUGIN_ROOT / FAILURES_FILE
        write_failure_report(report, model, result.placements, scope_text)
        if result.failed:
            summary += "\n\n菜单 → 放不下的位号… 可逐个查看并在板上选中挡住它们的器件。"
    from .kicad_io import write_warning
    _notify("Silk Placer", summary + write_warning() + f"\n\n日志：{PLUGIN_ROOT / 'last_run.log'}")
    return 1 if result.violations else 0


FAILURES_FILE = "last_failures.json"


def write_failure_report(path: Path, model, placements, scope_text: str) -> None:
    """Unplaced refs and who blocks them, for the 放不下的位号 dialog."""
    import datetime
    uids = {p.ref: p.uid for p in model.parts}
    items = []
    for pl in placements:
        if pl.ok:
            continue
        items.append({
            "ref": pl.ref, "uid": pl.uid, "action": pl.action, "note": pl.note,
            "blockers": [dict(b, uid=uids.get(b["owner"])) for b in pl.blockers],
        })
    data = {"board": model.name, "scope": scope_text,
            "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "items": items}
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("failure report: %s (%d)", path, len(items))
    except OSError as e:
        log.warning("could not write %s: %s", path, e)


def failures_main(argv: Optional[List[str]] = None) -> int:
    """放不下的位号: list last run's unplaced refs; picking one selects it and its
    blockers in KiCad."""
    ap = argparse.ArgumentParser(prog="silk_placer failures")
    ap.add_argument("--report", help="failure report (default: last run's)")
    ap.add_argument("--socket")
    ap.add_argument("--token")
    ap.add_argument("--log", metavar="FILE")
    ap.add_argument("-v", "--verbose", action="store_true")
    args, _ = ap.parse_known_args(list(sys.argv[1:] if argv is None else argv))
    if not args.log and PLUGIN_MODE:
        args.log = str(PLUGIN_ROOT / "last_failures.log")
    _setup_logging(args)
    path = Path(args.report) if args.report else PLUGIN_ROOT / FAILURES_FILE
    try:
        if not path.exists():
            _notify("Silk Placer", "还没有摆放记录。先运行一次「自动摆放位号」。")
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        if not data.get("items"):
            _notify("Silk Placer", "上次摆放没有放不下的位号。")
            return 0
        from .gui import run_failures_dialog
        from .kicad_io import FootprintSelector, connect
        kicad = connect(args.socket, args.token)
        selector = FootprintSelector(kicad.get_board(), kicad)
        return run_failures_dialog(data, selector)
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Silk Placer", f"打开放不下的位号列表出错：{e}", error=True)
        return 3


def failure_summary(failed, cfg) -> str:
    """Unplaced refs grouped by what happened to them."""
    if not failed:
        return ""
    kept, misleading, hidden = [], [], []
    for p in failed:
        action = p.action or cfg.on_fail
        if action == "hide":
            hidden.append(p.ref)
        elif action == "keep_misleading":
            misleading.append(p.ref)
        else:
            kept.append(p.ref)

    def names(refs):
        return ", ".join(refs[:15]) + (" …" if len(refs) > 15 else "")
    out = []
    if misleading:
        out.append(f"\n⚠ 需要手动调整（{len(misleading)}）：{names(misleading)}\n"
                   "  找不到位置，原位置离别的器件更近、会被误读，已保持不动")
    if kept:
        out.append(f"\n保持原位置（{len(kept)}）：{names(kept)}")
    if hidden:
        out.append(f"\n已隐藏（{len(hidden)}）：{names(hidden)}")
    return "".join(out)


# ---------------------------------------------------------------------------
# Settings dialog entry point
# ---------------------------------------------------------------------------

def settings_main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="silk_placer settings")
    ap.add_argument("--project-dir", help="edit this project's settings (default: ask KiCad)")
    ap.add_argument("--socket")
    ap.add_argument("--token")
    ap.add_argument("--log", metavar="FILE")
    ap.add_argument("-v", "--verbose", action="store_true")
    args, _ = ap.parse_known_args(argv)
    if not args.log and PLUGIN_MODE:
        args.log = str(PLUGIN_ROOT / "last_settings.log")
    _setup_logging(args)
    log.info("silk_placer %s settings  plugin dir: %s", __version__, PLUGIN_ROOT)
    try:
        project_dir, name = (Path(args.project_dir), Path(args.project_dir).name) if args.project_dir \
            else _ask_kicad_for_project(args)
        log.info("project: %s", project_dir or "none (only plugin defaults can be edited)")
        try:
            from .gui import run_settings_dialog
        except ImportError as e:
            log.error("wxPython not available: %s", e)
            _notify("Silk Placer", "找不到 wxPython，无法打开设置窗口。", error=True)
            return 4
        return run_settings_dialog(SettingsStore(PLUGIN_ROOT, project_dir), name)
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Silk Placer", f"设置窗口出错：{e}", error=True)
        return 3


def _ask_kicad_for_project(args):
    try:
        from .kicad_io import connect
        board = connect(args.socket, args.token).get_board()
    except Exception as e:
        log.warning("could not get the open board from KiCad: %s", e)
        return None, None
    pdir = _project_dir(board)
    name = None
    try:
        name = board.get_project().name or None
    except Exception:
        pass
    return pdir, name or (Path(board.name).stem if getattr(board, "name", "") else None)


# ---------------------------------------------------------------------------
# Restore hidden / moved reference designators
# ---------------------------------------------------------------------------

def restore_main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="silk_placer restore")
    ap.add_argument("--no-dialog", action="store_true", help="restore everything found, no questions")
    ap.add_argument("--include-masked", action="store_true",
                    help="also restore parts whose pads are all covered by solder mask (net ties)")
    ap.add_argument("--no-place", action="store_true", help="only restore, don't re-place")
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--selection", dest="scope", action="store_const", const="selection")
    scope.add_argument("--all", dest="scope", action="store_const", const="all")
    ap.set_defaults(scope="auto")
    ap.add_argument("--socket")
    ap.add_argument("--token")
    ap.add_argument("--log", metavar="FILE")
    ap.add_argument("-v", "--verbose", action="store_true")
    argv = list(sys.argv[1:] if argv is None else argv)
    args, _ = ap.parse_known_args(argv)
    if not args.log and PLUGIN_MODE:
        args.log = str(PLUGIN_ROOT / "last_restore.log")
    _setup_logging(args)
    log.info("silk_placer %s restore  args=%s", __version__, argv)
    try:
        return _restore(args)
    except progress.Cancelled:
        log.info("cancelled by the user")
        _notify("Silk Placer", "已取消，板子没有改动。")
        return 0
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Silk Placer", f"还原位号出错：{e}", error=True)
        return 3


def _restore(args) -> int:
    from .kicad_io import write_warning
    from .kicad_io import (KiCadReader, apply_placements, connect, find_references_to_restore,
                           restore_reference, restore_references, selected_footprint_uids)
    t0 = time.perf_counter()
    kicad = connect(args.socket, args.token)
    board = kicad.get_board()
    cfg = SettingsStore(PLUGIN_ROOT, _project_dir(board)).effective()
    from . import kicad_io as _kio; _kio.PROTECT_FOOTPRINTS = cfg.protect_footprints

    scope = None
    if args.scope != "all":
        sel, _ = selected_footprint_uids(board, [])
        if sel:
            scope = sel
        elif args.scope == "selection":
            _notify("Silk Placer", "没有选中任何封装或位号。")
            return 2
    items, fps = find_references_to_restore(board, scope)
    log.info("scope: %s; found %d references to restore: %s",
             f"selection ({len(scope)})" if scope else "whole board", len(items),
             ", ".join(f"{it.ref}[{it.problem}]" for it in items[:40]))
    if not items:
        _notify("Silk Placer", "没有需要还原的位号：范围内的位号都在丝印层上且可见。")
        return 0

    if args.no_dialog:
        chosen = [it for it in items if args.include_masked or not it.all_pads_masked]
        replace = not args.no_place
    else:
        try:
            from .gui import run_restore_dialog
        except ImportError as e:
            log.error("wxPython not available: %s", e)
            _notify("Silk Placer", "找不到 wxPython，无法打开窗口。", error=True)
            return 4
        res = run_restore_dialog(items, scope_text="选中的元件" if scope else "全板")
        if res is None:
            log.info("cancelled")
            return 0
        chosen, replace = res
    if not chosen:
        return 0
    uids = {it.uid for it in chosen}
    log.info("restoring %d: %s; re-place=%s", len(chosen), ", ".join(it.ref for it in chosen), replace)

    placed_info = ""
    if replace:
        reader = KiCadReader(kicad, board, cfg)
        model = reader.read()                     # restored refs are still hidden in KiCad here
        by_uid = {it.uid: it for it in chosen}
        for p in model.parts:
            if p.uid in by_uid:
                p.visible = True
                p.text_rect = None                # its old spot means nothing now
                p.meta["on_silk"] = True
        for uid in uids:
            if uid in reader.footprints:
                restore_reference(reader.footprints[uid], by_uid[uid].side)
        pcfg = copy.deepcopy(cfg)
        pcfg.sides = ["top", "bottom"]
        with progress_ui("Silk Placer", "正在摆放还原的位号…"):
            result = run(model, pcfg, uids)
        log.info(result.report())
        n = apply_placements(board, reader.footprints, {p.ref: p for p in model.parts},
                             result.placements, pcfg, message="Restore and place reference designators",
                             also_changed=uids)
        placed_info = f"\n其中自动摆放成功 {len(result.placed)} 个。"
        if result.failed:
            placed_info += "\n没找到位置（已还原、位置未动）：" + ", ".join(p.ref for p in result.failed[:15]) + \
                           (" …" if len(result.failed) > 15 else "")
    else:
        n = restore_references(board, fps, chosen)
    log.info("restored %d references in %.1fs (one undo step)", n, time.perf_counter() - t0)
    _notify("Silk Placer", f"已还原 {len(chosen)} 个位号到丝印层并设为可见。{placed_info}{write_warning()}\n可以用 Ctrl+Z 一次撤销。")
    return 0


# ---------------------------------------------------------------------------
# Toolbar menu (one button for everything)
# ---------------------------------------------------------------------------

def menu_main_entry(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="silk_placer menu")
    ap.add_argument("--socket")
    ap.add_argument("--token")
    ap.add_argument("--log", metavar="FILE")
    ap.add_argument("-v", "--verbose", action="store_true")
    args, _ = ap.parse_known_args(list(sys.argv[1:] if argv is None else argv))
    if not args.log and PLUGIN_MODE:
        args.log = str(PLUGIN_ROOT / "last_menu.log")
    _setup_logging(args)
    log.info("silk_placer %s menu", __version__)
    try:
        from .kicad_io import connect
        from .menu import menu_main
    except ImportError as e:
        log.exception("menu unavailable: %s", e)
        _notify("Silk Placer", f"无法打开菜单：{e}", error=True)
        return 4
    extra = []
    if args.socket:
        extra += ["--socket", args.socket]
    if args.token:
        extra += ["--token", args.token]
    runners = {
        "place": lambda: main(extra),
        "restore": lambda: restore_main(extra),
        "settings": lambda: settings_main(extra),
        "failures": lambda: failures_main(extra),
    }
    try:
        return menu_main(runners, PLUGIN_ROOT, lambda: connect(args.socket, args.token))
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Silk Placer", f"菜单出错：{e}", error=True)
        return 3
