"""Interface language: every text has a translation, and the setting works."""

from __future__ import annotations

import ast
import json
import re
import string
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from auto_silkscreen import cli, i18n  # noqa: E402
from auto_silkscreen.config import PlacerConfig  # noqa: E402
from auto_silkscreen.settings_store import SettingsStore  # noqa: E402

PACKAGE = ROOT / "src" / "auto_silkscreen"
CHINESE = re.compile(r"[\u4e00-\u9fff]")
LANGUAGES = [code for code in i18n.available() if code != i18n.DEFAULT]


def texts_in_code() -> set:
    """Everything passed to tr() / N_() as a literal, plus the settings table."""
    out = set()
    for f in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("tr", "N_"):
                if isinstance(node.args[0], ast.Constant):
                    out.add(node.args[0].value)
    # gui.py needs wx to be imported, so read its FIELDS table from the source
    tree = ast.parse((PACKAGE / "gui.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "FieldSpec":
            args = [a.value if isinstance(a, ast.Constant) else None for a in node.args]
            out.update([args[1], *(a for a in args[4:6] if a)])
            for kw in node.keywords:
                if kw.arg == "choices" and isinstance(kw.value, ast.List):
                    out.update(pair.elts[1].value for pair in kw.value.elts)
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "DIRECTION_CHOICES":
            out.update(pair.elts[1].value for pair in node.value.elts)
    return out


def placeholders(text: str) -> set:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


@pytest.mark.parametrize("code", LANGUAGES)
def test_every_text_is_translated(code):
    strings = json.loads((i18n.LOCALES / f"{code}.json").read_text(encoding="utf-8"))["strings"]
    used = texts_in_code()
    assert len(used) > 200
    assert sorted(used - set(strings)) == []                    # missing translations
    assert sorted(set(strings) - used) == []                    # translations nothing uses any more
    assert [t for t, s in strings.items() if placeholders(t) != placeholders(s)] == []


def test_code_and_main_readme_are_english():
    files = [*PACKAGE.rglob("*.py"), *(ROOT / "src").glob("*.*"), *(ROOT / "tools").glob("*.py"), ROOT / "README.md"]
    found = [f"{f.name}: {line.strip()}" for f in files if f.suffix in (".py", ".json", ".txt", ".md")
             for line in f.read_text(encoding="utf-8").splitlines() if CHINESE.search(line)]
    assert [line for line in found if "README.zh-CN.md" not in line] == []      # only links to the Chinese version


def test_english_is_the_default_and_unknown_languages_fall_back_to_it():
    assert PlacerConfig().language == i18n.DEFAULT == "en"
    assert i18n.tr("Save") == "Save"
    i18n.set_language("zh_CN")
    assert i18n.tr("Save") == "保存" and i18n.tr("Log: {path}", path="x") == "日志：x"
    assert i18n.tr("R12") == "R12"                              # not a text of ours: unchanged
    i18n.set_language("xx")
    assert i18n.tr("Save") == "Save"
    with pytest.raises(ValueError, match="en | zh_CN"):
        PlacerConfig.from_dict({"language": "xx"})


def test_language_belongs_to_the_plugin_not_to_a_project(tmp_path):
    plugin, proj = tmp_path / "plugin", tmp_path / "proj"
    plugin.mkdir()
    proj.mkdir()
    (plugin / "config.json").write_text(json.dumps({"gap": 0.3}), "utf-8")
    store = SettingsStore(plugin, proj)
    assert store.language() == "en"

    cfg = store.effective()
    cfg.language, cfg.avoid_vias = "zh_CN", False
    _, diff = store.save("project", cfg)                        # saved for this project ...
    assert diff == {"avoid_vias": False}
    assert store.raw("plugin") == {"language": "zh_CN", "gap": 0.3}     # ... but the language for all
    assert SettingsStore(plugin).effective().language == "zh_CN"

    (proj / "auto_silkscreen.json").write_text(json.dumps({"language": "en"}), "utf-8")
    assert store.effective().language == "zh_CN"                # ignored there

    cfg = store.effective()
    cfg.language = "en"
    store.save("project", cfg)
    assert store.raw("plugin") == {"gap": 0.3}

    (plugin / "config.json").write_text("{broken", "utf-8")
    assert store.language() == "en"                             # the error is reported later, in English


def test_entry_points_use_the_chosen_language(tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(cli, "PLUGIN_ROOT", tmp_path)
    monkeypatch.setattr(cli, "_notify", lambda title, message, error=False: shown.append(message))
    assert cli.failures_main([]) == 0                           # no run yet
    (tmp_path / "config.json").write_text(json.dumps({"language": "zh_CN"}), "utf-8")
    assert cli.failures_main([]) == 0
    assert shown[0].startswith("Nothing has been placed yet") and shown[1].startswith("还没有摆放记录")
