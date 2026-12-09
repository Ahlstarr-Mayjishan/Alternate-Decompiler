#!/usr/bin/env python3
"""Standalone entrypoint for the modular Potassium Rojo static reference analyzer.

Python 3.11+, standard library only. Imported game code is strictly data, never executed.
"""
import os
import sys

sys.dont_write_bytecode = True
VERSION = "1.0.0"
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from potassium_ref_pkg import *  # noqa: E402,F401,F403
from potassium_ref_pkg import storage as _storage  # noqa: E402


def run(directory, previous=None, watch=None, progress=None, spy_log=None):
    return _storage.run(directory, previous=previous, watch=watch, progress=progress, spy_log=spy_log, render_fn=render)


if __name__ == "__main__":
    raise SystemExit(main())
