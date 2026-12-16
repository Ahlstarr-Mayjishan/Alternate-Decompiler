"""luau_roundtrip.py: score decompiled Luau by recompiling it and comparing bytecode.

Run: python -I -B dev/tests/luau_roundtrip.py
Fixtures: dev/tests/fixtures/roundtrip (rebuild with make_fixtures.py there).
Most tests use the committed .bin files and need no compiler. The tests that
compile need luau-compile on PATH or in LUAU_COMPILE and are skipped otherwise.
"""
import contextlib
import importlib.util
import io
import json
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "roundtrip"
NAMES_FIX = ROOT / "tests" / "fixtures" / "bytecode-names"
sys.path.insert(0, str(ROOT / "scripts"))

spec = importlib.util.spec_from_file_location("luau_roundtrip", ROOT / "scripts" / "luau_roundtrip.py")
rt = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = rt
spec.loader.exec_module(rt)

try:
    COMPILER = rt.find_compiler()
except rt.CompilerMissing:
    COMPILER = None


def load(name, encoded=False):
    return rt.parse((FIX / name).read_bytes(), roblox_encoded=encoded)


def roblox_encode(data):
    """Apply the Roblox client opcode encoding (op * 227) to every instruction, not AUX words."""
    chunk = rt.parse(data, roblox_encoded=False)
    out = bytearray(data)
    for p in chunk.protos:  # each proto's code block is found by its bytes
        blob = struct.pack(f"<{len(p.code)}I", *p.code)
        at = out.find(blob)
        assert at >= 0
        i = 0
        while i < len(p.code):
            op = p.code[i] & 0xFF
            out[at + 4 * i] = (op * 227) & 0xFF
            i += 2 if op in rt.AUX_OPS else 1
    return bytes(out)


def function(result, name):
    return next(f for f in result["functions"] if f["name"] == name)


class Parse(unittest.TestCase):
    def test_tokens_keep_names_and_constants_not_registers(self):
        c = load("sample.bin")
        self.assertEqual(c.version, 14)
        self.assertEqual(c.decode_key, 1)
        main = c.protos[c.main].tokens
        for tok in ("imp:game", "nc:GetService", "k:Players", "gk:PlayerAdded", "nc:Connect", "ret"):
            self.assertIn(tok, main)
        damage = next(p for p in c.protos if p.name == "damage")
        self.assertEqual(damage.num_params, 2)
        self.assertIn("gk:Health", damage.tokens)
        self.assertIn("sk:Health", damage.tokens)
        self.assertFalse(any(t.startswith("move") for p in c.protos for t in p.tokens))

    def test_roblox_encoded_opcodes_are_detected(self):
        raw = (FIX / "sample.bin").read_bytes()
        enc = roblox_encode(raw)
        self.assertNotEqual(raw, enc)
        plain, decoded = rt.parse(raw), rt.parse(enc)
        self.assertEqual(decoded.decode_key, 203)
        self.assertEqual([p.tokens for p in plain.protos], [p.tokens for p in decoded.protos])
        self.assertEqual(rt.compare(plain, decoded)["score"], 1.0)

    def test_containers_from_the_names_audit_fixtures(self):
        plain = rt.parse((NAMES_FIX / "sample-g2.bin").read_bytes())
        have_zstd = bool(sys.modules["bytecode_names_audit"]._zstd_backend())
        for name in ("sample-g2.rsb1.bin", "sample-g2.rsb1-scrambled.bin", "sample-g1.bin", "sample-g2-types.bin"):
            with self.subTest(name):
                if "rsb1" in name and not have_zstd:
                    self.skipTest("no zstd backend (Python 3.14+, zstandard, or libzstd)")
                other = rt.parse((NAMES_FIX / name).read_bytes())
                self.assertEqual(rt.compare(plain, other)["score"], 1.0)

    def test_garbage_is_a_decode_error(self):
        with self.assertRaises(rt.DecodeError):
            rt.parse(b"\x06\x03garbage")


