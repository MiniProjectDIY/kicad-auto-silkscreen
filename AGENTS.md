# Auto Silkscreen: notes for coding agents

A KiCad 10 plugin (IPC API, Python) that places the reference designators of a board on the silkscreen.
[README.md](README.md) describes what it does for users: placement rules, settings, the project layout, how to
build and release. This file has what you need on top of that to change the code safely. If it disagrees with the code,
the code is right; correct this file in the same change.

## Ground rules

- **Don't write to a board that is open in KiCad unless the owner asks.** `python -m auto_silkscreen` without
  `--dry-run` changes whatever board is open. Work from snapshots (`--from-snapshot`) or with `--dry-run`.
- **Commit, push, release and open merge requests only when asked.** A version in KiCad's official repository can never
  be changed again; every fix needs a new version.
- The repository is public. Keep board data, local paths and private e-mail addresses out of it. Use the author identity
  that is already in `git log`, which may not be the one git is configured with on the machine.
- `src/`, `tools/*.py` and `README.md` are in English, checked by `tests/test_i18n.py`. Logs are always in English too.
- Change `README.md` and `README.zh-CN.md` together. No test compares them.
- The code has to parse with Python 3.9 (`min_version` in `src/plugin.json`). The only runtime dependencies are
  `kicad-python` (module `kipy`) and the wxPython that comes with KiCad.

## Setup and tests

Use KiCad's own Python, which has wxPython. On Windows (PowerShell):

```powershell
& "C:\Program Files\KiCad\10.0\bin\python.exe" -m venv --system-site-packages .venv
.venv\Scripts\python.exe -m pip install pytest jsonschema kicad-python
.venv\Scripts\python.exe -m pytest -q tests
```

- **No CI runs the tests**; the only workflow records download counts on the `stats` branch. Run them before every
  commit. All of them take about 40 s, or 20 s as four processes: `test_placer.py`, `test_rows.py`, `test_gui.py`, the rest.
- Missing modules skip tests silently: without kipy, `test_kicad_io.py` doesn't run at all, without wx `test_gui.py`.
  With everything installed, only 2 GUI tests are skipped.
- **Changes to `kicad_io.py` need both ends of the supported range**: the newest kicad-python and 0.8.0 (a second venv
  with `kicad-python==0.8.0`). An existing installation keeps the version it was created with, a new one gets the newest.
- With `KICAD_API_SOCKET` set, the code runs in plugin mode: windows open and logs go to `src/`. Unset it in a test
  shell, or set `AUTO_SILKSCREEN_NO_DIALOG=1` to suppress the windows.

## How a run works

```
cli.main → kicad_io.connect → KiCadReader.read → BoardModel → engine.run → [Placement]
         → kicad_io.apply_placements → _commit → KiCad (one undo step)
```

- Only `kicad_io.py` knows kipy, and it imports kipy inside functions: `cli.py` imports it even for offline runs.
  `gui.py` imports wx at the top, so import `gui` only where a window opens.
- Everything is in mm and in the board's frame: +Y points down, angles are counter-clockwise on screen. "top" is the
  smaller Y, for parts on the bottom side of the board as well.
- `engine.run()` is a chain of passes: `place_rows` → each part by itself → `local_repair` → `regroup_rows` →
  `group_far` (rows that found no strip get `place_away` before and after it) → `far_search` → `push_away` →
  `relaxed_pass` → `regroup_rows` (last resort) → `align_labels` → `refine_relative_positions` → `second_look` →
  `compact` (`compact.py`: crowded areas, a seeded random search) → conflicts with references that stay → `validate()`.
- Exit codes: 0 done, 1 `validate()` found problems, 2 nothing selected with `--selection`, 3 error, 4 no wxPython.

### Rules inside the engine

- Parts are told apart by their designator (`Part.ref`), so `select_parts()` leaves out parts that share one, and the
  result window lists them. Look parts up with `board.parts_by_ref()`, which doesn't have them either. In `kicad_io.py`,
  use the `uid`.
- A pass gets the list of placements and returns one per part in the same order. A trial that fails has to put back
  everything it took up.
