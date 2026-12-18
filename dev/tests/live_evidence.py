"""Persisted live evidence: agent contract, receiver compaction/rebuild, analyzer fusion, MCP sweep.
No executor, game or network. Run: python -I -B dev/tests/live_evidence.py"""
import importlib.util
import inspect
import json
import re
import os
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
close_index, GameRefIndex = probe_tests.close_index, probe_tests.GameRefIndex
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
    def test_evidence_growth_overlays_without_rebuild_and_carries_over(self):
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
                self.assertEqual(len(builds), 1)  # evidence alone no longer rebuilds: it is overlaid
                overlay = json.loads((out / "live-evidence.json").read_text(encoding="utf-8"))
                self.assertEqual((overlay["rev"], overlay["argShapes"][0]["count"]), (1, 4))
                status = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
                self.assertEqual((status["reason"], status["liveEvidence"], status["evidenceRev"], status["generation"]), ("update", 1, 1, 1))
                # New session of the same place: the old evidence is carried, new evidence merges on top.
                (base / "manifest.json").write_text(json.dumps({"live": True, "placeId": 7, "session": "bbbb2222"}), encoding="utf-8")
                (base / "live-status.json").write_text(json.dumps({"seq": 1, "session": "bbbb2222", "placeId": 7, "phase": "steady"}), encoding="utf-8")
                (base / "manifest.partial.jsonl").write_text(json.dumps(record) + "\n" + json.dumps(dict(record, liveId=2, index=2)) + "\n", encoding="utf-8")
                (base / "evidence.partial.jsonl").write_text(json.dumps(dict(shape(ACTION, "S->C", 1, [2], ["number", "number"]), session="s2")) + "\n", encoding="utf-8")
                for _ in range(40):
                    now += 0.5
                    rx.step(now)
                self.assertEqual(len(builds), 2)  # the new session is a real rebuild and folds the carried evidence once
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


class OverlayBase:
    """Shared helpers for the overlay test classes (no tests here, so subclasses do not inherit each other's tests)."""
    mcp = probe_tests.mcp

    def make(self, tmp, **status):
        out = Path(tmp) / "out"
        out.mkdir()
        build_fixture(out / "gen-000001")
        doc = {"generation": 1, "workspace": "gen-000001", "scripts": 3, "remotes": 2, "placeId": 1, "liveEvidence": 0,
               "evidenceRev": 0, "evidenceFolded": 0}
        doc.update(status)
        self.write_status(out, doc)
        return out

    @staticmethod
    def write_status(out, doc):
        (out / "live-status.json").write_text(json.dumps(doc), encoding="utf-8")

    @staticmethod
    def write_overlay(out, rev, shapes, place=1):
        (out / "live-evidence.json").write_text(json.dumps({"rev": rev, "at": 1000.5, "placeId": place, "argShapes": shapes}), encoding="utf-8")
        status = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
        status.update(evidenceRev=rev, evidenceAt=1000.5, liveEvidence=len(shapes))
        (out / "live-status.json").write_text(json.dumps(status), encoding="utf-8")

    def action(self, holder, untyped=False):
        index = holder.get()
        found = index.get_remote_protocol("Action", 5, untyped)
        return index, found


