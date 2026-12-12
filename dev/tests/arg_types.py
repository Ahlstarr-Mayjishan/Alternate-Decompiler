"""Unit tests for conservative static C->S argument type inference (potassium_ref_pkg.argtypes).

Run: python -I -B dev/tests/arg_types.py
"""
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from potassium_ref_pkg.analyzer import _enum_chain  # noqa: E402
from potassium_ref_pkg.argtypes import (  # noqa: E402
    make_arg_type_inferer, make_listener_usage_inferer, merge_slot_types, static_arg_slots, static_arg_types)
from potassium_ref_pkg.luau_parser import Parser  # noqa: E402
from potassium_ref_pkg.resolver import Resolved  # noqa: E402


class _NullResolver:
    export = None

    def resolve(self, expr):
        return Resolved("unknown")


def types_of(source):
    """Return static types of the args of the LAST `R:FireServer(...)` call in `source`."""
    parser = Parser(source)
    parser.block()
    infer = make_arg_type_inferer(parser, _NullResolver(), _enum_chain)
    send = [c for c in parser.calls if c.data[0].kind == "member" and c.data[0].data[1] == "FireServer"][-1]
    return static_arg_types(send.data[1], infer)


def handler_types(body, params="p1, p2"):
    """Usage-inferred types of an `R.OnClientEvent:Connect(function(<params>) <body> end)` handler."""
    parser = Parser(f"R.OnClientEvent:Connect(function({params})\n{body}\nend)")
    parser.block()
    fn = min(parser.fn_param_bindings, key=lambda e: e.token.start)
    return make_listener_usage_inferer(parser)(fn)


def slots_of(source):
    parser = Parser(source)
    parser.block()
    infer = make_arg_type_inferer(parser, _NullResolver(), _enum_chain)
    send = [c for c in parser.calls if c.data[0].kind == "member" and c.data[0].data[1] == "FireServer"][-1]
    return static_arg_slots(send.data[1], infer)


def forward_types(pre, body, params="p1, p2"):
    """(types, via) of the handler declared after `pre` (helper functions)."""
    parser = Parser(f"{pre}\nR.OnClientEvent:Connect(function({params})\n{body}\nend)")
    parser.block()
    fn = max(parser.fn_param_bindings, key=lambda e: e.token.start)
    types_for = make_listener_usage_inferer(parser)
    return types_for(fn), types_for.via(fn)


class ListenerForwardTests(unittest.TestCase):
    G = 'local function G(a, b) local x = a:lower() for _ in pairs(b) do end end'

    def test_forward_positive_and_via(self):
        types, via = forward_types(self.G, "G(p1, p2)")
        self.assertEqual(types, ["string", "table"])
        self.assertEqual(via, ["forward", "forward"])

    def test_forward_position_and_own_usage_wins(self):
        types, via = forward_types(self.G, "G(0, p1) local n = p2 + 1", "p1, p2")
        self.assertEqual(types, ["table", "number"])
        self.assertEqual(via, ["forward", None])
        types, via = forward_types(self.G, "G(p1, p2) local n = p1 + 1")  # own number usage: not overridden by forward
        self.assertEqual(types[0], "number")
        self.assertEqual(via[0], None)

    def test_forward_negatives(self):
        self.assertEqual(forward_types(self.G, "G = nil G(p1, p2)")[0], [None, None])  # reassigned callee
        self.assertEqual(forward_types(self.G, "p1 = 1 G(p1, p2)")[0][0], None)  # reassigned param
        self.assertEqual(forward_types(self.G, 'if type(p1) == "table" then end G(p1, p2)')[0][0], None)  # polymorphic
        self.assertEqual(forward_types("local function G(a) print(a) end", "G(p1)", "p1")[0], [None])  # G's param untyped
        self.assertEqual(forward_types(self.G, "G(p1, p2) G(p2, p1)")[0], [None, None])  # contradictory forwards
        # strictly one level: H types its param, G only forwards it, so the handler stays unknown
        pre = "local function H(a) local x = a:lower() end\nlocal function G(a) H(a) end"
        self.assertEqual(forward_types(pre, "G(p1)", "p1")[0], [None])

    def test_forward_deterministic(self):
        self.assertEqual(forward_types(self.G, "G(p1, p2)"), forward_types(self.G, "G(p1, p2)"))


