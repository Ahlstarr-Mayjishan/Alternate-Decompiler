"""Static client send pacing (potassium_ref_pkg.pacing): which construct governs a send, what the graph/MCP/_ref expose.

Run: python -I -B dev/tests/pacing.py
"""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from potassium_ref_pkg.luau_parser import Parser  # noqa: E402
from potassium_ref_pkg.pacing import COMMAND_CAP, make_pacer, pacing_label, summarize_remote  # noqa: E402

spec = importlib.util.spec_from_file_location("potassium_ref", ROOT / "scripts/potassium_ref.py")
ref = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ref
spec.loader.exec_module(ref)


def paces(source):
    """Pacing result of every R:FireServer/InvokeServer call in `source`, in source order."""
    parser = Parser(source)
    parser.block()
    pacer = make_pacer(parser)
    out = []
    for call in sorted(parser.calls, key=lambda e: e.token.start):
        callee = call.data[0]
        if callee.kind == "member" and callee.data[1] in ("FireServer", "InvokeServer"):
            out.append(pacer.pace(call))
    return out


def one(source):
    result = paces(source)
    assert len(result) == 1, result
    return result[0]


class ViaPositiveTests(unittest.TestCase):
    def test_time_guard_early_exit(self):
        got = one("local last = 0\nfunction f()\n  if tick() - last < 0.3 then return end\n  last = tick()\n  R:FireServer(1)\nend")
        self.assertEqual((got["via"], got["minInterval"], got["literal"], got["line"]), ("time-guard", 0.3, True, 3))
        self.assertNotIn("callee", got)
        self.assertNotIn("expr", got)

    def test_time_guard_wrapping_if_and_clock_alias_and_constant_folding(self):
        src = "local CD = 1 / 4\nlocal last = 0\nfunction f()\n  local now = os.clock()\n  if now - last >= CD + 0.25 then\n    last = now\n    R:FireServer(1)\n  end\nend"
        self.assertEqual(one(src)["minInterval"], 0.5)
        member = "function f()\n  if os.clock() - self.lastShot < 2 then return end\n  self.lastShot = os.clock()\n  R:FireServer(1)\nend"
        self.assertEqual((one(member)["via"], one(member)["minInterval"]), ("time-guard", 2.0))
        plus = "local last = 0\nfunction f()\n  if workspace:GetServerTimeNow() < last + 1.5 then return end\n  last = workspace:GetServerTimeNow()\n  R:FireServer(1)\nend"
        self.assertEqual(one(plus)["minInterval"], 1.5)

    def test_debounce_wait_in_the_same_function(self):
        src = "local busy = false\nfunction f()\n  if busy then return end\n  busy = true\n  R:FireServer(1)\n  task.wait(0.8)\n  busy = false\nend"
        got = one(src)
        self.assertEqual((got["via"], got["minInterval"], got["line"]), ("debounce-wait", 0.8, 6))

    def test_debounce_with_delay_reset(self):
        src = "local busy = false\nfunction f()\n  if busy then return end\n  busy = true\n  R:FireServer(1)\n  task.delay(0.7, function() busy = false end)\nend"
        self.assertEqual((one(src)["via"], one(src)["minInterval"]), ("debounce-wait", 0.7))

    def test_loop_wait(self):
        self.assertEqual(one("while task.wait(0.05) do R:FireServer(1) end")["via"], "loop-wait")
        got = one("for i = 1, 3 do\n  R:FireServer(i)\n  task.wait(0.2)\nend")
        self.assertEqual((got["via"], got["minInterval"], got["line"]), ("loop-wait", 0.2, 3))
        self.assertEqual(one("repeat\n  R:InvokeServer()\n  wait(1)\nuntil done")["minInterval"], 1.0)

    def test_config_cooldown_has_no_interval_and_a_bounded_expr(self):
        src = "local last = 0\nfunction f()\n  if tick() - last < Config.Cooldown then return end\n  last = tick()\n  R:FireServer(1)\nend"
        got = one(src)
        self.assertEqual((got["via"], got["minInterval"], got["literal"], got["expr"]), ("config-cooldown", None, False, "Config.Cooldown"))
        attr = 'function f(plr)\n  local busy = false\n  while task.wait(plr:GetAttribute("Delay") * 2) do R:FireServer(1) end\nend'
        got = one(attr)
        self.assertEqual((got["via"], got["minInterval"]), ("config-cooldown", None))
        self.assertLessEqual(len(got["expr"]), 60)
        long = "local last = 0\nfunction f()\n  if tick() - last < Settings.Combat.Skills.Fireball.CooldownSecondsBeforeTheNextCast.Value then return end\n  last = tick()\n  R:FireServer(1)\nend"
        self.assertLessEqual(len(one(long)["expr"]), 60)
        # a plain parameter or random value is not a config cooldown
        self.assertIsNone(one("function f(dt)\n  while task.wait(dt) do R:FireServer(1) end\nend"))
        self.assertIsNone(one("while task.wait(math.random(1, 3)) do R:FireServer(1) end"))


