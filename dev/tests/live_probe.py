"""Tests for the live probe bridge (scripts/potassium_ref_query_pkg/live_probe.py + Potassium Live.luau contract).

A fake agent thread plays the in-game agent: it heartbeats probe/agent.json and answers canned responses, so no
executor, game or network is involved. Run: python -I dev/tests/live_probe.py
"""
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("potassium_ref", ROOT / "scripts/potassium_ref.py")
ref = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ref
spec.loader.exec_module(ref)

from potassium_ref_query_pkg import live_probe, mcp  # noqa: E402
from potassium_ref_query_pkg.index import GameRefIndex  # noqa: E402
import potassium_live  # noqa: E402

LUAU = ROOT / "scripts" / "Potassium Live.luau"
LUAU_COPY = ROOT.parent / "Roblox scripts" / "Potassium Live.luau"

SENDER = 'local Reg = require(script.Parent.GrappleReplicator)\nReg.get("Lazy"):FireServer(1)\nlocal R = game:GetService("ReplicatedStorage").Remotes.Action\nR:FireServer("buy", 3)\nreturn {}'
LISTENER = 'local R = game:GetService("ReplicatedStorage").Remotes.Action\nR.OnClientEvent:Connect(function(kind, amount) end)\nreturn {}'


def build_fixture(root: Path) -> Path:
    nodes = [
        dict(id="root", name="ReplicatedStorage", className="ReplicatedStorage", parentId=None),
        dict(id="movement", name="Movement", className="Folder", parentId="root"),
        dict(id="specials", name="Specials", className="Folder", parentId="movement"),
        dict(id="remotes", name="Remotes", className="Folder", parentId="root"),
        dict(id="remote", name="Action", className="RemoteEvent", parentId="remotes"),
        dict(id="gone", name="Gone", className="RemoteEvent", parentId="remotes"),
    ]
    sources = {}
    for ident, name, source in (("replicator", "GrappleReplicator", "return {}"), ("sender", "Sender", SENDER), ("lis", "Lis", LISTENER)):
        rel = f"src/{ident}/init{ref.SCRIPTS['ModuleScript']}"
        nodes.append(dict(id=ident, name=name, parentId="specials", className="ModuleScript", rojoFile=rel))
        sources[rel] = source.encode("utf-8")
    root.mkdir(parents=True)
    (root / "src").mkdir()
    (root / "default.project.json").write_bytes(ref.json_bytes(dict(name="Fixture", tree={"$path": "src"})))
    (root / "studio-import-manifest.json").write_bytes(ref.json_bytes(dict(schemaVersion=2, nodes=nodes)))
    for rel, data in sources.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    ref.run(root)
    return root


def close_index(index):
    try:
        if index is not None and index._db is not None:
            index._db.close()
    except Exception:
        pass


class FakeAgent(threading.Thread):
    """Plays Potassium Live.luau: heartbeat + answers requests from `handlers` (kind -> fn(args) -> response fields)."""

    def __init__(self, agent_root: Path, handlers=None, answer=True, heartbeat=True):
        super().__init__(daemon=True)
        self.dir = agent_root / "probe"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.handlers, self.answer, self.heartbeat = handlers or {}, answer, heartbeat
        self.stop_event = threading.Event()
        self.seen = []
        self.seq = 0
        self.beat()

    def beat(self):
        self.seq += 1
        doc = {"placeId": 123, "gameId": 456, "seq": self.seq, "probeVersion": 1, "enabled": True,
               "capabilities": {"decompile": True, "getloadedmodules": True, "hookmetamethod": False, "listfiles": True}}
        (self.dir / "agent.json").write_text(json.dumps(doc), encoding="utf-8")

    def run(self):
        next_beat = 0.0
        while not self.stop_event.is_set():
            if self.heartbeat and time.monotonic() >= next_beat:
                self.beat()
                next_beat = time.monotonic() + 0.25  # realistic cadence, not a busy loop
            for path in sorted(self.dir.glob("req-*.json")):
                try:
                    request = json.loads(path.read_text(encoding="utf-8"))
                except ValueError:
                    continue
                path.unlink()
                self.seen.append(request)
                if not self.answer:
                    continue
                handler = self.handlers.get(request["kind"])
                if handler is None:
                    body = {"ok": False, "error": "unknown probe kind: " + request["kind"]}
                else:
                    body = handler(request["args"])
                    body = body if "ok" in body else {"ok": True, **body}
                (self.dir / f"res-{request['id']}.json").write_text(json.dumps({"id": request["id"], "elapsedMs": 3, "truncated": False, **body}), encoding="utf-8")
            time.sleep(0.02)

    def close(self):
        self.stop_event.set()
        self.join(2)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="liveprobe-")
        self.base = Path(self.temp.name)
        self.agent_root = self.base / "workspace" / "AHL Live" / "g"
        self.agent_root.mkdir(parents=True)
        self.out = self.base / "out"
        self.out.mkdir()
        self.export = build_fixture(self.base / "export")
        shutil.copytree(self.export, self.out / "gen-000001")
        self.write_status()
        self.agents = []
        self.holders = []
        self._old = (live_probe.POLL_SECONDS,)
        live_probe.POLL_SECONDS = 0.01

    def tearDown(self):
        for agent in self.agents:
            agent.close()
        for holder in self.holders:
            close_index(holder.index)
        live_probe.POLL_SECONDS = self._old[0]
        self.temp.cleanup()

    def write_status(self, **extra):
        doc = {"generation": 1, "workspace": "gen-000001", "scripts": 3, "remotes": 2, "agentRoot": str(self.agent_root.resolve())}
        doc.update(extra)
        (self.out / "live-status.json").write_text(json.dumps(doc), encoding="utf-8")

    def start_agent(self, handlers=None, **kwargs):
        agent = FakeAgent(self.agent_root, handlers, **kwargs)
        agent.start()
        self.agents.append(agent)
        return agent

    def holder(self):
        holder = mcp._IndexHolder(self.out)
        self.holders.append(holder)
        return holder

    def leftovers(self):
        return sorted(p.name for p in (self.agent_root / "probe").iterdir() if p.name != "agent.json")


