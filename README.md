# Auto Silkscreen – automatic reference designator placement for KiCad

**English** | [中文](README.zh-CN.md)

Places silkscreen reference designators by rule, using KiCad's official IPC API (`kicad-python` / `kipy`):
preferably above the courtyard, then left, right and below, while avoiding pads, vias, the courtyards of other
parts, existing silkscreen, other references and the board edge. All changes are written as **one undo step**, so
a single Ctrl+Z takes everything back.

> Status: tested on a real board (231 footprints) with KiCad 10.0.9 on Windows and, in a virtual
> display, on Linux (Debian 13). Also runs in KiCad 10.0.9 on macOS (Apple silicon).
> Back up your PCB before the first run, or look at the result first with `--dry-run --preview`.

## Quick start

1. **Install it.** In KiCad's main window, open the **Plugin and Content Manager**, search for "Auto Silkscreen", then
   click **Install** and **Apply Pending Changes**.
2. **Turn on the KiCad API.** Open **Preferences → Preferences… → Plugins**, tick **Enable KiCad API**, then restart
   KiCad.
3. **Open your board in the PCB editor.** The first time, give it a minute with the internet connected: KiCad downloads
   what the plugin needs, and only then shows the button.
4. **Click the R? button** at the right end of the top toolbar, then **Auto-place references**.

![The Auto Silkscreen button, an R? icon, is the last one in the top toolbar of the PCB editor](docs/toolbar-button.png)

To place only some references, select those parts first. Don't like the result? One Ctrl+Z takes everything back.

The plugin is not in the right-click menu, and not under Tools → External Plugins either: KiCad only lists plugins of the
older kind there.

### I can't find the button

**1. Look behind the small arrow.** If there are more buttons than fit, KiCad hides the last ones behind a small arrow at
the right end of the toolbar. Click it, or make the window wider.

![A click on the small arrow at the right end of the toolbar lists the hidden buttons, Auto Silkscreen among them](docs/toolbar-overflow.png)

**2. Check the list of plugins** in **Preferences → Preferences… → PCB Editor → Plugins**.

