"""Count debug names (local and upvalue names) kept in dumped Luau bytecode.

Answers one question: does the bytecode a Roblox client receives still carry the
original names of local variables and upvalues? If every function reports no
debug info, generated names like ``u1``/``v1`` in decompiled output are a real
limit. If some do, those names can be recovered exactly instead of guessed.

Standalone on purpose: it does not import the analyzer or the Rust parser, so it
can be run on any folder of ``.bin`` files that ``getscriptbytecode`` produced.

Accepted inputs per file (same set as ``dev/src/bytecode/container.rs``):
raw Luau bytecode (versions 3..14), a bare Zstd frame, an ``RSB1`` container,
or an XXH32-scrambled ``RSB1`` container. Zstd needs Python 3.14+
(``compression.zstd``), ``pip install zstandard``, or a system libzstd.

The bytecode layout follows ``VM/src/lvmload.cpp`` in luau-lang/luau.

It also counts type information (parameter and local types), which the
compiler keeps only for scripts compiled with types, such as ``--!native``.

By default only counts are printed. ``--samples N`` prints up to N names, which
may be someone else's code identifiers, so it is opt-in.

Usage:
    python -I dev/scripts/bytecode_names_audit.py <file-or-folder> [...]
        [--json report.json] [--per-file] [--samples N] [--all-files]
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

RSB1_MAGIC = b"RSB1"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
MAX_DECOMPRESSED = 64 * 1024 * 1024
DEFAULT_SUFFIXES = {".bin", ".luac", ".bytecode"}

# Constant tags (Common/include/Luau/Bytecode.h, LuauBytecodeConstantType).
K_NIL, K_BOOL, K_NUMBER, K_STRING, K_IMPORT, K_TABLE, K_CLOSURE = 0, 1, 2, 3, 4, 5, 6
K_VECTOR, K_TABLE_WITH_CONSTANTS, K_INTEGER_DEPRECATED = 7, 8, 9
K_CLASS_SHAPE, K_VECTORD = 10, 11
LPF_INLINABLE = 1 << 3
LFT_CALLTARGET, LFT_CONSTRUCT = 0, 1
# Type tags (LuauBytecodeType). Bit 7 marks an optional type.
LBC_TYPE_FUNCTION, LBC_TYPE_ANY = 5, 15
LBC_TYPE_OPTIONAL_BIT = 0x80


class ZstdUnavailable(Exception):
    pass


class DecodeError(Exception):
    pass


# --------------------------------------------------------------------------- containers


def _xxh32(data: bytes, seed: int) -> int:
    p1, p2, p3, p4, p5 = 0x9E3779B1, 0x85EBCA77, 0xC2B2AE3D, 0x27D4EB2F, 0x165667B1
    mask = 0xFFFFFFFF

    def rotl(x: int, r: int) -> int:
        return ((x << r) | (x >> (32 - r))) & mask

    def rnd(acc: int, lane: int) -> int:
        return (rotl((acc + lane * p2) & mask, 13) * p1) & mask

    n = len(data)
    pos = 0
    if n >= 16:
        v1, v2, v3, v4 = (seed + p1 + p2) & mask, (seed + p2) & mask, seed, (seed - p1) & mask
        while pos + 16 <= n:
            a, b, c, d = struct.unpack_from("<4I", data, pos)
            v1, v2, v3, v4 = rnd(v1, a), rnd(v2, b), rnd(v3, c), rnd(v4, d)
            pos += 16
        h = (rotl(v1, 1) + rotl(v2, 7) + rotl(v3, 12) + rotl(v4, 18)) & mask
    else:
        h = (seed + p5) & mask
    h = (h + n) & mask
    while pos + 4 <= n:
        (lane,) = struct.unpack_from("<I", data, pos)
        h = (rotl((h + lane * p3) & mask, 17) * p4) & mask
        pos += 4
    while pos < n:
        h = (rotl((h + data[pos] * p5) & mask, 11) * p1) & mask
        pos += 1
    h ^= h >> 15
    h = (h * p2) & mask
    h ^= h >> 13
    h = (h * p3) & mask
    h ^= h >> 16
    return h


_ZSTD_BACKEND = None


def _libzstd_backend():
    """Fallback: the system libzstd through ctypes (common on Linux/macOS)."""
    import ctypes
    import ctypes.util

    name = ctypes.util.find_library("zstd")
    if not name:
        return None
    lib = ctypes.CDLL(name)
    lib.ZSTD_getFrameContentSize.restype = ctypes.c_ulonglong
    lib.ZSTD_getFrameContentSize.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.ZSTD_decompress.restype = ctypes.c_size_t
    lib.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
    lib.ZSTD_isError.restype = ctypes.c_uint
    lib.ZSTD_isError.argtypes = [ctypes.c_size_t]

    def decompress(payload: bytes) -> bytes:
        size = lib.ZSTD_getFrameContentSize(payload, len(payload))
        if size >= 0xFFFFFFFFFFFFFFFE:  # unknown or error: fall back to the cap
            size = MAX_DECOMPRESSED + 1
        size = min(size, MAX_DECOMPRESSED + 1)
        buf = ctypes.create_string_buffer(max(1, size))
        n = lib.ZSTD_decompress(buf, size, payload, len(payload))
        if lib.ZSTD_isError(n):
            raise ValueError("libzstd reported an error")
        return buf.raw[:n]

    return decompress


def _zstd_backend():
    global _ZSTD_BACKEND
    if _ZSTD_BACKEND is None:
        try:
            from compression import zstd as _cz  # Python 3.14+

            _ZSTD_BACKEND = _cz.decompress
        except ImportError:
            try:
                import zstandard  # type: ignore

                def _zs(payload: bytes) -> bytes:
                    return zstandard.ZstdDecompressor().stream_reader(payload).read(MAX_DECOMPRESSED + 1)

                _ZSTD_BACKEND = _zs
            except ImportError:
                _ZSTD_BACKEND = _libzstd_backend() or False
    return _ZSTD_BACKEND


def _zstd_decompress(payload: bytes) -> bytes:
    backend = _zstd_backend()
    if not backend:
        raise ZstdUnavailable("needs zstd: Python 3.14+ or `pip install zstandard`")
    try:
        out = backend(payload)
    except Exception as exc:  # noqa: BLE001 - any decoder failure is a decode error
        raise DecodeError(f"zstd decompression failed: {exc}") from exc
    if len(out) > MAX_DECOMPRESSED:
        raise DecodeError("decompressed bytecode exceeds 64 MiB")
    return out


def _valid_version(v: int) -> bool:
    return 3 <= v <= 14 or v == 100


def _unpack_rsb1(buf: bytes) -> bytes:
    for start in (8, 4):  # [RSB1][size u32][zstd] or [RSB1][zstd]
        if len(buf) >= start + 4 and buf[start : start + 4] == ZSTD_MAGIC:
            try:
                out = _zstd_decompress(buf[start:])
            except DecodeError:
                continue
            if out and _valid_version(out[0]):
                return out
    raise DecodeError("RSB1 container did not hold Zstd-compressed Luau bytecode")


def _unscramble_rsb1(raw: bytes) -> bytes | None:
    if len(raw) < 12:
        return None
    key = bytes(((raw[i] ^ RSB1_MAGIC[i]) - i * 41) & 0xFF for i in range(4))
    out = bytes(b ^ ((key[i & 3] + i * 41) & 0xFF) for i, b in enumerate(raw))
    if out[:4] != RSB1_MAGIC:
        return None
    if _xxh32(out, 42) != int.from_bytes(key, "little"):
        return None
    return out


def normalize(raw: bytes) -> tuple[bytes, str]:
    """Return (raw Luau bytecode, container name)."""
    if len(raw) < 4:
        raise DecodeError("file shorter than 4 bytes")
    if raw[0] == 0:
        raise DecodeError("compile error chunk (version byte 0)")
    if raw[:4] == RSB1_MAGIC:
        return _unpack_rsb1(raw), "rsb1-plain"
    if raw[:4] == ZSTD_MAGIC:
        out = _zstd_decompress(raw)
        if len(out) >= 4 and _valid_version(out[0]):
            return out, "zstd"
        raise DecodeError("Zstd payload is not Luau bytecode")
    unscrambled = _unscramble_rsb1(raw)
    if unscrambled is not None:
        return _unpack_rsb1(unscrambled), "rsb1-scrambled"
    if _valid_version(raw[0]):
        return raw, "raw"
    raise DecodeError(f"unknown header byte 0x{raw[0]:02x}")


# --------------------------------------------------------------------------- parser


class Reader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def u8(self) -> int:
        if self.pos >= self.end:
            raise DecodeError(f"unexpected end of data at byte {self.pos}")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def skip(self, n: int) -> None:
        if n < 0 or self.pos + n > self.end:
            raise DecodeError(f"unexpected end of data skipping {n} bytes at {self.pos}")
        self.pos += n

    def take(self, n: int) -> bytes:
        start = self.pos
        self.skip(n)
        return self.data[start : self.pos]

    def varint(self, max_bytes: int = 5) -> int:
        result = shift = 0
        for _ in range(max_bytes):
            b = self.u8()
            result |= (b & 0x7F) << shift
            if not b & 0x80:
                return result
            shift += 7
        raise DecodeError("varint too long")


@dataclass
class TypeInfo:
    """Type tags from a function's typeinfo block (compiled with -t1 or --!native)."""

    params: list[int] = field(default_factory=list)
    upvalues: list[int] = field(default_factory=list)
    locals: list[int] = field(default_factory=list)

    @property
    def typed_params(self) -> int:
        return sum((t & ~LBC_TYPE_OPTIONAL_BIT) != LBC_TYPE_ANY for t in self.params)

    @property
    def typed_locals(self) -> int:
        return sum((t & ~LBC_TYPE_OPTIONAL_BIT) != LBC_TYPE_ANY for t in self.locals)