class ChannelTests(Base):
    def test_connected_and_disconnected_detection(self):
        holder = self.holder()
        status = live_probe.agent_status(holder)
        self.assertFalse(status["connected"])  # no probe dir yet
        agent = self.start_agent({}, heartbeat=False)
        status = live_probe.agent_status(holder)
        self.assertTrue(status["connected"])
        self.assertEqual((status["placeId"], status["seq"]), (123, 1))
        self.assertTrue(status["capabilities"]["listfiles"])
        old = time.time() - 60
        os.utime(agent.dir / "agent.json", (old, old))
        stale = live_probe.agent_status(holder)
        self.assertFalse(stale["connected"])
        self.assertIn("not connected", stale["reason"])
        self.assertNotIn(str(self.agent_root), json.dumps(status))  # no paths in get_live_status

    def test_agent_info_survives_torn_heartbeat_writes(self):
        agent = self.start_agent({}, heartbeat=False)
        text = (agent.dir / "agent.json").read_text(encoding="utf-8")
        channel = live_probe.ProbeChannel(self.agent_root)
        self.assertIsNotNone(channel.agent_info())  # the agent is already running: one good heartbeat is on record
        stop = threading.Event()

        def writer():
            # Non-atomic rewrite, as the in-game writefile does: truncate, then write.
            while not stop.is_set():
                (agent.dir / "agent.json").write_text("", encoding="utf-8")
                (agent.dir / "agent.json").write_text(text, encoding="utf-8")

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        try:
            misses = sum(1 for _ in range(500) if channel.agent_info() is None)
        finally:
            stop.set()
            thread.join(5)
        self.assertEqual(misses, 0)

    def test_round_trip_and_cleanup(self):
        agent = self.start_agent({"inspect": lambda a: {"result": {"echo": a["path"], "depth": a["depth"]}}})
        channel = live_probe.ProbeChannel(self.agent_root)
        response = channel.send("inspect", {"path": "ReplicatedStorage/Remotes/Action", "depth": 2}, timeout=5)
        self.assertTrue(response["ok"])
        self.assertEqual(response["result"], {"echo": "ReplicatedStorage/Remotes/Action", "depth": 2})
        self.assertEqual(agent.seen[0]["kind"], "inspect")
        self.assertEqual(self.leftovers(), [])

    def test_unknown_kind_is_agent_error_not_exception(self):
        self.start_agent({})
        response = live_probe.ProbeChannel(self.agent_root).send("rm_rf", {}, timeout=5)
        self.assertFalse(response["ok"])
        self.assertIn("unknown probe kind", response["error"])
        self.assertEqual(self.leftovers(), [])

    def test_timeout_path_leaves_nothing_behind(self):
        self.start_agent({}, answer=False)
        started = time.monotonic()
        response = live_probe.ProbeChannel(self.agent_root).send("inspect", {"path": "x"}, timeout=0.5)
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(response["ok"])
        self.assertIn("timed out", response["error"])
        self.assertEqual(self.leftovers(), [])

    def test_partial_response_is_retried(self):
        class Slow(FakeAgent):
            def run(self):
                while not self.stop_event.is_set():
                    for path in sorted(self.dir.glob("req-*.json")):
                        request = json.loads(path.read_text(encoding="utf-8"))
                        path.unlink()
                        target = self.dir / f"res-{request['id']}.json"
                        target.write_text('{"id": "', encoding="utf-8")  # torn write
                        time.sleep(0.15)
                        target.write_text(json.dumps({"id": request["id"], "ok": True, "result": {"v": 1}}), encoding="utf-8")
                    time.sleep(0.02)
        agent = Slow(self.agent_root)
        agent.start()
        self.agents.append(agent)
        response = live_probe.ProbeChannel(self.agent_root).send("inspect", {}, timeout=5)
        self.assertEqual(response["result"], {"v": 1})

    def test_stale_probe_files_are_swept(self):
        self.start_agent({"inspect": lambda a: {"result": {}}})
        stale = self.agent_root / "probe" / "res-deadbeef.json"
        stale.write_text("{}", encoding="utf-8")
        old = time.time() - 600
        os.utime(stale, (old, old))
        live_probe.ProbeChannel(self.agent_root).send("inspect", {}, timeout=5)
        self.assertFalse(stale.exists())


