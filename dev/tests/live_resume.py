"""Live agent continues in one folder per place (Resume, RESUME block) and the receiver reads that folder.

The runtime test runs the real RESUME block under the luau CLI with a fake file system; it is skipped when
`luau` is not on PATH. Run: python -I dev\\tests\\live_resume.py
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LUAU = ROOT / "Roblox scripts" / "Potassium Live.luau"
LUAU_COPY = ROOT / "dev" / "scripts" / "Potassium Live.luau"
sys.path.insert(0, str(ROOT / "dev" / "scripts"))
import potassium_live as live  # noqa: E402

HEAD = r'''
local fs = {}
function isfile(p) return fs[p] ~= nil end
function readfile(p) return fs[p] end
function writefile(p, t) fs[p] = t end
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
local R = "AHL Live/1"
local function rec(id, rev, path, hash, status, extra)
	local r = { liveId = id, rev = rev, robloxPath = path, className = "ModuleScript", bytecodeHash = hash, status = status or "decompiled", sourceFile = "sources/" .. hash .. ".luau" }
	for k, v in pairs(extra or {}) do r[k] = v end
	return r
end
fs[R .. "/manifest.partial.jsonl"] = table.concat({
	encode(rec(1, 1, "RS.A", "a1")),
	encode(rec(2, 1, "RS.B", "b1", "failed")),
	encode(rec(1, 2, "RS.A", "a2")),
	encode({ robloxPath = "RS.C", className = "LocalScript", status = "decompiled", bytecodeHash = "c1" }),
	encode(rec(3, 1, "RS.D", "d1")),
	encode(rec(4, 1, "RS.D", "d2")),
	"{torn",
}, "\n")
fs[R .. "/remotes.partial.jsonl"] = table.concat({
	encode({ robloxPath = "RS.R", className = "RemoteEvent" }),
	encode({ robloxPath = "RS.R", className = "RemoteEvent" }),
	encode({ robloxPath = "RS.R", className = "RemoteFunction" }),
}, "\n") .. "\n"
local scripts, remotes, maxId = loadCarry(R, decode, encode)
assert(#scripts == 5, "scripts " .. #scripts)
assert(maxId == 5, "maxId " .. maxId)
assert(scripts[1].liveId == 1 and scripts[1].rev == 2 and scripts[1].bytecodeHash == "a2", "latest rev wins")
for i, r in ipairs(scripts) do assert(r.index == i) end
assert(#remotes == 2, "remotes " .. #remotes)
-- the files were rewritten as the compacted carry
local lines = 0
for _ in string.gmatch(fs[R .. "/manifest.partial.jsonl"], "[^\n]+") do lines = lines + 1 end
assert(lines == 5, "rewritten lines " .. lines)
-- claims: by path and class, once each; duplicate siblings get their own entry
local a = claimCarried("RS.A", "ModuleScript")
assert(a and a.id == 1 and a.rev == 2 and a.hash == "a2")
assert(claimCarried("RS.A", "ModuleScript") == nil, "claimed twice")
assert(claimCarried("RS.C", "ModuleScript") == nil, "class must match")
assert(claimCarried("RS.C", "LocalScript").id == 5)
local d1, d2 = claimCarried("RS.D", "ModuleScript"), claimCarried("RS.D", "ModuleScript")
assert(d1.id == 3 and d2.id == 4)
-- remotes already known are not written again
assert(knownRemoteKeys[remoteKeyOf({ className = "RemoteEvent", robloxPath = "RS.R" })])
-- sources are reused by hash from this folder or the Native Exporter folder
fs["native/sources/n1.luau"] = "return 1"
assert(cachedSource("n1", { R, "native" }, 100) == "return 1")
assert(cachedSource("n1", { R, "native" }, 3) == nil, "oversized")
assert(cachedSource("../n1", { R, "native" }, 100) == nil, "unsafe hash")
assert(cachedSource(nil, { R }, 100) == nil)
-- empty folder
fs = {}
local s2, r2, m2 = loadCarry("AHL Live/2", decode, encode)
assert(#s2 == 0 and #r2 == 0 and m2 == 0 and fs["AHL Live/2/manifest.partial.jsonl"] == "")
print("LIVE_RESUME_OK")
'''


def resume_block(text):
    return text.split("-- RESUME-BEGIN")[1].split("-- RESUME-END")[0]


class LiveResumeStatic(unittest.TestCase):
    def test_copies_identical(self):
        self.assertEqual(LUAU.read_text(encoding="utf-8"), LUAU_COPY.read_text(encoding="utf-8"))

    def test_wiring(self):
        text = LUAU.read_text(encoding="utf-8")
        self.assertIn('Root = options.Root or ("AHL Live/" .. tostring(game.PlaceId)),', text)
        self.assertNotIn("tostring(os.time())),", text)
        self.assertIn("Resume = options.Resume ~= false", text)
        self.assertIn("claimCarried(robloxPath, instance.ClassName)", text)
        self.assertIn("cachedSource(hash, SOURCE_DIRS, CONFIG.MaxSourceBytes)", text)
        # a Resume=false run still starts empty
        self.assertIn('writefile(root .. "/manifest.partial.jsonl", "")', text)


class LiveResumeRuntime(unittest.TestCase):
    def test_resume_block_under_luau(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        block = resume_block(LUAU.read_text(encoding="utf-8"))
        block = block.replace("local function ", "function ").replace("local carriedByPath", "carriedByPath").replace("local knownRemoteKeys", "knownRemoteKeys")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.luau"
            path.write_text(HEAD + block + TEST, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("LIVE_RESUME_OK", r.stdout, r.stdout + r.stderr)


class ReceiverReadsCarriedFolder(unittest.TestCase):
    """A resumed folder: carried records first, then a new rev of a carried liveId and a new script."""

    def test_carried_and_new_revs_compact_to_one_record_per_script(self):
        def rec(live_id, rev, name, digest):
            return {"liveId": live_id, "rev": rev, "index": 0, "name": name, "className": "ModuleScript",
                    "robloxPath": f"ReplicatedStorage.{name}", "pathSegments": ["ReplicatedStorage", name],
                    "bytecodeHash": digest, "status": "decompiled", "sourceFile": f"sources/{digest}.luau"}

        with tempfile.TemporaryDirectory() as tmp:
            base, stage = Path(tmp) / "AHL Live" / "1", Path(tmp) / "out" / "_stage"
            (base / "sources").mkdir(parents=True)
            for digest in ("a1", "a2", "b1", "c1"):
                (base / "sources" / f"{digest}.luau").write_text("return 1\n", encoding="utf-8")
            carried = [rec(1, 2, "A", "a1"), rec(2, 1, "B", "b1")]  # rewritten carry from an earlier run
            this_run = [rec(1, 3, "A", "a2"), rec(3, 1, "C", "c1")]  # A changed, C is new; B not loaded now
            lines = carried + this_run
            (base / "manifest.partial.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
            (base / "remotes.partial.jsonl").write_text("", encoding="utf-8")
            scripts, _ = live.stage_input(base, stage)
            self.assertEqual([(r["name"], r["bytecodeHash"]) for r in scripts], [("A", "a2"), ("B", "b1"), ("C", "c1")])
            self.assertEqual([r["index"] for r in scripts], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
