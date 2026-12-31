"""Command line / plugin entry point.

Live (KiCad running, API server enabled):
    python -m auto_silkscreen                    # all references, applied as one undo step
    python -m auto_silkscreen --selection        # only selected footprints
    python -m auto_silkscreen --dry-run --preview out.svg
    python -m auto_silkscreen --dump board.json  # save a snapshot for offline work

Offline (no KiCad needed):
    python -m auto_silkscreen --from-snapshot board.json --preview out.svg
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
from typing import Dict, List, Optional, Set, Tuple

from . import __version__, progress
from .config import PlacerConfig, read_json
from .engine import ORDERINGS, run
from .i18n import N_, scope_name, set_language, tr
from .model import BoardModel, Side
from .settings_store import SettingsStore
from .strategies import available_strategies

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("auto_silkscreen")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="auto_silkscreen", description="Auto-place KiCad reference designators")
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


def _enable_high_dpi() -> None:
    """Draw windows at the screen's real resolution. The Python that comes with
    KiCad doesn't ask Windows for this (KiCad itself does), so Windows would
    enlarge the finished window, with jagged text. Only works before the
    process has its first window; later calls do nothing."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        per_monitor_v2 = ctypes.c_void_p(-4)         # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        ctypes.windll.user32.SetProcessDpiAwarenessContext(per_monitor_v2)
    except (AttributeError, OSError) as e:           # Windows older than 10 1703
        log.debug("no high-DPI support: %s", e)


def _setup(args) -> None:
    """Logging, interface language and sharp windows, for every entry point."""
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
    set_language(SettingsStore(PLUGIN_ROOT).language())
    _enable_high_dpi()