class StaticWorkspaceTests(unittest.TestCase):
    def test_static_workspace_returns_clear_error_without_exception(self):
        with tempfile.TemporaryDirectory(prefix="liveprobe-static-") as tmp:
            export = build_fixture(Path(tmp) / "export")
            holder = mcp._IndexHolder(export)
            index = GameRefIndex(export, fast=True)
            try:
                for name, args in (("live_inspect", {"path": "ReplicatedStorage"}), ("live_watch", {"remote": "Action"}),
                                   ("live_verify", {}), ("live_refresh_script", {"name": "Sender"}), ("live_observe", {"on": True})):
                    result = live_probe.dispatch(name, holder, index, args)
                    self.assertFalse(result["ok"], name)
                    self.assertIn("live agent not available: run Potassium Live.luau and point --mcp at the live output folder", result["error"])
                status = mcp._live_status(holder)
                self.assertEqual(status["mode"], "static")
                self.assertFalse(status["agent"]["connected"])
            finally:
                close_index(index)
                close_index(holder.index)

    def test_old_receiver_without_agent_root(self):
        with tempfile.TemporaryDirectory(prefix="liveprobe-old-") as tmp:
            out = Path(tmp)
            shutil.copytree(build_fixture(Path(tmp) / "export"), out / "gen-000001")
            (out / "live-status.json").write_text(json.dumps({"generation": 1, "workspace": "gen-000001"}), encoding="utf-8")
            holder = mcp._IndexHolder(out)
            try:
                self.assertIn("not available", live_probe.probe(holder, "inspect", {})["error"])
            finally:
                close_index(holder.index)