- `ctx.commit()` / `ctx.uncommit()` keep the obstacle index in step with the placements: every placed label is in it
  exactly once (`test_every_label_is_in_the_index_once_after_each_step`; add new passes to its list).
- Labels placed as a strip or block share `Placement.group`, and `ctx.legibility` needs to know the group as well:
  `join()` when they are placed, `leave()` when one is taken out.
- `Placement.direction` is more than a text for the log. `relaxed` as the first word means that the smaller clearances
  apply in `validate()`; `aligned`, `row top` and the like are checked too. Search for `.direction` before changing one.
- `validate()` is deliberately independent of the passes. Tests assert `result.violations == []`; if it fails, fix the
  pass, not the check.
- The same board always gives the same result. Sort sets before looping over them.
- `ctx.check()` and `index.query()` run very often. Compare the time in the report before and after a change.

## Where to change what

| Change | Files |
|---|---|
| New setting | `config.PlacerConfig` (and `validate()`), `gui.FIELDS`, `locales/zh_CN.json`, the table in both READMEs, `config.example.json` |
| New text in a window | `tr("…")`, or `N_("…")` in tables, and `locales/zh_CN.json`. Unused translations fail the test as well |
| New action | entry script in `src/`, `plugin.json`, icons, `PLUGIN_FILES` in `tools/build_pcm.py`, `menu.ITEMS`, `runners` in `cli.menu_main_entry` |
| New kind of obstacle | `model.ObstacleKind`, `config._default_clearance`, `KiCadReader.read`, `KIND_LABEL` and `BOARD_LEVEL` in `engine.py`, `preview.py` |
| New pass | function in `engine.py`, call and `progress.phase` range in `run()`, a switch in the config |
| New algorithm | "Adding an algorithm" in the README |

`tr()` needs a literal, not an f-string: `tr("Placed: {n}", n=n)`. In a `FieldSpec`, pass label, group and help by
position, otherwise the translation test doesn't see them.

## What KiCad and kipy do

Learned the hard way; most of it isn't documented. Check on a real KiCad before removing a workaround.

- **Timeouts**: kipy gives up after 2 s, but closing a commit on a real board can take longer. `connect()` waits 60 s,
  and only 2 s where KiCad is optional (menu header, settings).
- **No answer is not a refusal.** After a timeout KiCad may still carry out the request, so nothing is written a second
  time and the user is pointed to Ctrl+Z (`_no_answer`, `_half_written`).
- **Writing**: only the reference fields are sent, one request per footprint with the footprint as `container`. Whole
  footprints are the fallback: KiCad rebuilds them and drops repeated polygon points, so they no longer match the library.
  KiCad 10.0.9 crashes when a commit with many whole footprints is dropped.
- **Commits** have to name the document once a second editor is open. kipy 0.8 has no field for it, hence
  `_document_field`.
- **Selection**: kipy 0.9.3 raises an `AssertionError` without a message if a reference or value text is selected, so
  `_selection()` sends the request itself. An empty selection means the whole board, so one that can't be read, or has no
  part in it, must not look like an empty one (`cli._scope`).
- **Parents**: KiCad tells the parent of a text or pad since 10.0.6. For a text of the board itself that is the board, so
  check that the id is a footprint's.
- **New item types** appear in KiCad patch releases, and kipy then can't read the board at all. `tolerate_unknown_items()`
  keeps them byte for byte.
- **Text size**: `get_text_extents` returns the layout box, much larger than the ink. Measure with `get_text_as_shapes`.
- **Windows**: all KiCad processes share one pipe, `api.sock`. A leftover process without a window keeps it, and plugins
  of the next KiCad then talk to the wrong one (`api_owner.py`).
- **macOS**: `wx.GUIEventLoop.Pending()` is always True and `Dispatch()` waits a second for an event, so
  `while Pending(): Dispatch()` never ends. `ProgressWindow._pump()` uses `DispatchTimeout(0)` there.
