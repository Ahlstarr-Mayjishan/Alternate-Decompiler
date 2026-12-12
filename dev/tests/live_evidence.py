"""Persisted live evidence: agent contract, receiver compaction/rebuild, analyzer fusion, MCP sweep.
No executor, game or network. Run: python -I -B dev/tests/live_evidence.py"""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


probe_tests = load("live_probe_tests", HERE / "live_probe.py")
ref, live_probe, build_fixture = probe_tests.ref, probe_tests.live_probe, probe_tests.build_fixture
live = probe_tests.potassium_live
LUAU, LUAU_COPY = probe_tests.LUAU, probe_tests.LUAU_COPY

ACTION = "ReplicatedStorage/Remotes/Action"


def shape(path, direction, count, arities, types, cls="RemoteEvent"):
    return {"kind": "argShape", "path": path, "className": cls, "direction": direction, "count": count,
            "arities": arities, "types": types, "session": "s1"}


class CompactionTests(unittest.TestCase):
    def test_union_sum_and_determinism(self):
        records = [
            shape(ACTION, "S->C", 2, [2], ["string", "number"]),
            shape(ACTION, "S->C", 3, [3, 2], ["string", "nil", "Instance:Part"]),
            shape(ACTION, "C->S", 1, [1], ["Vector3"]),
            shape("Players/<Account>/PlayerGui/R", "S->C", 1, [0], []),
        ]
        out = live.compact_evidence(records)
        row = next(r for r in out if r["path"] == ACTION and r["direction"] == "S->C")
        self.assertEqual((row["count"], row["arities"], row["types"]), (5, [2, 3], ["string", "nil|number", "Instance:Part"]))
        self.assertEqual([r["path"] for r in out], sorted(r["path"] for r in out))
        self.assertEqual(json.dumps(out), json.dumps(live.compact_evidence(list(reversed(records)))))
        self.assertEqual(out, live.compact_evidence(out))  # idempotent: carried evidence merges again unchanged
        self.assertIn("Players/<Account>/PlayerGui/R", [r["path"] for r in out])  # agent-masked path survives untouched

    def test_cap_keeps_busiest_and_rejects_junk(self):
        records = [shape(f"ReplicatedStorage/R{i:03d}", "S->C", i + 1, [1], ["string"]) for i in range(260)]
        records += [{"path": "x", "direction": "sideways", "count": 1}, {"path": "", "direction": "S->C", "count": 1},
                    shape("ReplicatedStorage/Bad", "S->C", 1, [1], ["str ing", "a" * 99, 5])]
        out = live.compact_evidence(records)
        self.assertEqual(len(out), 200)
        self.assertNotIn("ReplicatedStorage/R000", [r["path"] for r in out])
        self.assertIn("ReplicatedStorage/R259", [r["path"] for r in out])
        bad = [r for r in out if r["path"] == "ReplicatedStorage/Bad"]
        self.assertTrue(all(r["types"] == ["nil", "nil", "nil"] for r in bad))

    def test_stage_writes_deterministic_file_and_signature_tracks_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, stage = Path(tmp) / "live", Path(tmp) / "stage"
            folder.mkdir()
            (folder / "manifest.partial.jsonl").write_text("", encoding="utf-8")
            (folder / "remotes.partial.jsonl").write_text("", encoding="utf-8")
            before = live.signature(folder)
            lines = [shape(ACTION, "S->C", 1, [1], ["string"]), shape(ACTION, "S->C", 1, [1], ["number"])]
            (folder / "evidence.partial.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
            self.assertNotEqual(before, live.signature(folder))
            live.stage_input(folder, stage)
            first = (stage / "live-evidence.json").read_bytes()
            live.stage_input(folder, stage)
            self.assertEqual(first, (stage / "live-evidence.json").read_bytes())
            self.assertEqual(json.loads(first)["argShapes"][0]["types"], ["number|string"])
            self.assertNotIn(b"session", first)


class ReceiverEvidenceTests(unittest.TestCase):
    def test_evidence_growth_triggers_update_generation_and_carries_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, out = Path(tmp) / "AHL Live" / "g", Path(tmp) / "out"
            (base / "sources").mkdir(parents=True)
            out.mkdir()
            (base / "manifest.json").write_text(json.dumps({"live": True, "placeId": 7, "session": "aaaa1111"}), encoding="utf-8")
            (base / "sources" / "A.luau").write_text("return 1\n", encoding="utf-8")
            record = {"liveId": 1, "rev": 1, "index": 1, "name": "A", "className": "ModuleScript", "robloxPath": "ReplicatedStorage.A",
                      "pathSegments": ["ReplicatedStorage", "A"], "status": "decompiled", "sourceFile": "sources/A.luau"}
            (base / "manifest.partial.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
            (base / "remotes.partial.jsonl").write_text("", encoding="utf-8")
            (base / "live-status.json").write_text(json.dumps({"seq": 1, "session": "aaaa1111", "placeId": 7, "phase": "steady"}), encoding="utf-8")
            original, builds = live.run_exe, []

            def fake_exe(exe, args, log, capture=None):
                if args[0] == "--convert-native":
                    Path(args[3]).mkdir(parents=True)
                    builds.append(Path(args[2]) / "live-evidence.json")
                    builds[-1] = json.loads(builds[-1].read_text(encoding="utf-8"))
                return True

            live.run_exe = fake_exe
            try:
                rx = live.LiveReceiver(base, out, "exe", 5, 1.0, 15.0, lambda m: None)
                now = 100.0
                steps = []
                for _ in range(6):
                    now += 0.5
                    steps.append(rx.step(now))
                self.assertEqual(len(builds), 1)
                self.assertEqual(builds[0], {"argShapes": []})
                (base / "evidence.partial.jsonl").write_text(json.dumps(shape(ACTION, "S->C", 4, [1], ["string"])) + "\n", encoding="utf-8")
                for _ in range(6):
                    now += 0.5
                    steps.append(rx.step(now))
                self.assertEqual(len(builds), 2)
                self.assertEqual(builds[1]["argShapes"][0]["count"], 4)
                status = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
                self.assertEqual((status["reason"], status["liveEvidence"]), ("update", 1))
                # New session of the same place: the old evidence is carried, new evidence merges on top.
                (base / "manifest.json").write_text(json.dumps({"live": True, "placeId": 7, "session": "bbbb2222"}), encoding="utf-8")
                (base / "live-status.json").write_text(json.dumps({"seq": 1, "session": "bbbb2222", "placeId": 7, "phase": "steady"}), encoding="utf-8")
                (base / "manifest.partial.jsonl").write_text(json.dumps(record) + "\n" + json.dumps(dict(record, liveId=2, index=2)) + "\n", encoding="utf-8")
                (base / "evidence.partial.jsonl").write_text(json.dumps(shape(ACTION, "S->C", 1, [2], ["number", "number"])) + "\n", encoding="utf-8")
                for _ in range(40):
                    now += 0.5
                    rx.step(now)
                merged = builds[-1]["argShapes"][0]
                self.assertEqual((merged["count"], merged["arities"], merged["types"]), (5, [1, 2], ["number|string", "number"]))
            finally:
                live.run_exe = original


class AnalyzerFusionTests(unittest.TestCase):
    def graph(self, root):
        return json.loads((root / "_ref" / "graph.json").read_text(encoding="utf-8"))

    def test_fusion_adds_types_without_touching_resolution_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = build_fixture(Path(tmp) / "plain")
            # evidence is found in the receiver's `_stage` sibling while a `gen-*` is analysed, and in the gen itself afterwards
            gen = Path(tmp) / "out" / "gen-000001"
            gen.parent.mkdir()
            shutil.copytree(plain, gen)
            shutil.rmtree(gen / "_ref")
            stage = gen.parent / "_stage"
            stage.mkdir()
            evidence = {"argShapes": [
                shape(ACTION, "S->C", 3, [2], ["string", "number"]),
                shape(ACTION, "C->S", 2, [2], ["string|nil", "Vector3"]),
                shape("ReplicatedStorage/Remotes/Nowhere", "S->C", 1, [0], []),
            ]}
            (stage / "live-evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
            ref.run(gen)
            base_graph, graph = self.graph(plain), self.graph(gen)
            for key in ("remote", "require", "remoteBreakdown", "files", "availableSources"):
                self.assertEqual(base_graph["stats"][key], graph["stats"][key], key)
            self.assertEqual(base_graph["edges"], graph["edges"])
            self.assertEqual(graph["stats"]["liveEvidence"], 1)  # unmatched remote ignored
            self.assertEqual(base_graph["stats"]["liveEvidence"], 0)
            spy = next(p for p in graph["protocol"] if p["logicalPath"].endswith("Remotes/Action"))["liveSpy"]
            self.assertEqual(spy["observedArgTypes"], ["string|nil", "Vector3"])
            self.assertEqual(spy["observedListenerArgTypes"], ["string", "number"])
            self.assertEqual(spy["liveShape"]["evidence"], "observed-live-shape")
            self.assertEqual(graph["mechanics"]["gameContext"]["liveArgShapes"][0]["path"], ACTION)
            self.assertEqual(graph == self.graph(gen), True)
            entry = next(e for e in graph["interactionSurface"]["entrypoints"] if e["logicalPath"].endswith("Remotes/Action"))
            self.assertIn("string|nil, Vector3", entry["callExpr"])
            protocol_md = (gen / "_ref" / "PROTOCOL.md").read_text(encoding="utf-8")
            self.assertIn("S->C OnClientEvent(string, number)", protocol_md)
            self.assertIn("src `OO`", protocol_md)

    def test_gen_snapshot_wins_and_bad_files_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_fixture(Path(tmp) / "x")
            (root / "live-evidence.json").write_text("{not json", encoding="utf-8")
            shutil.rmtree(root / "_ref")
            ref.run(root)
            self.assertEqual(self.graph(root)["stats"]["liveEvidence"], 0)


class SweepAndAgentContractTests(probe_tests.Base):
    def test_live_watch_all_summarises_top_40_with_totals(self):
        rows = [{"path": f"ReplicatedStorage/R{i:02d}", "className": "RemoteEvent", "count": i + 1, "arities": [1], "types": ["string"]} for i in range(60)]
        agent = self.start_agent({"watch": lambda a: {"result": {"seconds": a["seconds"], "discovered": 70, "connected": 60, "truncated": False,
                                                                  "evidenceLines": 60, "targets": rows}}})
        holder = self.holder()
        result = live_probe.dispatch("live_watch", holder, holder.index, {"remote": "*", "seconds": 99})
        self.assertTrue(result["ok"])
        sent = agent.seen[0]["args"]
        self.assertEqual((sent["targets"], sent["seconds"], sent["max"]), ("all", 30, 400))
        self.assertEqual((len(result["top"]), result["top"][0]["path"], result["active"], result["totalCalls"]), (40, "ReplicatedStorage/R59", 60, sum(range(1, 61))))
        self.assertEqual((result["discovered"], result["connected"], result["evidenceLines"]), (70, 60, 60))
        rows.append({"path": "Players/RealName/PlayerGui/Gui/Remote", "className": "RemoteEvent", "count": 999, "arities": [0], "types": []})
        masked = live_probe.dispatch("live_watch", holder, holder.index, {"remote": "*"})
        self.assertEqual(masked["top"][0]["path"], "Players/<Account>/PlayerGui/Gui/Remote")
        again = live_probe.dispatch("live_watch", holder, holder.index, {"targets": "all"})
        self.assertEqual(again["mode"], "all")

    def test_watch_timeout_not_clamped_below_sweep_window(self):
        self.assertGreater(live_probe.MAX_TIMEOUT, 30 + 12 - 1)
        sent = []
        original = live_probe.ProbeChannel.send
        live_probe.ProbeChannel.send = lambda self, kind, args=None, timeout=0: sent.append(timeout) or {"ok": True, "result": {"targets": []}}
        try:
            self.start_agent({})
            holder = self.holder()
            live_probe.dispatch("live_watch", holder, holder.index, {"remote": "*", "seconds": 25})
        finally:
            live_probe.ProbeChannel.send = original
        self.assertTrue(sent and sent[0] > 25 and min(sent[0], live_probe.MAX_TIMEOUT) > 25)

    def test_live_status_reports_evidence_count(self):
        self.write_status(liveEvidence=7)
        holder = self.holder()
        self.assertEqual(mcp_status(holder)["liveEvidence"], 7)

    def test_outgoing_summary_and_cs_records_compact(self):
        summary = {}
        result = {"outgoingHook": "restored", "outgoingNote": "outgoing hook restored",
                  "targets": [{"outgoing": {"count": 3}}, {"outgoing": {"count": 0}}, {"count": 1}]}
        live_probe._outgoing_summary(summary, result, True)
        self.assertEqual((summary["outgoingSupported"], summary["outgoingHook"], summary["outgoingRemotes"], summary["totalOutgoingCalls"]),
                         (True, "restored", 1, 3))
        bad = {}
        live_probe._outgoing_summary(bad, {"outgoingNote": "outgoing: unsupported (hookmetamethod/getnamecallmethod/newcclosure missing)"}, True)
        self.assertFalse(bad["outgoingSupported"])
        off = {}
        live_probe._outgoing_summary(off, result, False)
        self.assertEqual(off, {})
        fn = shape(ACTION + "Fn", "C->S", 2, [1, 2], ["string", "Instance:Part"], cls="RemoteFunction")
        out = live.compact_evidence([fn, shape(ACTION, "C->S", 1, [1], ["Vector3"])])
        self.assertEqual({r["direction"] for r in out}, {"C->S"})
        self.assertEqual(next(r for r in out if r["path"].endswith("Fn"))["types"], ["string", "Instance:Part"])

    def test_outgoing_hook_harness(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        text = LUAU.read_text(encoding="utf-8")
        block = text.split("-- OUTGOING-HOOK-BEGIN")[1].split("-- OUTGOING-HOOK-END")[0]
        script = HARNESS_HEAD + block + HARNESS_BODY
        with tempfile.TemporaryDirectory(prefix="outhook-") as d:
            path = Path(d) / "t.luau"
            path.write_text(script, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OUTGOING_OK", r.stdout)

    def run_observer_harness(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        text = LUAU.read_text(encoding="utf-8")
        evidence = text.split("-- EVIDENCE-BEGIN")[1].split("-- EVIDENCE-END")[0]
        observe = text.split("-- OBSERVE-BEGIN")[1].split("-- OBSERVE-END")[0]
        script = OBSERVE_HEAD + evidence + observe + OBSERVE_BODY
        with tempfile.TemporaryDirectory(prefix="observe-") as d:
            path = Path(d) / "t.luau"
            path.write_text(script, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OBSERVE_OK", r.stdout)
        return r.stdout

    def test_observer_harness_guard_flush_and_delta_compaction(self):
        out = self.run_observer_harness()
        lines = [json.loads(l[5:]) for l in out.splitlines() if l.startswith("LINE ")]
        fired = int(next(l for l in out.splitlines() if l.startswith("FIRED "))[6:])
        self.assertEqual(len(lines), 4)  # new tag, new tag, 300 s re-line, forced final line; nothing else
        self.assertTrue(all(l["direction"] == "S->C" and l["path"] == "ReplicatedStorage/Remotes/Action" for l in lines))
        merged = live.compact_evidence(lines)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["count"], fired)  # delta lines sum to every event the handler saw
        self.assertEqual(merged[0]["arities"], [1, 2])
        self.assertEqual(merged[0]["types"], ["boolean|string", "number"])
        self.assertNotIn("session", json.dumps(merged))

    def test_agent_contract(self):
        text = LUAU.read_text(encoding="utf-8")
        self.assertEqual(text, LUAU_COPY.read_text(encoding="utf-8"))
        self.assertNotIn("\r", text)
        for needle in ('targets == "all"', "evidence.partial.jsonl", '"S->C"', '"C->S"', "appendfile", "capBytes = 2 * 1024 * 1024",
                       "maskText(safeJsonString(path, 400))", "OUTGOING-HOOK-BEGIN", "checkcaller()", "table.pack(...)", "ctx.original(self, ...)", "CORE_ROOTS[service.Name]", "RobloxReplicatedStorage", "clampInt(args.seconds, 1, sweep and 30 or 15", "OBSERVE-BEGIN", "EVIDENCE-BEGIN", "OBSERVE.check(instance)", "skippedNoListener = skippedNoListener", "PROBES.observe", "options.Observe == true", "getconnections"):
            self.assertIn(needle, text)


HARNESS_HEAD = """
local EVIDENCE = { }
function EVIDENCE.new() return { count = 0, arities = {}, types = {} } end
function EVIDENCE.note(ev, packed)
	ev.count += 1
	table.insert(ev.arities, packed.n)
	for i = 1, packed.n do ev.types[i] = typeof(packed[i]) end
end
local currentMethod = "FireServer"
local callerIsOurs = false
function getnamecallmethod() return currentMethod end
function checkcaller() return callerIsOurs end
"""

HARNESS_BODY = """
local remote, other = {}, {}
local rec = OUTGOING.newRecord()
local seen
local ctx = { active = true, byRemote = { [remote] = rec } }
ctx.original = function(self, ...)
	seen = table.pack(...)
	return "r1", nil, "r3", nil
end
local hook = OUTGOING.makeHook(ctx)

-- trailing nils pass through exactly; return values (with nil holes) are returned unchanged
local a, b, c, d = hook(remote, 1, nil, "x", nil, nil)
assert(seen.n == 5 and seen[1] == 1 and seen[2] == nil and seen[3] == "x", "args altered")
assert(a == "r1" and b == nil and c == "r3" and d == nil, "returns altered")
assert(rec.count == 1 and rec.ev.arities[1] == 5 and rec.ev.types[3] == "string", "not recorded")

-- other remote / other method: no record
hook(other, 1)
currentMethod = "FireClient"
hook(remote, 1)
assert(rec.count == 1, "wrong method or remote recorded")
currentMethod = "InvokeServer"
hook(remote)
assert(rec.count == 2, "InvokeServer not recorded")

-- checkcaller: our own calls are passed through but not recorded
callerIsOurs = true
hook(remote, 9)
callerIsOurs = false
assert(rec.count == 2 and seen.n == 1 and seen[1] == 9, "checkcaller call recorded or dropped")

-- recording failure never reaches the caller and the original still runs
local realNote = EVIDENCE.note
EVIDENCE.note = function() error("boom") end
seen = nil
hook(remote, 4, nil)
assert(seen and seen.n == 2, "original skipped after recorder error")
EVIDENCE.note = realNote

-- inactive flag: pure pass-through
ctx.active = false
local before = rec.count
hook(remote, 1)
assert(rec.count == before and seen.n == 1, "inactive hook recorded")

-- an error in the original propagates untouched
ctx.original = function() error("orig", 0) end
local ok, err = pcall(hook, remote, 1)
assert(not ok and err == "orig", "original error altered")

-- restore through a fake hookmetamethod
local installed
local function hookmetamethod(obj, name, fn)
	local prev = installed
	installed = fn
	return prev or function() end
end
local orig = hookmetamethod(nil, "__namecall", hook)
assert(installed == hook and type(orig) == "function")
assert(pcall(hookmetamethod, nil, "__namecall", orig) and installed == orig, "restore failed")
print("OUTGOING_OK")
"""


OBSERVE_HEAD = """
local root = "AHL Live/test"
local session = "s1"
local function try(fn, ...) local ok, a = pcall(fn, ...) if ok then return a end return nil end
local function safeJsonString(v) return tostring(v or "") end
local function maskText(t) return t end
local fs = {}
function isfile(p) return fs[p] ~= nil end
function readfile(p) return fs[p] end
function appendfile(p, t) fs[p] = (fs[p] or "") .. t end
local function encode(v)
	local t = type(v)
	if t == "string" then return '"' .. v .. '"' end
	if t == "number" or t == "boolean" then return tostring(v) end
	if t ~= "table" then return "null" end
	if #v > 0 or next(v) == nil then
		local out = {}
		for i, x in ipairs(v) do out[i] = encode(x) end
		return "[" .. table.concat(out, ",") .. "]"
	end
	local keys = {}
	for k in pairs(v) do table.insert(keys, k) end
	table.sort(keys)
	local out = {}
	for _, k in ipairs(keys) do table.insert(out, encode(k) .. ":" .. encode(v[k])) end
	return "{" .. table.concat(out, ",") .. "}"
end
local HttpService = { JSONEncode = function(_, v) return encode(v) end }
local state = { stopped = false }
local watchActive = false
local knownRemotes = {}
local function refreshPlayerNames() end
local function maskedPath(i) return i.path end
task = { wait = function() end }
local function newSignal()
	local signal = { conns = {} }
	function signal:Connect(fn)
		local conn = { fn = fn }
		function conn:Disconnect()
			local at = table.find(signal.conns, conn)
			if at then table.remove(signal.conns, at) end
		end
		table.insert(signal.conns, conn)
		return conn
	end
	return signal
end
local function fire(signal, ...)
	for _, conn in ipairs(table.clone(signal.conns)) do conn.fn(...) end
end
local realGetconnections = function(signal) return table.clone(signal.conns) end
getconnections = realGetconnections
local function newRemote(path)
	return { ClassName = "RemoteEvent", path = path, Parent = {}, OnClientEvent = newSignal() }
end
"""

OBSERVE_BODY = """
local now = 0
OBSERVE.clock = function() return now end
local remote = newRemote("ReplicatedStorage/Remotes/Action")
knownRemotes[remote] = true
local fired = 0
local function send(...) fire(remote.OnClientEvent, ...) end
local function status() return OBSERVE.status() end
local function lineCount() return select(2, string.gsub(fs[EVIDENCE.file] or "", "\\n", "")) end

-- 1. no connection while nobody listens (connecting would drain the engine queue)
local st = OBSERVE.setOn(true)
assert(st.active and st.supported, "not active")
OBSERVE.tick()
assert(#remote.OnClientEvent.conns == 0, "connected to an unlistened remote")
assert(status().observed == 0 and status().skippedNoListener == 1, "skipped count")
assert(OBSERVE.check(remote) == "none", "check none")

-- 2. connects once the game listens
local gameConn = remote.OnClientEvent:Connect(function() end)
assert(OBSERVE.check(remote) == "listening", "check listening")
OBSERVE.tick()
assert(#remote.OnClientEvent.conns == 2 and status().observed == 1 and status().skippedNoListener == 0, "no connect")
assert(OBSERVE.check(remote) == "listening", "own connection must not count as a listener")
send("a", 1); fired += 1
assert(status().events == 1, "event count")

-- 3. disconnects when the game listener goes away; reconnects when it returns
gameConn:Disconnect()
OBSERVE.tick()
assert(#remote.OnClientEvent.conns == 0 and status().observed == 0, "did not disconnect")
assert(OBSERVE.check(remote) == "none", "own connection counted after disconnect")
gameConn = remote.OnClientEvent:Connect(function() end)
OBSERVE.tick()
assert(#remote.OnClientEvent.conns == 2 and status().observed == 1, "no reconnect")

-- 4. flush rules (injected clock): new tag -> line; unchanged -> no line before 300 s; new tag/arity -> line
send("a", 2); fired += 1
now = 10; OBSERVE.tick()
assert(lineCount() == 0, "flushed before 30 s")
now = 31; OBSERVE.tick()
assert(lineCount() == 1, "no line for a new tag")
send("b", 3); fired += 1  -- same tags/arity as the line: nothing new
now = 62; OBSERVE.tick()
assert(lineCount() == 1, "unchanged remote rewritten before 300 s")
send(true); fired += 1  -- new tag in slot 1 and a new arity
now = 93; OBSERVE.tick()
assert(lineCount() == 2, "no line for expanded types")
send(true); fired += 1
now = 130; OBSERVE.tick()
assert(lineCount() == 2, "rewrote before 300 s")
now = 400; OBSERVE.tick()
assert(lineCount() == 3, "no 300 s re-line")
now = 440; OBSERVE.tick()
assert(lineCount() == 3, "idle remote rewritten")
assert(status().linesWritten == 3 and status().lastFlush == 0, "status after flush")

-- 5. cap: lines that do not fit are counted, not written
send("c", 4); fired += 1
local capBefore = EVIDENCE.capBytes
EVIDENCE.capBytes = EVIDENCE.bytes + 5
now = 500; OBSERVE.flush(true)
assert(status().droppedByCap == 1 and lineCount() == 3, "cap not respected")
EVIDENCE.capBytes = capBefore
fired -= 1  -- that event was dropped by the cap, so it is not part of any line

-- 6. final flush on off writes pending counts, disconnects everything
send("d", 5); fired += 1
local off = OBSERVE.setOn(false)
assert(not off.active and lineCount() == 4, "final flush")
assert(#remote.OnClientEvent.conns == 1, "observer connection left behind")

-- 7. unsupported without getconnections: nothing connected
getconnections = nil
local un = OBSERVE.setOn(true)
assert(un.supported == false and un.active == false and un.reason, "unsupported status")
OBSERVE.tick()
assert(#remote.OnClientEvent.conns == 1, "connected without getconnections")
assert(OBSERVE.check(remote) == "unavailable")
assert(OBSERVE.guardNote(0, true):find("guard unavailable"))
getconnections = realGetconnections
assert(OBSERVE.guardNote(3, false):find("skipped 3"))
assert(OBSERVE.guardNote(0, false) == nil)

-- 8. a watch connection does not hide a missing game listener from the observer's own count, and dead remotes are pruned
gameConn:Disconnect()
OBSERVE.setOn(true)
OBSERVE.tick()
assert(status().observed == 0)
remote.Parent = nil
OBSERVE.tick(); OBSERVE.flush(true)
assert(status().skippedNoListener == 0, "dead remote still waiting")
OBSERVE.setOn(false)

print("FIRED " .. fired)
for line in string.gmatch(fs[EVIDENCE.file], "[^\\n]+") do print("LINE " .. line) end
print("OBSERVE_OK")
"""


def mcp_status(holder):
    return probe_tests.mcp._live_status(holder)


if __name__ == "__main__":
    unittest.main()