class LootCoreStyleTests(unittest.TestCase):
    SRC = (
        "local u4 = false\n"
        "local function PlayPickUpAnimation(p)\n  p:Play()\n  task.wait(0.51)\nend\n"
        "btn.Click:Connect(function()\n"
        "  if not (u4 or u19) then\n    u4 = true\n    PlayPickUpAnimation(btn)\n    R:FireServer(1)\n    u4 = false\n  end\nend)\n"
        "cash.Click:Connect(function()\n  if u4 then\n    return\n  end\n  u4 = true\n  PlayPickUpAnimation(cash)\n  R:FireServer(2)\n  u4 = false\nend)\n"
    )

    def test_callee_wait_gives_the_literal_pace_and_names_the_callee(self):
        for got in paces(self.SRC):
            self.assertEqual((got["via"], got["minInterval"], got["literal"], got["callee"]), ("debounce-wait", 0.51, True, "PlayPickUpAnimation"))
            self.assertEqual(got["line"], 4)

    def test_only_one_level_of_callee(self):
        src = "local busy = false\nlocal function inner() task.wait(1) end\nlocal function outer() inner() end\nfunction f()\n  if busy then return end\n  busy = true\n  outer()\n  R:FireServer(1)\n  busy = false\nend"
        self.assertIsNone(one(src))


class NegativeTests(unittest.TestCase):
    def test_guard_in_a_sibling_branch_does_not_dominate(self):
        src = "local last = 0\nfunction f(x)\n  if x then\n    if tick() - last < 0.3 then return end\n    last = tick()\n  end\n  R:FireServer(1)\nend"
        self.assertIsNone(one(src))
        sibling = "local busy = false\nfunction f(x)\n  if x then\n    if busy then return end\n    busy = true\n    task.wait(1)\n    busy = false\n  else\n    R:FireServer(1)\n  end\nend"
        self.assertIsNone(one(sibling))

    def test_guard_after_the_send_does_not_govern_it(self):
        src = "local last = 0\nfunction f()\n  R:FireServer(1)\n  if tick() - last < 0.3 then return end\n  last = tick()\nend"
        self.assertIsNone(one(src))

    def test_flag_without_a_yield_is_not_pacing(self):
        src = "local busy = false\nfunction f()\n  if busy then return end\n  busy = true\n  R:FireServer(1)\n  busy = false\nend"
        self.assertIsNone(one(src))

    def test_time_var_never_assigned_a_clock_is_not_pacing(self):
        self.assertIsNone(one("local last = 0\nfunction f()\n  if tick() - last < 0.3 then return end\n  R:FireServer(1)\nend"))

    def test_burst_inside_a_loop_is_not_paced_by_a_guard_outside_it(self):
        src = "local last = 0\nfunction f()\n  if tick() - last < 1 then return end\n  last = tick()\n  for i = 1, 30 do R:FireServer(i) end\nend"
        self.assertIsNone(one(src))
        nested = "while true do\n  for i = 1, 30 do R:FireServer(i) end\n  task.wait(1)\nend"
        self.assertIsNone(one(nested))

    def test_wait_without_a_number_and_conditional_waits_are_not_pacing(self):
        self.assertIsNone(one("while true do\n  R:FireServer(1)\n  task.wait()\nend"))
        self.assertIsNone(one("while true do\n  R:FireServer(1)\n  if x then task.wait(1) end\nend"))

    def test_closure_boundary_is_respected(self):
        src = "while true do\n  task.wait(1)\n  btn.Click:Connect(function() R:FireServer(1) end)\nend"
        self.assertIsNone(one(src))


