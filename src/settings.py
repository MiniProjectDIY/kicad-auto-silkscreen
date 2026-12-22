"""Toolbar action: open the settings dialog.

KiCad 9/10 don't pass plugin.json `args` to Python actions, so every action
has its own entry script instead.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from auto_silkscreen.cli import settings_main  # noqa: E402

if __name__ == "__main__":
    sys.exit(settings_main(sys.argv[1:]))