class WrapperPassThroughTests(unittest.TestCase):
    def test_positive_and_via(self):
        src = 'local function F(a)\n R:FireServer(a)\nend\nF(1)\nF(2)'
        self.assertEqual(types_of(src), ["number"])
        self.assertEqual(slots_of(src), {"staticArgTypes": ["number"], "staticArgVia": ["wrapper"]})

    def test_direct_slots_have_no_via(self):
        self.assertEqual(slots_of('R:FireServer(1)'), {"staticArgTypes": ["number"]})

    def test_position_and_chain_of_wrappers(self):
        src = 'local function G(x, y)\n R:FireServer(y)\nend\nlocal function F(a, b) G(a, b) end\nF(1, "s")'
        self.assertEqual(types_of(src), ["string"])

    def test_untyped_or_missing_sites_are_ignored_but_one_typed_site_required(self):
        base = 'local function F(a)\n R:FireServer(a)\nend\n'
        self.assertEqual(types_of(base + 'F(1) F(x) F()'), ["number"])
        self.assertEqual(types_of(base + 'F(x) F(y)'), [None])
        self.assertEqual(types_of(base + 'F(nil)'), [None])
        self.assertEqual(types_of(base + 'F(1) F(nil)'), ["nil|number"])

    def test_negative_conflicting_sites(self):
        base = 'local function F(a)\n R:FireServer(a)\nend\n'
        self.assertEqual(types_of(base + 'F(1) F("x")'), [None])
        self.assertEqual(types_of(base + 'F(Vector3.new()) F(CFrame.new())'), [None])
        self.assertEqual(types_of(base + 'F(Instance.new("Part")) F(Instance.new("Model"))'), ["Instance"])

    def test_negative_reassigned_param_and_function(self):
        self.assertEqual(types_of('local function F(a)\n a = "x"\n R:FireServer(a)\nend\nF(1)'), [None])
        self.assertEqual(types_of('local function F(a)\n R:FireServer(a)\nend\nF = nil\nF(1)'), [None])

    def test_negative_function_used_as_value(self):
        base = 'local function F(a)\n R:FireServer(a)\nend\n'
        self.assertEqual(types_of(base + 'F(1) Connect(F)'), [None])
        self.assertEqual(types_of(base + 'F(1) t.cb = F'), [None])

    def test_recursion_is_guarded(self):
        self.assertEqual(types_of('local function F(a)\n R:FireServer(a)\n F(a)\nend\nF(1)'), ["number"])
        self.assertEqual(types_of('local function F(a)\n R:FireServer(a)\n F(a)\nend'), [None])
        # F and G call each other; only the external F(1) is typed, the cycle contributes nothing and cannot loop
        src = 'local function F(a)\n R:FireServer(a)\n G(a)\nend\nlocal function G(b) F(b) end\nF(1)'
        self.assertEqual(types_of(src), ["number"])
        src = 'local G\nlocal function F(a)\n R:FireServer(a)\n G(a)\nend\nG = function(b) F(b) end'
        self.assertEqual(types_of(src), [None])

    def test_param_usage_fallback(self):
        src = 'Conn:Connect(function(p)\n if p:IsA("Part") then R:FireServer(p) end\nend)'
        self.assertEqual(slots_of(src), {"staticArgTypes": ["Instance"], "staticArgVia": ["param-usage"]})
        self.assertEqual(types_of('Conn:Connect(function(p)\n R:FireServer(p)\nend)'), [None])

    def test_method_self_and_anonymous_params_stay_unknown(self):
        self.assertEqual(types_of('function M:send()\n R:FireServer(self)\nend'), [None])

    def test_deterministic(self):
        src = 'local function F(a, b)\n R:FireServer(a, b)\nend\nF(1, "s")\nF(2, "t")'
        self.assertEqual(slots_of(src), slots_of(src))
        self.assertEqual(types_of(src), ["number", "string"])


