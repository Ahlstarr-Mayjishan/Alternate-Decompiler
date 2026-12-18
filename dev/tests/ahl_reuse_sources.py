"""Potassium Decompiler.luau reuses sources decompiled in earlier runs of the same place (ReuseSources, REUSE block).

The runtime test runs the real REUSE block under the luau CLI with a fake file system; it is skipped when
`luau` is not on PATH. Run: python -I dev\\tests\\ahl_reuse_sources.py
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LUAU = ROOT / "Roblox scripts" / "Potassium Decompiler.luau"
LUAU_COPY = ROOT / "dev" / "Potassium Decompiler.luau"

HEAD = r'''
local fs, folders = {}, {}
game = { PlaceId = 42 }
CONFIG = { ReuseSources = true, SourceCacheRoot = "potassium_export_42_sources" }
api = {
	readfile = function(p) local t = fs[p]; if t == nil then error("missing " .. p) end; return t end,
	writefile = function(p, t) fs[p] = t end,
	makefolder = function(p) if folders[p] then error("exists") end; folders[p] = true end,
}
function failureText(v) return string.find(v, "failed to decompile", 1, true) ~= nil end
function validUtf8(v) return true end
'''

TEST = r'''
-- nothing cached yet
assert(readReusedSource("abc") == nil)
-- the exporter's own cache is written and read back
writeReusedSource("abc", "return 1")
assert(fs["potassium_export_42_sources/abc.luau"] == "return 1")
assert(readReusedSource("abc") == "return 1")
-- an existing folder (makefolder throws) does not stop later writes
writeReusedSource("def", "return 2")
assert(fs["potassium_export_42_sources/def.luau"] == "return 2")
-- Native Exporter and Live folders of the same place are read too
fs["potassium_native_decompile_42/sources/n1.luau"] = "return 3"
fs["AHL Live/42/sources/l1.luau"] = "return 4"
assert(readReusedSource("n1") == "return 3" and readReusedSource("l1") == "return 4")
-- failure text, empty files and unsafe hashes are never reused
fs["potassium_export_42_sources/bad.luau"] = "-- failed to decompile"
fs["potassium_export_42_sources/empty.luau"] = ""
assert(readReusedSource("bad") == nil and readReusedSource("empty") == nil)
assert(readReusedSource("../abc") == nil and readReusedSource(nil) == nil)
writeReusedSource("../x", "return 5")
assert(fs["potassium_export_42_sources/../x.luau"] == nil)
-- ReuseSources=false reads and writes nothing
CONFIG.ReuseSources = false
assert(readReusedSource("abc") == nil)
writeReusedSource("ghi", "return 6")
assert(fs["potassium_export_42_sources/ghi.luau"] == nil)
print("AHL_REUSE_OK")
'''


def reuse_block(text):
    return text.split("-- REUSE-BEGIN")[1].split("-- REUSE-END")[0]


class AhlReuseStatic(unittest.TestCase):
    def test_copies_identical(self):
        self.assertEqual(LUAU.read_text(encoding="utf-8"), LUAU_COPY.read_text(encoding="utf-8"))

    def test_wiring(self):
        text = LUAU.read_text(encoding="utf-8")
        self.assertIn("ReuseSources = options.ReuseSources ~= false", text)
        # reuse only when Script.Source is not readable, before any decompile attempt
        self.assertLess(text.index("readReusedSource(hash)"), text.index("pcall(api.decompile, instance)"))
        # the cache is written after the privacy scrub, never raw decompiler output
        self.assertLess(text.index("source = privacySource(source)"), text.index("writeReusedSource(hash, source)"))


class AhlReuseRuntime(unittest.TestCase):
    def test_reuse_block_under_luau(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        block = reuse_block(LUAU.read_text(encoding="utf-8")).replace("local function ", "function ")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.luau"
            path.write_text(HEAD + block + TEST, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("AHL_REUSE_OK", r.stdout, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
