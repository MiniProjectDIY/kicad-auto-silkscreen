"""Layered settings storage, shared by the CLI and the settings dialog.

Layers (later wins):
    built-in defaults
    plugin   : <plugin dir>/config.json          – applies to every project
    project  : <project dir>/auto_silkscreen.json – applies to this board only

Files only contain values that differ from the layer below, so changing a
plugin-wide default later still reaches projects that never overrode it.

The interface language is the exception: it always belongs to the plugin.

Project settings under the former name of the plugin (silk_placer.json) are read
until the project's settings are saved again, which replaces that file.
"""

from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import OLD_PROJECT_CONFIG_NAME, PROJECT_CONFIG_NAME, PlacerConfig, read_json
from .i18n import DEFAULT

PLUGIN_CONFIG_NAME = "config.json"
SCOPES = ("plugin", "project")


def _norm(v: Any) -> Any:
    """Normalise values for comparison/storage (float noise from spin controls)."""
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return v


def diff_config(cfg: PlacerConfig, base: PlacerConfig) -> Dict[str, Any]:
    """Keys of `cfg` that differ from `base`; dict fields are diffed per key."""
    out: Dict[str, Any] = {}
    for f in fields(PlacerConfig):
        a, b = _norm(getattr(cfg, f.name)), _norm(getattr(base, f.name))
        if isinstance(a, dict) and isinstance(b, dict):
            sub = {k: v for k, v in a.items() if b.get(k) != v}
            if sub:
                out[f.name] = sub
        elif a != b:
            out[f.name] = a
    return out


class SettingsStore:
    def __init__(self, plugin_root: Path, project_dir: Optional[Path] = None):
        self.plugin_file = Path(plugin_root) / PLUGIN_CONFIG_NAME
        self.project_file = Path(project_dir) / PROJECT_CONFIG_NAME if project_dir else None

    # -- reading -------------------------------------------------------------
    def path(self, scope: str) -> Optional[Path]:
        return self.plugin_file if scope == "plugin" else self.project_file

    def _source(self, scope: str) -> Optional[Path]:
        """The file `scope` is read from; None if it has none."""
        p = self.path(scope)
        if p is not None and scope == "project" and not p.exists():
            p = p.with_name(OLD_PROJECT_CONFIG_NAME)
        return p if p is not None and p.exists() else None

    def raw(self, scope: str) -> Dict[str, Any]:
        p = self._source(scope)
        if p is None:
            return {}
        data = read_json(p)
        data.pop("_comment", None)
        if scope == "project":
            data.pop("language", None)
        return data

    def language(self) -> str:
        """Interface language. Never raises, so problems can still be reported."""
        try:
            return str(self.raw("plugin").get("language", DEFAULT))
        except (OSError, ValueError):
            return DEFAULT

    def _layers_up_to(self, scope: Optional[str]) -> List[dict]:
        """Raw layers from the bottom up to and including `scope` (None = none)."""
        order = [s for s in SCOPES if s != "project" or self.project_file is not None]
        if scope is None:
            return []
        return [self.raw(s) for s in order[: order.index(scope) + 1]]

    def base_for(self, scope: str) -> PlacerConfig:
        """What a scope inherits: everything below it."""
        below = {"plugin": None, "project": "plugin"}[scope]
        return PlacerConfig.from_layers(self._layers_up_to(below))

    def effective(self, scope: Optional[str] = None) -> PlacerConfig:
        """Config as the placer sees it (default: the most specific scope available)."""
        scope = scope or ("project" if self.project_file is not None else "plugin")
        return PlacerConfig.from_layers(self._layers_up_to(scope))

    def sources(self) -> List[str]:
        return [str(p) for p in map(self._source, SCOPES) if p is not None]

    # -- writing -------------------------------------------------------------
    def save(self, scope: str, cfg: PlacerConfig) -> Tuple[Optional[Path], Dict[str, Any]]:
        """Write only what differs from the inherited config. An empty diff
        removes the file. Returns (path written or removed, diff)."""
        path = self.path(scope)
        if path is None:
            raise ValueError("no project is open, can't save project settings")
        cfg.validate()
        if scope == "project":
            self._save_language(cfg.language)
        diff = diff_config(cfg, self.base_for(scope))
        # make sure the stored file still loads cleanly on top of its base
        PlacerConfig.from_layers(self._layers_up_to({"plugin": None, "project": "plugin"}[scope]) + [diff])
        self._write(path, diff)
        if scope == "project":
            old = path.with_name(OLD_PROJECT_CONFIG_NAME)
            if old.exists():
                old.unlink()
        return path, diff

    def _save_language(self, code: str) -> None:
        if code != self.language():
            data = self.raw("plugin")
            data.pop("language", None)
            self._write(self.plugin_file, {**({} if code == DEFAULT else {"language": code}), **data})

    @staticmethod
    def _write(path: Path, data: Dict[str, Any]) -> None:
        if data:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        elif path.exists():
            path.unlink()