def parse_typeinfo(blob: bytes, types_version: int) -> TypeInfo | None:
    """Decode one typeinfo block (Compiler/src/BytecodeBuilder.cpp, writeTypeInfo)."""
    if not blob:
        return None
    info = TypeInfo()
    if types_version == 1:
        sig = blob
    else:
        r = Reader(blob)
        size_func, size_ups, size_locals = r.varint(), r.varint(), r.varint()
        sig = r.take(size_func)
        info.upvalues = list(r.take(size_ups))
        for _ in range(size_locals):  # type, register, startpc, length
            info.locals.append(r.u8())
            r.u8()
            r.varint()
            r.varint()
    if len(sig) >= 2 and sig[0] == LBC_TYPE_FUNCTION:
        info.params = list(sig[2 : 2 + sig[1]])
    return info


@dataclass
class ProtoInfo:
    index: int
    num_params: int
    nups: int
    has_debugname: bool
    has_lineinfo: bool
    has_debuginfo: bool
    local_names: list[str]
    upvalue_names: list[str]
    types: TypeInfo | None = None

    @property
    def nameable(self) -> bool:
        # A function with params or upvalues always gets a debug-info block at -g2.
        return self.num_params > 0 or self.nups > 0


@dataclass
class ChunkInfo:
    version: int
    types_version: int
    protos: list[ProtoInfo] = field(default_factory=list)
    proto_errors: int = 0