- `args` in `plugin.json` never reach Python plugins, so every action has its own entry script.
- `kicad_io.py` uses private names of kipy: `board._doc`, `board._kicad`, `kipy.util.proto._any_urls`,
  `board_types._proto_to_object`, `._proto`. Look at these first when a new kicad-python breaks something.

Fakes that replace a kipy method hide errors inside kipy; that is how the selection error went unnoticed. For reading,
prefer `_live_board()` in `tests/test_kicad_io.py` (kipy's own `Board` with a fake connection); for writing,
`_server_board()`, which accepts and refuses updates like KiCad does.

## Looking into a problem report

The installed plugin writes its logs into its own folder, on Windows
`Documents\KiCad\10.0\3rdparty\plugins\com_github_miniprojectdiy_kicad-auto-silkscreen`:

- `last_run.log` (settings files used, selection, every pass, traceback), `last_menu.log`, `last_restore.log`,
  `last_settings.log`, `last_failures.log`; each run overwrites its log
- `last_board.json`: the board as it was read; `last_failures.json`: what blocked the unplaced references

Read the log even if the user says that it worked: a failed run can look fine on the board. To repeat a run offline, with
its settings and selection, run this in `src/`:

```python
from auto_silkscreen import BoardModel, run
from auto_silkscreen.settings_store import SettingsStore

model = BoardModel.from_json(r"<plugin folder>/last_board.json")
cfg = SettingsStore(r"<plugin folder>", r"<project folder>").effective()
only = {p.uid for p in model.parts if p.ref in {"R1", "R2"}}      # None: the whole board
print(run(model, cfg, only).report())
```

- Settings used while reading the board are already part of a snapshot: `pad_include_mask`, `mask_expansion_min`,
  `edge_piece_len`, `normalize_justify` and the text size. Changing them needs a new snapshot from KiCad.
- `--from-snapshot` on the command line uses `src/config.json` and an `auto_silkscreen.json` next to the snapshot, and
  always takes the whole board.
- To turn a problem into a test, cut the area out of the snapshot, give it a neutral `name` and put it in
  `tests/fixtures/`. A whole snapshot is somebody's design.

To try a change in KiCad, copy the changed files from `src/` over the installed ones: ask first, make a backup, and close
the plugin's windows. Every click starts a new process, so changed Python files don't need a restart of KiCad. Reinstalling
or updating in the Plugin and Content Manager overwrites the copy.

## Releasing

Follow "Building and releasing" in the README. In addition:

- `tools/release.py` runs the tests only if its Python has pytest. "tests: NOT RUN" is not a pass.
- Leave `METADATA` in `tools/build_pcm.py` alone between the release and `tools/pcm_submit.py`, which compares the two.
- Clone the metadata fork completely; GitLab refuses pushes from a shallow clone. Start the branch
  `auto-silkscreen-<version>` from the current upstream `main`. The diff should be one new entry in `metadata.json`.
- The merge request is called "Update Auto Silkscreen to <version>", with the sections Changes, Testing and Use of AI
  ([example](https://gitlab.com/kicad/addons/metadata/-/merge_requests/819)). GitLab's page for creating it shows 404 to
  anybody who isn't signed in.
- Merged isn't online yet. KiCad publishes its index separately, half a day to more than two days later: `update_time_utc` in
  <https://repository.kicad.org/repository.json> has to be later than the merge.
- A package installed from a file is never offered an update on the Installed tab, only on the Plugins tab.

## Known gaps

- Only footprints, their texts and pads are read from the selection. With nothing but tracks, vias or zones selected, it
  counts as empty, and the menu says "whole board".
- On Linux, only tried in a virtual display (reading, writing, the menu, the settings; KiCad 10.0.9), not on a real
  desktop. On macOS, the user of one machine reported that it works (KiCad 10.0.9, arm64).
- KiCad refills the zones when the references are written, so a saved board differs in the fills as well.
- Not every setting is documented: the README table lacks `w_relpos`, `push_away`, `local_repair` and others, and
  `config.example.json` lacks those of the later passes. `config.py` has them all.
- `ObstacleKind.KEEPOUT` is never created, and `new_overlaps()` / `overlaps_for()` are only used by a test.
- More in "Known limits and ideas" in the README.
