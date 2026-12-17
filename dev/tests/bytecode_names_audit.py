"""bytecode_names_audit.py: debug-name counts on bytecode compiled at -g0/-g1/-g2.

Run: python -I -B dev/tests/bytecode_names_audit.py
Fixtures: dev/tests/fixtures/bytecode-names (regenerate with make_fixtures.py there).
If luau-compile is on PATH, the -g2 fixture is also rebuilt and compared.
"""
import contextlib
import importlib.util
import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "bytecode-names"

spec = importlib.util.spec_from_file_location("bytecode_names_audit", ROOT / "scripts" / "bytecode_names_audit.py")
tool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tool
spec.loader.exec_module(tool)

G2_LOCALS = ["value", "low", "high", "start", "self", "self", "amount", "before", "counter", "steps"]
G2_UPVALUES = ["Counter", "clamp", "steps", "counter"]


def chunk(name):
    data, container = tool.normalize((FIX / name).read_bytes())
    return tool.parse_chunk(data), container


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


class Xxh32(unittest.TestCase):
    def test_reference_vectors(self):
        self.assertEqual(tool._xxh32(b"", 0), 0x02CC5D05)
        self.assertEqual(tool._xxh32(b"abc", 0), 0x32D153FF)
        self.assertEqual(tool._xxh32(b"Nobody inspects the spammish repetition", 0), 0xE2293B2F)


class DebugLevels(unittest.TestCase):
    def test_g0_has_no_debug_data(self):
        c, container = chunk("sample-g0.bin")
        self.assertEqual((container, c.version, len(c.protos), c.proto_errors), ("raw", 14, 6, 0))
        self.assertFalse(any(p.has_lineinfo or p.has_debugname or p.has_debuginfo for p in c.protos))

    def test_g1_has_lines_and_function_names_but_no_variable_names(self):
        c, _ = chunk("sample-g1.bin")
        self.assertTrue(all(p.has_lineinfo for p in c.protos))
        self.assertEqual(sum(p.has_debugname for p in c.protos), 4)
        self.assertFalse(any(p.has_debuginfo for p in c.protos))

    def test_g2_has_local_and_upvalue_names(self):
        for name in ("sample-g2.bin", "sample-g2-types.bin"):
            with self.subTest(name):
                c, _ = chunk(name)
                self.assertEqual(c.proto_errors, 0)
                self.assertTrue(all(p.has_debuginfo for p in c.protos))
                locals_ = [n for p in c.protos for n in p.local_names]
                upvalues = [n for p in c.protos for n in p.upvalue_names]
                self.assertEqual(len(locals_), 17)
                self.assertEqual(sorted(upvalues), sorted(G2_UPVALUES))
                for expected in G2_LOCALS:
                    self.assertIn(expected, locals_)


class TypeInfoCounts(unittest.TestCase):
    def test_types_only_where_compiled_with_types(self):
        plain, _ = chunk("sample-g2.bin")
        self.assertFalse(any(p.types for p in plain.protos))
        typed, _ = chunk("sample-g2-types.bin")
        self.assertEqual([p.types.params for p in typed.protos][:3], [[2, 2, 2], [2], [4, 2]])  # number, table

    def test_audit_totals(self):
        t = tool.audit([FIX / "sample-g2.bin", FIX / "sample-g2-types.bin"])["totals"]
        self.assertEqual(
            (t["functionsWithTypeInfo"], t["functionsWithTypedParams"], t["typedLocals"], t["scriptsWithTypes"]),
            (6, 3, 2, 1),
        )

    def test_any_is_not_a_type_hint(self):
        info = tool.parse_typeinfo(bytes([4, 0, 1, 5, 2, 15, 0x8F, 15, 0, 0, 0]), 3)
        self.assertEqual((info.params, info.typed_params, info.locals, info.typed_locals), ([15, 0x8F], 0, [15], 0))


class Containers(unittest.TestCase):
    def test_wrapped_g2_matches_raw(self):
        if not tool._zstd_backend():
            self.skipTest("no zstd backend (Python 3.14+, zstandard, or libzstd)")
        raw, _ = chunk("sample-g2.bin")
        for name, kind in (
            ("sample-g2.zstd.bin", "zstd"),
            ("sample-g2.rsb1.bin", "rsb1-plain"),
            ("sample-g2.rsb1-scrambled.bin", "rsb1-scrambled"),
        ):
            with self.subTest(name):
                c, container = chunk(name)
                self.assertEqual(container, kind)
                self.assertEqual(
                    [(p.local_names, p.upvalue_names) for p in c.protos],
                    [(p.local_names, p.upvalue_names) for p in raw.protos],
                )

    def test_scrambled_header_is_not_mistaken_for_raw(self):
        data = (FIX / "sample-g2.rsb1-scrambled.bin").read_bytes()
        self.assertNotEqual(data[:4], b"RSB1")
        self.assertIsNotNone(tool._unscramble_rsb1(data))


