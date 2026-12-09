#!/usr/bin/env python3
"""Zero-dependency AI Query Engine & Stdio MCP Server for Potassium Rojo _ref workspaces."""
from __future__ import annotations
import os
import sys

sys.dont_write_bytecode = True
MCP_PROTOCOL_VERSION = "2024-11-05"
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from potassium_ref_query_pkg import *  # noqa: E402,F401,F403

if __name__ == "__main__":
    raise SystemExit(main())
