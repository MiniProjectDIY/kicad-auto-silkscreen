"""Build a KiCad Plugin and Content Manager (PCM) package.

    python tools/build_pcm.py            # -> dist/silk-placer-pcm-<version>.zip

Archive layout expected by PCM "Install from File...":
    metadata.json          package metadata (PCM schema v1)
    plugins/               copied to <KiCad>/<ver>/3rdparty/plugins/<identifier>/
        plugin.json        IPC plugin manifest
        main.py, requirements.txt, icons, silk_placer/ ...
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
sys.path.insert(0, str(ROOT))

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
    "requirements.txt", "config.example.json", "README.md",
    "icon-24.png", "icon-48.png", "icon-menu-24.png", "icon-menu-48.png",
    "icon-cfg-24.png", "icon-cfg-48.png",
    "icon-restore-24.png", "icon-restore-48.png",
]


def validate(metadata: dict) -> None:
    try:
        import jsonschema
    except ImportError:
        print("jsonschema not installed; skipping schema validation")
        return
    schemas = ROOT / "tools" / "schemas"
    checks = [("pcm.v1.schema.json", metadata),
              ("api.v1.schema.json", json.loads((ROOT / "plugin.json").read_text("utf-8")))]
    for name, doc in checks:
        path = schemas / name
        if not path.exists():
            print(f"{name} not found; skipping")
            continue
        jsonschema.validate(doc, json.loads(path.read_text("utf-8")))
        print(f"{name}: OK")


def make_icon(path: Path) -> None:
    from PIL import Image
    Image.open(ROOT / "icon-48.png").resize((64, 64), Image.NEAREST).save(path)


def build() -> Path:
    validate(METADATA)
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    out = dist / f"silk-placer-pcm-{__version__}.zip"
    icon = dist / "icon-64.png"
    make_icon(icon)

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("metadata.json", json.dumps(METADATA, indent=2, ensure_ascii=False))
        for name in PLUGIN_FILES:
            z.write(ROOT / name, f"plugins/{name}")
        for f in sorted((ROOT / "silk_placer").rglob("*.py")):
            z.write(f, "plugins/" + f.relative_to(ROOT).as_posix())
        z.write(icon, "resources/icon.png")
    icon.unlink()
    return out


if __name__ == "__main__":
    path = build()
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            print("  ", n)
    print("built", path)
