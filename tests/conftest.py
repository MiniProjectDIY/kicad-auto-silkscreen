import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from silk_placer import i18n  # noqa: E402


@pytest.fixture(autouse=True)
def english():
    """Every test starts in the default language, whatever the one before it chose."""
    i18n.set_language(i18n.DEFAULT)
    yield
    i18n.set_language(i18n.DEFAULT)
