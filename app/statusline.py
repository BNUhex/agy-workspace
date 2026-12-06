#!/usr/bin/python3 -IS
"""Run the standard-library redraw hook using a bytecode-cacheable renderer."""

import os
import sys

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from agy_statusline import main, read_handoff_snapshot, render, update_handoff

if __name__ == "__main__":
    main()
