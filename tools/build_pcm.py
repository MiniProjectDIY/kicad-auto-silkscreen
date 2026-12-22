"""Build a KiCad Plugin and Content Manager (PCM) package.

    python tools/build_pcm.py            # -> release/silk-placer-pcm-<version>.zip

Archive layout expected by PCM "Install from File...":
    metadata.json          package metadata (PCM schema v1)
    plugins/               copied to <KiCad>/<ver>/3rdparty/plugins/<identifier>/
        plugin.json        IPC plugin manifest
        everything in src/, plus the READMEs
    resources/icon.png     64x64 icon shown in the PCM

If `jsonschema` is installed (it comes with kicad-python) and the KiCad schemas
are found in tools/schemas/, both manifests are validated before zipping.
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

from silk_placer import __version__  # noqa: E402

IDENTIFIER = "io.github.bi.silk-placer"

METADATA = {
    "$schema": "https://go.kicad.org/pcm/schemas/v1",
    "name": "Silk Placer",
    "description": "Auto-place silkscreen reference designators around courtyards (IPC API)",
    "description_full": (
        "Places reference designators next to their courtyard: top first, then left, right, "
        "bottom. Avoids pads, vias, courtyards, existing silkscreen, other references and the "
        "board edge. All changes are applied as a single undo step.\n\n"
        "Requires KiCad 9.0.1+ with Preferences > Plugins > Enable KiCad API server."
    ),
    "identifier": IDENTIFIER,
    "type": "plugin",
    "author": {"name": "BI", "contact": {}},
    "license": "MIT",
    "resources": {},
    "tags": ["silkscreen", "placement", "pcb"],
    "keep_on_update": ["config\\.json$"],
    "versions": [
        {
            "version": __version__,
            "status": "development",
            "kicad_version": "9.0",
            "runtime": "ipc",
        }
    ],
}

PLUGIN_FILES = [
    "plugin.json", "menu.py", "place.py", "restore.py", "settings.py", "main.py",
    "requirements.txt", "config.example.json",
    "icon-24.png", "icon-48.png", "icon-menu-24.png", "icon-menu-48.png",
    "icon-cfg-24.png", "icon-cfg-48.png",
    "icon-restore-24.png", "icon-restore-48.png",
]

DOCS = ["README.md", "README.zh-CN.md"]


def validate(metadata: dict) -> None:
    try:
        import jsonschema
    except ImportError:
        print("jsonschema not installed; skipping schema validation")
        return
    schemas = ROOT / "tools" / "schemas"
    checks = [("pcm.v1.schema.json", metadata),
              ("api.v1.schema.json", json.loads((SRC / "plugin.json").read_text("utf-8")))]
    for name, doc in checks:
        path = schemas / name
        if not path.exists():
            print(f"{name} not found; skipping")
            continue
        jsonschema.validate(doc, json.loads(path.read_text("utf-8")))
        print(f"{name}: OK")


def build() -> Path:
    validate(METADATA)
    RELEASE.mkdir(exist_ok=True)
    out = RELEASE / f"silk-placer-pcm-{__version__}.zip"

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("metadata.json", json.dumps(METADATA, indent=2, ensure_ascii=False))
        for name in PLUGIN_FILES:
            z.write(SRC / name, f"plugins/{name}")
        for name in DOCS:
            z.write(ROOT / name, f"plugins/{name}")
        for f in sorted((SRC / "silk_placer").rglob("*")):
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
