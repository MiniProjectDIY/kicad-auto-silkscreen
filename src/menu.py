"""Toolbar button: pop up the Auto Silkscreen menu.

KiCad 9/10 don't pass plugin.json `args` to Python actions, so every action
has its own entry script instead.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from auto_silkscreen.cli import menu_main_entry  # noqa: E402

if __name__ == "__main__":
    sys.exit(menu_main_entry(sys.argv[1:]))