class OverlayTests(OverlayBase, unittest.TestCase):
    """Wave 16: evidence recorded after a generation was built reaches get_protocol without a rebuild."""

    def test_overlay_types_slots_filters_untyped_and_keeps_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.make(tmp)
            holder = self.mcp._IndexHolder(out)
            try:
                index, before = self.action(holder)
                self.assertEqual(before["remotes"][0]["signatureSources"]["s2c"], "??")
                self.assertNotIn("evidenceOverlay", before)
                self.assertEqual(index.get_remote_protocol("", 10, True)["untypedTotal"], 1)
                self.write_overlay(out, 1, [shape(ACTION, "S->C", 3, [2], ["string", "number"]), shape("ReplicatedStorage/Nowhere", "S->C", 1, [1], ["string"])])
                index, after = self.action(holder)
                item = after["remotes"][0]
                self.assertEqual((item["signature"]["s2c"], item["signatureSources"]["s2c"]), ("OnClientEvent(string, number)", "OO"))
                self.assertTrue(item["liveSpy"]["overlay"])
                self.assertEqual(item["liveSpy"]["liveShape"]["evidence"], "observed-live-shape")
                self.assertEqual(after["evidenceOverlay"], {"rev": 1, "at": 1000.5, "applied": 1, "unmatched": 1})
                typed = index.get_remote_protocol("", 10, True)
                self.assertEqual((typed["untypedTotal"], typed["remotes"]), (0, []))
                self.assertEqual(typed["evidenceOverlay"]["rev"], 1)
                self.assertEqual(holder.reloads, 0)  # no generation change: the index was not rebuilt
                self.assertEqual(index.get_game_brain()["stats"]["liveEvidence"], 1)
                status = self.mcp._live_status(holder)
                self.assertEqual((status["evidenceRev"], status["evidenceOverlay"]["applied"], status["liveEvidence"]), (1, 1, 2))
                # tool layer: protected from budget trimming, even on a tiny budget
                data = self.mcp._dispatch_tool(index, "get_protocol", {"untyped": False, "query": "Action", "budget_bytes": 2000})
                self.assertEqual(data["evidenceOverlay"]["rev"], 1)
                # a newer revision replaces (superset), it does not add
                self.write_overlay(out, 2, [shape(ACTION, "S->C", 9, [1], ["string"])])
                index, again = self.action(holder)
                self.assertEqual(again["remotes"][0]["signature"]["s2c"], "OnClientEvent(string, ??)")
                self.assertEqual((again["evidenceOverlay"]["rev"], again["remotes"][0]["liveSpy"]["serverToClientCount"]), (2, 9))
            finally:
                close_index(holder.index)

    def test_overlay_is_parsed_once_per_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.make(tmp)
            holder = self.mcp._IndexHolder(out)
            try:
                self.write_overlay(out, 1, [shape(ACTION, "S->C", 3, [2], ["string", "number"])])
                holder.get()
                raw = holder._ov_raw
                for _ in range(5):
                    holder.get()
                self.assertIs(holder._ov_raw, raw)
                self.assertIs(holder.index._overlay, holder._ov_active)
            finally:
                close_index(holder.index)

    def test_generation_that_already_holds_the_evidence_makes_overlay_a_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.make(tmp)
            holder = self.mcp._IndexHolder(out)
            try:
                self.write_overlay(out, 3, [shape(ACTION, "S->C", 3, [2], ["string", "number"])])
                self.assertIn("evidenceOverlay", self.action(holder)[1])
                status = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
                status["evidenceFolded"] = 3  # a rebuild folded revision 3 into its snapshot
                self.write_status(out, status)
                index, found = self.action(holder)
                self.assertNotIn("evidenceOverlay", found)
                self.assertNotIn("overlay", found["remotes"][0].get("liveSpy") or {})
                self.assertEqual(found["remotes"][0]["signatureSources"]["s2c"], "??")
                # a later overlay (rev 4 > folded 3) applies again
                self.write_overlay(out, 4, [shape(ACTION, "S->C", 3, [2], ["string", "number"])])
                self.assertEqual(self.action(holder)[1]["evidenceOverlay"]["rev"], 4)
                # evidence of another place is never shown
                self.write_overlay(out, 5, [shape(ACTION, "S->C", 3, [2], ["string", "number"])], place=99)
                self.assertNotIn("evidenceOverlay", self.action(holder)[1])
            finally:
                close_index(holder.index)

    def test_same_size_rewrite_within_one_tick_is_read_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.make(tmp)
            holder = self.mcp._IndexHolder(out)
            try:
                self.write_overlay(out, 1, [shape(ACTION, "S->C", 9, [1], ["string"])])
                self.assertEqual(self.action(holder)[1]["evidenceOverlay"]["rev"], 1)
                path = out / "live-evidence.json"
                before = os.stat(path)
                self.write_overlay(out, 2, [shape(ACTION, "S->C", 9, [1], ["string"])])  # same length as rev 1
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # as if written in the same tick
                self.assertEqual(os.stat(path).st_size, before.st_size)
                self.assertEqual(self.action(holder)[1]["evidenceOverlay"]["rev"], 2)
            finally:
                close_index(holder.index)

    def test_slot_counters_follow_the_overlay_exactly_and_never_double_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.make(tmp)
            holder = self.mcp._IndexHolder(out)
            try:
                base = holder.get().get_game_brain()["stats"]["sToCArgTypes"]
                self.write_overlay(out, 1, [shape(ACTION, "S->C", 9, [1], ["string"])])  # fills one of the two S->C slots
                index, found = self.action(holder)
                self.assertEqual(found["remotes"][0]["signatureSources"]["s2c"], "O?")
                over = index.get_game_brain()["stats"]
                self.assertEqual({k: over["sToCArgTypes"][k] - base[k] for k in base},
                                 {k: (1 if k in {"known", "observed"} else 0) for k in base})
                # a rebuild folded revision 1 into its snapshot: overlay off, the (rebuilt) counters are used as they are
                status = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
                status["evidenceFolded"] = 1
                self.write_status(out, status)
                index, found = self.action(holder)
                self.assertNotIn("evidenceOverlay", found)
                self.assertEqual(index.get_game_brain()["stats"]["sToCArgTypes"], base)
                # newer evidence on top of the fold counts the slot once (rev 2 > folded 1)
                self.write_overlay(out, 2, [shape(ACTION, "S->C", 9, [1], ["string"])])
                index, _ = self.action(holder)
                self.assertEqual(index.get_game_brain()["stats"]["sToCArgTypes"]["observed"], base["observed"] + 1)
            finally:
                close_index(holder.index)

    def test_static_workspace_is_unaffected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = build_fixture(Path(tmp) / "static")
            (Path(tmp) / "static" / "live-evidence.json").write_text(json.dumps({"rev": 9, "argShapes": [shape(ACTION, "S->C", 1, [1], ["string"])]}), encoding="utf-8")
            holder = self.mcp._IndexHolder(root)
            try:
                found = holder.get().get_remote_protocol("Action", 5)
                self.assertNotIn("evidenceOverlay", found)
                self.assertEqual(found["remotes"][0]["signatureSources"]["s2c"], "??")
                self.assertIsNone(holder.index._overlay)
                self.assertNotIn("evidenceOverlay", self.mcp._live_status(holder))
            finally:
                close_index(holder.index)

    def test_shared_helper_is_identical_and_matches_build_time_fusion(self):
        from potassium_ref_pkg import surface
        from potassium_ref_query_pkg import index as index_mod
        for name in ("_live_clean_type", "live_remote_lookup", "live_shape_map", "fuse_live_shape", "live_listener_map", "fuse_live_listener",
                     "live_absent_bound", "_sig_direction", "merge_remote_signature"):
            self.assertEqual(inspect.getsource(getattr(surface, name)), inspect.getsource(getattr(index_mod, name)), name)
        with tempfile.TemporaryDirectory() as tmp:
            plain = build_fixture(Path(tmp) / "plain")
            gen = Path(tmp) / "out" / "gen-000001"
            gen.parent.mkdir()
            shutil.copytree(plain, gen)
            shutil.rmtree(gen / "_ref")
            (gen.parent / "_stage").mkdir()
            shapes = [shape(ACTION, "S->C", 3, [2], ["string", "number"]), shape(ACTION, "C->S", 2, [2], ["string|nil", "Vector3"]),
                      shape("Remotes.Action", "S->C", 7, [3], ["a", "b", "c"])]
            (gen.parent / "_stage" / "live-evidence.json").write_text(json.dumps({"argShapes": shapes}), encoding="utf-8")
            ref.run(gen)
            built = json.loads((gen / "_ref" / "graph.json").read_text(encoding="utf-8"))
            expected = next(p for p in built["protocol"] if p["logicalPath"].endswith("Remotes/Action"))
            base = GameRefIndex(plain, fast=True)
            try:
                base.set_overlay({"rev": 1, "at": 1.0, "shapes": shapes})
                got = next(p for p in base.protocol if p["logicalPath"].endswith("Remotes/Action"))
            finally:
                close_index(base)
            got = dict(got, liveSpy={k: v for k, v in got["liveSpy"].items() if k != "overlay"})
            self.assertEqual(got, expected)  # overlay == what a full rebuild would have fused


def listener(path, state, at=1000, checks=2, direction="S->C"):
    return {"kind": "listener", "path": path, "className": "RemoteEvent", "direction": direction, "state": state, "checks": checks, "at": at}


def synth(listeners=None, sends=None, spy=None, cls="RemoteEvent", live=None, **extra):
    """A protocol entry as graph.json holds it, for the pure signature / reason functions."""
    item = {"id": "r", "logicalPath": "ReplicatedStorage/R", "className": cls, "sends": sends or [], "listeners": listeners or []}
    if spy is not None:
        item["liveSpy"] = spy
    if live is not None:
        item["liveListener"] = live
    item.update(extra)
    return item


def sc_listener(*params):
    return {"script": "x", "line": 1, "api": "OnClientEvent:Connect", "direction": "server->client", "params": list(params)}


def spy_s2c(count, arities, types):
    return {"count": count, "clientToServerCount": 0, "serverToClientCount": count, "observedArgTypes": [], "observedListenerArgTypes": types,
            "liveShape": {"evidence": "observed-live-shape", "clientToServerCount": 0, "serverToClientCount": count, "arities": {"S->C": arities}}}