def _string(strings: list[bytes], idx: int) -> str | None:
    if idx == 0:
        return None
    if idx - 1 >= len(strings):
        raise DecodeError(f"string index {idx} out of range")
    return strings[idx - 1].decode("utf-8", "replace")


def _skip_constants(r: Reader, count: int) -> None:
    for _ in range(count):
        tag = r.u8()
        if tag == K_NIL:
            pass
        elif tag == K_BOOL:
            r.skip(1)
        elif tag == K_NUMBER:
            r.skip(8)
        elif tag in (K_STRING, K_CLOSURE):
            r.varint()
        elif tag == K_IMPORT:
            r.skip(4)
        elif tag == K_TABLE:
            for _ in range(r.varint()):
                r.varint()
        elif tag == K_TABLE_WITH_CONSTANTS:
            for _ in range(r.varint()):
                r.varint()
                r.skip(4)
        elif tag == K_VECTOR:
            r.skip(16)
        elif tag == K_INTEGER_DEPRECATED:
            r.skip(8)
        elif tag == K_CLASS_SHAPE:
            r.varint()  # class name constant
            private_fields = r.u8()
            private_methods = r.u8()
            props = r.varint()
            methods = r.varint()
            public = (props - private_fields) + (methods - private_methods)
            if public < 0:
                raise DecodeError("class shape with negative member count")
            for _ in range(public):
                r.varint()
        elif tag == K_VECTORD:
            r.skip(32)
        else:
            raise DecodeError(f"unknown constant tag {tag}")


