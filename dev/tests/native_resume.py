"""Native Exporter keeps earlier runs in the same folder (KeepPreviousRuns, RESUME block).

The runtime test runs the real RESUME block under the luau CLI with a fake file system; it is skipped when
`luau` is not on PATH. Run: python -I dev\\tests\\native_resume.py
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LUAU = ROOT / "Roblox scripts" / "Potassium Native Exporter.luau"
LUAU_COPY = ROOT / "dev" / "scripts" / "Potassium Native Exporter.luau"

HEAD = r'''
local fs = {}
function isFile(p) return fs[p] ~= nil end
function readFile(p) return fs[p] end
function writeFile(p, t) fs[p] = t end
task = { wait = function() end }
local function ser(v)
	if type(v) == "table" then
		local parts = {}
		for k, x in pairs(v) do parts[#parts + 1] = "[" .. ser(k) .. "]=" .. ser(x) end
		table.sort(parts)
		return "{" .. table.concat(parts, ",") .. "}"
	elseif type(v) == "string" then
		return string.format("%q", v)
	end
	return tostring(v)
end
local encode = ser
local decode = function(line) return assert((loadstring or load)("return " .. line))() end
'''

TEST = r'''
local R = "out"
local function rec(path, hash) return { robloxPath = path, className = "ModuleScript", bytecodeHash = hash } end
-- run 1 wrote A and two sibling scripts named B; the last line is torn
fs[R .. "/manifest.partial.jsonl"] = encode(rec("RS.A", "a1")) .. "\n" .. encode(rec("RS.B", "b1")) .. "\n" .. encode(rec("RS.B", "b2")) .. "\n{torn"
local carry = loadCarry(R, "manifest", decode, encode, scriptKey)
assert(#carry == 3, "carry " .. #carry)
assert(fs[R .. "/manifest.previous.jsonl"]:find("RS.A", 1, true), "carry not saved before the manifest is cleared")
-- run 2 sees only B: A is carried over, both old B records are replaced
local extra = unseenCarry(carry, { ["RS.B"] = true }, scriptKey)
assert(#extra == 1 and extra[1].robloxPath == "RS.A" and extra[1].carriedOver == true)
-- a run that crashed: previous holds A, B, B; partial holds only C
fs[R .. "/manifest.partial.jsonl"] = encode(rec("RS.C", "c1")) .. "\n"
carry = loadCarry(R, "manifest", decode, encode, scriptKey)
assert(#carry == 4, "crash carry " .. #carry)
-- the newer file wins per key
fs[R .. "/manifest.previous.jsonl"] = encode(rec("RS.A", "old")) .. "\n"
fs[R .. "/manifest.partial.jsonl"] = encode(rec("RS.A", "new")) .. "\n"
carry = loadCarry(R, "manifest", decode, encode, scriptKey)
assert(#carry == 1 and carry[1].bytecodeHash == "new")
-- remotes are keyed by class and path
assert(remoteKey({ robloxPath = "RS.R", className = "RemoteEvent" }) ~= remoteKey({ robloxPath = "RS.R", className = "RemoteFunction" }))
-- an empty folder starts empty; records without a path are skipped
fs = {}
assert(#loadCarry(R, "remotes", decode, encode, remoteKey) == 0 and fs[R .. "/remotes.previous.jsonl"] == "")
fs[R .. "/manifest.partial.jsonl"] = encode({ name = "x" }) .. "\n"
assert(#loadCarry(R, "manifest", decode, encode, scriptKey) == 0)
print("NATIVE_RESUME_OK")
'''


def resume_block(text):
    return text.split("-- RESUME-BEGIN")[1].split("-- RESUME-END")[0]


class NativeResumeStatic(unittest.TestCase):
    def test_copies_identical(self):
        self.assertEqual(LUAU.read_text(encoding="utf-8"), LUAU_COPY.read_text(encoding="utf-8"))

    def test_wiring(self):
        text = LUAU.read_text(encoding="utf-8")
        self.assertIn("KeepPreviousRuns = true", text)
        # the carry is saved before the manifest is cleared, and appended after both phases
        self.assertLess(text.index('loadCarry(CONFIG.OutputRoot, "manifest"'), text.index('writeFile(CONFIG.OutputRoot .. "/manifest.partial.jsonl", "")'))
        self.assertIn("unseenCarry(carriedScripts, seenScripts, scriptKey)", text)
        self.assertIn("unseenCarry(carriedRemotes, seenRemotes, remoteKey)", text)
        self.assertIn("seenScripts[fullName] = true", text)


class NativeResumeRuntime(unittest.TestCase):
    def test_resume_block_under_luau(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        block = resume_block(LUAU.read_text(encoding="utf-8")).replace("local function ", "function ")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.luau"
            path.write_text(HEAD + block + TEST, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("NATIVE_RESUME_OK", r.stdout, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