- Auto Silkscreen is listed: tick **Show Button**. Unticking it for plugins you rarely use makes room in the toolbar.
- It isn't listed: check that the KiCad API is on (step 2 above). If it is, KiCad could not set up the Python environment
  that it creates for each plugin. It doesn't show an error for that. Close KiCad, delete the folder
  `com.github.miniprojectdiy.kicad-auto-silkscreen` in the place below, start KiCad again and wait a minute:
  - Windows: `%LOCALAPPDATA%\KiCad\10.0\python-environments\`
  - macOS: `~/Library/Caches/KiCad/10.0/python-environments/`
  - Linux: `~/.cache/kicad/10.0/python-environments/`

**3. Still nothing?** Close KiCad and start it with its log turned on. On Windows, in a Command Prompt (change the path if
KiCad is installed somewhere else):

```bat
set KICAD_ALLOC_CONSOLE=1
set KICAD_ENABLE_WXTRACE=1
set KICAD_FORCE_CONSOLE_TRACE=1
set WXTRACE=KICAD_API
"C:\Program Files\KiCad\10.0\bin\kicad.exe"
```

On Linux, in a terminal:

```bash
KICAD_ENABLE_WXTRACE=1 WXTRACE=KICAD_API kicad
```

Then [open an issue](https://github.com/MiniProjectDIY/kicad-auto-silkscreen/issues) with the lines that contain
`kicad-auto-silkscreen`, `pip stderr` or `ERROR`. Remove your user name from the paths first.

## Requirements

- KiCad 10, with **Preferences → Preferences… → Plugins → Enable KiCad API** turned on
- Python 3.9+, `kicad-python >= 0.8`

Up to version 0.18.1 the plugin was called Silk Placer. KiCad sees the new name as a different plugin: if you had
settings for all projects, first copy `config.json` from the old plugin folder to the new one, then remove Silk Placer
in the Plugin and Content Manager.

## Two ways to use it

### A. As a KiCad plugin (toolbar button)

**Recommended: install from the Plugin and Content Manager**, see [Quick start](#quick-start).

**Or install a downloaded package**, for example a release that isn't in the Plugin and Content Manager yet:

1. KiCad main window → Plugin and Content Manager → "Install from File…", then choose
   `auto-silkscreen-pcm-<version>.zip` from the
   [GitHub release](https://github.com/MiniProjectDIY/kicad-auto-silkscreen/releases), or build it yourself
   (`python tools/build_pcm.py` writes it to `release/`). Don't use the source code zip.
2. Restart the PCB editor. KiCad creates a virtual environment in the background and installs
   `requirements.txt`; the first time this can take a while.

**Or install by hand**: copy the contents of `src/` into a subfolder of the plugin folder:
- Windows: `Documents\KiCad\<version>\plugins\auto-silkscreen\`
- macOS: `~/Documents/KiCad/<version>/plugins/auto-silkscreen/`
- Linux: `~/.local/share/kicad/<version>/plugins/auto-silkscreen/`

The top toolbar then has a single **Auto Silkscreen** button, at the right end
([can't find it?](#i-cant-find-the-button)). It opens a menu at the mouse pointer:

- **Auto-place references**
- **Show hidden references…**: brings back references that were hidden or moved to another layer (see below)
- **Unplaced references…**: goes through the references that found no position in the last run, and selects what
  blocks them on the board
- **Settings…** (see "Settings")
- **Show the last log**

**What gets processed**: if parts are selected (the footprint, its reference text or a pad), only those; otherwise
the whole board. The first line of the menu shows it, for example "Selected: 3 → only these are processed".
If only texts of the board itself are selected, nothing is changed.

> `plugin.json` has no dropdown menus: each action of an IPC plugin can only be one toolbar button, so the plugin
> opens the menu itself. Placing, showing hidden references and the settings are also registered as actions of
> their own, without a button by default. To get separate buttons, turn them on in
> Preferences → Preferences… → PCB Editor → Plugins.

A small window shows the result (or the error) when a run ends. The plugin folder then contains:
- `last_run.log`: how long each step took, what was selected, which settings were used and the placement report;
  after an error, also the full traceback. Logs are always in English.
- `last_board.json`: a snapshot of the board as it was read, to reproduce problems offline with `--from-snapshot`

> KiCad 9/10 don't pass the `args` from `plugin.json` to Python plugins, so each action has its own entry script.

### Language

The plugin is in English by default. For Simplified Chinese, open **Settings…** and choose it at the top right, under **Language**. The choice
applies to all projects, from the next time a window opens.

### B. Command line (recommended for debugging)

With the PCB open in KiCad and the KiCad API turned on:

```bash
pip install kicad-python
cd kicad-auto-silkscreen/src

python -m auto_silkscreen --dry-run --preview out.svg   # only calculate and write an SVG preview; board unchanged
python -m auto_silkscreen                               # the selection if there is one, otherwise the whole board
python -m auto_silkscreen --all                         # ignore the selection, process the whole board
python -m auto_silkscreen --selection                   # requires a selection, otherwise an error
python -m auto_silkscreen --dump board.json             # save a board snapshot to work on the algorithm offline
```

Offline, without KiCad:

```bash
cd kicad-auto-silkscreen
python tests/synth_board.py demo.json               # generate a synthetic test board
python -m pytest -q tests                           # the dialog tests need wxPython (on Linux: xvfb-run)