def _parse_proto(r: Reader, index: int, version: int, types_version: int, strings: list[bytes]) -> ProtoInfo:
    r.u8()  # maxstacksize
    num_params = r.u8()
    nups = r.u8()
    r.u8()  # is_vararg
    flags = 0
    types = None
    if version >= 4:
        flags = r.u8()
        if types_version:
            types = parse_typeinfo(r.take(r.varint()), types_version)
    size_code = r.varint()
    r.skip(size_code * 4)
    _skip_constants(r, r.varint())
    for _ in range(r.varint()):  # child protos
        r.varint()
    r.varint()  # linedefined
    debugname = _string(strings, r.varint())
    has_lineinfo = r.u8() != 0
    if has_lineinfo:
        gap = r.u8()
        intervals = ((size_code - 1) >> gap) + 1 if size_code > 0 else 0
        r.skip(size_code + intervals * 4)
    has_debuginfo = r.u8() != 0
    local_names: list[str] = []
    upvalue_names: list[str] = []
    if has_debuginfo:
        for _ in range(r.varint()):
            name = _string(strings, r.varint())
            r.varint()  # startpc
            r.varint()  # endpc
            r.u8()  # register
            if name is not None:
                local_names.append(name)
        for _ in range(r.varint()):
            name = _string(strings, r.varint())
            if name is not None:
                upvalue_names.append(name)
    if version >= 11:
        for _ in range(r.varint()):
            kind = r.u8()
            if kind in (LFT_CALLTARGET, LFT_CONSTRUCT):
                r.varint()
            else:
                raise DecodeError(f"unknown feedback slot kind {kind}")
    if version >= 12 and flags & LPF_INLINABLE:
        r.varint(max_bytes=10)
    return ProtoInfo(
        index=index,
        num_params=num_params,
        nups=nups,
        has_debugname=debugname is not None,
        has_lineinfo=has_lineinfo,
        has_debuginfo=has_debuginfo,
        local_names=local_names,
        upvalue_names=upvalue_names,
        types=types,
    )


def parse_chunk(data: bytes) -> ChunkInfo:
    r = Reader(data)
    version = r.u8()
    if not _valid_version(version):
        raise DecodeError(f"unsupported bytecode version {version}")
    types_version = r.u8() if version >= 4 else 0
    strings = [r.take(r.varint()) for _ in range(r.varint())]
    if types_version == 3:
        while r.u8() != 0:  # userdata type remapping: index, name
            r.varint()
    chunk = ChunkInfo(version=version, types_version=types_version)
    for idx in range(r.varint()):
        if version >= 12:
            size = r.varint()
            start = r.pos
            r.skip(size)
            sub = Reader(data, start, start + size)
            try:
                chunk.protos.append(_parse_proto(sub, idx, version, types_version, strings))
            except DecodeError:
                chunk.proto_errors += 1
        else:
            chunk.protos.append(_parse_proto(r, idx, version, types_version, strings))
    return chunk


# --------------------------------------------------------------------------- report


def collect_files(paths: list[Path], all_files: bool) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and (all_files or f.suffix.lower() in DEFAULT_SUFFIXES):
                    out.append(f)
        elif p.is_file():
            out.append(p)
        else:
            raise SystemExit(f"not found: {p}")
    return out


def audit(files: list[Path], samples: int = 0) -> dict:
    t = Counter()
    versions: Counter = Counter()
    containers: Counter = Counter()
    errors: Counter = Counter()
    per_file = []
    sample_names: list[dict] = []
    for f in files:
        t["files"] += 1
        try:
            data, container = normalize(f.read_bytes())
            chunk = parse_chunk(data)
        except ZstdUnavailable as exc:
            errors[str(exc)] += 1
            per_file.append({"file": str(f), "error": str(exc)})
            continue
        except (DecodeError, OSError) as exc:
            errors[re.sub(r"\d+", "N", str(exc))] += 1
            per_file.append({"file": str(f), "error": str(exc)})
            continue
        t["scripts"] += 1
        containers[container] += 1
        versions[chunk.version] += 1
        t["protoErrors"] += chunk.proto_errors
        f_locals = sum(len(p.local_names) for p in chunk.protos)
        f_upvals = sum(len(p.upvalue_names) for p in chunk.protos)
        f_debug = sum(p.has_debuginfo for p in chunk.protos)
        t["functions"] += len(chunk.protos)
        t["functionsNameable"] += sum(p.nameable for p in chunk.protos)
        t["functionsWithDebugInfo"] += f_debug
        t["functionsWithLineInfo"] += sum(p.has_lineinfo for p in chunk.protos)
        t["functionsWithDebugName"] += sum(p.has_debugname for p in chunk.protos)
        typed = [p.types for p in chunk.protos if p.types]
        t["functionsWithTypeInfo"] += len(typed)
        t["functionsWithTypedParams"] += sum(ti.typed_params > 0 for ti in typed)
        t["typedLocals"] += sum(ti.typed_locals for ti in typed)
        if any(ti.typed_params or ti.typed_locals for ti in typed):
            t["scriptsWithTypes"] += 1
        t["localNames"] += f_locals
        t["upvalueNames"] += f_upvals
        if f_locals or f_upvals:
            t["scriptsWithNames"] += 1
        per_file.append(
            {
                "file": str(f),
                "container": container,
                "version": chunk.version,
                "functions": len(chunk.protos),
                "functionsWithDebugInfo": f_debug,
                "localNames": f_locals,
                "upvalueNames": f_upvals,
                "protoErrors": chunk.proto_errors,
            }
        )
        for p in chunk.protos:
            for kind, names in (("local", p.local_names), ("upvalue", p.upvalue_names)):
                for name in names:
                    if len(sample_names) < samples:
                        sample_names.append({"file": f.name, "function": p.index, "kind": kind, "name": name})
    totals = {
        k: t[k]
        for k in (
            "files",
            "scripts",
            "functions",
            "functionsNameable",
            "functionsWithDebugInfo",
            "functionsWithLineInfo",
            "functionsWithDebugName",
            "localNames",
            "upvalueNames",
            "scriptsWithNames",
            "functionsWithTypeInfo",
            "functionsWithTypedParams",
            "typedLocals",
            "scriptsWithTypes",
            "protoErrors",
        )
    }
    return {
        "totals": totals,
        "versions": {str(k): v for k, v in sorted(versions.items())},
        "containers": dict(sorted(containers.items())),
        "errors": dict(errors.most_common()),
        "perFile": per_file,
        "samples": sample_names,
        "verdict": verdict(totals),
    }


