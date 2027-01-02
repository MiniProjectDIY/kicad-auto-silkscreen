"""Build a KiCad Plugin and Content Manager (PCM) package.

    python tools/build_pcm.py            # -> release/auto-silkscreen-pcm-<version>.zip

Archive layout expected by PCM "Install from File...":
    metadata.json          package metadata (PCM schema v2, also valid as v1)
    plugins/               copied to <KiCad>/<ver>/3rdparty/plugins/<identifier>/
        plugin.json        IPC plugin manifest
        everything in src/, plus the READMEs and the license
    resources/icon.png     64x64 icon shown in the PCM

If `jsonschema` is installed (it comes with kicad-python) and the KiCad schemas
are found in tools/schemas/, both manifests are validated before zipping.
tests/test_package.py checks the rest of the rules for KiCad's official addon
repository, tools/pcm_submit.py prepares the files for it.
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"              # exactly what KiCad gets as the plugin folder
RELEASE = ROOT / "release"
sys.path.insert(0, str(SRC))

from auto_silkscreen import __version__  # noqa: E402

OWNER = "MiniProjectDIY"
REPO = f"https://github.com/{OWNER}/kicad-auto-silkscreen"
IDENTIFIER = "com.github.miniprojectdiy.kicad-auto-silkscreen"   # can't change once it is in KiCad's repository

METADATA = {
    "$schema": "https://go.kicad.org/pcm/schemas/v2",
    "name": "Auto Silkscreen",
    "description": "Auto-place silkscreen reference designators around courtyards (IPC API)",
    "description_full": (
        "Places reference designators next to their courtyard: top first, then left, right, "
        "bottom. Avoids pads, vias, courtyards, existing silkscreen, other references and the "
        "board edge. All changes are applied as a single undo step.\n\n"
        "References that were hidden or moved to another layer can be brought back to the silkscreen. "
        "The interface is in English, with Simplified Chinese as an option in the settings.\n\n"
        "To start: turn on Preferences > Preferences... > Plugins > Enable KiCad API and restart KiCad. Then click the "
        "R? button at the right end of the top toolbar in the PCB editor. The first time, it takes about a minute to "
        "appear. If the toolbar is full, the button is behind the small arrow at its end.\n\n"
        "Requires KiCad 10."
    ),
    "identifier": IDENTIFIER,
    "type": "plugin",
    "author": {"name": OWNER, "contact": {"github": f"https://github.com/{OWNER}"}},
    "license": "MIT",
    "resources": {"homepage": REPO, "issues": f"{REPO}/issues"},
    "tags": ["silkscreen", "placement", "pcb"],
    "keep_on_update": ["/config\\.json$"],      # settings for all projects
    "versions": [
        {
            "version": __version__,
            "status": "testing",
            "kicad_version": "10.0",
            "runtime": "ipc",
        }
    ],
}

PLUGIN_FILES = [
    "plugin.json", "menu.py", "place.py", "restore.py", "settings.py", "main.py",
    "requirements.txt", "config.example.json",
] + [f"{icon}{theme}-{size}.png" for icon in ("icon", "icon-menu", "icon-restore", "icon-cfg")
     for theme in ("", "-dark") for size in (24, 48)]

DOCS = ["README.md", "README.zh-CN.md", "LICENSE"]


def validate(metadata: dict) -> None:
    try:
        import jsonschema
    except ImportError:
        print("jsonschema not installed; skipping schema validation")
        return
    schemas = ROOT / "tools" / "schemas"
    checks = [("pcm.v2.schema.json", metadata),
              ("pcm.v1.schema.json", metadata),
              ("api.v1.schema.json", json.loads((SRC / "plugin.json").read_text("utf-8")))]
    for name, doc in checks:
        path = schemas / name
        if not path.exists():
            print(f"{name} not found; skipping")
            continue
        jsonschema.validate(doc, json.loads(path.read_text("utf-8")))
        print(f"{name}: OK")


def build(folder: Path = RELEASE) -> Path:
    validate(METADATA)
    folder.mkdir(exist_ok=True)
    out = folder / f"auto-silkscreen-pcm-{__version__}.zip"

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("metadata.json", json.dumps(METADATA, indent=2, ensure_ascii=False))
        for name in PLUGIN_FILES:
            z.write(SRC / name, f"plugins/{name}")
        for name in DOCS:
            z.write(ROOT / name, f"plugins/{name}")
        for f in sorted((SRC / "auto_silkscreen").rglob("*")):
            if f.suffix in (".py", ".json"):
                z.write(f, "plugins/" + f.relative_to(SRC).as_posix())
        z.write(SRC / "icon-64.png", "resources/icon.png")
    return out


if __name__ == "__main__":
    path = build()
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            print("  ", n)
    print("built", path)