class SkippableWaitTests(unittest.TestCase):
    def test_callee_wait_behind_an_early_return_does_not_count(self):
        src = "local busy = false\nlocal function anim(x)\n  if not x then return end\n  task.wait(1)\nend\nfunction f()\n  if busy then return end\n  busy = true\n  R:FireServer(1)\n  anim(false)\n  busy = false\nend"
        self.assertIsNone(one(src))
        ok = src.replace("  if not x then return end\n", "  print(x)\n")
        self.assertEqual(one(ok)["callee"], "anim")

    def test_continue_or_exit_between_send_and_loop_wait_means_no_pace(self):
        self.assertIsNone(one("while true do\n  R:FireServer(1)\n  if y then continue end\n  task.wait(1)\nend"))
        self.assertIsNone(one("for i = 1, 9 do\n  R:FireServer(i)\n  if y then break end\n  task.wait(1)\nend"))
        # before the send, or after the wait, an exit does not matter
        self.assertEqual(one("while true do\n  if y then continue end\n  R:FireServer(1)\n  task.wait(1)\nend")["via"], "loop-wait")
        self.assertEqual(one("while true do\n  task.wait(1)\n  R:FireServer(1)\n  if y then continue end\nend")["via"], "loop-wait")

    def test_flag_set_inside_an_if_is_not_unconditional(self):
        src = "local busy = false\nfunction f()\n  if busy then return end\n  if c then busy = true end\n  R:FireServer(1)\n  task.wait(1)\n  busy = false\nend"
        self.assertIsNone(one(src))
        wrapped = "local busy = false\nfunction f()\n  if not busy then\n    busy = true\n    R:FireServer(1)\n    task.wait(1)\n    busy = false\n  end\nend"
        self.assertEqual(one(wrapped)["via"], "debounce-wait")


class SummaryTests(unittest.TestCase):
    @staticmethod
    def send(script, line, command=None, via=None, interval=None):
        item = {"script": script, "line": line, "command": command, "direction": "client->server"}
        if via:
            item["pacing"] = {"via": via, "minInterval": interval, "line": line, "literal": interval is not None}
        return item

    def test_command_keying_min_literal_and_example(self):
        sends = [self.send("b", 9, "Fire", "time-guard", 0.5), self.send("a", 3, "Fire", "loop-wait", 0.2), self.send("a", 7, "Fire"),
                 self.send("a", 8, None, "config-cooldown", None), self.send("a", 9, None), self.send("a", 10, "Idle"),
                 dict(self.send("a", 11, "Server", "time-guard", 9.0), direction="server->client")]
        out, truncated, paced, total = summarize_remote(sends)
        self.assertEqual((truncated, paced, total), (False, 3, 6))
        self.assertEqual(list(out), ["*", "Fire"])  # commands without a paced site are not listed; server sends are ignored
        self.assertEqual(out["Fire"], {"minInterval": 0.2, "via": ["loop-wait", "time-guard"], "pacedSites": 2, "totalSites": 3, "example": {"script": "a", "line": 3}})
        self.assertEqual(out["*"], {"minInterval": None, "via": ["config-cooldown"], "pacedSites": 1, "totalSites": 2, "example": {"script": "a", "line": 8}})

    def test_command_cap_keeps_the_busiest_then_by_name_and_flags_truncation(self):
        sends = []
        for i in range(40):
            for site in range(1 + (i < 10)):  # first ten commands have two sites
                sends.append(self.send("s", i * 10 + site, f"Skill{i:02d}", "time-guard", 1.0))
        out, truncated, paced, total = summarize_remote(sends)
        self.assertEqual((len(out), truncated, paced, total), (COMMAND_CAP, True, 50, 50))
        self.assertEqual(sorted(out)[:10], [f"Skill{i:02d}" for i in range(10)])  # the two-site commands always survive
        self.assertNotIn("Skill39", out)  # ties resolved by name: the alphabetically last single-site commands are dropped
        self.assertEqual(list(out), sorted(out))

    def test_deterministic_under_input_order(self):
        sends = [self.send("s", i, f"C{i % 5}", "debounce-wait", 0.5 + (i % 3)) for i in range(30)]
        first = summarize_remote(sends)
        self.assertEqual(json.dumps(first), json.dumps(summarize_remote(list(reversed(sends)))))
        self.assertEqual(json.dumps(first), json.dumps(summarize_remote(sends)))

    def test_label(self):
        self.assertEqual(pacing_label({"*": {"minInterval": 0.51, "via": ["debounce-wait"], "pacedSites": 8, "totalSites": 8}}), ">=0.51s debounce-wait")
        self.assertEqual(pacing_label({"a": {"minInterval": 2.0, "via": ["time-guard"], "pacedSites": 1, "totalSites": 3},
                                       "b": {"minInterval": 0.5, "via": ["loop-wait"], "pacedSites": 1, "totalSites": 1}}), ">=0.5s time-guard+loop-wait (2/4 sites)")
        self.assertEqual(pacing_label({"*": {"minInterval": None, "via": ["config-cooldown"], "pacedSites": 1, "totalSites": 1}}), "config-cooldown (interval from config)")
        self.assertIsNone(pacing_label({}))