class ToolTests(Base):
    def test_live_inspect_cross_references_static_index(self):
        node = {"name": "Sender", "className": "ModuleScript", "path": "ReplicatedStorage/Movement/Specials/Sender",
                "props": {"hash": "H1"}, "attributes": [], "tags": [], "children": [], "childCount": 0}
        self.start_agent({"inspect": lambda a: {"result": node}, "module": lambda a: {"result": {"valueType": "table", "value": {"a": 1}}}})
        stage = self.out / "_stage"
        stage.mkdir()
        record = {"liveId": 1, "rev": 1, "pathSegments": ["ReplicatedStorage", "Movement", "Specials", "Sender"], "bytecodeHash": "H1"}
        (stage / "manifest.partial.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
        holder = self.holder()
        result = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "ReplicatedStorage/Movement/Specials/Sender", "module": True})
        self.assertTrue(result["ok"])
        self.assertEqual(result["node"]["attributes"], {})  # Roblox encodes {} as []
        self.assertEqual(result["static"]["kind"], "script")
        self.assertEqual(result["static"]["hashMatch"], "unchanged since export")
        self.assertEqual(result["module"]["value"], {"a": 1})
        record["bytecodeHash"] = "OLD"
        (stage / "manifest.partial.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
        again = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "ReplicatedStorage/Movement/Specials/Sender"})
        self.assertEqual(again["static"]["hashMatch"], "changed since export")

    def test_live_inspect_find_mode(self):
        captured = {}

        def find(args):
            captured.update(args)
            return {"truncated": True, "result": {"root": "Workspace/NPCs", "count": 2, "scanned": 20000, "stoppedBy": "maxScan", "matches": [
                {"path": "Workspace/NPCs/Bandit", "className": "Model", "value": True},
                {"path": "Players/RealName/Plot", "className": "Model", "value": True}]}}

        self.start_agent({"find": find})
        holder = self.holder()
        result = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "Workspace/NPCs", "find": {
            "className": "Model", "attribute": "ProtectFromPlayers", "attributeValue": True, "max": 999, "bogus": 1}})
        self.assertTrue(result["ok"], result)
        self.assertEqual(captured, {"path": "Workspace/NPCs", "className": "Model", "attribute": "ProtectFromPlayers",
                                    "attributeValue": True, "max": 200, "maxScan": 20000})
        self.assertEqual((result["mode"], result["count"], result["stoppedBy"]), ("find", 2, "maxScan"))
        self.assertTrue(result["truncated"])
        self.assertIn("narrow the root", result["note"])
        self.assertEqual(result["matches"][1]["path"], "Players/<Account>/Plot")  # defense-in-depth masking
        captured.clear()
        tagged = live_probe.dispatch("live_inspect", holder, holder.index, {"find": {"tag": "Breakables"}})
        self.assertTrue(tagged["ok"], tagged)
        self.assertEqual(captured["path"], "game")
        self.assertEqual(captured["tag"], "Breakables")
        empty = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "Workspace", "find": {"max": 3}})
        self.assertFalse(empty["ok"])
        self.assertIn("at least one of", empty["error"])

    def test_live_inspect_remote_static_counts(self):
        node = {"name": "Action", "className": "RemoteEvent", "path": "ReplicatedStorage/Remotes/Action", "props": [], "attributes": [], "tags": []}
        self.start_agent({"inspect": lambda a: {"result": node}})
        holder = self.holder()
        result = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "game.ReplicatedStorage.Remotes.Action"})
        self.assertEqual(result["static"]["kind"], "remote")
        self.assertEqual((result["static"]["senders"], result["static"]["listeners"]), (1, 1))

    def test_live_watch_resolves_name_and_compares_protocol(self):
        captured = {}

        def watch(args):
            captured.update(args)
            return {"result": {"seconds": args["seconds"], "targets": [
                {"path": "ReplicatedStorage/Remotes/Action", "kind": "event", "className": "RemoteEvent", "count": 4,
                 "shape": ["string", "number"], "arities": [2], "samples": [["buy", 3]]}]}}

        self.start_agent({"watch": watch})
        holder = self.holder()
        result = live_probe.dispatch("live_watch", holder, holder.index, {"remote": "Action", "seconds": 99})
        self.assertTrue(result["ok"], result)
        self.assertEqual(captured["seconds"], 15)
        self.assertEqual(captured["targets"], [{"path": "ReplicatedStorage/Remotes/Action", "kind": "event"}])
        target = result["targets"][0]
        self.assertEqual(target["staticProtocol"]["listenerParams"], [["kind", "amount"]])
        self.assertTrue(any("arity matches" in note for note in target["agreement"]), target["agreement"])
        captured.clear()
        self.agents[0].handlers["watch"] = lambda a: {"result": {"seconds": 1, "targets": [
            {"path": "ReplicatedStorage/Remotes/Action", "kind": "event", "count": 1, "arities": [5], "samples": []}]}}
        result = live_probe.dispatch("live_watch", holder, holder.index, {"targets": [{"path": "ReplicatedStorage/Remotes/Action", "kind": "event"}]})
        self.assertTrue(any("extra args beyond handler params" in note for note in result["targets"][0]["agreement"]))
        bad = live_probe.dispatch("live_watch", holder, holder.index, {"targets": [{"path": "x", "kind": "nope"}]})
        self.assertFalse(bad["ok"])

    def test_live_watch_sample_values_opt_in(self):
        captured = []

        def watch(args):
            captured.append(dict(args))
            if args["targets"] == "all":
                return {"result": {"seconds": 2, "sampleValues": args.get("sampleValues") is True, "targets": [
                    {"path": "ReplicatedStorage/Remotes/Action", "className": "RemoteEvent", "count": 2, "arities": [2], "types": ["string", "number"],
                     "values": [["Throw", 3], ["Players/RealName/Tool", "<UserId>"]],
                     "outgoing": {"count": 1, "types": ["string"], "values": [["Revive"]]}}]}}
            return {"result": {"seconds": 1, "sampleValues": args.get("sampleValues") is True, "valuesDropped": True, "targets": [
                {"path": "ReplicatedStorage/Remotes/Action", "kind": "event", "count": 0, "arities": [], "samples": [],
                 "outgoing": {"count": 1, "arities": [1], "types": ["string"], "values": [["Ping"]]}}]}}

        self.start_agent({"watch": watch})
        holder = self.holder()
        plain = live_probe.dispatch("live_watch", holder, holder.index, {"remote": "*", "seconds": 2})
        self.assertNotIn("sampleValues", captured[-1])  # default off: the agent is not asked
        self.assertNotIn("samplesNote", plain)
        sweep = live_probe.dispatch("live_watch", holder, holder.index, {"remote": "*", "seconds": 2, "outgoing": True, "sampleValues": True})
        self.assertTrue(captured[-1]["sampleValues"])
        row = sweep["top"][0]
        self.assertEqual(row["values"][0], ["Throw", 3])
        self.assertEqual(row["values"][1][0], "Players/<Account>/Tool")
        self.assertEqual(row["outgoing"]["values"], [["Revive"]])
        self.assertTrue(sweep["sampleValues"])
        self.assertIn("reply only", sweep["samplesNote"])
        targeted = live_probe.dispatch("live_watch", holder, holder.index, {
            "targets": [{"path": "ReplicatedStorage/Remotes/Action", "kind": "event"}], "outgoing": True, "sampleValues": "yes"})
        self.assertNotIn("sampleValues", captured[-1])  # only a real boolean true opts in
        targeted = live_probe.dispatch("live_watch", holder, holder.index, {
            "targets": [{"path": "ReplicatedStorage/Remotes/Action", "kind": "event"}], "outgoing": True, "sampleValues": True})
        self.assertEqual(targeted["targets"][0]["outgoing"]["values"], [["Ping"]])
        self.assertIn("too large", targeted["samplesNote"])
        self.agents[0].handlers["watch"] = lambda a: {"result": {"seconds": 1, "targets": []}}
        old_agent = live_probe.dispatch("live_watch", holder, holder.index, {"remote": "*", "sampleValues": True})
        self.assertFalse(old_agent["sampleValues"])
        self.assertIn("does not support", old_agent["samplesNote"])

    def test_live_observe_round_trip_status_and_guard_fields(self):
        status = {"active": True, "supported": True, "observed": 12, "skippedNoListener": 3, "events": 99, "linesWritten": 5,
                  "droppedByCap": 0, "lastFlush": 4, "atCap": False, "listenerLines": 7,
                  "listenerState": {"connected": 12, "noListener": 3, "released": 1, "unchecked": 0}}
        calls = []

        def observe(args):
            calls.append(dict(args))
            if "on" in args and status["supported"]:
                status["active"] = args["on"]
            return {"result": dict(status)}

        agent = self.start_agent({"observe": observe})
        holder = self.holder()
        on = live_probe.dispatch("live_observe", holder, holder.index, {"on": True})
        self.assertTrue(on["ok"], on)
        self.assertEqual((on["active"], on["observed"], on["skippedNoListener"], on["events"], on["lastFlush"]), (True, 12, 3, 99, 4))
        self.assertEqual(calls[-1], {"on": True})
        self.assertEqual((on["listenerLines"], on["listenerState"]["noListener"]), (7, 3))  # why remotes are silent: per-state counts
        off = live_probe.dispatch("live_observe", holder, holder.index, {"on": False})
        self.assertEqual((off["active"], calls[-1]), (False, {"on": False}))
        only = live_probe.dispatch("live_observe", holder, holder.index, {"on": False, "status_only": True})
        self.assertEqual(calls[-1], {})  # status_only never changes the observer
        self.assertTrue(only["ok"])
        none = live_probe.dispatch("live_observe", holder, holder.index, {})
        self.assertEqual(calls[-1], {})
        self.assertEqual(self.leftovers(), [])
        status.update(supported=False, active=False, reason="getconnections unavailable")
        un = live_probe.dispatch("live_observe", holder, holder.index, {"on": True})
        self.assertEqual((un["supported"], un["active"]), (False, False))
        self.assertIn("getconnections", un["note"])
        # heartbeat carries the observer status into get_live_status.agent
        doc = json.loads((agent.dir / "agent.json").read_text(encoding="utf-8"))
        doc["observe"] = {"active": True, "observed": 2}
        (agent.dir / "agent.json").write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(live_probe.agent_status(holder)["observe"], {"active": True, "observed": 2})
        # live_watch exposes the agent's queue-guard report
        agent.handlers["watch"] = lambda a: {"result": {"seconds": 1, "skippedNoListener": 4, "note": "skipped 4 remote(s) with no existing listener (queue guard)",
                                                         "targets": []}}
        sweep = live_probe.dispatch("live_watch", holder, holder.index, {"remote": "*"})
        self.assertEqual(sweep["skippedNoListener"], 4)
        self.assertIn("queue guard", sweep["note"])
        self.assertIn("type-only argShape", sweep["note"])
        one = live_probe.dispatch("live_watch", holder, holder.index, {"targets": [{"path": "ReplicatedStorage/Remotes/Action", "kind": "event"}]})
        self.assertEqual((one["skippedNoListener"], "queue guard" in one["note"]), (4, True))
        agent.handlers["watch"] = lambda a: {"result": {"seconds": 1, "targets": []}}
        quiet = live_probe.dispatch("live_watch", holder, holder.index, {"targets": [{"path": "ReplicatedStorage/Remotes/Action", "kind": "event"}]})
        self.assertNotIn("skippedNoListener", quiet)
        self.assertNotIn("note", quiet)

    def test_live_verify_set_logic(self):
        runtime = [
            {"path": "ReplicatedStorage/Remotes/Action", "className": "RemoteEvent"},
            {"path": "ReplicatedStorage/Registry/Lazy", "className": "RemoteEvent"},
            {"path": "Players/Bob/PlayerGui/Secret", "className": "RemoteEvent"},
        ]
        self.start_agent({"remotes": lambda a: {"result": {"count": 3, "remotes": runtime}}})
        holder = self.holder()
        result = live_probe.dispatch("live_verify", holder, holder.index, {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingAtRuntime"], ["ReplicatedStorage/Remotes/Gone"])
        self.assertEqual(result["newAtRuntime"], ["Players/<Account>/PlayerGui/Secret", "ReplicatedStorage/Registry/Lazy"])
        sites = result["unresolvedSitesNowResolvable"]
        self.assertEqual([(s["script"], s["line"], s["name"]) for s in sites], [("ReplicatedStorage/Movement/Specials/Sender", 2, "Lazy")])
        self.assertEqual(sites[0]["runtimePaths"], ["ReplicatedStorage/Registry/Lazy"])
        self.assertNotIn("Bob", json.dumps(result))
        filtered = live_probe.dispatch("live_verify", holder, holder.index, {"query": "gone"})
        self.assertEqual(filtered["missingAtRuntime"], ["ReplicatedStorage/Remotes/Gone"])
        self.assertEqual(filtered["unresolvedSitesNowResolvableCount"], 0)

    def test_live_refresh_script_diff(self):
        live_source = SENDER.replace('"buy", 3', '"sell", 9')
        self.start_agent({"refresh": lambda a: {"result": {"path": a["path"], "hash": "H2", "bytes": len(live_source), "source": live_source, "truncated": False}}})
        holder = self.holder()
        changed = live_probe.dispatch("live_refresh_script", holder, holder.index, {"name": "Sender"})
        self.assertTrue(changed["ok"], changed)
        self.assertIn("changed", changed, changed)
        self.assertTrue(changed["changed"])
        self.assertIn('-R:FireServer("buy", 3)', changed["diff"])
        self.assertIn('+R:FireServer("sell", 9)', changed["diff"])
        self.assertLessEqual(len(changed["diff"].splitlines()), live_probe.MAX_DIFF_LINES)
        self.assertEqual(changed["hashLive"], "H2")
        same = SENDER
        self.agents[0].handlers["refresh"] = lambda a: {"result": {"path": a["path"], "hash": "H3", "bytes": len(same), "source": same, "truncated": False}}
        unchanged = live_probe.dispatch("live_refresh_script", holder, holder.index, {"path": "ReplicatedStorage/Movement/Specials/Sender"})
        self.assertFalse(unchanged["changed"])
        self.assertEqual(unchanged["diff"], "")

    def test_agent_failure_and_privacy_masking(self):
        self.start_agent({"inspect": lambda a: {"ok": False, "error": "not found at segment 2 (Players/Mallory/Backpack)"}})
        holder = self.holder()
        result = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "Players/Mallory"})
        self.assertFalse(result["ok"])
        self.assertNotIn("Mallory", result["error"])
        self.assertEqual(live_probe.mask_players({"a/Players/Zed/x": ["Players/Zed/PlayerGui", "Players/<Account>/ok", "Players/<LocalPlayer>/ok"]}),
                         {"a/Players/<Account>/x": ["Players/<Account>/PlayerGui", "Players/<Account>/ok", "Players/<LocalPlayer>/ok"]})

    def test_live_status_has_agent_block_and_results_are_bounded(self):
        big = [{"path": f"ReplicatedStorage/R/{i:04d}" + "x" * 80, "className": "RemoteEvent"} for i in range(300)]
        self.start_agent({"remotes": lambda a: {"result": {"count": 300, "remotes": big}}})
        holder = self.holder()
        status = mcp._live_status(holder)
        self.assertTrue(status["agent"]["connected"])
        result = live_probe.dispatch("live_verify", holder, holder.index, {})
        trimmed = mcp._fit_budget(result, live_probe.LIVE_MAX_BYTES)
        self.assertLessEqual(len(json.dumps(trimmed, separators=(",", ":")).encode()), live_probe.LIVE_MAX_BYTES)
        self.assertEqual(result["newAtRuntime"], sorted(result["newAtRuntime"]))