class ArityBoundTests(unittest.TestCase):
    """Wave 17 D1: >= 20 events and a max arity below the handler's param count make the trailing slots absent, not unknown."""
    sig = staticmethod(__import__("potassium_ref_query_pkg.index", fromlist=["x"]).merge_remote_signature)

    def test_threshold_at_20_events(self):
        for count, absent in ((19, False), (20, True), (89, True)):
            m = self.sig(synth([sc_listener("a", "b")], spy=spy_s2c(count, [1], ["Instance:Part"])))
            self.assertEqual(m["signature"]["s2c"], "OnClientEvent(Instance:Part, nil)" if absent else "OnClientEvent(Instance:Part, ??)", count)
            self.assertEqual(m["signatureSources"]["s2c"], "OA" if absent else "O?", count)
            # an absent slot is known not to be sent, not an observed type: it is reported beside typedSlots, never inside it
            self.assertEqual((m["typedSlots"], m["totalSlots"]), (1, 2), count)
            self.assertEqual(m.get("absent"), {"s2c": [2]} if absent else None, count)
            self.assertEqual(m.get("absentSlots"), 1 if absent else None, count)

    def test_absent_slots_are_not_typed_and_not_untyped(self):
        # 1 observed slot + 2 absent ones: typed 1/3 with 2 absent, and nothing left for a live watch to resolve
        absent_only = synth([sc_listener("a", "b", "c")], spy=spy_s2c(25, [1], ["string"]))
        m = self.sig(absent_only)
        self.assertEqual((m["signature"]["s2c"], m["signatureSources"]["s2c"]), ("OnClientEvent(string, nil, nil)", "OAA"))
        self.assertEqual((m["typedSlots"], m["absentSlots"], m["totalSlots"]), (1, 2, 3))
        from potassium_ref_pkg import surface
        self.assertEqual(surface.merge_remote_signature(absent_only), m)
        unknown = synth([sc_listener("a", "b", "c")], spy=spy_s2c(19, [1], ["string"]))  # too few events: slots 2-3 stay unknown
        rows = GameRefIndex._untyped_protocol("", [absent_only, unknown], 10)
        self.assertEqual([r["signatureSources"]["s2c"] for r in rows["remotes"]], ["O??"])

    def test_variable_arity_uses_the_max_and_bigger_params_stay_unknown(self):
        m = self.sig(synth([sc_listener("a", "b", "c")], spy=spy_s2c(40, [1, 2], ["string", "number"])))
        self.assertEqual((m["signature"]["s2c"], m["signatureSources"]["s2c"], m["absent"]), ("OnClientEvent(string, number?, nil)", "OOA", {"s2c": [3]}))
        full = self.sig(synth([sc_listener("a", "b")], spy=spy_s2c(40, [1, 2], ["string", "number"])))  # arity reaches the params: nothing absent
        self.assertNotIn("absent", full)
        self.assertEqual(full["typedSlots"], full["totalSlots"])
        short = self.sig(synth([sc_listener("a")], spy=spy_s2c(40, [1, 2], ["string", "number"])))  # more args than params: unchanged
        self.assertNotIn("absent", short)

    def test_only_unknown_slots_and_never_variadic_handlers(self):
        typed = self.sig(synth([sc_listener("a", "b")], spy=spy_s2c(30, [1], ["string"]), inferredListenerArgTypes=["string", "number"]))
        self.assertEqual((typed["signatureSources"]["s2c"], typed["signature"]["s2c"]), ("OU", "OnClientEvent(string, number?)"))  # a typed slot is never overridden
        self.assertNotIn("absent", typed)
        variadic = self.sig(synth([sc_listener("a", "...")], spy=spy_s2c(30, [1], ["string"])))
        self.assertNotIn("absent", variadic)
        self.assertEqual(variadic["signatureSources"]["s2c"][0], "O")
        no_listener = self.sig(synth([], spy=spy_s2c(30, [1], ["string"])))
        self.assertNotIn("absent", no_listener)

    def test_static_senders_bound_the_absent_slots(self):
        def send(count, shapes, api="FireClient"):
            return {"script": "s", "line": 2, "api": api, "direction": "server->client", "argCount": count, "argShapes": shapes}
        three = synth([sc_listener("a", "b", "c")], sends=[send(4, ["p", "f(x)", "g(y)", "h(z)"])], spy=spy_s2c(50, [1, 2], ["string", "number"]))
        m = self.sig(three)  # a static call site passes 3 args: slot 3 stays unknown
        self.assertEqual((m["signatureSources"]["s2c"], m.get("absent")), ("OO?", None))
        two = synth([sc_listener("a", "b", "c")], sends=[send(3, ["p", "f(x)", "v"])], spy=spy_s2c(50, [1, 2], ["string", "number"]))
        m = self.sig(two)  # static max arity 2 equals the live max: slot 3 is absent
        self.assertEqual((m["signatureSources"]["s2c"], m["absent"]), ("OOA", {"s2c": [3]}))
        all_clients = synth([sc_listener("a", "b", "c")], sends=[send(3, ["f(x)", "g(y)", "h"], "FireAllClients")], spy=spy_s2c(50, [1, 2], ["string", "number"]))
        self.assertNotIn("absent", self.sig(all_clients))  # FireAllClients has no player argument
        for vararg in (["p", "f(x)", "..."], ["p", "table.unpack(t)"], ["p", "f()"], ["p", "self:Get()"], ["p", "a.b(x)"], ["p", "g(y)", "call"]):
            m = self.sig(synth([sc_listener("a", "b", "c")], sends=[send(len(vararg), vararg)], spy=spy_s2c(50, [1, 2], ["string", "number"])))
            self.assertNotIn("absent", m, vararg)
        # a call in a non-last position is one value: FireServer(f(), 1) has arity 2, so slot 3 is still absent
        mid = synth([{"script": "x", "line": 1, "api": "OnServerEvent:Connect", "direction": "client->server", "params": ["plr", "a", "b", "c"]}],
                    sends=[{"script": "s", "line": 2, "api": "FireServer", "direction": "client->server", "argCount": 2, "argShapes": ["f()", "1"]}],
                    spy={"count": 50, "clientToServerCount": 50, "serverToClientCount": 0, "observedArgTypes": [],
                         "liveShape": {"evidence": "observed-live-shape", "clientToServerCount": 50, "serverToClientCount": 0, "arities": {"C->S": [2]}}})
        m = self.sig(mid)
        self.assertEqual(m["absent"], {"c2s": [3]})
        # a quoted string that merely looks like a call is not a call
        lit = json.loads(json.dumps(mid))
        lit["sends"][0]["argShapes"] = ["1", '"x(y)"']
        self.assertEqual(self.sig(lit)["absent"], {"c2s": [3]})
        from potassium_ref_pkg import surface
        for it in (three, two, all_clients, mid, lit):
            self.assertEqual(surface.merge_remote_signature(it), self.sig(it))  # rebuild-time and query-time paths agree

    def test_c2s_needs_outgoing_evidence_and_a_handler(self):
        handler = {"script": "s", "line": 1, "api": "OnServerEvent:Connect", "direction": "client->server", "params": ["player", "a", "b"]}
        spy = {"count": 30, "clientToServerCount": 30, "serverToClientCount": 0, "observedArgTypes": ["string"],
               "liveShape": {"evidence": "observed-live-shape", "clientToServerCount": 30, "serverToClientCount": 0, "arities": {"C->S": [1]}}}
        m = self.sig(synth([handler], spy=spy))
        self.assertEqual((m["signature"]["c2s"], m["signatureSources"]["c2s"], m["absent"]), ("FireServer(string, nil)", "OA", {"c2s": [2]}))
        spy["liveShape"]["clientToServerCount"] = 19
        spy["clientToServerCount"] = 19
        self.assertNotIn("absent", self.sig(synth([handler], spy=spy)))
        spy["liveShape"]["clientToServerCount"] = 30
        self.assertNotIn("absent", self.sig(synth([], spy=spy)))  # no handler: no declared params to bound


