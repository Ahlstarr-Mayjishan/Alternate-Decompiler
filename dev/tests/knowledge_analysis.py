"""Tests for knowledge.py: library detection with versions, roblox-ts imports, name loaders, tag-bound components.

Run with Python -B:  python -B tests/knowledge_analysis.py --report <dir>/knowledge.json
All Luau below is synthetic test data written for these tests; it is parsed, never executed.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("reference_analysis", TESTS / "reference_analysis.py")
reference_analysis = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = reference_analysis
_spec.loader.exec_module(reference_analysis)
ref, Fixture, ROOT = reference_analysis.ref, reference_analysis.Fixture, reference_analysis.ROOT
QA = None


def folder(fixture, ident, name, parent, cls="Folder"):
    fixture.nodes.append(dict(id=ident, name=name, className=cls, parentId=parent))


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="kb-", dir=QA)
        self.fixture = Fixture(Path(self.temp.name) / "export")

    def tearDown(self):
        self.temp.cleanup()

    def mcp(self, *calls):
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}]
        for index, (name, arguments) in enumerate(calls, 2):
            requests.append({"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
        proc = subprocess.run([sys.executable, str(ROOT / "scripts/potassium_ref_query.py"), "mcp", str(self.fixture.root)],
                              input="\n".join(json.dumps(r) for r in requests) + "\n", capture_output=True, text=True, encoding="utf-8", check=True)
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        return [json.loads(r["result"]["content"][0]["text"]) for r in replies[1:]]

    # 1. Library detection with version -------------------------------------------------------------------
    def test_wally_index_path_link_module_and_unknown_package(self):
        f = self.fixture
        folder(f, "pkgs", "Packages", "root")
        folder(f, "idx", "_Index", "pkgs")
        folder(f, "sigdir", "sleitnick_signal@2.0.1", "idx")
        folder(f, "otherdir", "someone_tiny-util@0.3.0-rc.1", "idx")
        f.add("sig", "signal", "sigdir", "local Signal = {}\nfunction Signal.new() return setmetatable({}, Signal) end\nreturn Signal\n")
        f.add("sigsub", "Connection", "sig", "return {}\n")
        f.add("tiny", "tiny-util", "otherdir", "return {}\n")
        f.add("link", "Signal", "pkgs", 'return require(script.Parent._Index["sleitnick_signal@2.0.1"]["signal"])\n')
        f.add("game", "Shop", "movement", 'local Signal = require(game.ReplicatedStorage.Packages.Signal)\nreturn {}\n')
        graph = f.write().graph()
        sig = graph["scripts"]["sig"]["library"]
        self.assertEqual((sig["name"], sig["package"], sig["version"], sig["evidence"]), ("Signal", "sleitnick_signal", "2.0.1", "wally-path"))
        self.assertEqual(graph["scripts"]["sigsub"]["library"]["version"], "2.0.1")
        tiny = graph["scripts"]["tiny"]["library"]
        self.assertEqual((tiny["name"], tiny["category"], tiny["version"]), ("someone_tiny-util", "unknown", "0.3.0-rc.1"))
        self.assertEqual(graph["scripts"]["link"]["library"]["evidence"], "wally-link")
        self.assertEqual(graph["scripts"]["sig"]["executionContext"], "third-party-library")
        self.assertNotIn("library", graph["scripts"]["game"])
        dossier, = self.mcp(("get_script", {"view": "dossier", "query": "Packages/_Index/sleitnick_signal@2.0.1/signal"}))
        self.assertEqual(dossier["library"]["version"], "2.0.1")
        self.assertTrue(dossier["isLibrary"])

    def test_copied_library_outside_packages_is_library_by_name_and_markers(self):
        f = self.fixture
        promise_src = ("local Promise = {}\nPromise.Status = {Started='Started'}\n"
                       "local function unhandledRejection() end\nfunction Promise:andThenCall(cb) end\nreturn Promise\n")
        f.add("promise", "Promise", "movement", promise_src)
        f.add("user", "Combat", "movement", "local P = require(script.Parent.Promise)\nreturn {}\n")
        graph = f.write().graph()
        lib = graph["scripts"]["promise"]["library"]
        self.assertEqual((lib["name"], lib["evidence"], lib["confidence"]), ("Promise", "name+markers", "high"))
        self.assertTrue(graph["decompileHealth"]["perScript"]["promise"]["isLibrary"])

    def test_renamed_copy_is_medium_and_gameplay_namesake_is_not_a_library(self):
        f = self.fixture
        janitor_src = ("local J = {}\nfunction J:LinkToInstance(i) end\nJ.CurrentlyCleaning = false\n"
                       "function J:AddPromise(p) end\nfunction J:RemoveNoClean(k) end\nreturn J\n")
        f.add("renamed", "CleanupHelper", "movement", janitor_src)
        # A gameplay module that happens to be called "Signal" (traffic light): no package path, no markers.
        f.add("traffic", "Signal", "movement", "local Light = {}\nfunction Light.SetColor(c) end\nreturn Light\n")
        graph = f.write().graph()
        lib = graph["scripts"]["renamed"]["library"]
        self.assertEqual((lib["name"], lib["confidence"], lib["evidence"]), ("Janitor", "medium", "markers-only"))
        self.assertFalse(graph["decompileHealth"]["perScript"]["renamed"]["isLibrary"])  # medium never hides code
        self.assertNotIn("library", graph["scripts"]["traffic"])
        self.assertNotEqual(graph["scripts"]["traffic"]["executionContext"], "third-party-library")

    # 2. roblox-ts ---------------------------------------------------------------------------------------
    def test_roblox_ts_import_and_get_module_join_the_require_graph(self):
        f = self.fixture
        folder(f, "inc", "rbxts_include", "root")
        f.add("runtime", "RuntimeLib", "inc", "local TS = {}\nfunction TS.import(c, m, ...) end\nreturn TS\n")
        folder(f, "nm", "node_modules", "inc")
        folder(f, "scope", "@rbxts", "nm")
        folder(f, "roactpkg", "roact", "scope")
        f.add("roact", "src", "roactpkg", "local Roact = {}\nfunction Roact.createElement() end\nreturn Roact\n")
        folder(f, "tsout", "TS", "root")
        f.add("util", "util", "tsout", "local M = {}\nfunction M.clamp(x) return x end\nreturn M\n")
        f.add("main", "main", "tsout", "\n".join([
            'local v1 = require(game:GetService("ReplicatedStorage"):WaitForChild("rbxts_include"):WaitForChild("RuntimeLib"))',
            'local v2 = v1.import(script, game:GetService("ReplicatedStorage"), "TS", "util")',
            'local v3 = v1.import(script, v1.getModule(script, "@rbxts", "roact").src)',
            'local v4 = v1.import(script, script.Parent, "missing")',
            'v2.clamp(5)',
            'return {}',
        ]), cls="LocalScript")
        graph = f.write().graph()
        main = graph["scripts"]["main"]
        targets = sorted((e["target"], e.get("via")) for e in main["requires"])
        self.assertEqual(targets, [("roact", "roblox-ts"), ("runtime", None), ("util", "roblox-ts")])
        self.assertTrue(any(u["kind"] == "require" and u["reason"].startswith("roblox-ts") for u in main["unresolved"]))
        self.assertEqual(graph["stats"]["require"]["total"], 4)
        self.assertEqual(graph["scripts"]["roact"]["library"]["package"], "@rbxts/roact")
        self.assertIn("main", graph["scripts"]["util"]["requiredBy"])

    def test_ts_injected_runtime_global_form(self):
        f = self.fixture
        f.add("util", "util", "movement", "return {}\n")
        f.add("main", "main", "movement", 'local TS = _G[script]\nlocal u = TS.import(script, script.Parent, "util")\nreturn {}\n')
        graph = f.write().graph()
        self.assertEqual([(e["target"], e.get("via")) for e in graph["scripts"]["main"]["requires"]], [("util", "roblox-ts")])

    def test_non_runtime_import_method_is_not_a_require(self):
        f = self.fixture
        f.add("main", "main", "movement", 'local Store = {}\nfunction Store.import(a, b) end\nStore.import(script, "x")\nreturn {}\n')
        graph = f.write().graph()
        self.assertFalse(graph["scripts"]["main"]["requires"])
        self.assertEqual(graph["stats"]["require"]["total"], 0)

    # 3. Name loaders ------------------------------------------------------------------------------------
    def test_nevermore_loader_resolves_unique_names_and_reports_ambiguity(self):
        f = self.fixture
        folder(f, "pkg", "Packages", "root")
        f.add("loader", "loader", "pkg", "local L = {}\nfunction L.load(s) return require end\nreturn L\n")
        f.add("maid", "Maid", "pkg", "local Maid = {}\nfunction Maid.new() end\nreturn Maid\n")
        folder(f, "a", "Client", "pkg")
        folder(f, "b", "Server", "pkg")
        f.add("cfg1", "Config", "a", "return {}\n")
        f.add("cfg2", "Config", "b", "return {}\n")
        f.add("svc", "WeaponService", "pkg", "\n".join([
            "local v1 = require(script.Parent.loader).load(script)",
            'local v2 = v1("Maid")',
            'local v3 = v1("Config")',
            'local v4 = v1("DoesNotExist")',
            "v2.new()",
            "return {}",
        ]))
        graph = f.write().graph()
        svc = graph["scripts"]["svc"]
        self.assertEqual(sorted((e["target"], e.get("via")) for e in svc["requires"]), [("loader", None), ("maid", "name-loader")])
        reasons = [u["reason"] for u in svc["unresolved"] if u["kind"] == "require"]
        self.assertTrue(any("2 ModuleScripts named 'Config'" in r for r in reasons), reasons)
        self.assertTrue(any("no ModuleScript named 'DoesNotExist'" in r for r in reasons), reasons)
        self.assertEqual(graph["stats"]["require"]["total"], 4)

    def test_old_nevermore_and_nearest_copy_wins(self):
        f = self.fixture
        f.add("nm", "Nevermore", "root", "return function(name) end\n")
        folder(f, "client", "Client", "movement")
        f.add("near", "Config", "client", "return {}\n")
        f.add("far", "Config", "remotes", "return {}\n")
        f.add("ctl", "Controller", "client", 'local require = require(game.ReplicatedStorage:WaitForChild("Nevermore"))\nlocal c = require("Config")\nreturn {}\n')
        graph = f.write().graph()
        self.assertEqual(sorted((e["target"], e.get("via")) for e in graph["scripts"]["ctl"]["requires"]), [("near", "name-loader"), ("nm", None)])

    def test_shared_registry_holds_a_module(self):
        f = self.fixture
        f.add("maid", "Maid", "movement", "local Maid = {}\nfunction Maid.new() end\nreturn Maid\n")
        f.add("boot", "Boot", "movement", "shared.Maid = require(script.Parent.Maid)\nreturn {}\n", cls="LocalScript")
        f.add("user", "User", "movement", "local M = shared.Maid\nM.new()\nreturn {}\n", cls="LocalScript")
        graph = f.write().graph()
        self.assertIn({"line": 2, "source": "user", "symbol": "new", "target": "maid"}, graph["moduleCalls"])

    # 4. Tag-bound components ----------------------------------------------------------------------------
    def test_component_binder_and_flamework_tags_reach_state_bus(self):
        f = self.fixture
        folder(f, "pkg", "Packages", "root")
        f.add("component", "Component", "pkg", "local C = {}\nfunction C.new(cfg) end\nreturn C\n")
        f.add("binder", "Binder", "pkg", "local B = {}\nfunction B.new(tag, cls) end\nreturn B\n")
        f.add("lavacls", "LavaClass", "movement", "return {}\n")
        f.add("lava", "Lava", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Component)",
            'local v2 = v1.new({ Tag = "Lava", Ancestors = { workspace } })',
            "return v2",
        ]))
        f.add("binders", "Binders", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Binder)",
            'local v2 = v1.new("Hot", require(script.Parent.LavaClass))',
            "return {}",
        ]))
        f.add("door", "Door", "movement", "\n".join([
            "local Door = {}",
            'Reflect.decorate(Door, "$c:game@Door", Component, { { tag = "Door" } })',
            'game:GetService("CollectionService"):AddTag(workspace.Part, "Door")',
            "return Door",
        ]))
        graph = f.write().graph()
        tags = {t["key"]: t for t in graph["stateBus"]["tags"]}
        lava = tags["Lava"]["listeners"][0]
        self.assertEqual((lava["api"], lava["component"], lava["logicalPath"]), ("RbxUtil Component", "Lava", "ReplicatedStorage/Movement/Lava"))
        hot = tags["Hot"]["listeners"][0]
        self.assertEqual((hot["api"], hot["component"], hot["componentScript"]), ("Nevermore Binder", "LavaClass", "ReplicatedStorage/Movement/LavaClass"))
        door = tags["Door"]
        self.assertEqual(door["listeners"][0]["api"], "Flamework")
        self.assertEqual(door["listeners"][0]["component"], "Door")
        self.assertEqual(door["writerCount"], 1)
        bus, = self.mcp(("get_state_bus", {"query": "Lava"}))
        self.assertIn("RbxUtil Component", json.dumps(bus))

    def test_new_with_tag_field_on_unrelated_class_is_ignored(self):
        f = self.fixture
        f.add("item", "Item", "movement", 'local Item = {}\nfunction Item.new(c) end\nlocal x = Item.new({ Tag = "Sword" })\nreturn Item\n')
        graph = f.write().graph()
        self.assertFalse([t for t in graph["stateBus"]["tags"] if t["key"] == "Sword"])

    # 5. UI built in code -------------------------------------------------------------------------------
    def _packages(self, *names):
        folder(self.fixture, "pkg", "Packages", "root")
        for name in names:
            self.fixture.add(f"lib_{name.lower()}", name, "pkg", f"local M = {{}}\nfunction M.new() end\nreturn M\n")

    def test_react_elements_buttons_and_handler_remotes_reach_ui_map(self):
        f = self.fixture
        self._packages("React", "ReactRoblox")
        f.add("shop", "ShopApp", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.React)",
            "local v2 = require(game.ReplicatedStorage.Packages.ReactRoblox)",
            "local v3 = game.ReplicatedStorage.Remotes.Action",
            "local v4 = v1.createElement",
            "local function v5(p1)",
            '    return v4("Frame", { Size = UDim2.new(1, 0, 1, 0) }, {',
            '        BuyButton = v4("TextButton", { Text = "Buy", [v1.Event.Activated] = function()',
            '            v3:FireServer("buy", 1)',
            "        end }),",
            '        Title = v4("TextLabel", { Text = "Shop" }),',
            '        Close = v4("ImageButton", { [v1.Event.MouseButton1Click] = function() end }),',
            "    })",
            "end",
            'local v6 = v2.createRoot(Instance.new("ScreenGui"))',
            "v6:render(v1.createElement(v5))",
            "return {}",
        ]), cls="LocalScript")
        graph = f.write().graph()
        ui = graph["scripts"]["shop"]["codeUi"]
        self.assertEqual(ui["frameworks"], ["React"])
        self.assertEqual(ui["elements"], {"Frame": 1, "ImageButton": 1, "TextButton": 1, "TextLabel": 1, "v5": 1})
        self.assertEqual(ui["components"], ["v5"])
        buttons = {b["label"]: b for b in ui["buttons"]}
        self.assertEqual(set(buttons), {"Buy", "Close"})
        self.assertEqual((buttons["Buy"]["events"], buttons["Buy"]["remotes"]), (["Activated"], ["remote"]))
        self.assertNotIn("remotes", buttons["Close"])
        self.assertEqual(ui["roots"][0]["api"], "React.createRoot")
        group, = [g for g in graph["uiMap"] if g["screenGui"] == "React UI (code)"]
        self.assertEqual(group["builtWith"], ["React"])
        self.assertIn("Buy", group["staticButtons"])
        code_btn = group["scripts"][0]["codeUi"]["buttons"][0]
        self.assertEqual((code_btn["label"], code_btn["remotes"]), ("Buy", ["ReplicatedStorage/Remotes/Action"]))
        md = (f.root / "_ref/UI-MAP.md").read_text(encoding="utf-8")
        self.assertIn("Built in code", md)
        self.assertIn("Buy", md)
        ui_lookup, = self.mcp(("lookup", {"section": "ui", "query": "buy"}))
        self.assertIn("React UI (code)", json.dumps(ui_lookup))

    def test_fusion_vide_and_iris_ui(self):
        f = self.fixture
        self._packages("Fusion", "vide", "Iris")
        f.add("inv", "Inventory", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Fusion)",
            "local v2 = v1.New",
            "local v3 = v1.OnEvent",
            "local v4 = game.ReplicatedStorage.Remotes.Action",
            'local v5 = v2 "ScreenGui" {',
            '    Name = "InventoryGui",',
            "    [v1.Children] = {",
            '        v2 "TextButton" { Name = "EquipButton", Text = "Equip", [v3 "Activated"] = function() v4:FireServer("equip") end },',
            "    },",
            "}",
            "local v6 = v1.scoped(v1)",
            'local v7 = v6:New "Frame" { Name = "Panel" }',
            "return {}",
        ]), cls="LocalScript")
        f.add("menu", "Menu", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.vide)",
            "local v2 = v1.create",
            "local v3 = game.ReplicatedStorage.Remotes.Action",
            "v1.mount(function()",
            '    return v2 "TextButton" { Text = "Play", Activated = function() v3:FireServer("play") end }',
            "end, game.Players.LocalPlayer.PlayerGui)",
            "return {}",
        ]), cls="LocalScript")
        f.add("debug", "DebugPanel", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Iris)",
            'v1.Window({ "Debug" })',
            'if v1.Button({ "Reset" }).clicked() then end',
            "v1.End()",
            "return {}",
        ]), cls="LocalScript")
        f.add("plain", "Plain", "movement", "\n".join([
            "local Item = {}",
            "function Item.createElement(a, b) end",
            'Item.createElement("Frame", {})',
            'local x = Instance.new("Frame")',
            "return Item",
        ]))
        graph = f.write().graph()
        inv = graph["scripts"]["inv"]["codeUi"]
        self.assertEqual(inv["frameworks"], ["Fusion"])
        self.assertEqual(inv["elements"], {"Frame": 1, "ScreenGui": 1, "TextButton": 1})
        equip, = inv["buttons"]
        self.assertEqual((equip["label"], equip["events"], equip["remotes"]), ("Equip", ["Activated"], ["remote"]))
        self.assertEqual(inv["roots"][0]["name"], "InventoryGui")
        menu = graph["scripts"]["menu"]["codeUi"]
        self.assertEqual((menu["frameworks"], menu["buttons"][0]["label"], menu["buttons"][0]["remotes"]), (["Vide"], "Play", ["remote"]))
        self.assertEqual(menu["roots"][0]["api"], "Vide.mount")
        dbg = graph["scripts"]["debug"]["codeUi"]
        self.assertEqual((dbg["roots"][0]["name"], dbg["buttons"][0]["label"]), ("Debug", "Reset"))
        self.assertNotIn("codeUi", graph["scripts"]["plain"])
        guis = {g["screenGui"] for g in graph["uiMap"]}
        self.assertTrue({"InventoryGui", "Vide UI (code)", "Debug"} <= guis, guis)

    # 6. App state --------------------------------------------------------------------------------------
    def test_rodux_store_reducers_and_dispatch(self):
        f = self.fixture
        self._packages("Rodux")
        f.add("invred", "Inventory", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Rodux)",
            "return v1.createReducer({ items = {}, gold = 0 }, {",
            "    AddItem = function(p1, p2) return p1 end,",
            "    SpendGold = function(p1, p2) return p1 end,",
            "})",
        ]))
        f.add("setred", "Settings", "movement", "return function(s, a) return s end\n")
        f.add("store", "Store", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Rodux)",
            "local v2 = v1.combineReducers({ inventory = require(script.Parent.Inventory), settings = require(script.Parent.Settings) })",
            "return v1.Store.new(v2, nil, { v1.thunkMiddleware })",
        ]))
        f.add("shopui", "ShopUi", "movement", "\n".join([
            "local v1 = require(script.Parent.Store)",
            'v1:dispatch({ type = "AddItem", item = "Sword" })',
            'v1:dispatch({ type = "Unknown" })',
            "return {}",
        ]), cls="LocalScript")
        graph = f.write().graph()
        app = graph["stateBus"]["appState"]
        kinds = {(s["framework"], s["kind"], s["script"].split("/")[-1]) for s in app["stores"]}
        self.assertEqual(kinds, {("Rodux", "reducer", "Inventory"), ("Rodux", "reducer", "Store"), ("Rodux", "store", "Store")})
        inv, = [s for s in app["stores"] if s["script"].endswith("Inventory")]
        self.assertEqual((inv["stateKeys"], inv["actions"]), (["items", "gold"], ["AddItem", "SpendGold"]))
        root, = [s for s in app["stores"] if s["kind"] == "reducer" and s["script"].endswith("Store")]
        self.assertEqual(root["slices"], {"inventory": "ReplicatedStorage/Movement/Inventory", "settings": "ReplicatedStorage/Movement/Settings"})
        disp = {d["action"]: d for d in app["dispatches"]}
        self.assertEqual(disp["AddItem"]["handledBy"], ["ReplicatedStorage/Movement/Inventory"])
        self.assertEqual(disp["Unknown"]["handledBy"], [])
        md = (f.root / "_ref/STATE-BUS.md").read_text(encoding="utf-8")
        self.assertIn("App state", md)
        self.assertIn("AddItem", md)
        bus, = self.mcp(("lookup", {"section": "state_bus", "query": "AddItem"}))
        self.assertEqual(bus["appState"]["dispatches"][0]["action"], "AddItem")

    def test_reflex_producers_root_dispatch_and_broadcaster(self):
        f = self.fixture
        self._packages("Reflex")
        f.add("slice", "InventorySlice", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Reflex)",
            "local v2 = {}",
            "v2.inventorySlice = v1.createProducer({ coins = 0, items = {} }, {",
            "    addCoins = function(p1, p2) return p1 end,",
            "    removeItem = function(p1, p2) return p1 end,",
            "})",
            "return v2",
        ]))
        f.add("rootp", "RootProducer", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Reflex)",
            "return v1.combineProducers({ inventory = require(script.Parent.InventorySlice).inventorySlice })",
        ]))
        f.add("hud", "Hud", "movement", "local v1 = require(script.Parent.RootProducer)\nv1.addCoins(5)\nv1.notAnAction()\nreturn {}\n", cls="LocalScript")
        f.add("bcast", "Broadcast", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Reflex)",
            "local v2 = game.ReplicatedStorage.Remotes.Action",
            "local v3 = v1.createBroadcaster({",
            "    producers = {},",
            "    dispatch = function(p1, p2) v2:FireClient(p1, p2) end,",
            "})",
            "return {}",
        ]), cls="Script")
        graph = f.write().graph()
        app = graph["stateBus"]["appState"]
        prod, = [s for s in app["stores"] if s["kind"] == "producer"]
        self.assertEqual((prod["name"], prod["stateKeys"], prod["actions"]), ("inventorySlice", ["coins", "items"], ["addCoins", "removeItem"]))
        root, = [s for s in app["stores"] if s["kind"] == "root"]
        self.assertEqual(root["slices"], {"inventory": "ReplicatedStorage/Movement/InventorySlice"})
        sync, = [s for s in app["stores"] if s["kind"] == "sync"]
        self.assertEqual((sync["direction"], sync["remotes"]), ("server->client", ["remote"]))
        d, = app["dispatches"]
        self.assertEqual((d["framework"], d["action"], d["from"], d["target"]),
                         ("Reflex", "addCoins", "ReplicatedStorage/Movement/Hud", "ReplicatedStorage/Movement/RootProducer"))

    def test_charm_atoms_and_charm_sync(self):
        f = self.fixture
        self._packages("Charm", "CharmSync")
        f.add("atoms", "Atoms", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Charm)",
            "local v2 = v1.atom(0)",
            "return { coins = v2, settings = v1.atom({ music = true, sfx = 0.5 }), total = v1.computed(function() return v2() end) }",
        ]))
        f.add("sync", "Sync", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.CharmSync)",
            "local v2 = require(script.Parent.Atoms)",
            "local v3 = v1.server({ atoms = { coins = v2.coins, settings = v2.settings } })",
            "return {}",
        ]), cls="Script")
        f.add("user", "CoinUi", "movement", "local v1 = require(script.Parent.Atoms)\nv1.coins(10)\nreturn {}\n", cls="LocalScript")
        graph = f.write().graph()
        app = graph["stateBus"]["appState"]
        atoms = {s.get("name"): s for s in app["stores"] if s["framework"] == "Charm"}
        self.assertEqual(set(atoms), {"coins", "settings", "total"})
        self.assertEqual(atoms["settings"]["stateKeys"], ["music", "sfx"])
        self.assertEqual(atoms["total"]["kind"], "computed")
        sync, = [s for s in app["stores"] if s["framework"] == "CharmSync"]
        self.assertEqual((sync["direction"], sync["stateKeys"]), ("server->client", ["coins", "settings"]))
        d, = [d for d in app["dispatches"] if d["from"].endswith("CoinUi")]
        self.assertEqual((d["framework"], d["op"], d["action"]), ("Charm", "call", "coins"))

    # 7. Player data sync -------------------------------------------------------------------------------
    def test_profile_store_and_replica_service_paths(self):
        f = self.fixture
        self._packages("ProfileStore", "ReplicaService", "ReplicaController")
        f.add("tmpl", "Template", "movement", "return { Coins = 0, Inventory = {}, Level = 1 }\n")
        f.add("data", "DataService", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.ProfileStore)",
            "local v2 = require(game.ReplicatedStorage.Packages.ReplicaService)",
            'local v3 = v1.New("PlayerData_v2", require(script.Parent.Template))',
            'local v4 = v2.NewClassToken("PlayerData")',
            "game.Players.PlayerAdded:Connect(function(p1)",
            '    local v5 = v3:StartSessionAsync("Player_" .. p1.UserId)',
            '    local v6 = v2.NewReplica({ ClassToken = v4, Data = v5.Data, Replication = p1 })',
            '    v6:SetValue({ "Coins" }, 100)',
            '    v6:ArrayInsert("Inventory", "Sword")',
            "    v6:SetValue(p1.Name, 1)",
            "end)",
            "return {}",
        ]), cls="Script")
        f.add("client", "DataClient", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.ReplicaController)",
            'v1.ReplicaOfClassCreated("PlayerData", function(p1)',
            '    p1:ListenToChange({ "Coins" }, function(p2) end)',
            '    p1:ListenToArrayInsert({ "Inventory" }, function(p2) end)',
            "end)",
            "v1.RequestData()",
            "return {}",
        ]), cls="LocalScript")
        graph = f.write().graph()
        pd = graph["stateBus"]["playerData"]
        store, = pd["profileStores"]
        self.assertEqual((store["framework"], store["name"], store["templateKeys"]), ("ProfileStore", "PlayerData_v2", ["Coins", "Inventory", "Level"]))
        cls, = pd["replicaClasses"]
        self.assertEqual(cls["class"], "PlayerData")
        self.assertEqual(cls["dataKeys"], ["Coins", "Inventory", "Level"])
        self.assertEqual(cls["replication"], "p1")
        self.assertEqual(cls["serverWrites"], ["Coins", "Inventory"])
        self.assertEqual(cls["clientListens"], ["Coins", "Inventory"])
        self.assertEqual(cls["clientScripts"], ["ReplicatedStorage/Movement/DataClient"])
        self.assertEqual(graph["scripts"]["data"]["playerData"]["sessionLines"], [6])
        md = (f.root / "_ref/STATE-BUS.md").read_text(encoding="utf-8")
        self.assertIn("Player data", md)
        self.assertIn("PlayerData", md)
        bus, = self.mcp(("lookup", {"section": "state_bus", "query": "PlayerData"}))
        self.assertEqual(bus["playerData"]["replicaClasses"][0]["class"], "PlayerData")
        dossier, = self.mcp(("get_script", {"view": "dossier", "query": "ReplicatedStorage/Movement/DataClient"}))
        self.assertEqual(dossier["playerData"]["clientClasses"][0]["class"], "PlayerData")

    def test_new_replica_api_with_tokens_and_on_set(self):
        f = self.fixture
        self._packages("Replica")
        f.add("srv", "Server", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Replica)",
            'local v2 = v1.Token("Stats")',
            "local v3 = v1.New({ Token = v2, Data = { Kills = 0, Deaths = 0 } })",
            "v3:Replicate()",
            'v3:Set({ "Kills" }, 1)',
            "return {}",
        ]), cls="Script")
        f.add("cli", "Client", "movement", "\n".join([
            "local v1 = require(game.ReplicatedStorage.Packages.Replica)",
            'v1.OnNew("Stats", function(p1) p1:OnSet({ "Kills" }, function() end) end)',
            "v1.RequestData()",
            "return {}",
        ]), cls="LocalScript")
        graph = f.write().graph()
        cls, = graph["stateBus"]["playerData"]["replicaClasses"]
        self.assertEqual((cls["class"], cls["dataKeys"], cls["serverWrites"], cls["clientListens"]), ("Stats", ["Kills", "Deaths"], ["Kills"], ["Kills"]))
        self.assertEqual(graph["scripts"]["srv"]["playerData"]["replication"], [{"op": "Replicate", "line": 4}])


    # 5. One entry page and one machine map per area -------------------------------------------------------
    def test_readme_area_map_and_library_page(self):
        f = self.fixture
        folder(f, "pkgs", "Packages", "root")
        folder(f, "idx", "_Index", "pkgs")
        folder(f, "sigdir", "sleitnick_signal@2.0.1", "idx")
        folder(f, "fusdir", "elttob_fusion@0.3.0", "idx")
        f.add("sig", "signal", "sigdir", "local Signal = {}\nreturn Signal\n")
        f.add("fus", "fusion", "fusdir", "return {}\n")
        f.add("shop", "Shop", "movement", 'game.ReplicatedStorage.Buy:FireServer(1)\nreturn {}\n')
        graph = f.write().graph()
        areas = {a["id"]: a for a in graph["areas"]}
        self.assertEqual(len(areas), 16)
        self.assertEqual(areas["network"]["depth"], "analyzer")
        self.assertGreaterEqual(areas["network"]["found"], 1)
        self.assertEqual(areas["ui"]["libraries"], ["Fusion 0.3.0"])
        self.assertEqual(areas["ecs"]["depth"], "library-only")
        self.assertEqual(areas["ecs"]["found"], 0)
        self.assertEqual((areas["state"]["depth"], areas["player-data"]["depth"]), ("analyzer", "analyzer"))
        self.assertIn("STATE-BUS.md", areas["state"]["pages"])
        names = {(lib["name"], lib["version"], lib["scripts"]) for lib in graph["libraries"]}
        self.assertIn(("Signal", "2.0.1", 1), names)
        out = self.fixture.root / "_ref"
        readme = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("| Mạng (network) | phân tích riêng |", readme)
        self.assertIn("[REMOTES.md](REMOTES.md)", readme)
        self.assertIn("Fusion 0.3.0", readme)
        self.assertLessEqual(len(readme.encode("utf-8")), ref.PAGE_BYTES)
        listing = (out / "libraries/list.md").read_text(encoding="utf-8")
        self.assertIn("Signal 2.0.1 (events)", listing)
        self.assertIn("README.md", (out / "AGENT-QUICKSTART.md").read_text(encoding="utf-8"))
        everything, ui = self.mcp(("lookup", {"section": "areas"}), ("lookup", {"section": "areas", "query": "ui"}))
        self.assertEqual(everything["areaTotal"], 16)
        self.assertEqual([a["id"] for a in ui["areas"]], ["ui"])
        self.assertEqual([lib["name"] for lib in ui["libraries"]], ["Fusion"])


def main():
    global QA
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    QA = args.report.parent.resolve()
    QA.mkdir(parents=True, exist_ok=True)
    reference_analysis.QA = QA
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(KnowledgeTests))
    report = {"knowledgeSha256": hashlib.sha256((ROOT / "scripts/potassium_ref_pkg/knowledge.py").read_bytes()).hexdigest(),
              "pythonVersion": sys.version.split()[0], "testsRun": result.testsRun, "failures": len(result.failures),
              "errors": len(result.errors), "success": result.wasSuccessful()}
    args.report.write_bytes(ref.json_bytes(report))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