def verdict(t: dict) -> str:
    if t["scripts"] == 0:
        return "no-data"
    if t["localNames"] or t["upvalueNames"]:
        return "names-present"
    return "names-stripped"


VERDICT_TEXT = {
    "no-data": "No bytecode could be read, so there is no answer yet.",
    "names-present": "Local or upvalue names ARE present in some scripts: the tool can use the real names there.",
    "names-stripped": "No local or upvalue names in any script: generated names (u1, v1) are a real limit.",
}


def print_report(report: dict, per_file: bool) -> None:
    t = report["totals"]
    print(f"Files scanned:              {t['files']}")
    print(f"Scripts decoded:            {t['scripts']}")
    if report["errors"]:
        print(f"Files not decoded:          {t['files'] - t['scripts']}")
        for reason, n in report["errors"].items():
            print(f"  {n:6}  {reason}")
    if t["scripts"]:
        print(f"Bytecode versions:          {', '.join(f'v{k}: {v}' for k, v in report['versions'].items())}")
        print(f"Containers:                 {', '.join(f'{k}: {v}' for k, v in report['containers'].items())}")
        print(f"Functions:                  {t['functions']}")
        if t["protoErrors"]:
            print(f"Functions not parsed:       {t['protoErrors']}")
        print(f"  with function name:       {t['functionsWithDebugName']}  (debug level 1+)")
        print(f"  with line info:           {t['functionsWithLineInfo']}  (debug level 1+)")
        print(f"  with params or upvalues:  {t['functionsNameable']}  (would carry names at debug level 2)")
        print(f"  with local/upvalue names: {t['functionsWithDebugInfo']}  (debug level 2)")
        print(f"Local variable names:       {t['localNames']}")
        print(f"Upvalue names:              {t['upvalueNames']}")
        print(f"Scripts with any names:     {t['scriptsWithNames']} of {t['scripts']}")
        print(f"Functions with type info:   {t['functionsWithTypeInfo']}  (compiled with types, e.g. --!native)")
        print(f"  with typed parameters:    {t['functionsWithTypedParams']}")
        print(f"Typed locals:               {t['typedLocals']}")
        print(f"Scripts with any types:     {t['scriptsWithTypes']} of {t['scripts']}")
    if per_file:
        print("\nPer file:")
        for row in report["perFile"]:
            if "error" in row:
                print(f"  {row['file']}: ERROR {row['error']}")
            else:
                print(
                    f"  {row['file']}: v{row['version']} {row['container']} functions={row['functions']}"
                    f" debuginfo={row['functionsWithDebugInfo']} locals={row['localNames']} upvalues={row['upvalueNames']}"
                )
    if report["samples"]:
        print("\nSample names:")
        for s in report["samples"]:
            print(f"  {s['file']} f{s['function']} {s['kind']}: {s['name']}")
    print("\nVerdict: " + VERDICT_TEXT[report["verdict"]])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="+", type=Path, help="bytecode files or folders (searched recursively)")
    ap.add_argument("--json", type=Path, help="also write the full report as JSON")
    ap.add_argument("--per-file", action="store_true", help="print one line per file")
    ap.add_argument("--samples", type=int, default=0, metavar="N", help="print up to N names (off by default)")
    ap.add_argument("--all-files", action="store_true", help="read every file, not only .bin/.luac/.bytecode")
    args = ap.parse_args(argv)
    files = collect_files(args.paths, args.all_files)
    report = audit(files, max(0, args.samples))
    print_report(report, args.per_file)
    if args.json:
        if not args.samples:
            report.pop("samples")
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if report["verdict"] != "no-data" else 2


if __name__ == "__main__":
    sys.exit(main())