cd src
python -m auto_silkscreen --from-snapshot ../demo.json --preview out.svg
```

Common options: `--config FILE`, `--ignore-vias`, `--side top|bottom|both`,
`--orientation follow|auto|horizontal|keep`, `--order area_desc|area_asc|position|ref|constrained`,
`--strategy NAME`, `-v`.

## Placement rules

Rows and columns of similar parts come first (`place_rows`, on by default). Their references are placed as one strip,
in the order of the parts. In this order of preference:

- beside the parts, all on the same side and in line. A long row may be split into several strips, preferably where
  the size or the spacing of the parts changes. In a narrow gap a reference may be up to 0.05 mm out of line
- one after the other beyond an end of the row
- together in a free area nearby, up to `group_max_gap` away, once all other parts are placed

If the references of similar parts side by side end up in three or more places, some of them far away, or if a part of
a row has no position at the end, the row is done again: all these references go beyond the ends of the row, in the
order of the parts. References in the way make room, for example by changing to the other side of their part (at most
`push_max`). This is only kept if every reference involved gets a position.

A row that does better part by part, and every other part, goes through the steps below (by default from the largest
courtyard to the smallest, so large parts get their position first):

1. Candidate positions are generated around the courtyard, in 0.05 mm steps up to 0.5 mm from it and in `gap_step`
   steps beyond that: direction (above → left → right → below; for upright parts turned by 90° to left → above →
   below → right) × text angle (along the long side of the part; parts that are about square, such as SOT-23-6,
   prefer horizontal text; with `follow_fallback` the other direction is the last resort)
   × distance (from 0.05 mm in steps of 0.2 mm up to 1.5 mm; in tight places also closer, down to reaching into
   the part's own courtyard as far as the `courtyard` clearance allows) × sliding along the edge (0, ±0.2, ±0.4 … up to half
   the edge length)
2. Each candidate gets a cost: `direction rank × 1.0 + extra distance × 1.5/mm + sliding × 0.8/mm`, plus 4.0 for
   vertical text on a square part. Left and right of an upright part are nearly equal, as are above and below a
   square one. A position right against another part or reference costs up to 2.0 more (`w_near`), because it is
   easily misread
3. The cheapest position that passes the collision check and the **legibility check** is taken, and becomes an
   obstacle for the parts that follow. The legibility check (`legibility`, on by default):
   - Nearest: the gap between a reference and the courtyard of its own part may not be more than 0.05 mm
     (`assoc_tolerance`) larger than the gap to any other part with a reference (whose courtyard is reduced by the
     allowed overlap)
   - Order: for parts above each other whose references are in the same column, the references must be in the same
     vertical order as the parts; likewise for parts side by side

   Better no position than one that gets misread.
4. After the first round, parts without a position get a search further away (`far_search`, on by default, up to
   5 mm, with the four corners and without the sliding limit). This happens once all other parts are placed, so it
   doesn't take nearby positions away from them.
5. What is still unplaced is tried once more with smaller clearances (`relax_on_fail`, on by default: 0.35 mm of
   courtyard overlap, 0.08 mm to silkscreen and references; pads, vias, the board edge and the legibility rules
   are not relaxed).
6. If there is still no position, `on_fail` decides: `keep` leaves the reference where it is (default), `hide`
   hides it. With `keep`, if the old position itself is misleading (closer to another part, for example a crossed
   position from an earlier run), `on_fail_misleading` applies: by default the reference stays, but doesn't count
   as an obstacle, so it doesn't push out neighbours that are placed correctly, and the result window lists it
   under "Adjust by hand". It can also be hidden instead.

Once everything is placed, references in a poor position get a second look: positions that have become free, and
gaps so narrow that the steps of the search miss them.

Where references are still more than 2.5 mm from their part, or have no position, the references around them are
taken up as well and arranged anew in many different orders (`compact_crowded`, on by default). Here references may
be stacked like lines of text, in the order of the parts, even if one of them is then closer to the neighbour than to
its own part. The new arrangement is only used if it is clearly better.

Obstacles and their clearances (`clearance`, mm):

| Kind | Source | Default |
|---|---|---|
| pad | Pads with a solder mask opening (on the side of the opening; area = pad + mask expansion). Pads covered by solder mask count as tracks and are not avoided; NPTH holes are avoided on both sides. Some board houses need more to print the text completely | 0.05 |
| via | Vias (both sides) | 0.10 |
| courtyard | Courtyards of parts, including the part's own; 0.25 mm of overlap is allowed by default. Footprints whose pads are all covered by solder mask (net ties, say) are not avoided | -0.25 |
| silk | Silkscreen lines of footprints, visible fields such as Value, silkscreen graphics and text on the board (text is measured by its actual strokes) | 0.15 |
| ref | References that are already placed or don't move | 0.15 |
| mask | Solder mask openings drawn on the board | 0.15 |
| edge | Edge.Cuts (split into 1 mm pieces, so irregular outlines and slots inside the board are avoided too) | 0.30 |

The `courtyard` clearance can be negative (such as `-0.2`), which lets references reach into the margin of
neighbouring courtyards. To ignore courtyards completely, add `"courtyard"` to `ignore_kinds`.

References that are not processed: hidden ones, ones that are not on a silkscreen layer (moved to Fab, say), those
on a side that is turned off, and those of locked footprints with `skip_locked=true`. They stay as they are and
count as obstacles. So do references that more than one part has: the result window lists them, so that they can be
corrected.

References that could not be placed and keep their position are obstacles as well: placed references that overlap
them are taken up and placed again (up to 6 rounds). If a conflict remains after that, the reference goes back to
its original position, so no new overlaps are left behind. The final check includes these references too.

The mask expansion comes from, in this order: the pad, the footprint, the board (Board Setup → Solder Mask/Paste).
The board setting is read from the text of the board file, because the IPC API doesn't offer it yet; if that
fails, 0 is used. If the design has no mask expansion because the board house adds its own, enter their value as
"Assume at least this mask expansion" in the settings.

To give all references the same text size with every run, turn on "Apply this size when placing" on the Text page
of the settings. (There is no separate bulk resize any more; use KiCad's "Edit Text and Graphics Properties".)

Text is measured by its actual strokes, like KiCad's silkscreen DRC does. KiCad's GetTextExtents returns the
layout box (with descenders and line spacing, about 1.46 mm high for 0.8 mm text) and is only used if the strokes
are not available.

## Showing hidden references

Brings back references that were hidden or moved to another layer (Fab, a user layer, the silkscreen of the other
side …), all at once. It does not undo automatic placement: use Ctrl+Z in the PCB editor for that.

- As above, only the selected parts if there is a selection, otherwise the whole board. The window lists every
  reference found and why; each one can be unchecked.
- Parts whose pads are all covered by solder mask (net ties, say) are left out by default, as their references are
  usually hidden on purpose.
- Each reference is made visible and moved back to the silkscreen of its side (F.Silkscreen or B.Silkscreen).
- "Then place these references automatically" is on by default. Both together are one undo step.
- The reference field of a KiCad footprint is mandatory and can't really be deleted. A "deleted" one is usually
  hidden or on another layer, and can be recovered here.

Command line, in `src/`: `python restore.py --no-dialog [--include-masked] [--no-place] [--all|--selection]`

## Settings

**Settings…** in the menu opens the settings window:

- **Save to**: "This project" only affects this board; "All projects" changes the plugin defaults. Project
  settings override the plugin defaults. The files only store what differs, so a later change of the plugin
  defaults also reaches projects that never set that value.
- **Language**, at the top right: applies to all projects, whatever "Save to" says
- **General**: avoiding vias, board sides, direction priority (check and move up/down), text direction,
  what to do if nothing fits, hidden references, leaving references alone that are already fine
- **Spacing**: distances from the courtyard, sliding range, minimum distance to each kind of obstacle
- **Text**: height, width and line width of the references, and "Apply this size when placing"
- **Advanced**: processing order, vertical text angle, oversized courtyards, cost weights, what happens when
  nothing fits, locked footprints
- **Restore defaults**: goes back to the values below (project → plugin defaults, plugin defaults → built-in
  defaults); the language stays as it is

The window uses the wxPython that comes with KiCad (KiCad creates plugin environments with
`--system-site-packages`, so nothing else needs to be installed).

### Settings files (normally no need to edit them)

The window saves to the two JSON files below. Later layers override earlier ones:

1. Built-in defaults
2. `config.json` in the plugin folder: all projects (kept when the PCM updates the plugin)
3. `auto_silkscreen.json` in the project folder, next to the `.kicad_pro`: only this board. A `silk_placer.json`
   from before version 0.19.0, when the plugin was called Silk Placer, still works until the settings are saved again
4. Command line options such as `--ignore-vias` or `--orientation`

`--config FILE` replaces layers 2 and 3. Misspelled keys are reported as an error. Keys the window doesn't show
(such as `ignore_kinds` or `strategy`) are kept when you save from the window.

| Key | Meaning |
|---|---|
| `language` | Interface language: `en` (default) or `zh_CN`. Only in the plugin's `config.json`; ignored in project files |
| `strategy` | Placement algorithm; only `rule` so far |
| `order` | Processing order: `area_desc` / `area_asc` / `position` / `ref` / `constrained` (least free space first) |
| `directions` | Direction priority, from `top bottom left right top_left top_right bottom_left bottom_right` |
| `gap`, `gap_step`, `max_gap` | Distances from the courtyard |
| `legibility`, `assoc_tolerance` | Prevent mix-ups between parts (on by default), and the tolerance for "nearest" (default 0.05 mm) |
| `relax_on_fail`, `relax_courtyard`, `relax_silk` | Try again with smaller clearances if nothing fits (on by default), and the courtyard / silkscreen clearance used for that |
| `on_fail_misleading` | Nothing fits and the old position is misleading: `keep` (default: stays, doesn't push others out, listed for manual work) / `hide` |
| `fine_step`, `fine_range` | Fine steps close to the courtyard (default 0.05 mm steps within 0.5 mm) |
| `align_labels`, `align_extra_cost` | Same side for the references of parts in a row (on by default): a reference that differs moves to the side the row uses, and references in the way make room, for at most `align_extra_cost` more (default 2.5) |
| `group_far`, `group_companions`, `group_max_gap` | References of adjacent parts that don't fit go to one free area nearby, arranged like the parts; small parts in between that would fit come along (on by default). The area is at most 6 mm from the parts; this limit also applies to the strips of `place_rows` |
| `place_rows` | Place the references of parts in a row as one strip (on by default, see above). Has no effect with `keep_existing_if_valid` |
| `far_search`, `far_max_gap` | Search further away for unplaced references (on by default), and how far (default 5 mm) |
| `compact_crowded` | Rearrange the references of a crowded area if some of them are more than 2.5 mm from their part or have no position (on by default, see above) |
| `slide_step`, `slide_extra`, `max_slide` | Step for sliding along the edge; up to half the edge length by default, `slide_extra` allows more, `max_slide` is the hard limit (default 5 mm, keeps large parts fast) |
| `orientation` | `follow` (default: along the long side of the part, horizontal for parts that are about square) / `auto` (horizontal first) / `horizontal` / `keep` (current angle) |
| `follow_fallback` | With `follow`: allow the other text direction once nothing fits in the part's own direction (default false) |
| `square_ratio` | With `follow`: parts whose courtyard aspect ratio is below this (round test points, SOT-23-6, many ICs) count as square: horizontal text preferred, vertical allowed (default 1.35) |
| `rotate_directions` | With `follow`: turn the direction priority by 90° for upright parts (above→left, left→above, right→below, below→right), so the reference sits along the long side (default true) |
| `vertical_angle` | Angle of vertical text, default 90 (reads bottom to top) |
| `w_direction`, `w_gap`, `w_slide`, `w_vertical` | Cost weights; `w_vertical` (default 0.6) only with `auto` |
| `w_square_vertical` | With `follow`: cost of vertical text on a square part (default 4) |
| `w_near` | Cost of a position right against another part or reference (default 2, 0 = ignored) |
| `pad_include_mask`, `mask_expansion_min` | Measure pads by their mask opening (on by default); assume at least this mask expansion in mm (default 0) |
| `avoid_vias` | Default true. With false, references may cover vias (plugged, filled or tented) and vias are no longer obstacles |
| `clearance`, `ignore_kinds` | See the table above; `ignore_kinds` accepts any obstacle kind, such as `["courtyard"]` |
| `edge_piece_len` | Length of the pieces the board edge and silkscreen lines are split into |
| `max_courtyard_ratio` | Parts whose courtyard covers more than this share of the board (enclosures, shields) are not obstacles (default 0.3) |
| `sides` | Which board sides to process |
| `skip_hidden`, `skip_locked` | Skip hidden references / locked footprints |
| `protect_footprints` | If KiCad only accepts whole footprints, skip those it would change beyond the reference (default true) |
| `normalize_justify` | Centre-justify moved references (keeping this true is recommended) |
| `on_fail` | `keep` / `hide` |
| `ref_text_height`, `ref_text_width`, `ref_text_thickness` | Reference text size (mm) |
| `resize_on_place` | Apply that size when placing (default false) |
| `strategy_options` | Options for the algorithm, such as `{"keep_existing_if_valid": true}`: leave references alone that are already fine and only fix the others |

## Building and releasing

Both scripts only need Python's standard library. If `python` doesn't start on Windows, use `py`.

To only build the package for "Install from File…", `release/auto-silkscreen-pcm-<version>.zip`:

```bash
python tools/build_pcm.py
```

To publish a GitHub release (needs git and `gh`; run `gh auth login` once):

1. Raise `__version__` in `src/auto_silkscreen/__init__.py`, commit and push
2. `python tools/release.py`: checks and builds without changing anything on GitHub, and lists what is missing
3. `python tools/release.py --publish`: creates release `v<version>` with the package attached

The release notes list the commit subjects since the last release, or your own text with `--notes "…"`. Nothing is
published if there are uncommitted changes, commits that aren't pushed, or if the version is already released. The
tests run first if this Python has pytest; otherwise the script says they were not run. With `jsonschema`
installed, the manifests are checked against KiCad's schemas.

The `release/` folder is not in git. The published packages are attached to the GitHub releases.

### KiCad's official repository

The Plugin and Content Manager lists what is in https://gitlab.com/kicad/addons/metadata. The
[rules](https://dev-docs.kicad.org/en/addons/) are checked by `tests/test_package.py` as far as possible. In addition,
the GitHub repository has to be public with issues turned on. For each version:

1. Publish the GitHub release (see above)
2. Fork the metadata repository on GitLab, clone the fork and create a branch (not `main`, the checks need that)
3. `python tools/pcm_submit.py --to <folder of the clone>`: downloads the published package and writes
   `packages/com.github.miniprojectdiy.kicad-auto-silkscreen/` with `metadata.json` and the icon
4. Commit and push. When the pipeline on GitLab has passed, the log of its `build` job has the address of a temporary
   repository: add it in the Plugin and Content Manager and install the plugin from there
5. Open the merge request

A package in the official repository can't be changed any more; every fix needs a new version.

## Project layout

```
README.md, README.zh-CN.md
docs/                  pictures of the READMEs
src/                   exactly what KiCad gets as the plugin folder
  plugin.json          plugin manifest
  menu.py, place.py, restore.py, settings.py   entry scripts of the actions (only the menu has a button by default)
  main.py              general entry script
  requirements.txt, config.example.json, icon-*.png
  auto_silkscreen/
    geometry.py        Rect, rotation, splitting of lines and arcs (pure geometry, no dependencies)
    model.py           BoardModel / Part / Obstacle / Placement, JSON snapshots
    spatial.py         SpatialIndex interface and GridIndex (could be replaced by an R-tree)
    config.py          PlacerConfig
    engine.py          run(): select parts → build the index → rows → run the strategy → independent validate()
    rows.py            rows and columns of parts, placed as strips
    compact.py         crowded areas: references taken up together and arranged anew
    strategies/
      base.py          PlacementStrategy, CollisionChecker, PlacementContext, registry
      rule_based.py    RingCandidateGenerator and RuleBasedStrategy
    kicad_io.py        KiCad ↔ BoardModel, the only module that depends on kipy
    api_owner.py       checks that the KiCad answering is the one that started the plugin (Windows)
    preview.py         SVG preview for debugging
    progress.py        progress reports of long runs
    settings_store.py  layered settings (plugin defaults / project), stores only differences
    i18n.py, locales/  interface language and translations
    gui.py             wxPython windows; the settings are generated from the FIELDS table
    cli.py             command line and plugin entry points
    menu.py            popup menu of the toolbar button
