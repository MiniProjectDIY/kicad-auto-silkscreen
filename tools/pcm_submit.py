"""Prepare the files for KiCad's official addon repository.

    python tools/pcm_submit.py                          # -> release/pcm/packages/<identifier>/
    python tools/pcm_submit.py --to ../metadata         # into a checkout of the metadata repository
    python tools/pcm_submit.py --package some.zip       # dry run with a local package

Run it after `python tools/release.py --publish`. It downloads the published
package the way everybody else does, without signing in, and writes metadata.json
with its checksum and sizes, plus the icon. Versions that are already in the
metadata.json of the checkout are kept; KiCad doesn't allow changing them.

Nothing is uploaded: the result goes into a merge request to
https://gitlab.com/kicad/addons/metadata (rules: https://dev-docs.kicad.org/en/addons/).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_pcm import IDENTIFIER, METADATA, RELEASE, REPO, __version__, validate  # noqa: E402

URL = f"{REPO}/releases/download/v{__version__}/auto-silkscreen-pcm-{__version__}.zip"


def download(url: str) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        hint = ("\nIs the version released, and is the GitHub repository public? KiCad only accepts packages that "
                "anybody can download." if e.code == 404 else "")
        sys.exit(f"{url}: HTTP {e.code}{hint}")
    except urllib.error.URLError as e:
        sys.exit(f"{url}: {e.reason}")


def submission(package: bytes, url: str, published: Optional[dict] = None) -> dict:
    """metadata.json for the official repository: ours, with the download details
    of `package`, and the other versions from `published`."""
    with zipfile.ZipFile(io.BytesIO(package)) as z:
        inside = json.loads(z.read("metadata.json"))
        install_size = sum(i.file_size for i in z.infolist())
    if inside != METADATA:
        raise ValueError("metadata.json in the package differs from tools/build_pcm.py; release a new version")
    out = copy.deepcopy(METADATA)
    version = out["versions"][0]
    version.update(download_sha256=hashlib.sha256(package).hexdigest(), download_size=len(package),
                   download_url=url, install_size=install_size)
    older = []
    for v in (published or {}).get("versions", []):
        if v["version"] != version["version"]:
            older.append(v)
        elif v["download_sha256"] != version["download_sha256"]:
            raise ValueError(f"version {v['version']} is already in KiCad's repository with another package; "
                             "raise __version__ and release again")
    out["versions"] = [version] + older
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Prepare the files for KiCad's official addon repository")
    ap.add_argument("--to", type=Path, default=RELEASE / "pcm", metavar="DIR",
                    help="checkout of https://gitlab.com/kicad/addons/metadata (default: release/pcm)")
    ap.add_argument("--package", type=Path, help="use this file instead of downloading the released one (dry run)")
    args = ap.parse_args(argv)

    package = args.package.read_bytes() if args.package else download(URL)
    folder = args.to / "packages" / IDENTIFIER
    target = folder / "metadata.json"
    try:
        metadata = submission(package, URL, json.loads(target.read_text("utf-8")) if target.exists() else None)
    except ValueError as e:
        sys.exit(str(e))
    validate(metadata)

    folder.mkdir(parents=True, exist_ok=True)
    target.write_bytes((json.dumps(metadata, indent=4, ensure_ascii=False) + "\n").encode("utf-8"))
    with zipfile.ZipFile(io.BytesIO(package)) as z:
        (folder / "icon.png").write_bytes(z.read("resources/icon.png"))
    print(f"written to {folder}")
    if args.package:
        print("dry run: don't submit this, the checksum has to be that of the released package")
    return 0


if __name__ == "__main__":
    sys.exit(main())
