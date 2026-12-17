"""Rebuild the round-trip fixtures: python -I make_fixtures.py PATH_TO_LUAU_COMPILE

sample.bin is the "original" bytecode. The other sources are candidates the
tests score against it: renamed (same behaviour, other names), inverted (one
condition flipped) and swapped (one comparison's operands swapped). typed.bin
is compiled with type information (-t1) for the typeinfo tests.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
compiler = sys.argv[1]
for name in ("sample", "sample-renamed", "sample-inverted", "sample-swapped"):
    out = subprocess.run([compiler, "--binary", "-O1", "-g1", str(HERE / f"{name}.luau")], capture_output=True, check=True)
    (HERE / f"{name}.bin").write_bytes(out.stdout)
out = subprocess.run([compiler, "--binary", "-O2", "-g1", str(HERE / "sample.luau")], capture_output=True, check=True)
(HERE / "sample-O2.bin").write_bytes(out.stdout)
out = subprocess.run([compiler, "--binary", "-O1", "-g1", "-t1", str(HERE / "typed.luau")], capture_output=True, check=True)
(HERE / "typed.bin").write_bytes(out.stdout)
