"""The PCM package against the rules of KiCad's official addon repository:
https://dev-docs.kicad.org/en/addons/ and the checks its CI runs on a merge
request (ci/validate/ in https://gitlab.com/kicad/addons/metadata).
"""

from __future__ import annotations

import ast
import copy
import hashlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import build_pcm  # noqa: E402
import pcm_submit  # noqa: E402

METADATA = build_pcm.METADATA
URL = "https://example.com/package.zip"


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> Path:
    return build_pcm.build(tmp_path_factory.mktemp("release"))


@pytest.fixture(scope="module")
def files(package) -> dict:
    with zipfile.ZipFile(package) as z:
        assert z.testzip() is None
        assert {i.compress_type for i in z.infolist()} <= {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}   # ISO 21320-1
        assert len(z.namelist()) == len(set(z.namelist()))
        return {n: z.read(n) for n in z.namelist()}


def manifest(files) -> dict:
    return json.loads(files["plugins/plugin.json"])


# --------------------------------------------------------------------------- metadata
@pytest.mark.parametrize("schema", ["pcm.v2.schema.json", "pcm.v1.schema.json"])     # KiCad's CI checks both
def test_metadata_schema(schema):
    jsonschema = pytest.importorskip("jsonschema")
    rules = json.loads((ROOT / "tools" / "schemas" / schema).read_text("utf-8"))
    jsonschema.validate(METADATA, rules)
    jsonschema.validate(pcm_submit.submission(_zip(METADATA), URL), rules)


def test_plugin_manifest_schema():
    jsonschema = pytest.importorskip("jsonschema")
    rules = json.loads((ROOT / "tools" / "schemas" / "api.v1.schema.json").read_text("utf-8"))
    jsonschema.validate(json.loads((ROOT / "src" / "plugin.json").read_text("utf-8")), rules)


def test_identifier_and_links_belong_to_the_repository():
    m = re.fullmatch(r"https://github\.com/([\w-]+)/([\w-]+)", build_pcm.REPO)
    assert METADATA["identifier"] == f"com.github.{m[1].lower()}.{m[2]}"
    assert 2 <= len(METADATA["identifier"]) <= 50
    assert METADATA["resources"]["homepage"] == build_pcm.REPO
    assert METADATA["resources"]["issues"].startswith(build_pcm.REPO)                 # issue tracking is required
    assert METADATA["author"]["name"] and METADATA["author"]["contact"]


def test_texts():
    assert len(METADATA["description"]) <= 150
    assert len(METADATA["description_full"]) <= 1000
    for key in ("name", "description", "description_full"):
        assert METADATA[key].isascii(), f"{key} must be in English"


def test_license():
    text = (ROOT / "LICENSE").read_text("utf-8")
    assert METADATA["license"] == "MIT" and text.startswith("MIT License") and "Copyright (c)" in text


def test_settings_survive_an_update():
    """KiCad tests the path below 3rdparty/, with dots in the identifier as underscores."""
    folder = f"/plugins/{METADATA['identifier'].replace('.', '_')}"

    def kept(name):
        return any(re.search(p, f"{folder}/{name}") for p in METADATA["keep_on_update"])
    assert kept("config.json")
    assert not any(kept(n) for n in ("config.example.json", "plugin.json", "auto_silkscreen/config.py"))


# --------------------------------------------------------------------------- package
def test_only_expected_files(files):
    allowed = re.compile(r"metadata\.json|resources/icon\.png|plugins/[\w.-]+\.(py|json|txt|md|png)|plugins/LICENSE"
                         r"|plugins/auto_silkscreen/([a-z_]+/)*\w+\.(py|json)")
    assert [n for n in files if not allowed.fullmatch(n)] == []
    # what the plugin writes at run time stays out
    assert not [n for n in files if re.search(r"__pycache__|/config\.json$|/last_", n)]


def test_nothing_from_the_sources_is_missing(files):
    sources = {f"plugins/{p.relative_to(ROOT / 'src').as_posix()}" for p in (ROOT / "src").rglob("*.py")}
    locales = {f"plugins/auto_silkscreen/locales/{p.name}"
               for p in (ROOT / "src" / "auto_silkscreen" / "locales").glob("*.json")}
    assert locales and (sources | locales | {"plugins/LICENSE", "plugins/requirements.txt"}) <= set(files)


def test_packaged_metadata(files):
    inside = json.loads(files["metadata.json"])
    assert len(inside["versions"]) == 1
    assert not [k for k in inside["versions"][0] if k.startswith("download_") or k == "install_size"]


def test_icon(files):
    icon = files["resources/icon.png"]
    assert icon.startswith(b"\x89PNG\r\n\x1a\n") and len(icon) <= 20480
    assert struct.unpack(">II", icon[16:24]) == (64, 64)


def test_manifest_matches_the_package(files):
    plugin = manifest(files)
    assert plugin["identifier"] == METADATA["identifier"]
    for action in plugin["actions"]:
        for name in [action["entrypoint"]] + action["icons-light"] + action["icons-dark"]:
            assert f"plugins/{name}" in files


def test_code_parses_with_the_oldest_python(files):
    oldest = tuple(int(n) for n in manifest(files)["runtime"]["min_version"].split("."))
    for name, data in files.items():
        if name.endswith(".py"):
            ast.parse(data, name, feature_version=oldest)


def test_unpacked_plugin_runs_on_its_own(package, tmp_path):
    with zipfile.ZipFile(package) as z:
        z.extractall(tmp_path)
    board, out = ROOT / "tests" / "fixtures" / "tp3_tp4.json", tmp_path / "out.svg"
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "KICAD_API_SOCKET")}
    r = subprocess.run([sys.executable, "place.py", "--from-snapshot", str(board), "--preview", str(out)],
                       cwd=tmp_path / "plugins", env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stdout + r.stderr
    assert out.exists()


# --------------------------------------------------------------------------- files for the official repository
def _zip(metadata: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("metadata.json", json.dumps(metadata))
    return buf.getvalue()


def test_submission_describes_the_package(package):
    data = package.read_bytes()
    got = pcm_submit.submission(data, URL)
    version = got["versions"][0]
    assert version["download_sha256"] == hashlib.sha256(data).hexdigest()
    assert version["download_size"] == package.stat().st_size and version["download_url"] == URL
    with zipfile.ZipFile(package) as z:
        assert version["install_size"] == sum(len(z.read(n)) for n in z.namelist())
    assert "download_url" not in METADATA["versions"][0]                             # ours stays as it is
    assert pcm_submit.URL.startswith(build_pcm.REPO) and pcm_submit.URL.endswith(package.name)


def test_submission_keeps_published_versions():
    published = {"versions": [{"version": "0.0.1", "download_sha256": "a" * 64, "status": "testing"}]}
    before = copy.deepcopy(published)
    got = pcm_submit.submission(_zip(METADATA), URL, published)
    assert [v["version"] for v in got["versions"]] == [METADATA["versions"][0]["version"], "0.0.1"]
    assert got["versions"][1] == before["versions"][0]
    again = pcm_submit.submission(_zip(METADATA), URL, got)                          # running it twice changes nothing
    assert again == got


def test_submission_refuses_a_changed_package():
    published = {"versions": [{"version": METADATA["versions"][0]["version"], "download_sha256": "a" * 64}]}
    with pytest.raises(ValueError, match="already in KiCad's repository"):
        pcm_submit.submission(_zip(METADATA), URL, published)
    with pytest.raises(ValueError, match="differs from"):
        pcm_submit.submission(_zip({**METADATA, "name": "Something else"}), URL)