tests/
tools/
  build_pcm.py         builds the PCM package and checks metadata.json and plugin.json against KiCad's schemas
  release.py           checks, builds and creates the GitHub release
  pcm_submit.py        prepares the files for KiCad's official repository
  make_icons.py        draws the icons (needs Pillow)
  schemas/             KiCad's pcm.v1 / pcm.v2 / api.v1 schemas
release/               built packages (not in git)
```

### Adding a language

Texts are English in the code (`tr("…")`), and the English text is the key of the translation. Copy
`src/auto_silkscreen/locales/zh_CN.json` to `<code>.json`, change `name` to the language's own name and translate the
values. The language then shows up in the settings. `tests/test_i18n.py` reports missing and unused texts.

### Adding an algorithm

The algorithm is completely separate from KiCad: a strategy only sees the `BoardModel`. A new one can be run
offline as often as needed on real board snapshots from `--dump`, with `--preview` to look at the result, and
`engine.validate()` independently checks for overlaps, which makes it suitable for regression tests.

The only algorithm that comes with the plugin is `rule` (`strategies/rule_based.py`). The following is a skeleton
for one of your own. It inherits from `RuleBasedStrategy` because later steps, such as rows and second looks, also
use its other methods (`place_one`, `squeeze_in`, `total_cost`, `generator`):

```python
# src/auto_silkscreen/strategies/my_strategy.py
from .base import register
from .rule_based import RuleBasedStrategy