def fake_index(remotes=(), protocol=(), unresolved=(), scripts=None):
    """Minimal stand-in for GameRefIndex: only the attributes live_verify / live_watch read."""
    nodes = {}
    for i, (logical, inferred) in enumerate(remotes):
        nodes[f"r{i}"] = {"logicalPath": logical, "className": "RemoteEvent", "inferred": inferred}
    for sid, logical in (scripts or {}).items():
        nodes[sid] = {"logicalPath": logical, "className": "ModuleScript"}
    return SimpleNamespace(nodes=nodes, graph={"protocol": list(protocol), "unresolved": list(unresolved)})


def remote_reply(*paths):
    return lambda a: {"result": {"count": len(paths), "remotes": [{"path": p, "className": "RemoteEvent"} for p in paths]}}


class RegressionTests(Base):
    def test_verify_normalizes_player_masks_on_both_sides(self):  # bug 1
        self.start_agent({"remotes": remote_reply("Players/Bob/NightboundPick")})
        holder = self.holder()
        index = fake_index([("ReplicatedStorage/_RuntimeOrphans/Players/<Account>/NightboundPick", False)])
        result = live_probe.dispatch("live_verify", holder, index, {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingAtRuntime"], [])
        self.assertEqual(result["newAtRuntime"], [])
        self.assertNotIn("Bob", json.dumps(result))

    def test_verify_strips_orphans_prefix_and_excludes_engine(self):  # bug 2
        self.start_agent({"remotes": remote_reply("RobloxReplicatedStorage/CanChatWith", "CoreGui/Chat/Ev",
                                                  "Players/Bob/Other", "ReplicatedStorage/Surprise")})
        holder = self.holder()
        index = fake_index([
            ("ReplicatedStorage/_RuntimeOrphans/RobloxReplicatedStorage/CanChatWith", False),
            ("CorePackages/Lib/Ev", False),
            ("ReplicatedStorage/_RuntimeOrphans/Players/<Account>/Other", False),
            ("ReplicatedStorage/Gone2", False),
        ])
        result = live_probe.dispatch("live_verify", holder, index, {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["missingAtRuntime"], ["ReplicatedStorage/Gone2"])
        self.assertEqual(result["newAtRuntime"], ["ReplicatedStorage/Surprise"])
        self.assertEqual(result["excludedEngine"], 3)  # canchatwith, coregui/chat/ev, corepackages/lib/ev

    def test_unresolved_sites_are_deduped(self):  # bug 3
        self.start_agent({"remotes": remote_reply("ReplicatedStorage/Registry/Lazy")})
        holder = self.holder()
        site = {"kind": "remote", "script": "s1", "line": 2, "code": 'Reg.get("Lazy"):FireServer(1)'}
        index = fake_index(unresolved=[dict(site), dict(site)], scripts={"s1": "ReplicatedStorage/Movement/Specials/Sender"})
        result = live_probe.dispatch("live_verify", holder, index, {})
        self.assertEqual(result["unresolvedSitesNowResolvableCount"], 1)
        self.assertEqual([(s["script"], s["line"], s["name"]) for s in result["unresolvedSitesNowResolvable"]],
                         [("ReplicatedStorage/Movement/Specials/Sender", 2, "Lazy")])

    def test_inferred_remotes_are_split_out(self):  # bug 4
        self.start_agent({"remotes": remote_reply("ReplicatedStorage/Remotes/Action", "ReplicatedStorage/Remotes/Seen")})
        holder = self.holder()
        index = fake_index([
            ("ReplicatedStorage/Remotes/Action", False),
            ("ReplicatedStorage/Remotes/Gone", False),
            ("ReplicatedStorage/Remotes/Ghost", True),
            ("ReplicatedStorage/Remotes/Seen", True),
        ])
        result = live_probe.dispatch("live_verify", holder, index, {})
        self.assertEqual(result["missingAtRuntime"], ["ReplicatedStorage/Remotes/Gone"])
        self.assertEqual(result["missingAtRuntimeCount"], 1)
        self.assertEqual(result["inferredNotFound"], ["ReplicatedStorage/Remotes/Ghost"])
        self.assertEqual(result["inferredNotFoundCount"], 1)
        self.assertEqual(result["confirmedInferred"], ["ReplicatedStorage/Remotes/Seen"])
        self.assertEqual(result["confirmedInferredCount"], 1)
        self.assertEqual(result["newAtRuntime"], [])

    def test_refresh_verdict_follows_bytecode_hash(self):  # bug 5
        stage = self.out / "_stage"
        stage.mkdir()
        record = {"liveId": 1, "rev": 1, "pathSegments": ["ReplicatedStorage", "Movement", "Specials", "Sender"], "bytecodeHash": "H2"}
        (stage / "manifest.partial.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
        live_source = SENDER.replace('"buy", 3', '"sell", 9')
        state = {"hash": "H2"}
        self.start_agent({"refresh": lambda a: {"result": {"path": a["path"], "hash": state["hash"], "bytes": len(live_source), "source": live_source, "truncated": False}}})
        holder = self.holder()
        same = live_probe.dispatch("live_refresh_script", holder, holder.index, {"name": "Sender"})
        self.assertTrue(same["ok"], same)
        self.assertFalse(same["changed"])
        self.assertTrue(same["verdict"].startswith("bytecode unchanged since export"))
        self.assertIsNone(same["diff"])
        forced = live_probe.dispatch("live_refresh_script", holder, holder.index, {"name": "Sender", "forceDiff": True})
        self.assertFalse(forced["changed"])
        self.assertIn('+R:FireServer("sell", 9)', forced["diff"])
        state["hash"] = "H9"
        changed = live_probe.dispatch("live_refresh_script", holder, holder.index, {"name": "Sender"})
        self.assertIn("changed", changed, changed)
        self.assertTrue(changed["changed"])
        self.assertEqual(changed["verdict"], "bytecode changed since export")
        self.assertIn('+R:FireServer("sell", 9)', changed["diff"])
        (stage / "manifest.partial.jsonl").unlink()
        unknown = live_probe.dispatch("live_refresh_script", holder, holder.index, {"name": "Sender"})
        self.assertTrue(unknown["changed"])
        self.assertIn("hash unavailable", unknown["verdict"])

    def test_inspect_reports_child_truncation_and_asks_for_60(self):  # bug 6
        kids = [{"name": f"C{i:02d}", "className": "Folder", "path": f"ReplicatedStorage/Big/C{i:02d}"} for i in range(40)]
        node = {"name": "Big", "className": "Folder", "path": "ReplicatedStorage/Big", "props": {}, "attributes": {}, "tags": [],
                "children": kids, "childCount": 59}
        agent = self.start_agent({"inspect": lambda a: {"result": dict(node)}})
        holder = self.holder()
        result = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "ReplicatedStorage/Big"})
        self.assertEqual(agent.seen[-1]["args"]["maxChildren"], 60)
        self.assertEqual(result["node"]["childrenShown"], 40)
        self.assertTrue(result["node"]["childrenTruncated"])
        agent.handlers["inspect"] = lambda a: {"result": dict(node, children=kids[:2], childCount=2)}
        complete = live_probe.dispatch("live_inspect", holder, holder.index, {"path": "ReplicatedStorage/Big"})
        self.assertEqual(complete["node"]["childrenShown"], 2)
        self.assertNotIn("childrenTruncated", complete["node"])

    def test_agreement_wording_is_arity_aware(self):  # bug 7
        proto = {"listeners": [{"params": ["a", "b", "c", "d", "e", "f"]}], "sends": []}
        notes = live_probe._agreement({"count": 3, "arities": [7, 5, 6]}, proto, False)
        self.assertEqual(notes, [
            "compatible: handler has 1 trailing optional param(s) (observed [5], expected [6])",
            "arity matches static handlers (observed [6], expected [6])",
            "extra args beyond handler params (observed [7], expected [6]) — handler ignores them or static params are incomplete",
        ])
        sender = live_probe._agreement({"outgoing": {"count": 1, "arities": [1]}}, {"listeners": [], "sends": [{"argCount": 2}]}, True)
        self.assertEqual(sender, ["compatible: sender has 1 trailing optional param(s) (observed [1], expected [2])"])


class McpWiringTests(unittest.TestCase):
    def test_tool_list_pin_and_live_tool_budget(self):
        render = importlib.import_module("potassium_ref_pkg.render")
        self.assertEqual(tuple(t["name"] for t in mcp.MCP_TOOLS), render.MCP_VISIBLE_TOOLS)
        live_tools = [t for t in mcp.MCP_TOOLS if t["name"].startswith("live_")]
        self.assertEqual(tuple(t["name"] for t in live_tools), live_probe.LIVE_TOOL_NAMES)
        self.assertLessEqual(len(live_tools), 5)
        observe = next(t for t in live_tools if t["name"] == "live_observe")
        self.assertEqual(set(observe["inputSchema"]["properties"]), {"on", "status_only"})
        self.assertEqual(observe["inputSchema"]["properties"]["on"]["type"], "boolean")
        self.assertNotIn("required", observe["inputSchema"])
        for tool in live_tools:
            self.assertLess(len(tool["description"]), 330)
            self.assertTrue(tool["annotations"]["readOnlyHint"])

    def test_pacing_and_timing_are_documented_in_tool_descriptions(self):
        by_name = {t["name"]: t["description"] for t in mcp.MCP_TOOLS}
        for name in ("get_protocol", "get_game_brain"):
            self.assertIn("NOT the server", by_name[name], name)
            self.assertIn("clientPacing", by_name[name], name)
        self.assertIn("liveTiming", by_name["get_protocol"])
        self.assertIn("observedVsClient", by_name["get_protocol"])
        self.assertIn("liveTiming", by_name["get_live_status"])
        legacy = {t["name"]: t["description"] for t in mcp._ALL_TOOLS}
        self.assertIn("NOT the server's limit", legacy["get_remote_protocol"])
        self.assertIn("invokeRtt", legacy["get_remote_protocol"])

    def test_mcp_server_end_to_end_without_agent(self):
        with tempfile.TemporaryDirectory(prefix="liveprobe-mcp-") as tmp:
            export = build_fixture(Path(tmp) / "export")
            proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "scripts/potassium_ref_query.py"), "mcp", str(export)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            watchdog = threading.Timer(60, proc.kill)
            watchdog.start()
            try:
                def call(i, method, params):
                    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
                    proc.stdin.flush()
                    return json.loads(proc.stdout.readline())
                call(1, "initialize", {"protocolVersion": "2025-11-25"})
                reply = call(2, "tools/call", {"name": "live_verify", "arguments": {}})
                self.assertFalse(reply["result"]["isError"])
                self.assertIn("live agent not available", reply["result"]["content"][0]["text"])
            finally:
                watchdog.cancel()
                proc.kill()
                proc.wait(10)  # Windows keeps query.sqlite locked until the process is really gone: wait before the temp folder is removed
                proc.stdin.close()
                proc.stdout.close()


class ReceiverTests(unittest.TestCase):
    def test_agent_root_in_live_status(self):
        with tempfile.TemporaryDirectory(prefix="liveprobe-rx-") as tmp:
            base = Path(tmp)
            live = base / "AHL Live" / "g"
            (live / "sources").mkdir(parents=True)
            (live / "sources" / "h1.luau").write_text("return 1\n", encoding="utf-8")
            record = {"liveId": 1, "rev": 1, "index": 1, "name": "A", "className": "ModuleScript", "robloxPath": "ReplicatedStorage.A",
                      "pathSegments": ["ReplicatedStorage", "A"], "status": "decompiled", "sourceFile": "sources/h1.luau"}
            (live / "manifest.partial.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
            out = base / "out"
            out.mkdir()

            def fake_exe(exe, args, log, capture=None):
                if args and args[0] == "--convert-native":
                    Path(args[3]).mkdir(parents=True)
                return True

            original = potassium_live.run_exe
            potassium_live.run_exe = fake_exe
            try:
                status = potassium_live.build_generation(live, out, "exe", 3, lambda text: None)
            finally:
                potassium_live.run_exe = original
            self.assertEqual(status["agentRoot"], str(live.resolve()))
            written = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
            self.assertEqual(written["agentRoot"], str(live.resolve()))
            self.assertNotIn("time", json.dumps(written).lower())


class LuauContractTests(unittest.TestCase):
    def test_copies_identical_lf_only(self):
        a, b = LUAU.read_bytes(), LUAU_COPY.read_bytes()
        self.assertEqual(hashlib.sha256(a).hexdigest(), hashlib.sha256(b).hexdigest())
        self.assertNotIn(b"\r", a)
        text = a.decode("utf-8")
        for needle in ("PROBES.inspect", "PROBES.module", "PROBES.remotes", "PROBES.find", "PROBES.watch", "PROBES.refresh", "agent.json", "probeVersion",
                       "module not loaded; refusing to require", "unknown probe kind", "hookmetamethod"):
            self.assertIn(needle, text)
        for forbidden in ("FireServer(", "InvokeServer(", ":Destroy(", "os.time()", "loadstring"):
            self.assertNotIn(forbidden, text.split("PROBES.inspect", 1)[1] if forbidden != "os.time()" else text.split("probe/agent.json", 1)[0].split("-- ===== Live probes", 1)[-1])

    def test_outgoing_timing_contract(self):
        text = LUAU.read_text(encoding="utf-8")
        hook = text.split("-- OUTGOING-HOOK-BEGIN")[1].split("-- OUTGOING-HOOK-END")[0]
        for needle in ("OUTGOING.gapEdgesMs", "OUTGOING.timeSend", "OUTGOING.finish(rec, t0, ctx.original(self, ...))", "os.clock()", "starts", "done"):
            self.assertIn(needle, hook)
        # the original call is never wrapped: its errors and yields pass through untouched (an unfinished invoke is `incomplete`)
        self.assertNotIn("pcall(ctx.original", text)
        self.assertNotIn("task.wait", hook)
        self.assertNotIn("task.spawn", hook)
        self.assertIn('kind = "timing"', text)
        self.assertIn("maxRemotes = 400", hook)

    def test_find_probe_contract(self):
        text = LUAU.read_text(encoding="utf-8")
        block = text.split("-- FIND-BEGIN")[1].split("-- FIND-END")[0]
        # read-only, capped, budgeted, masked
        for needle in ("clampInt(args.max, 1, FIND.maxResults, 50)", "clampInt(args.maxScan, 1, FIND.maxScan, 20000)", "over(b)",
                       "maskedPath(instance)", "CollectionService.GetTagged", "CORE_ROOTS[service.Name]", "not isCore(instance)",
                       'stop = "maxScan"', 'stop = "max"', 'stop = "budget"'):
            self.assertIn(needle, block)
        for forbidden in ("SetAttribute", "AddTag", "RemoveTag", "Destroy", ":Fire", "Invoke", "require(", "GetDescendants"):
            self.assertNotIn(forbidden, block)

    def test_sample_values_contract(self):
        text = LUAU.read_text(encoding="utf-8")
        block = text.split("-- SAMPLES-BEGIN")[1].split("-- SAMPLES-END")[0]
        for needle in ("max = 5", "strMax = 40", "maskText(", "maskedPath(value)", "<UserId>", "SAMPLES.userIds()", "player.UserId"):
            self.assertIn(needle, block)
        for forbidden in ("writefile", "appendfile", "EVIDENCE.", "task.wait", "require("):
            self.assertNotIn(forbidden, block)
        # values never reach the persisted evidence stream, and the agent only samples when asked
        evidence = text.split("-- EVIDENCE-BEGIN")[1].split("-- EVIDENCE-END")[0]
        self.assertNotIn(".values", evidence)
        self.assertIn("args.sampleValues == true and SAMPLES.userIds() or nil", text)
        self.assertIn("if ctx.sample then", text.split("-- OUTGOING-HOOK-BEGIN")[1].split("-- OUTGOING-HOOK-END")[0])

    def test_stylua_and_analyze(self):
        import shutil as sh
        stylua, analyze = sh.which("stylua"), sh.which("luau-analyze")
        if not stylua or not analyze:
            self.skipTest("stylua/luau-analyze not installed")
        for path in (LUAU, LUAU_COPY):
            self.assertEqual(subprocess.run([stylua, "--check", str(path)], capture_output=True).returncode, 0, path)
        result = subprocess.run([analyze, str(LUAU)], capture_output=True, text=True)
        bad = [line for line in (result.stdout + result.stderr).splitlines() if line.strip() and "Unknown global" not in line and "UnknownType" not in line]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
