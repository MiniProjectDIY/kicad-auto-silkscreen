from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from silk_placer.config import PlacerConfig  # noqa: E402
from silk_placer.settings_store import SettingsStore, diff_config  # noqa: E402


def test_diff_only_changed_keys_and_nested():
    base = PlacerConfig()
    cfg = PlacerConfig(avoid_vias=False)
    cfg.clearance = {**cfg.clearance, "pad": 0.15000000001, "edge": 0.5}   # float noise ignored
    assert diff_config(cfg, base) == {"avoid_vias": False, "clearance": {"edge": 0.5}}
    assert diff_config(base, base) == {}


def test_layers_and_save_roundtrip(tmp_path):
    plugin, proj = tmp_path / "plugin", tmp_path / "proj"
    plugin.mkdir()
    proj.mkdir()
    store = SettingsStore(plugin, proj)

    # plugin-wide: horizontal text
    p_cfg = store.effective("plugin")
    p_cfg.orientation = "horizontal"
    path, diff = store.save("plugin", p_cfg)
    assert path == plugin / "config.json" and diff == {"orientation": "horizontal"}

    # project: inherits horizontal, overrides vias only
    cfg = store.effective()
    assert cfg.orientation == "horizontal"
    cfg.avoid_vias = False
    path, diff = store.save("project", cfg)
    assert diff == {"avoid_vias": False}                      # orientation not duplicated
    assert json.loads((proj / "silk_placer.json").read_text("utf-8")) == {"avoid_vias": False}

    # changing the plugin default later still reaches the project
    p_cfg.orientation = "keep"
    store.save("plugin", p_cfg)
    assert store.effective().orientation == "keep" and store.effective().avoid_vias is False

    # setting the project back to inherited values removes its file
    cfg = store.effective()
    cfg.avoid_vias = True
    _, diff = store.save("project", cfg)
    assert diff == {} and not (proj / "silk_placer.json").exists()


def test_no_project_means_plugin_scope(tmp_path):
    store = SettingsStore(tmp_path, None)
    assert store.path("project") is None
    assert store.effective().avoid_vias is True
    try:
        store.save("project", PlacerConfig())
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_keys_not_in_dialog_are_preserved(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"ignore_kinds": ["courtyard"]}), "utf-8")
    store = SettingsStore(tmp_path, None)
    cfg = store.effective()
    cfg.gap = 0.3
    _, diff = store.save("plugin", cfg)
    assert diff == {"ignore_kinds": ["courtyard"], "gap": 0.3}