class ListenerUsageTests(unittest.TestCase):
    def test_instance_rules(self):
        self.assertEqual(handler_types('p1:IsA("Part") p2:FindFirstChild("x")'), ["Instance", "Instance"])
        self.assertEqual(handler_types("local a = p1.Parent local b = p2.ClassName"), ["Instance", "Instance"])
        self.assertEqual(handler_types('p1:Destroy() print(p1:GetAttribute("a"))', "p1"), ["Instance"])

    def test_number_rules(self):
        self.assertEqual(handler_types("local a = p1 + 1 if p2 > 5 then end"), ["number", "number"])
        self.assertEqual(handler_types("local a = math.floor(p1) local b = math.max(2, p2)"), ["number", "number"])

    def test_string_and_boolean_rules(self):
        self.assertEqual(handler_types('if p1 == "x" then end local s = p2:lower()'), ["string", "string"])
        self.assertEqual(handler_types('if p1 ~= "x" then end local s = string.len(p2)'), ["string", "string"])
        self.assertEqual(handler_types("if p1 == true then end if p2 == false then end"), ["boolean", "boolean"])

    def test_table_rules(self):
        self.assertEqual(handler_types("for k, v in pairs(p1) do end for i, v in ipairs(p2) do end"), ["table", "table"])
        self.assertEqual(handler_types("table.insert(p1, 1) local n = #p2"), ["table", "table"])
        self.assertEqual(handler_types("local x = p1[k]", "p1"), ["table"])

    def test_vector3_rule(self):
        self.assertEqual(handler_types("local m = p1.Magnitude local z = p1.Z", "p1"), ["Vector3"])
        self.assertEqual(handler_types("local m = p1.Magnitude", "p1"), [None])

    def test_negative_reassigned(self):
        self.assertEqual(handler_types("p1 = 5 local a = p1 + 1 p2 += 1 local b = p2 + 1"), [None, None])

    def test_negative_conflicting(self):
        self.assertEqual(handler_types('p1:IsA("X") if p1 == "s" then end', "p1"), [None])
        self.assertEqual(handler_types('p1:IsA("X") for _ in pairs(p1) do end', "p1"), [None])
        # a weak table hint never overrides decisive usage
        self.assertEqual(handler_types("local a = p1 + 1 local b = p1[k]", "p1"), ["number"])

    def test_negative_weak_or_truthiness_only(self):
        self.assertEqual(handler_types("local a = p1.Position local b = p2.CFrame"), [None, None])
        self.assertEqual(handler_types("if p1 then end if not p2 then end"), [None, None])
        self.assertEqual(handler_types("local a = p1.Name local b = p2 * 2"), [None, None])
        self.assertEqual(handler_types("local a = p1.Position:Lerp(x)", "p1"), [None])

    def test_other_variable_not_confused(self):
        self.assertEqual(handler_types('local q = 1 local a = q + 1 p1:IsA("X")'), ["Instance", None])

    def test_deterministic_and_union_across_listeners(self):
        body = 'p1:IsA("X") if p2 == "k" then end'
        self.assertEqual(handler_types(body), handler_types(body))
        self.assertEqual(merge_slot_types([["Instance", None], ["string", "string"]]), ["Instance|string", "string"])


