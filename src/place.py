"""Action: place references (selected footprints if any are selected, else the whole board).

KiCad 9/10 don't pass plugin.json `args` to Python actions, so every action
has its own entry script instead.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from auto_silkscreen.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