def _notify(title: str, message: str, error: bool = False) -> None:
    """Best-effort pop-up when running as a plugin (no console there)."""
    if not PLUGIN_MODE or os.environ.get("AUTO_SILKSCREEN_NO_DIALOG"):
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
    """Defaults <- plugin config.json <- project auto_silkscreen.json <- CLI flags.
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
def progress_ui(title: str = "Auto Silkscreen", message: Optional[str] = None):
    """Progress window while the placer runs (plugin mode only). The window is
    closed when the block ends, or earlier with progress.finish()."""
    from . import progress
    message = message or tr("Reading the board…")
    window = None
    if PLUGIN_MODE and not os.environ.get("AUTO_SILKSCREEN_NO_DIALOG"):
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
    _setup(args)
    log.info("auto_silkscreen %s  python %s  args=%s", __version__, sys.version.split()[0], argv)
    log.info("plugin dir: %s", PLUGIN_ROOT)
    if extra:
        log.info("ignoring extra arguments: %s", extra)
    from .progress import Cancelled
    try:
        with progress_ui():
            return _main(args)
    except Cancelled:
        log.info("cancelled by the user; the board was not changed")
        _notify("Auto Silkscreen", tr("Cancelled. The board was not changed."))
        return 0
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Auto Silkscreen", tr("Something went wrong: {error}\n\nDetails: {path}",
                                 error=e, path=PLUGIN_ROOT / "last_run.log"), error=True)
        return 3


def _scope(args, board, footprints=None) -> Tuple[Optional[Set[str]], str]:
    """uids of the footprints to work on, or None for the whole board. The text is
    empty, or says why there is nothing to do."""
    from .kicad_io import selected_footprint_uids
    if args.scope == "all":
        return None, ""
    uids, kinds = selected_footprint_uids(board, footprints)
    names = sorted(footprints[u].reference_field.text.value for u in uids if u in footprints) if footprints else []
    log.info("selection: %s -> %s", kinds or "nothing",
             ", ".join(names) or (f"{len(uids)} footprints" if uids else "no footprint"))
    problem = ""
    if uids:
        return uids, ""
    if kinds:                    # not the whole board: the user wanted to work on something in particular
        problem = N_("There is no part in the selection, so nothing was changed.\nSelect parts or their references "
                     "to process only those, or clear the selection to process the whole board.")
    elif args.scope == "selection":
        problem = N_("Nothing is selected. Select a footprint, its reference text or a pad, then run this again.")
    if problem:
        log.error(problem.replace("\n", " "))
    return None, tr(problem) if problem else ""


def _main(args) -> int:
    t0 = time.perf_counter()
    live = args.from_snapshot is None
    only = None
    if live:
        from .kicad_io import KiCadReader, apply_placements, connect
        kicad = connect(args.socket, args.token)
        board = kicad.get_board()
        cfg = _load_config(args, _project_dir(board))
        from . import kicad_io as _kio; _kio.PROTECT_FOOTPRINTS = cfg.protect_footprints
        log.info("reading board ...")
        progress.phase(0.02, 0.06, tr("Reading the board…"))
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

    if live:
        only, problem = _scope(args, board, reader.footprints)
        if problem:
            progress.finish()
            _notify("Auto Silkscreen", problem)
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
        progress.phase(0.97, 1.0, tr("Writing to the board…"))
        resize = cfg.ref_text_size if cfg.resize_on_place else None
        if resize:
            log.info("resizing placed references to %.2f x %.2f mm, stroke %.2f mm", *resize)
        n = apply_placements(board, reader.footprints, {p.ref: p for p in model.parts},
                             result.placements, cfg, resize=resize)
        log.info("updated %d references (one undo step)", n)
    log.info("total %.1fs", time.perf_counter() - t0)

    progress.finish()                         # close the progress window before the result dialog
    summary = tr("Scope: {scope}\nPlaced: {placed}, failed: {failed}, skipped: {skipped}\nReferences changed: {n}",
                 scope=scope_name(len(only or ())), placed=len(result.placed), failed=len(result.failed),
                 skipped=len(result.skipped), n=n)
    summary += duplicates_summary(result.duplicates) + failure_summary(result.failed, cfg)
    if PLUGIN_MODE or args.dump:
        report = Path(args.dump).with_name(FAILURES_FILE) if args.dump else PLUGIN_ROOT / FAILURES_FILE
        write_failure_report(report, model, result.placements, len(only or ()))
        if result.failed:
            summary += "\n\n" + tr("Menu → Unplaced references… goes through them one by one and selects "
                                    "what blocks them on the board.")
    from .kicad_io import write_warning
    _notify("Auto Silkscreen", summary + write_warning() + "\n\n"
            + tr("Log: {path}", path=PLUGIN_ROOT / "last_run.log"))
    return 1 if result.violations else 0


FAILURES_FILE = "last_failures.json"


def write_failure_report(path: Path, model, placements, selected: int) -> None:
    """Unplaced refs and who blocks them, for the "Unplaced references" dialog."""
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
    data = {"board": model.name, "selected": selected,
            "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "items": items}
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("failure report: %s (%d)", path, len(items))
    except OSError as e:
        log.warning("could not write %s: %s", path, e)


def failures_main(argv: Optional[List[str]] = None) -> int:
    """Unplaced references: list last run's unplaced refs; picking one selects it and its
    blockers in KiCad."""
    ap = argparse.ArgumentParser(prog="auto_silkscreen failures")
    ap.add_argument("--report", help="failure report (default: last run's)")
    ap.add_argument("--socket")
    ap.add_argument("--token")
    ap.add_argument("--log", metavar="FILE")
    ap.add_argument("-v", "--verbose", action="store_true")
    args, _ = ap.parse_known_args(list(sys.argv[1:] if argv is None else argv))
    if not args.log and PLUGIN_MODE:
        args.log = str(PLUGIN_ROOT / "last_failures.log")
    _setup(args)
    path = Path(args.report) if args.report else PLUGIN_ROOT / FAILURES_FILE
    try:
        if not path.exists():
            _notify("Auto Silkscreen", tr("Nothing has been placed yet. Run “Auto-place references” first."))
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        if not data.get("items"):
            _notify("Auto Silkscreen", tr("The last run found a position for every reference."))
            return 0
        from .gui import run_failures_dialog
        from .kicad_io import FootprintSelector, connect
        kicad = connect(args.socket, args.token)
        selector = FootprintSelector(kicad.get_board(), kicad)
        return run_failures_dialog(data, selector)
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Auto Silkscreen", tr("Could not open the list of unplaced references: {error}", error=e), error=True)
        return 3


def _names(refs: List[str]) -> str:
    return ", ".join(refs[:15]) + (" …" if len(refs) > 15 else "")


def duplicates_summary(duplicates: Dict[str, int]) -> str:
    """Parts that were skipped because they share a designator."""
    if not duplicates:
        return ""
    return "\n" + tr("⚠ Skipped, more than one part has this reference ({n}): {refs}\n  Give every part its own "
                     "reference, then run this again.",
                     n=len(duplicates), refs=_names([f"{ref} ×{n}" for ref, n in duplicates.items()]))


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

    out = []
    if misleading:
        out.append("\n" + tr("⚠ Adjust by hand ({n}): {refs}\n  No position found, and the current one is closer "
                             "to another part and gets misread. Not moved.",
                             n=len(misleading), refs=_names(misleading)))
    if kept:
        out.append("\n" + tr("Position kept ({n}): {refs}", n=len(kept), refs=_names(kept)))
    if hidden:
        out.append("\n" + tr("Hidden ({n}): {refs}", n=len(hidden), refs=_names(hidden)))
    return "".join(out)


# ---------------------------------------------------------------------------
# Settings dialog entry point
# ---------------------------------------------------------------------------

def settings_main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="auto_silkscreen settings")
    ap.add_argument("--project-dir", help="edit this project's settings (default: ask KiCad)")
    ap.add_argument("--socket")
    ap.add_argument("--token")
    ap.add_argument("--log", metavar="FILE")
    ap.add_argument("-v", "--verbose", action="store_true")
    args, _ = ap.parse_known_args(argv)
    if not args.log and PLUGIN_MODE:
        args.log = str(PLUGIN_ROOT / "last_settings.log")
    _setup(args)
    log.info("auto_silkscreen %s settings  plugin dir: %s", __version__, PLUGIN_ROOT)
    try:
        project_dir, name = (Path(args.project_dir), Path(args.project_dir).name) if args.project_dir \
            else _ask_kicad_for_project(args)
        log.info("project: %s", project_dir or "none (only plugin defaults can be edited)")
        try:
            from .gui import run_settings_dialog
        except ImportError as e:
            log.error("wxPython not available: %s", e)
            _notify("Auto Silkscreen", tr("wxPython was not found, so the window can't open."), error=True)
            return 4
        return run_settings_dialog(SettingsStore(PLUGIN_ROOT, project_dir), name)
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Auto Silkscreen", tr("The settings window failed: {error}", error=e), error=True)
        return 3


def _ask_kicad_for_project(args):
    try:
        from .kicad_io import QUICK_TIMEOUT_MS, connect
        board = connect(args.socket, args.token, QUICK_TIMEOUT_MS).get_board()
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
    ap = argparse.ArgumentParser(prog="auto_silkscreen restore")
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
    _setup(args)
    log.info("auto_silkscreen %s restore  args=%s", __version__, argv)
    try:
        return _restore(args)
    except progress.Cancelled:
        log.info("cancelled by the user")
        _notify("Auto Silkscreen", tr("Cancelled. The board was not changed."))
        return 0
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Auto Silkscreen", tr("Could not show the hidden references: {error}", error=e), error=True)
        return 3


def _restore(args) -> int:
    from .kicad_io import write_warning
    from .kicad_io import (KiCadReader, apply_placements, connect, find_references_to_restore,
                           restore_reference, restore_references)
    t0 = time.perf_counter()
    kicad = connect(args.socket, args.token)
    board = kicad.get_board()
    cfg = SettingsStore(PLUGIN_ROOT, _project_dir(board)).effective()
    from . import kicad_io as _kio; _kio.PROTECT_FOOTPRINTS = cfg.protect_footprints

    scope, problem = _scope(args, board)
    if problem:
        _notify("Auto Silkscreen", problem)
        return 2
    items, fps = find_references_to_restore(board, scope)
    log.info("scope: %s; found %d references to restore: %s",
             f"selection ({len(scope)})" if scope else "whole board", len(items),
             ", ".join(f"{it.ref}[{it.layer or 'hidden'}]" for it in items[:40]))
    if not items:
        _notify("Auto Silkscreen", tr("No hidden references: every reference in scope is visible and on the silkscreen.\n"
                                      "To undo automatic placement, use Ctrl+Z."))
        return 0

    if args.no_dialog:
        chosen = [it for it in items if args.include_masked or not it.all_pads_masked]
        replace = not args.no_place
    else:
        try:
            from .gui import run_restore_dialog
        except ImportError as e:
            log.error("wxPython not available: %s", e)
            _notify("Auto Silkscreen", tr("wxPython was not found, so the window can't open."), error=True)
            return 4
        res = run_restore_dialog(items, scope_text=scope_name(len(scope or ())))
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
        with progress_ui("Auto Silkscreen", tr("Placing these references…")):
            result = run(model, pcfg, uids)
        log.info(result.report())
        n = apply_placements(board, reader.footprints, {p.ref: p for p in model.parts},
                             result.placements, pcfg, message="Show and place hidden references",
                             also_changed=uids)
        placed_info = "\n" + tr("Placed automatically: {n}", n=len(result.placed))
        if result.failed:
            placed_info += "\n" + tr("No position found (now visible, not moved): {refs}",
                                     refs=_names([p.ref for p in result.failed]))
        placed_info += duplicates_summary(result.duplicates)
    else:
        n = restore_references(board, fps, chosen)
    log.info("restored %d references in %.1fs (one undo step)", n, time.perf_counter() - t0)
    _notify("Auto Silkscreen", tr("Made visible on the silkscreen: {n}", n=len(chosen))
            + placed_info + write_warning() + "\n" + tr("Ctrl+Z undoes all of it in one step."))
    return 0


# ---------------------------------------------------------------------------
# Toolbar menu (one button for everything)
# ---------------------------------------------------------------------------

def menu_main_entry(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="auto_silkscreen menu")
    ap.add_argument("--socket")
    ap.add_argument("--token")
    ap.add_argument("--log", metavar="FILE")
    ap.add_argument("-v", "--verbose", action="store_true")
    args, _ = ap.parse_known_args(list(sys.argv[1:] if argv is None else argv))
    if not args.log and PLUGIN_MODE:
        args.log = str(PLUGIN_ROOT / "last_menu.log")
    _setup(args)
    log.info("auto_silkscreen %s menu", __version__)
    try:
        from .kicad_io import QUICK_TIMEOUT_MS, connect
        from .menu import menu_main
    except ImportError as e:
        log.exception("menu unavailable: %s", e)
        _notify("Auto Silkscreen", tr("Could not open the menu: {error}", error=e), error=True)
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
        return menu_main(runners, PLUGIN_ROOT, lambda: connect(args.socket, args.token, QUICK_TIMEOUT_MS))
    except Exception as e:
        log.exception("FAILED: %s", e)
        _notify("Auto Silkscreen", tr("The menu failed: {error}", error=e), error=True)
        return 3