class ArgTypeTests(unittest.TestCase):
    def test_literals_and_tables(self):
        self.assertEqual(types_of('R:FireServer("a", 1, true, nil, {}, function() end)'),
                         ["string", "number", "boolean", "nil", "table", "function"])

    def test_constructors_and_enum(self):
        got = types_of('R:FireServer(Vector3.new(1,2,3), CFrame.new(), Color3.fromRGB(1,2,3), UDim2.new(), Enum.KeyCode.E, Instance.new("Part"), Instance.new(x))')
        self.assertEqual(got, ["Vector3", "CFrame", "Color3", "UDim2", "EnumItem", "Instance:Part", "Instance"])

    def test_services_and_player(self):
        src = 'local P = game:GetService("Players")\nlocal lp = P.LocalPlayer\nR:FireServer(workspace, game:GetService("RunService"), lp, P.LocalPlayer.Name, workspace.CurrentCamera)'
        self.assertEqual(types_of(src), ["Instance:Workspace", "Instance:RunService", "Instance:Player", "string", "Instance:Camera"])

    def test_known_returning_calls(self):
        got = types_of('R:FireServer(tick(), os.clock(), workspace:GetServerTimeNow(), math.floor(x), tostring(x), string.format("%d", x), workspace:FindFirstChild("A"), table.concat(t))')
        self.assertEqual(got, ["number", "number", "number", "number", "string", "string", "Instance|nil", "string"])

    def test_find_results_nilable(self):
        got = types_of('R:FireServer(R:FindFirstChildWhichIsA("Model"), R:FindFirstAncestorWhichIsA("Model"), '
                       'R:FindFirstChildOfClass("Part"), R:FindFirstAncestorOfClass("Model"), R:FindFirstAncestor("A"), '
                       'R:FindFirstChild("Head"), R:FindFirstChild(x), R:WaitForChild("A"))')
        self.assertEqual(got, ["Instance:Model|nil", "Instance:Model|nil", "Instance:Part|nil", "Instance:Model|nil",
                               "Instance|nil", "Instance:BasePart|nil", "Instance|nil", "Instance"])
        self.assertEqual(types_of('R:FireServer(R:FindFirstAncestorWhichIsA(c))'), ["Instance|nil"])

    def test_operators(self):
        got = types_of('R:FireServer(#t, not x, a .. b, 1 + 2, a < b, a == b, 2 ^ x, `hi {x}`)')
        self.assertEqual(got, ["number", "boolean", "string", "number", "boolean", "boolean", "number", "string"])

    def test_members_on_typed_owners(self):
        src = ('local m = game:GetService("Players").LocalPlayer:GetMouse()\n'
               'local part = Instance.new("Part")\n'
               'R:FireServer(m.Hit, m.Hit.Position, part.Position, part.CFrame, part.CFrame.LookVector, x.Name)')
        self.assertEqual(types_of(src), ["CFrame", "Vector3", "Vector3", "CFrame", "Vector3", "string"])

    def test_vector_arithmetic_is_not_number(self):
        src = 'local a = Vector3.new(1,2,3)\nR:FireServer(a * 2, a + a, a + 1, x * 2)'
        # Vector arithmetic keeps Vector3; Vector3 + number and unknown operands stay unknown (never wrongly "number").
        self.assertEqual(types_of(src), ["Vector3", "Vector3", None, None])

    def test_single_assignment_local_propagates(self):
        src = 'local u6 = Vector3.new(0,0,0)\nlocal u7 = u6\nR:FireServer(u6, u7)'
        self.assertEqual(types_of(src), ["Vector3", "Vector3"])

    def test_negative_reassigned_local_unknown(self):
        src = 'local u6 = 5\nu6 = "x"\nR:FireServer(u6)'
        self.assertEqual(types_of(src), [None])
        src = 'local u6 = 5\nu6 += 1\nR:FireServer(u6)'
        self.assertEqual(types_of(src), [None])
        src = 'local u6 = 5\nlocal function f() u6 = {} end\nR:FireServer(u6)'
        self.assertEqual(types_of(src), [None])

    def test_negative_unknown_call_and_params(self):
        src = 'local function f(p1)\n R:FireServer(p1, g(), u.Position, x:GetAttribute("a"), a and b)\nend'
        self.assertEqual(types_of(src), [None, None, None, None, None])

    def test_shadowed_global_not_trusted(self):
        # A script that reassigns a global helper must not be typed through it.
        src = 'tick = function() return "x" end\nR:FireServer(tick())'
        self.assertEqual(types_of(src), [None])

    def test_union_across_sites_sorted_and_deterministic(self):
        merged = merge_slot_types([["string", None], ["number", "boolean"], ["string"]])
        self.assertEqual(merged, ["number|string", "boolean"])
        self.assertEqual(merged, merge_slot_types([["string"], ["string", None], ["number", "boolean"]]))
        self.assertEqual(merge_slot_types([[None, None]]), [None, None])

    def test_repeat_run_identical(self):
        src = 'local a = tick()\nR:FireServer(a, workspace.CurrentCamera.CFrame, "k" .. a)'
        self.assertEqual(types_of(src), types_of(src))


if __name__ == "__main__":
    unittest.main()