class UnknownReasonTests(unittest.TestCase):
    idx = __import__("potassium_ref_query_pkg.index", fromlist=["x"])

    def reasons(self, item, live_any=True):
        return self.idx.unknown_reasons(item, self.idx.merge_remote_signature(item), live_any)

    def test_vocabulary(self):
        send = {"script": "x", "line": 1, "api": "FireServer", "direction": "client->server", "argCount": 1, "argShapes": ["x"]}
        silent = [sc_listener("a")]
        self.assertEqual(self.reasons(synth(silent, live={"state": "none"})), {"s2c": "no-runtime-listener"})
        self.assertEqual(self.reasons(synth(silent, live={"state": "released"})), {"s2c": "no-runtime-listener"})
        self.assertEqual(self.reasons(synth(silent, live={"state": "present"})), {"s2c": "listened-not-fired"})
        self.assertEqual(self.reasons(synth([sc_listener("a")], live={"state": "present"}, spy=spy_s2c(3, [1], ["string"]))), {})  # typed by evidence
        self.assertEqual(self.reasons(synth([], sends=[dict(send, direction="server->client", api="FireClient", argCount=2, argShapes=["p", "x"])],
                                            spy=spy_s2c(0, [], []))), {"s2c": "no-static-listener"})
        self.assertEqual(self.reasons(synth([sc_listener("a")])), {"s2c": "not-fired"})  # static listener, no runtime state, zero events
        self.assertEqual(self.reasons(synth([sc_listener("a", "b")], spy=spy_s2c(17, [1], ["string"]))), {"s2c": "few-events"})  # 17 < 20 events
        local = synth([], sends=[{"script": "x", "line": 1, "api": "Fire", "direction": "local", "argCount": 1, "argShapes": ["f(x)"]}], cls="BindableEvent")
        self.assertEqual(self.reasons(local), {"local": "unresolved"})  # what is left
        self.assertEqual(self.reasons(synth(silent, live={"state": "none"}), live_any=False), {"s2c": "no-live-session"})
        c2s = synth([], sends=[dict(send, argShapes=["f(x)"])])
        self.assertEqual(self.reasons(c2s), {"c2s": "c2s-not-captured"})
        self.assertEqual(self.reasons(c2s, live_any=False), {"c2s": "no-live-session"})
        seen = dict(c2s, liveSpy={"count": 3, "clientToServerCount": 3, "serverToClientCount": 0, "observedArgTypes": []})
        self.assertEqual(self.reasons(seen), {"c2s": "few-events"})
        many = dict(c2s, liveSpy={"count": 50, "clientToServerCount": 50, "serverToClientCount": 0, "observedArgTypes": []})
        self.assertEqual(self.reasons(many), {"c2s": "observed-untyped"})
        self.assertEqual(self.reasons(synth([sc_listener("a", "b")], spy=spy_s2c(20, [2], ["string", "?"]))), {"s2c": "observed-untyped"})
        self.assertEqual(self.reasons(synth([sc_listener("a", "b")], spy=spy_s2c(19, [2], ["string", "?"]))), {"s2c": "few-events"})
        self.assertEqual(self.idx.UNKNOWN_REASONS, ("no-runtime-listener", "listened-not-fired", "no-static-listener", "c2s-not-captured", "no-live-session", "not-fired", "few-events", "observed-untyped", "unresolved"))
        for reason in self.idx.UNKNOWN_REASONS:
            if reason != "unresolved":
                self.assertIn(reason, self.idx.UNKNOWN_HINTS)

    def test_listener_summary(self):
        idx = self.idx
        self.assertEqual(idx.remote_listener(synth([sc_listener("a"), sc_listener("b")])), {"static": 2, "runtime": "unknown"})
        self.assertEqual(idx.remote_listener(synth([], live={"state": "none", "at": 77})), {"static": 0, "runtime": "none", "at": 77})
        self.assertEqual(idx.remote_listener(synth([], live={"state": "bogus"}))["runtime"], "unknown")