class Compare(unittest.TestCase):
    def setUp(self):
        self.orig = load("sample.bin")

    def test_same_behaviour_with_other_names_and_opt_level_is_exact(self):
        for name in ("sample-renamed.bin", "sample.bin"):
            with self.subTest(name):
                res = rt.compare(self.orig, load(name))
                self.assertEqual(res["score"], 1.0)
                self.assertEqual(res["counts"]["exact"], len(self.orig.protos))

    def test_inverted_condition_is_caught_in_the_right_function(self):
        res = rt.compare(self.orig, load("sample-inverted.bin"))
        self.assertLess(res["score"], 1.0)
        self.assertLess(function(res, "loop")["score"], 1.0)
        self.assertEqual(function(res, "damage")["score"], 1.0)

    def test_swapped_comparison_is_caught(self):
        res = rt.compare(self.orig, load("sample-swapped.bin"))
        self.assertLess(function(res, "damage")["score"], 1.0)
        self.assertEqual(function(res, "loop")["score"], 1.0)

    def test_missing_function_scores_zero(self):
        cand = load("sample.bin")
        main = cand.protos[cand.main]
        main.children = main.children[:-1]  # drop the PlayerAdded callback
        res = rt.compare(self.orig, cand)
        self.assertEqual(res["counts"]["far"], 1)
        self.assertLess(res["score"], 1.0)

    def test_buckets(self):
        self.assertEqual([rt.bucket(s) for s in (1.0, 0.95, 0.7, 0.1)], ["exact", "close", "differs", "far"])