@register("my_strategy")
class MyStrategy(RuleBasedStrategy):
    def place(self, ctx, parts):
        gen = self.generator                        # reuse the candidate positions
        ...                                         # ctx.checker.check(rect, side) for collisions
        ...                                         # ctx.commit / ctx.uncommit to take up and place again
        return placements
```

Then add `from . import my_strategy` to `strategies/__init__.py` and set `"strategy": "my_strategy"` in the settings
file. Options of the new algorithm go into `strategy_options`. To show one in the settings window, add a line to
`gui.FIELDS`, such as `FieldSpec("strategy_options.iterations", "Iterations", "float", ADVANCED, "My strategy")`,
and its translation. Processing orders are functions in `engine.ORDERINGS`; obstacle kinds are added to
`model.ObstacleKind`, with a default in `clearance`.

## Known limits and ideas

- Long rows with obstacles in between are split into several strips, which may end up on different sides.
- Mostly greedy: references are only taken up and placed again for the cases described above, so the result
  depends on the processing order. Only crowded areas are optimised as a whole (`compact_crowded`), not the
  board.
- Collisions use axis-aligned rectangles, which is conservative for parts at angles other than 90°. Polygons
  (shapely) could replace them.
- Text **inside** a slot in the board isn't detected (only the edge of the slot is checked).
- Rule areas, dimensions and copper zones on the silkscreen layer are not obstacles yet.
- The text size isn't reduced when no position is found.

## License

[MIT](LICENSE)
