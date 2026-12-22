"""Interface language.

The English text in the code is also the key: `tr("Save")` returns the text in
the chosen language, or the English one if there is no translation. Log files
are always English.

To add a language, add locales/<code>.json: {"name": <its own name>,
"strings": {<English>: <translation>}}. It then shows up in the settings, and
tests/test_i18n.py checks that nothing is missing.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Dict

log = logging.getLogger("auto_silkscreen")

DEFAULT = "en"
LOCALES = Path(__file__).with_name("locales")
_strings: Dict[str, str] = {}


@lru_cache(maxsize=None)
def _locale(code: str) -> dict:
    return json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def available() -> Dict[str, str]:
    """{code: the language's own name}, English first."""
    out = {DEFAULT: "English"}
    for f in sorted(LOCALES.glob("*.json")):
        out[f.stem] = _locale(f.stem)["name"]
    return out


def set_language(code: str) -> None:
    global _strings
    if code not in available():
        log.warning("unknown language %r, using English", code)
        code = DEFAULT
    _strings = {} if code == DEFAULT else _locale(code)["strings"]


def tr(text: str, **values) -> str:
    """`text` in the current language, with {placeholders} filled in."""
    text = _strings.get(text, text)
    return text.format(**values) if values else text


def scope_name(selected: int) -> str:
    """What a run works on: so many selected parts, or (0) the whole board."""
    return tr("selected parts ({n})", n=selected) if selected else tr("whole board")


def N_(text: str) -> str:
    """Marks a text that is translated later, where it is shown (tables, constants)."""
    return text