class Format(unittest.TestCase):
    def build_v14(self):
        # One proto using constant tags 10 (class shape) and 11 (double vector),
        # laid out as Bytecode/src/BytecodeBuilder.cpp writes them.
        strings = [b"Shape", b"x", b"m", b"hidden"]
        body = bytes([4, 0, 0, 0, 0]) + varint(0)  # maxstack, params, nups, vararg, flags, typesize
        body += varint(0)  # no code
        consts = bytes([3]) + varint(1) + bytes([3]) + varint(2) + bytes([3]) + varint(3)
        consts += bytes([10]) + varint(0) + bytes([0, 0]) + varint(1) + varint(1) + varint(1) + varint(2)
        consts += bytes([11]) + struct.pack("<4d", 1.0, 2.0, 3.0, 0.0)
        body += varint(5) + consts
        body += varint(0) + varint(0) + varint(0)  # child protos, linedefined, debugname
        body += bytes([0])  # no lineinfo
        body += bytes([1]) + varint(1) + varint(4) + varint(0) + varint(0) + bytes([0]) + varint(0)
        body += varint(0)  # feedback slots
        out = bytes([14, 3]) + varint(len(strings))
        for s in strings:
            out += varint(len(s)) + s
        out += bytes([0])  # userdata remapping terminator
        out += varint(1) + varint(len(body)) + body + varint(0)
        return out

    def test_class_shape_and_double_vector_constants(self):
        c = tool.parse_chunk(self.build_v14())
        self.assertEqual(c.proto_errors, 0)
        self.assertEqual(c.protos[0].local_names, ["hidden"])

    def test_bad_proto_is_isolated_in_v12_plus(self):
        data = bytearray(self.build_v14())
        data[data.index(bytes([11]) + struct.pack("<d", 1.0))] = 99  # unknown constant tag
        c = tool.parse_chunk(bytes(data))
        self.assertEqual((len(c.protos), c.proto_errors), (0, 1))


class Cli(unittest.TestCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tool.main([str(a) for a in args])
        return code, out.getvalue()

    def test_folder_report_and_json_without_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "dump"
            dump.mkdir()
            shutil.copy(FIX / "sample-g1.bin", dump / "a.bin")
            shutil.copy(FIX / "sample-g2.bin", dump / "b.bin")
            (dump / "broken.bin").write_bytes(b"\x0e\x03\xff")
            (dump / "notes.txt").write_text("ignored")
            report_path = Path(tmp) / "report.json"
            code, text = self.run_main(dump, "--json", report_path)
            self.assertEqual(code, 0)
            self.assertNotIn("amount", text)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertNotIn("samples", report)
            self.assertEqual(report["verdict"], "names-present")
            t = report["totals"]
            self.assertEqual((t["files"], t["scripts"], t["scriptsWithNames"]), (3, 2, 1))
            self.assertEqual((t["localNames"], t["upvalueNames"]), (17, 4))

    def test_stripped_verdict_and_samples_opt_in(self):
        code, text = self.run_main(FIX / "sample-g1.bin")
        self.assertEqual(code, 0)
        self.assertIn("real limit", text)
        _, text = self.run_main(FIX / "sample-g2.bin", "--samples", "3")
        self.assertIn("local: value", text)

    def test_no_readable_bytecode_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "x.bin").write_bytes(b"\x00compile error")
            code, _ = self.run_main(tmp)
            self.assertEqual(code, 2)


class FreshCompile(unittest.TestCase):
    def test_current_luau_compile_matches_fixture(self):
        compiler = shutil.which("luau-compile")
        if not compiler:
            self.skipTest("luau-compile not on PATH")
        data = subprocess.run(
            [compiler, "--binary", "-g2", str(FIX / "sample.luau")], capture_output=True, check=True
        ).stdout
        c = tool.parse_chunk(data)
        self.assertEqual(c.proto_errors, 0)
        self.assertEqual(sum(len(p.local_names) for p in c.protos), 17)


if __name__ == "__main__":
    unittest.main(verbosity=2)