SENDER = (
    'local R = game:GetService("ReplicatedStorage").Remotes.Action\nlocal last = 0\n'
    'local function fire(kind)\n\tif tick() - last < 0.5 then return end\n\tlast = tick()\n\tR:FireServer("buy", 3)\nend\n'
    'local u4 = false\nlocal function anim() task.wait(0.51) end\n'
    'local function loot()\n\tif u4 then return end\n\tu4 = true\n\tanim()\n\tR:FireServer("take")\n\tu4 = false\nend\nreturn {}'
)


def build(root):
    nodes = [dict(id="root", name="ReplicatedStorage", className="ReplicatedStorage", parentId=None),
             dict(id="remotes", name="Remotes", className="Folder", parentId="root"),
             dict(id="remote", name="Action", className="RemoteEvent", parentId="remotes"),
             dict(id="sender", name="Sender", className="ModuleScript", parentId="root", rojoFile=f"src/sender/init{ref.SCRIPTS['ModuleScript']}")]
    root.mkdir(parents=True)
    (root / "src" / "sender").mkdir(parents=True)
    (root / "default.project.json").write_bytes(ref.json_bytes(dict(name="Fixture", tree={"$path": "src"})))
    (root / "studio-import-manifest.json").write_bytes(ref.json_bytes(dict(schemaVersion=2, nodes=nodes)))
    (root / "src" / "sender" / f"init{ref.SCRIPTS['ModuleScript']}").write_bytes(SENDER.encode("utf-8"))
    ref.run(root)
    return root


class EndToEndTests(unittest.TestCase):
    def test_graph_protocol_mcp_and_ref_pages(self):
        from potassium_ref_query_pkg.index import GameRefIndex
        with tempfile.TemporaryDirectory() as tmp:
            a, b = build(Path(tmp) / "a"), build(Path(tmp) / "b")
            raw = (a / "_ref" / "graph.json").read_bytes()
            self.assertEqual(raw, (b / "_ref" / "graph.json").read_bytes())  # deterministic
            graph = json.loads(raw)
            self.assertEqual(graph["stats"]["pacing"], {"remotes": 1, "pacedRemotes": 1, "pacedSites": 2})
            entry = graph["protocol"][0]
            self.assertEqual(entry["clientPacing"]["buy"]["via"], ["time-guard"])
            self.assertEqual(entry["clientPacing"]["buy"]["minInterval"], 0.5)
            self.assertEqual((entry["clientPacing"]["take"]["minInterval"], entry["clientPacing"]["take"]["via"]), (0.51, ["debounce-wait"]))
            self.assertEqual(sorted(s["pacing"]["via"] for s in entry["sends"]), ["debounce-wait", "time-guard"])
            self.assertEqual([s["pacing"].get("callee") for s in entry["sends"] if s["command"] == "take"], ["anim"])
            self.assertEqual(list(entry["clientPacing"]), sorted(entry["clientPacing"]))
            protocol_md = (a / "_ref" / "PROTOCOL.md").read_text(encoding="utf-8")
            self.assertIn("pace `>=0.5s time-guard+debounce-wait`", protocol_md)
            self.assertIn("NOT the server's limit", protocol_md)
            self.assertLessEqual(len(protocol_md.encode("utf-8")), 10000)
            listing = (a / "_ref" / "protocol" / "list.md").read_text(encoding="utf-8")
            self.assertIn("Client pacing (how fast the game's own client sends this", listing)
            self.assertIn("`take`: >=0.51s via debounce-wait (1/1 sites)", listing)
            index = GameRefIndex(a, fast=True)
            try:
                found = index.get_remote_protocol("Action", 3)
                item = found["remotes"][0]
                self.assertEqual(item["pacing"], ">=0.5s time-guard+debounce-wait")
                self.assertIn("NOT the server's limit", found["pacingHint"])
                self.assertEqual(item["clientPacing"], entry["clientPacing"])
                brain = index.get_game_brain()
                self.assertIn("1/1 client remotes (2 send sites)", brain["clientPacing"])
                self.assertIn("NOT the server limit", brain["clientPacing"])
            finally:
                if index._db is not None:
                    index._db.close()


if __name__ == "__main__":
    unittest.main()