class ExportFolder(unittest.TestCase):
    """score_export and write_best with compile_source stubbed by fixtures."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="roundtrip-test-"))
        self.export = self.tmp / "export"
        (self.export / "sources").mkdir(parents=True)
        (self.export / "bytecode").mkdir()
        (self.export / "bytecode" / "abc.bin").write_bytes((FIX / "sample.bin").read_bytes())
        (self.export / "sources" / "abc.luau").write_bytes((FIX / "sample-inverted.luau").read_bytes())
        rec = {
            "name": "Module",
            "robloxPath": "ReplicatedStorage.Module",
            "sourceFile": "sources/abc.luau",
            "bytecodeFile": "bytecode/abc.bin",
            "bytecodeRobloxEncoded": False,
            "decompiler": "potassium",
            "status": "decompiled",
        }
        lines = [json.dumps(rec), json.dumps({**rec, "robloxPath": "Workspace.NoBytecode", "bytecodeFile": None})]
        (self.export / "manifest.partial.jsonl").write_text("\n".join(lines) + "\n", "utf-8")
        (self.export / "manifest.json").write_text('{"format": "potassium-native-export"}', "utf-8")
        self.alt = self.tmp / "tovek"
        self.alt.mkdir()
        (self.alt / "abc.luau").write_bytes((FIX / "sample-renamed.luau").read_bytes())
        by_source = {(FIX / f"{n}.luau").read_bytes(): (FIX / f"{n}.bin").read_bytes()
                     for n in ("sample", "sample-renamed", "sample-inverted", "sample-swapped")}  # fmt: skip
        self._real = rt.compile_source
        rt.compile_source = lambda compiler, source, level: (by_source.get(source), None if source in by_source else "compile-error: stub")

    def tearDown(self):
        rt.compile_source = self._real
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_alt_wins_and_best_folder_points_to_it(self):
        before = sorted((p.relative_to(self.export), p.read_bytes()) for p in self.export.rglob("*") if p.is_file())
        report = rt.score_export(self.export, Path("stub"), [("tovek", self.alt)])
        self.assertEqual(report["totals"]["scored"], 1)
        self.assertEqual(report["totals"]["noBytecode"], 1)
        self.assertEqual(report["totals"]["altBeatsPrimary"], 1)
        script = report["scripts"][0]
        self.assertEqual(script["best"], "tovek")
        self.assertEqual(script["bestScore"], 1.0)
        out = self.tmp / "best"
        self.assertEqual(rt.write_best(self.export, report, [("tovek", self.alt)], out), 1)
        recs = [json.loads(line) for line in (out / "manifest.partial.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual(recs[0]["decompiler"], "tovek")
        self.assertEqual((out / recs[0]["sourceFile"]).read_bytes(), (FIX / "sample-renamed.luau").read_bytes())
        self.assertTrue((out / "bytecode" / "abc.bin").is_file())
        after = sorted((p.relative_to(self.export), p.read_bytes()) for p in self.export.rglob("*") if p.is_file())
        self.assertEqual(before, after, "the input export must not change")

    def test_compile_error_scores_zero(self):
        (self.export / "sources" / "abc.luau").write_text("local x = ", "utf-8")
        report = rt.score_export(self.export, Path("stub"), [])
        cand = report["scripts"][0]["candidates"][0]
        self.assertEqual(cand["score"], 0.0)
        self.assertTrue(cand["error"].startswith("compile-error"))

    def test_unsafe_paths_are_ignored(self):
        recs = [json.loads(x) for x in (self.export / "manifest.partial.jsonl").read_text("utf-8").splitlines()]
        recs[0]["bytecodeFile"] = "../outside.bin"
        (self.export / "manifest.partial.jsonl").write_text("\n".join(map(json.dumps, recs)), "utf-8")
        report = rt.score_export(self.export, Path("stub"), [])
        self.assertEqual(report["totals"].get("scored", 0), 0)

    def test_cli_prints_counts_only(self):
        buf = io.StringIO()
        real_find = rt.find_compiler
        rt.find_compiler = lambda explicit=None: Path("stub")
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                code = rt.main(["export", str(self.export), "--alt", f"tovek={self.alt}"])
        finally:
            rt.find_compiler = real_find
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("scored: 1", text)
        self.assertNotIn("ReplicatedStorage", text)
        self.assertTrue((self.export / "roundtrip.json").is_file())


def with_userdata_type(data, type_name, param_tag_from, param_tag_to):
    """Register one tagged userdata type in the header and retag one parameter."""
    r = rt.Reader(data)
    assert r.u8() == 14 and r.u8() == 3
    strings = [r.take(r.varint()) for _ in range(r.varint())]
    ref = strings.index(type_name.encode()) + 1
    assert data[r.pos] == 0  # empty userdata remap list
    head, tail = data[: r.pos], data[r.pos :]
    sig = bytes([5, 2, param_tag_from, 3])  # function(userdata?, string)
    assert tail.count(sig) == 1
    tail = tail.replace(sig, bytes([5, 2, param_tag_to, 3]))
    return head + bytes([1, ref]) + tail  # index 0 + 1, name ref; then the old terminator


class Types(unittest.TestCase):
    def test_parameter_and_local_types(self):
        c = load("typed.bin")
        add = next(p for p in c.protos if p.name == "add")
        greet = next(p for p in c.protos if p.name == "greet")
        self.assertEqual(add.types.params, ["number", "number"])
        self.assertEqual(add.types.locals, ["number"])
        self.assertEqual(greet.types.params, ["userdata?", "string"])
        self.assertIsNone(load("sample.bin").protos[0].types)

    def test_tagged_userdata_gets_its_name(self):
        data = with_userdata_type((FIX / "typed.bin").read_bytes(), "Vector3", 0x87, 0xC0)
        greet = next(p for p in rt.parse(data).protos if p.name == "greet")
        self.assertEqual(greet.types.params, ["Vector3?", "string"])

    def test_types_command(self):
        buf = io.StringIO()
        out = Path(tempfile.mkdtemp(prefix="roundtrip-types-")) / "types.json"
        with contextlib.redirect_stdout(buf):
            self.assertEqual(rt.main(["types", str(FIX / "typed.bin"), str(FIX / "sample.bin"), "--json", str(out)]), 0)
        report = json.loads(out.read_text("utf-8"))
        self.assertEqual(report["totals"]["scriptsWithTypes"], 1)
        self.assertEqual(report["totals"]["functionsWithTypes"], 2)
        self.assertEqual(report["types"]["number"], 3)
        self.assertIn("functionsWithTypes: 2", buf.getvalue())
        self.assertNotIn("greet", buf.getvalue())
        shutil.rmtree(out.parent, ignore_errors=True)


@unittest.skipUnless(COMPILER, "luau-compile not found")
class WithCompiler(unittest.TestCase):
    def test_check_source_round_trips(self):
        orig = load("sample.bin")
        self.assertEqual(rt.check_source(orig, COMPILER, (FIX / "sample-renamed.luau").read_bytes())["score"], 1.0)
        self.assertLess(rt.check_source(orig, COMPILER, (FIX / "sample-swapped.luau").read_bytes())["score"], 1.0)

    def test_o2_original_matches_its_source(self):
        orig = load("sample-O2.bin")
        res = rt.check_source(orig, COMPILER, (FIX / "sample.luau").read_bytes())
        self.assertEqual(res["score"], 1.0)
        self.assertEqual(res["optLevel"], 2)

    def test_syntax_error(self):
        res = rt.check_source(load("sample.bin"), COMPILER, b"local x = ")
        self.assertEqual(res["score"], 0.0)
        self.assertTrue(res["error"].startswith("compile-error"))

    def test_pick_names_the_better_candidate(self):
        res = rt.pick(load("sample.bin"), COMPILER, [
            ("a", (FIX / "sample-inverted.luau").read_bytes()),
            ("b", (FIX / "sample-renamed.luau").read_bytes()),
        ])  # fmt: skip
        self.assertEqual(res["best"], "b")


if __name__ == "__main__":
    unittest.main(verbosity=2)
