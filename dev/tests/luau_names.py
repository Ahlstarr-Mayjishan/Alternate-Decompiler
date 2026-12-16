"""luau_names.py: carry chosen names into a newer decompile.

Run: python -I -B dev/tests/luau_names.py
"""
import contextlib
import importlib.util
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("luau_names", ROOT / "scripts" / "luau_names.py")
ln = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ln
spec.loader.exec_module(ln)
GEN = re.compile(ln.GENERATED)

OLD = """local Players = game:GetService("Players")
local function addCoins(player, amount)
	local stats = player:FindFirstChild("leaderstats")
	if stats then
		stats.Coins.Value += amount
	end
	return if stats then stats.Coins.Value else 0
end
local function onJoin(target)
	for index, item in ipairs({1, 2}) do
		addCoins(target, item * index)
	end
end
Players.PlayerAdded:Connect(onJoin)
return addCoins
"""

# What a decompiler prints for OLD: v-names for locals, p-names per function for parameters.
NEW = """local v1 = game:GetService("Players")
local function v2(p1, p2)
    local v3 = p1:FindFirstChild("leaderstats")
    if v3 then
        v3.Coins.Value += p2
    end
    return if v3 then v3.Coins.Value else 0
end
local function v4(p1)
    for v5, v6 in ipairs({1, 2}) do
        v2(p1, v6 * v5)
    end
end
v1.PlayerAdded:Connect(v4)
return v2
"""


def carry(old, new):
    text, stats = ln.carry_file(old, new, GEN)
    return text, dict(stats)


class CarryFile(unittest.TestCase):
    def test_unchanged_code_gets_every_name_back(self):
        text, stats = carry(OLD, NEW)
        self.assertEqual(stats["filesChanged"], 1)  # p1 is reused, so the whole file does not line up by name
        self.assertEqual(text.replace("    ", "\t"), OLD)

    def test_same_file_with_one_name_per_variable_is_unchanged(self):
        new = NEW.replace("v4(p1)", "v4(p3)").replace("v2(p1, v6", "v2(p3, v6")
        text, stats = carry(OLD, new)
        self.assertEqual(stats["filesUnchanged"], 1)
        self.assertEqual(text.replace("    ", "\t"), OLD)

    def test_changed_line_keeps_names_elsewhere(self):
        text, _ = carry(OLD, NEW.replace("v6 * v5)", "v6 * v5 + 1)"))
        self.assertIn("addCoins(target, item * index + 1)", text)
        self.assertIn("local stats = player:FindFirstChild", text)

    def test_renumbered_names_after_a_new_local(self):
        new = NEW
        for k in range(6, 0, -1):
            new = re.sub(rf"\bv{k}\b", f"v{k + 1}", new)
        new = new.replace('local v2 = game', 'local v1 = 42\nlocal v2 = game')
        text, _ = carry(OLD, new)
        self.assertIn("local v1 = 42", text)  # new code keeps its generated name
        self.assertIn('local Players = game:GetService("Players")', text)
        self.assertIn("local function onJoin(target)", text)

    def test_reused_parameter_names_are_scoped_per_function(self):
        new = NEW.replace("v6 * v5)", "v6 * v5 * 2)").replace("v1.PlayerAdded", "print(1)\nv1.PlayerAdded")
        text, _ = carry(OLD, new)
        self.assertIn("addCoins(target, item * index * 2)", text)
        self.assertIn("function addCoins(player, amount)", text)

    def test_name_already_used_in_new_file_is_not_taken(self):
        new = NEW.replace("return v2\n", "local stats = 1\nreturn v2\n")
        text, stats = carry(OLD, new)
        self.assertIn("local v3 = p1", text.replace("player", "p1"))
        self.assertGreaterEqual(stats.get("skippedConflict", 0), 1)

    def test_same_name_twice_in_old_file_comes_back_twice(self):
        old = "local x = 1\nlocal function f(x)\n\treturn x + 1\nend\nfor i, v in ipairs({}) do print(i, v) end\nfor i, v in ipairs({}) do print(v, i) end\nreturn f(x)\n"
        new = "local v1 = 1\nlocal function v2(p1)\n\treturn p1 + 1\nend\nfor v3, v4 in ipairs({}) do print(v3, v4) end\nfor v3, v4 in ipairs({}) do print(v4, v3) end\nreturn v2(v1)\n"
        text, stats = carry(old, new)
        self.assertEqual(text, old)
        self.assertEqual(stats.get("skippedConflict", 0), 0)

    def test_rewritten_function_keeps_generated_names(self):
        body_start = NEW.index("    local v3")
        body_end = NEW.index("end\nlocal function v4")
        new = NEW[:body_start] + "    local v3 = {}\n    for v7 = 1, p2 do table.insert(v3, v7) end\n    return v3\n" + NEW[body_end:]
        text, _ = carry(OLD, new)
        self.assertNotIn("stats", text)
        self.assertNotIn("amount", text)
        self.assertIn("local function addCoins(", text)  # the function name still lines up

    def test_unparsable_old_file_changes_nothing(self):
        text, stats = carry("local x = [[", NEW)
        self.assertEqual(text, NEW)
        self.assertEqual(stats["unparsed"], 1)

    def test_function_spans_with_if_expression(self):
        toks = ln.lex(OLD)
        spans = ln._functions(toks)
        self.assertEqual(len(spans), 2)
        self.assertEqual(toks[spans[0][1] - 1].value, "end")
        self.assertEqual(toks[spans[0][1]].value, "local")


class CarryFolder(unittest.TestCase):
    def test_folder_inputs_unchanged_and_counts_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for side, text in (("old", OLD), ("new", NEW)):
                (tmp / side / "ReplicatedStorage").mkdir(parents=True)
                (tmp / side / "ReplicatedStorage" / "Coins.luau").write_text(text, "utf-8")
            (tmp / "new" / "default.project.json").write_text("{}", "utf-8")
            (tmp / "new" / "Fresh.luau").write_text("local v1 = 1\n", "utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = ln.main(["carry", str(tmp / "old"), str(tmp / "new"), str(tmp / "out"), "--report", str(tmp / "r.json")])
            self.assertEqual(code, 0)
            self.assertEqual((tmp / "new" / "ReplicatedStorage" / "Coins.luau").read_text("utf-8"), NEW)
            result = (tmp / "out" / "ReplicatedStorage" / "Coins.luau").read_text("utf-8")
            self.assertIn("addCoins", result)
            self.assertEqual((tmp / "out" / "Fresh.luau").read_text("utf-8"), "local v1 = 1\n")
            self.assertTrue((tmp / "out" / "default.project.json").is_file())
            self.assertIn("filesRenamed: 1", out.getvalue())
            self.assertNotIn("addCoins", out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ln.main(["carry", str(tmp / "old"), str(tmp / "new"), str(tmp / "new")]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
