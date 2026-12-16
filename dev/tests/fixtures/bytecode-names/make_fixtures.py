"""Regenerate the fixtures beside this file (needs luau-compile on PATH and a libzstd).

    python -I dev/tests/fixtures/bytecode-names/make_fixtures.py [path/to/luau-compile]

Outputs: sample-g0/g1/g2.bin and sample-g2-types.bin (raw bytecode), plus the -g2 file
wrapped as a bare Zstd frame, a plain RSB1 container and a scrambled RSB1 container.
"""
import ctypes
import ctypes.util
import importlib.util
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parents[2] / "scripts" / "bytecode_names_audit.py"
spec = importlib.util.spec_from_file_location("bytecode_names_audit", TOOL)
audit = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = audit
spec.loader.exec_module(audit)

compiler = sys.argv[1] if len(sys.argv) > 1 else shutil.which("luau-compile")
if not compiler:
    sys.exit("luau-compile not found")


def compile_(*flags):
    return subprocess.run([compiler, "--binary", *flags, str(HERE / "sample.luau")], capture_output=True, check=True).stdout


def zstd_compress(data: bytes) -> bytes:
    lib = ctypes.CDLL(ctypes.util.find_library("zstd"))
    lib.ZSTD_compressBound.restype = ctypes.c_size_t
    lib.ZSTD_compress.restype = ctypes.c_size_t
    lib.ZSTD_compress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
    cap = lib.ZSTD_compressBound(ctypes.c_size_t(len(data)))
    buf = ctypes.create_string_buffer(cap)
    n = lib.ZSTD_compress(buf, cap, data, len(data), 3)
    return buf.raw[:n]


for g in (0, 1, 2):
    (HERE / f"sample-g{g}.bin").write_bytes(compile_(f"-g{g}"))
(HERE / "sample-g2-types.bin").write_bytes(compile_("-g2", "-t1"))

raw = (HERE / "sample-g2.bin").read_bytes()
frame = zstd_compress(raw)
plain = b"RSB1" + struct.pack("<I", len(raw)) + frame
key = struct.pack("<I", audit._xxh32(plain, 42))
scrambled = bytes(b ^ ((key[i & 3] + i * 41) & 0xFF) for i, b in enumerate(plain))
(HERE / "sample-g2.zstd.bin").write_bytes(frame)
(HERE / "sample-g2.rsb1.bin").write_bytes(plain)
(HERE / "sample-g2.rsb1-scrambled.bin").write_bytes(scrambled)
print("fixtures written to", HERE)