class ListenerOverlayTests(OverlayBase, unittest.TestCase):
    """Wave 17: listener state through the overlay and a rebuild, with unknownReason / listener fields in the MCP answers."""

    @staticmethod
    def write_listener_overlay(out, rev, shapes, listeners, place=1):
        (out / "live-evidence.json").write_text(json.dumps({"rev": rev, "at": 1000.5, "placeId": place, "argShapes": shapes, "listenerState": listeners}), encoding="utf-8")
        status = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
        status.update(evidenceRev=rev, evidenceAt=1000.5, liveEvidence=len(shapes), liveListeners=len(listeners))
        (out / "live-status.json").write_text(json.dumps(status), encoding="utf-8")

    def test_reasons_follow_the_listener_state_without_a_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.make(tmp)
            holder = self.mcp._IndexHolder(out)
            try:
                index, found = self.action(holder)
                item = found["remotes"][0]
                self.assertEqual((item["listener"], item["unknownReason"]), ({"static": 1, "runtime": "unknown"}, {"s2c": "no-live-session"}))
                self.assertEqual(index.get_remote_protocol("", 10, True)["unknownReasons"], {"no-live-session": 2})
                for state, runtime, reason in (("no-listener", "none", "no-runtime-listener"), ("connected", "present", "listened-not-fired"), ("released", "released", "no-runtime-listener")):
                    self.write_listener_overlay(out, {"no-listener": 1, "connected": 2, "released": 3}[state], [], [listener(ACTION, state, at=2000)])
                    index, found = self.action(holder)
                    item = found["remotes"][0]
                    self.assertEqual(item["listener"], {"static": 1, "runtime": runtime, "at": 2000}, state)
                    self.assertEqual(item["unknownReason"], {"s2c": reason}, state)
                    self.assertEqual(item["liveListener"]["state"], runtime)
                    self.assertEqual(found["evidenceOverlay"]["listeners"], 1)
                    untyped = index.get_remote_protocol("", 10, True)
                    self.assertEqual(untyped["unknownReasons"], {reason: 2})
                    self.assertEqual(untyped["remotes"][0]["listener"]["runtime"], runtime)
                    self.assertEqual(untyped["remotes"][0]["unknownReason"], {"s2c": reason})
                    self.assertIn(reason, untyped["unknownHints"])
                self.assertEqual(holder.reloads, 0)
                status = self.mcp._live_status(holder)
                self.assertEqual(status["listeners"], {"present": 0, "none": 0, "released": 1, "unknown": 0})
                gaps = holder.index.get_game_brain()["argTypeGaps"]
                self.assertIn("2 unknown arg slots: no-runtime-listener 2", gaps)
                self.assertIn("released 1", gaps)
                # shapes arrive: the slots type and the reason disappears; listener info stays
                self.write_listener_overlay(out, 4, [shape(ACTION, "S->C", 3, [2], ["string", "number"])], [listener(ACTION, "connected", at=2100)])
                index, found = self.action(holder)
                item = found["remotes"][0]
                self.assertNotIn("unknownReason", item)
                self.assertEqual(item["listener"]["runtime"], "present")
                self.assertEqual(index.get_remote_protocol("", 10, True)["untypedTotal"], 0)
                self.assertNotIn("unknownReasons", index.get_remote_protocol("", 10, True))
            finally:
                close_index(holder.index)

    def test_c2s_hint_and_budget_protection(self):
        idx = self.idx = __import__("potassium_ref_query_pkg.index", fromlist=["x"])
        item = synth([], sends=[{"script": "x", "line": 1, "api": "FireServer", "direction": "client->server", "argCount": 1, "argShapes": ["f(x)"]}])
        extras = idx.GameRefIndex._signature_extras(item, True)
        self.assertEqual(extras["unknownReason"], {"c2s": "c2s-not-captured"})
        self.assertIn("outgoing=true", extras["unknownHint"])
        self.assertNotIn("unknownHint", idx.GameRefIndex._signature_extras(item, True, hint=False))
        self.assertEqual(extras["listener"], {"static": 0, "runtime": "unknown"})
        for key in ("unknownReasons", "unknownHints", "argTypeGaps"):
            self.assertIn(key, idx._BUDGET_PROTECTED)

    def test_rebuild_fuses_listener_state_like_the_overlay(self):
        from potassium_ref_pkg import surface
        from potassium_ref_query_pkg import index as index_mod
        with tempfile.TemporaryDirectory() as tmp:
            plain = build_fixture(Path(tmp) / "plain")
            gen = Path(tmp) / "out" / "gen-000001"
            gen.parent.mkdir()
            shutil.copytree(plain, gen)
            shutil.rmtree(gen / "_ref")
            (gen.parent / "_stage").mkdir()
            shapes = [shape(ACTION, "S->C", 30, [1], ["string"])]
            listeners = [listener(ACTION, "connected", at=1234), listener("ReplicatedStorage/Nowhere", "no-listener")]
            (gen.parent / "_stage" / "live-evidence.json").write_text(json.dumps({"argShapes": shapes, "listenerState": listeners}), encoding="utf-8")
            ref.run(gen)
            built = json.loads((gen / "_ref" / "graph.json").read_text(encoding="utf-8"))
            expected = next(p for p in built["protocol"] if p["logicalPath"].endswith("Remotes/Action"))
            self.assertEqual(built["stats"]["liveListeners"], 1)
            self.assertNotIn("1234", json.dumps(built))  # observation times never reach graph.json (determinism)
            base = GameRefIndex(plain, fast=True)
            try:
                base.set_overlay({"rev": 1, "at": 1.0, "shapes": shapes, "listeners": listeners})
                got = next(p for p in base.protocol if p["logicalPath"].endswith("Remotes/Action"))
            finally:
                close_index(base)
            got = dict(got, liveSpy={k: v for k, v in got["liveSpy"].items() if k != "overlay"}, liveListener={k: v for k, v in got["liveListener"].items() if k != "at"})
            self.assertEqual(got, expected)
            self.assertEqual(expected["liveListener"], {"state": "present", "checks": 2})
            # D1 agrees between the rebuild path (surface) and the query path (index): both see 30 events of arity 1 vs 2 params
            a, b = surface.merge_remote_signature(expected), index_mod.merge_remote_signature(got)
            self.assertEqual(a, b)
            self.assertEqual((a["signature"]["s2c"], a["signatureSources"]["s2c"], a["absent"]), ("OnClientEvent(string, nil)", "OA", {"s2c": [2]}))
            md = (gen / "_ref" / "PROTOCOL.md").read_text(encoding="utf-8")
            self.assertIn("OnClientEvent(string, nil)", md)


    def test_rebuild_keeps_the_latest_listener_state_when_two_paths_match(self):
        # Two records reach the same remote (its own path and a by-name match elsewhere); the later observation must win
        # even though observation times are not written to graph.json and the newer record sorts first by path.
        with tempfile.TemporaryDirectory() as tmp:
            plain = build_fixture(Path(tmp) / "plain")
            shutil.rmtree(plain / "_ref")
            listeners = [listener(ACTION, "released", at=2000), listener("Workspace/Zed/Action", "connected", at=1000)]
            (plain / "live-evidence.json").write_text(json.dumps({"argShapes": [], "listenerState": listeners}), encoding="utf-8")
            ref.run(plain)
            built = json.loads((plain / "_ref" / "graph.json").read_text(encoding="utf-8"))
            action = next(p for p in built["protocol"] if p["logicalPath"].endswith("Remotes/Action"))
            self.assertEqual(action["liveListener"]["state"], "released")
            self.assertNotIn("2000", json.dumps(built["mechanics"]["gameContext"]))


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

    def test_permanent_namecall_hook_harness(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        text = LUAU.read_text(encoding="utf-8")
        block = text.split("-- OUTGOING-HOOK-BEGIN")[1].split("-- OUTGOING-HOOK-END")[0]
        script = HARNESS_HEAD + block + PERMANENT_BODY
        with tempfile.TemporaryDirectory(prefix="outhook-") as d:
            path = Path(d) / "t.luau"
            path.write_text(script, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PERMANENT_OK", r.stdout)

    def test_namecall_hook_is_installed_once_and_never_restored(self):
        text = LUAU.read_text(encoding="utf-8")
        # one install site (OUTGOING.ensureHook) and no restore call anywhere
        self.assertEqual(text.count('"__namecall"'), 1)
        self.assertIn('pcall(hookmetamethod, game, "__namecall", hook)', text)
        self.assertNotIn("hookCtx.original)", text)
        for needle in ('OUTGOING.sharedKey = "__AHL_LIVE_NAMECALL"', "env[OUTGOING.sharedKey] = shared", "if handler == nil then",
                       "pcall(OUTGOING.deactivate, hookCtx)", "pcall(OUTGOING.deactivate, nil)"):
            self.assertIn(needle, text)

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
        every = [json.loads(l[5:]) for l in out.splitlines() if l.startswith("LINE ")]
        lines = [l for l in every if l["kind"] == "argShape"]
        listeners = [l for l in every if l["kind"] == "listener"]
        self.assertEqual([l["state"] for l in listeners[-4:]], ["no-listener", "connected", "released", "released"])
        self.assertTrue(all(l["direction"] == "S->C" and isinstance(l["at"], int) and l["checks"] >= 1 for l in listeners))
        self.assertEqual(live.compact_listeners(every)[-1]["state"], "released")  # the receiver reads what the agent wrote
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


PERMANENT_BODY = """
env = {}
probeCapabilities = { hookmetamethod = true }
hookBroken = false
game = {}
function newcclosure(f) return f end
local base = function(self, ...) return "base", select("#", ...) end
installed = base
installs = 0
function hookmetamethod(obj, name, fn)
	installs += 1
	local prev = installed
	installed = fn
	return prev
end
local remote = {}
local shared, how = OUTGOING.ensureHook()
assert(shared and how == "installed" and installs == 1 and env.__AHL_LIVE_NAMECALL == shared, "install")
local ours = installed

-- idle: pure pass-through, nothing recorded, nil holes kept
local r, n = ours(remote, 1, nil, 3)
assert(r == "base" and n == 3, "idle pass-through")

-- a second watch or a re-run of the agent (same getgenv) reuses the hook: no second install
local again, how2 = OUTGOING.ensureHook()
assert(again == shared and how2 == "reused" and installs == 1, "reuse")

-- another script (a hub) hooks after us: hub -> ours -> base
local hubSeen = 0
local hubOld
hubOld = hookmetamethod(game, "__namecall", function(self, ...)
	hubSeen += 1
	return hubOld(self, ...)
end)
local hub = installed

-- a watch records through the hub's chain
local rec = OUTGOING.newRecord()
local ctx = { byRemote = { [remote] = rec } }
OUTGOING.activate(shared, ctx)
local a, cnt = hub(remote, "x", 2)
assert(a == "base" and cnt == 2 and rec.count == 1 and hubSeen == 1, "active record through hub")

-- end of the watch: only the flag changes, the hub stays on top of the chain
OUTGOING.deactivate(ctx)
assert(installed == hub and installs == 2, "hub hook must stay installed after the watch")
hub(remote, "y")
assert(rec.count == 1 and hubSeen == 2, "idle after deactivate")

-- a stale ctx never switches off a newer watch
local ctx2 = { byRemote = { [remote] = rec } }
OUTGOING.activate(shared, ctx2)
OUTGOING.deactivate(ctx)
hub(remote, "z")
assert(rec.count == 2, "stale deactivate turned off a newer watch")

-- agent Stop(): everything idle, hook still installed
OUTGOING.deactivate(nil)
hub(remote, "w")
assert(rec.count == 2 and installed == hub and installs == 2, "stop")

-- unsupported executor: no install, clear reason
env = {}
probeCapabilities = { hookmetamethod = false }
local none, why = OUTGOING.ensureHook()
assert(none == nil and string.find(why, "unsupported", 1, true) and installs == 2, "unsupported")
print("PERMANENT_OK")
"""

OBSERVE_HEAD = """
local root = "AHL Live/test"
local session = "s1"
local function try(fn, ...) local ok, a = pcall(fn, ...) if ok then return a end return nil end
local function safeJsonString(v) return tostring(v or "") end
local function safeJsonNumber(v) return v end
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
local function lineCount() return select(2, string.gsub(fs[EVIDENCE.file] or "", '"kind":"argShape"', "")) end
local function lstates()
	local out = {}
	for l in string.gmatch(fs[EVIDENCE.file] or "", "[^\\n]+") do
		if string.find(l, '"kind":"listener"', 1, true) then
			table.insert(out, (string.match(l, '"state":"([%w%-]+)"')))
		end
	end
	return out
end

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
assert(status().droppedByCap == 2 and lineCount() == 3, "cap not respected") -- the shape line and the listener line
assert(status().listenerCapped == true, "cap flag not set")
local droppedBefore = status().droppedByCap
now = 501; OBSERVE.flush(true)
assert(status().droppedByCap == droppedBefore and status().listenerCapped == true, "capped listener batch rebuilt")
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

-- 9. listener-state lines: no-listener -> connected -> released, a line per change (not per check), counted in status
knownRemotes[remote] = nil
local quiet = newRemote("ReplicatedStorage/Remotes/Quiet")
knownRemotes[quiet] = true
local base = #lstates()
now = 1000; OBSERVE.setOn(true); OBSERVE.tick()
assert(status().listenerState.noListener == 1 and status().listenerState.connected == 0, "no-listener state")
now = 1031; OBSERVE.tick()
assert(#lstates() == base + 1 and lstates()[base + 1] == "no-listener", "no-listener line")
now = 1062; OBSERVE.tick()
assert(#lstates() == base + 1, "unchanged state rewritten")
local game2 = quiet.OnClientEvent:Connect(function() end)
now = 1093; OBSERVE.tick()
assert(status().listenerState.connected == 1 and lstates()[base + 2] == "connected", "connected line")
game2:Disconnect()
now = 1124; OBSERVE.tick()
assert(status().listenerState.released == 1 and lstates()[base + 3] == "released", "released line")
now = 1155; OBSERVE.tick()
assert(#lstates() == base + 3 and status().listenerState.released == 1, "released state not sticky")
assert(status().listenerLines == 3, "listener line count")
OBSERVE.setOn(false)
assert(#lstates() == base + 4 and lstates()[base + 4] == "released", "final flush rewrites states")
for l in string.gmatch(fs[EVIDENCE.file], "[^\\n]+") do
	if string.find(l, "listener", 1, true) then assert(string.find(l, '"direction":"S->C"', 1, true) and string.find(l, '"at":', 1, true) and string.find(l, '"checks":', 1, true), l) end
end

print("FIRED " .. fired)
for line in string.gmatch(fs[EVIDENCE.file], "[^\\n]+") do print("LINE " .. line) end
print("OBSERVE_OK")
"""


def mcp_status(holder):
    return probe_tests.mcp._live_status(holder)



# ---------------- Wave 19: passive outgoing timing + client pacing comparison ----------------
PACED_SENDER = ('local Reg = require(script.Parent.GrappleReplicator)\nReg.get("Lazy"):FireServer(1)\n'
                'local R = game:GetService("ReplicatedStorage").Remotes.Action\nlocal last = 0\n'
                'local function fire()\n\tif tick() - last < 0.5 then return end\n\tlast = tick()\n\tR:FireServer("buy", 3)\nend\nreturn {}')


def timing_row(path=ACTION, sends=6, gaps=None, min_gap=3.0, per_sec=4, starts=0, done=0, rtt=None):
    hist = [0] * 16
    for index, value in (gaps or {0: sends - 1}).items():
        hist[index] = value
    row = {"kind": "timing", "path": path, "className": "RemoteEvent", "direction": "C->S", "sends": sends, "gaps": hist,
           "maxPerSec": per_sec, "starts": starts, "done": done, "rtt": [0] * 16}
    if min_gap is not None:
        row["minGapMs"] = min_gap
    for index, value in (rtt or {}).items():
        row["rtt"][index] = value
    return row


class TimingMathTests(unittest.TestCase):
    def helpers(self):
        from potassium_ref_pkg import surface
        from potassium_ref_query_pkg import index as index_mod
        return surface, index_mod

    def test_percentiles_from_buckets(self):
        surface, index_mod = self.helpers()
        for mod in (surface, index_mod):
            hist = [0] * 16
            self.assertIsNone(mod.timing_percentile_ms(hist, 0.5))
            hist[10] = 10  # (150, 250] ms
            self.assertEqual((mod.timing_percentile_ms(hist, 0.5), mod.timing_percentile_ms(hist, 0.95)), (200.0, 245.0))
            two = [5, 0, 5] + [0] * 13  # (0, 1] and (2, 5]
            self.assertEqual((mod.timing_percentile_ms(two, 0.5), mod.timing_percentile_ms(two, 0.95)), (1.0, 4.7))
            tail = [0] * 15 + [4]  # open-ended last bucket reports its lower edge
            self.assertEqual(mod.timing_percentile_ms(tail, 0.5), 3000.0)

    def test_edges_are_pinned_across_agent_receiver_and_query_side(self):
        surface, index_mod = self.helpers()
        text = LUAU.read_text(encoding="utf-8")
        match = re.search(r"OUTGOING\.gapEdgesMs = \{([^}]*)\}", text)
        edges = tuple(int(x) for x in match.group(1).split(",") if x.strip())
        self.assertEqual(len(edges) + 1, 16)
        self.assertEqual(edges, live.TIMING_EDGES_MS)
        self.assertEqual(edges, surface.TIMING_EDGES_MS)
        self.assertEqual(edges, index_mod.TIMING_EDGES_MS)
        for name in ("_timing_int", "_timing_hist", "timing_percentile_ms", "live_timing_map", "fuse_live_timing"):
            self.assertEqual(inspect.getsource(getattr(surface, name)), inspect.getsource(getattr(index_mod, name)), name)

    def test_live_timing_map_sums_rows_per_remote(self):
        surface, _ = self.helpers()
        by_path, by_name = surface.live_remote_lookup([("r1", ACTION, "Action")])
        rows = [timing_row(sends=3, min_gap=9.0, per_sec=2, starts=2, done=1), timing_row(path="Remotes.Action", sends=2, min_gap=4.0, per_sec=5),
                timing_row(path="Nowhere/Else", sends=7), dict(timing_row(), direction="S->C")]
        mapped = surface.live_timing_map(rows, by_path, by_name)
        self.assertEqual(list(mapped), ["r1"])
        self.assertEqual({k: mapped["r1"][k] for k in ("sends", "minGapMs", "maxPerSecond", "starts", "done")}, {"sends": 5, "minGapMs": 4.0, "maxPerSecond": 5, "starts": 2, "done": 1})


class TimingAgentTests(unittest.TestCase):
    """Runs the real OUTGOING-HOOK block (and the real evidence flush) under the luau CLI with a fake clock."""
    HEAD = HARNESS_HEAD + "local now = 0\nlocal os = { clock = function() return now end, time = function() return 1 end }\n"

    def luau(self, script):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        with tempfile.TemporaryDirectory(prefix="timing-") as d:
            path = Path(d) / "t.luau"
            path.write_text(script, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_hook_aggregates_gaps_window_and_invoke_round_trips(self):
        block = LUAU.read_text(encoding="utf-8").split("-- OUTGOING-HOOK-BEGIN")[1].split("-- OUTGOING-HOOK-END")[0]
        body = """
local remote = {}
local rec = OUTGOING.newRecord()
local ctx = { active = true, byRemote = { [remote] = rec } }
ctx.original = function(self, ...) return "r", nil, "z", nil end
local hook = OUTGOING.makeHook(ctx)
for _, t in ipairs({ 1.0, 1.0005, 1.6, 2.0 }) do now = t; hook(remote, 1) end
local t = rec.timing
assert(t.sends == 4 and rec.count == 4, "sends")
assert(math.abs(t.minGap - 0.5) < 1e-6, "min gap " .. tostring(t.minGap))
assert(t.gaps[1] == 1 and t.gaps[13] == 1 and t.gaps[12] == 1, "buckets")  -- 0.5 ms, 599.5 ms, 400 ms
assert(t.maxPerSec == 3, "max per second " .. t.maxPerSec)
local total = 0
for _, n in ipairs(t.gaps) do total += n end
assert(total == 3 and #t.gaps == 16, "histogram size")
assert(t.starts == 0, "FireServer never counts an invoke")
-- InvokeServer: the round trip is measured around the unmodified original call; returns pass through with nil holes
currentMethod = "InvokeServer"
ctx.original = function(self, ...) now += 0.3; return "a", nil, "c", nil end
now = 5.0
local a, b, c, d = hook(remote, 1)
assert(a == "a" and b == nil and c == "c" and d == nil, "invoke returns altered")
assert(t.starts == 1 and t.done == 1 and t.rtt[12] == 1, "invoke timing")  -- 300 ms
-- an error in the original propagates unchanged and counts as incomplete
ctx.original = function() error("orig", 0) end
now = 6.0
local ok, err = pcall(hook, remote, 2)
assert(not ok and err == "orig", "original error altered")
assert(t.starts == 2 and t.done == 1, "incomplete invoke")
-- own calls are not timed; an inactive hook is a pure pass-through
ctx.original = function() return 1 end
callerIsOurs = true
hook(remote, 3)
callerIsOurs = false
ctx.active = false
hook(remote, 4)
assert(t.sends == 6 and t.starts == 2, "own or inactive calls timed")
print("TIMING_OK")
"""
        self.assertIn("TIMING_OK", self.luau(self.HEAD + block + body))

    def test_flush_writes_values_free_timing_lines_the_receiver_sums(self):
        text = LUAU.read_text(encoding="utf-8")
        evidence = text.split("-- EVIDENCE-BEGIN")[1].split("-- EVIDENCE-END")[0]
        block = text.split("-- OUTGOING-HOOK-BEGIN")[1].split("-- OUTGOING-HOOK-END")[0]
        head = OBSERVE_HEAD + "local now = 0\nlocal os = { clock = function() return now end, time = function() return 1 end }\n" + (
            "function getnamecallmethod() return \"InvokeServer\" end\nfunction checkcaller() return false end\n")
        body = """
local remote = {}
local rec = OUTGOING.newRecord()
local ctx = { active = true, byRemote = { [remote] = rec }, original = function() now += 0.02 return 1 end }
local hook = OUTGOING.makeHook(ctx)
local unused = OUTGOING.newRecord()
for _, t in ipairs({ 1.0, 1.01, 1.5 }) do now = t; hook(remote, "SECRET-VALUE", 5) end
local records = {
	{ path = "ReplicatedStorage/Remotes/Action", className = "RemoteFunction", count = 0, ev = EVIDENCE.new(), outgoing = rec },
	{ path = "ReplicatedStorage/Remotes/Idle", className = "RemoteEvent", count = 0, ev = EVIDENCE.new(), outgoing = unused },
}
EVIDENCE.flush(records)
for line in string.gmatch(fs[EVIDENCE.file] or "", "[^\\n]+") do print("LINE " .. line) end
print("FLUSH_OK")
"""
        out = self.luau(head + evidence + block + body)
        self.assertIn("FLUSH_OK", out)
        self.assertNotIn("SECRET-VALUE", out)
        lines = [json.loads(l[5:]) for l in out.splitlines() if l.startswith("LINE ")]
        timing = [l for l in lines if l["kind"] == "timing"]
        self.assertEqual(len(timing), 1)  # the idle remote writes nothing
        row = timing[0]
        self.assertEqual(set(row), {"kind", "path", "className", "direction", "sends", "gaps", "maxPerSec", "session", "minGapMs", "starts", "done", "rtt"})
        self.assertEqual((row["sends"], row["direction"], row["starts"], row["done"], row["maxPerSec"]), (3, "C->S", 3, 3, 3))
        compact = live.compact_timing(lines)
        self.assertEqual((compact[0]["sends"], compact[0]["minGapMs"], sum(compact[0]["gaps"]), sum(compact[0]["rtt"])), (3, 10.0, 2, 3))
        self.assertEqual(live.compact_evidence(lines), [x for x in live.compact_evidence(lines) if x["count"] > 0])  # timing lines never leak into argShapes
        self.assertEqual(sum(1 for l in lines if l["kind"] == "argShape"), 1)


class TimingOverlayTests(OverlayBase, unittest.TestCase):
    """Timing reaches get_protocol through the overlay without a rebuild and equals what a rebuild fuses; clientPacing is compared."""
    SENDER_PATCH = PACED_SENDER

    def make_paced(self, tmp, **status):
        original = probe_tests.SENDER
        probe_tests.SENDER = PACED_SENDER
        try:
            return self.make(tmp, **status)
        finally:
            probe_tests.SENDER = original

    @staticmethod
    def write_timing(out, rev, rows, place=1):
        (out / "live-evidence.json").write_text(json.dumps({"rev": rev, "at": 1000.5, "placeId": place, "argShapes": [], "timing": rows}), encoding="utf-8")
        status = json.loads((out / "live-status.json").read_text(encoding="utf-8"))
        status.update(evidenceRev=rev, evidenceAt=1000.5)
        (out / "live-status.json").write_text(json.dumps(status), encoding="utf-8")

    def test_static_pacing_then_timing_overlay_without_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.make_paced(tmp)
            holder = self.mcp._IndexHolder(out)
            try:
                index, before = self.action(holder)
                item = before["remotes"][0]
                self.assertEqual(item["clientPacing"]["buy"]["minInterval"], 0.5)
                self.assertEqual(item["clientPacing"]["buy"]["via"], ["time-guard"])
                self.assertEqual(item["pacing"], ">=0.5s time-guard")
                self.assertIn("NOT the server's limit", before["pacingHint"])
                self.assertNotIn("liveTiming", item)
                self.assertIn("NOT the server limit", index.get_game_brain()["clientPacing"])
                self.assertEqual(index.get_game_brain()["stats"]["pacing"], {"remotes": 1, "pacedRemotes": 1, "pacedSites": 1})
                # a script that ran faster than the game's own pace
                self.write_timing(out, 1, [timing_row(sends=30, gaps={0: 29}, min_gap=0.4, per_sec=30, starts=3, done=2, rtt={9: 2})])
                index, after = self.action(holder)
                item = after["remotes"][0]
                self.assertEqual(item["liveTiming"]["sends"], 30)
                self.assertEqual((item["liveTiming"]["minGapMs"], item["liveTiming"]["maxPerSecond"], item["liveTiming"]["p50GapMs"]), (0.4, 30, 0.5))
                self.assertEqual(item["liveTiming"]["invokeRtt"], {"p50Ms": 125.0, "p95Ms": 147.5, "incomplete": 1})
                self.assertEqual(item["observedVsClient"]["verdict"], "faster-than-client")
                self.assertEqual(item["observedVsClient"]["clientMinIntervalMs"], 500.0)
                self.assertEqual(after["evidenceOverlay"]["timing"], 1)
                self.assertEqual(holder.reloads, 0)
                status = self.mcp._live_status(holder)
                self.assertEqual(status["liveTiming"], {"remotes": 1, "sends": 30, "fasterThanClient": 1})
                # a newer revision replaces (totals), and a slow caller is within the client pace
                self.write_timing(out, 2, [timing_row(sends=4, gaps={13: 3}, min_gap=900.0, per_sec=1)])
                index, again = self.action(holder)
                self.assertEqual(again["remotes"][0]["liveTiming"]["sends"], 4)
                self.assertEqual(again["remotes"][0]["observedVsClient"]["verdict"], "within-client-pace")
                self.assertNotIn("invokeRtt", again["remotes"][0]["liveTiming"])
                self.assertEqual(self.mcp._live_status(holder)["liveTiming"]["fasterThanClient"], 0)
            finally:
                close_index(holder.index)

    def test_rebuild_fuses_timing_like_the_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = probe_tests.SENDER
            probe_tests.SENDER = PACED_SENDER
            try:
                plain = build_fixture(Path(tmp) / "plain")
            finally:
                probe_tests.SENDER = original
            gen = Path(tmp) / "out" / "gen-000001"
            gen.parent.mkdir()
            shutil.copytree(plain, gen)
            shutil.rmtree(gen / "_ref")
            (gen.parent / "_stage").mkdir()
            rows = [timing_row(sends=30, gaps={0: 29}, min_gap=0.4, per_sec=30, starts=3, done=2, rtt={9: 2}), timing_row(path="Nowhere/Else", sends=5)]
            (gen.parent / "_stage" / "live-evidence.json").write_text(json.dumps({"argShapes": [], "timing": rows}), encoding="utf-8")
            ref.run(gen)
            built = json.loads((gen / "_ref" / "graph.json").read_text(encoding="utf-8"))
            self.assertEqual(built["stats"]["liveTiming"], 1)  # unmatched row ignored
            expected = next(p for p in built["protocol"] if p["logicalPath"].endswith("Remotes/Action"))
            base = GameRefIndex(plain, fast=True)
            try:
                base.set_overlay({"rev": 1, "at": 1.0, "shapes": [], "timing": rows})
                got = next(p for p in base.protocol if p["logicalPath"].endswith("Remotes/Action"))
            finally:
                close_index(base)
            self.assertEqual((got["liveTiming"], got["observedVsClient"]), (expected["liveTiming"], expected["observedVsClient"]))
            self.assertEqual(built["mechanics"]["gameContext"]["liveTiming"], rows)  # same rows, no timestamps
            self.assertNotIn('"at"', json.dumps(expected["liveTiming"]))


if __name__ == "__main__":
    unittest.main()
