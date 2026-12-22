"""KiCad IPC plugin entry point (see plugin.json). Arguments come from the action's `args`."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from auto_silkscreen.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
