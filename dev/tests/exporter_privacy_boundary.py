"""Exporter privacy: backslash boundary for known UserIds (mirror of `mask_ids` in potassium_ref_pkg/privacy.py).

Runs the real PRIVACY block of `Potassium Decompiler.luau` under the `luau` CLI with mocked Roblox globals; skipped when
`luau` is not on PATH. Run: python -I dev\\tests\\exporter_privacy_boundary.py
"""
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LUAU = ROOT / "dev" / "Potassium Decompiler.luau"
sys.path.insert(0, str(ROOT / "dev" / "scripts"))

# Parity inputs: the same text must scrub to the same output in Python (`scrub_source_text`) and in the exporter
# (`privacySource`). Names: TestUserA (local). Ids: 123456789, 321, 123456789012345.
SOURCE_CASES = [
    # (1) backslash + CR/LF/CRLF continuation stays inside the quoted string
    "return 'a\\\r\nTestUserA'\n", "return 'a\\\nTestUserA'\n", "return 'a\\\rTestUserA'\n",
    'return "a\\\r\nTestUserA"\n', 'return "a\\\nTestUserA"\n',
    "return 'a\\\r\n\\\r\nTestUserA'\n", "return 'a\\\r\nTestUserA\nTestUserA'\n",
    # (2) backtick interpolation: `{...}` is code; literals nested in it follow the normal rules
    "local s = `{TestUserA}`\n", "local s = `hi TestUserA {TestUserA} TestUserA`\n", "local s = `{[[\\321]]}`\n",
    "local s = `{f({a = 1}, 'TestUserA')} TestUserA`\n", "local s = `a {`b TestUserA {TestUserA}`} TestUserA`\n",
    "local s = `\\{TestUserA}`\n", "local s = `{x -- TestUserA\n}`\n", "local s = `{{TestUserA}}`\n",
    # (3) unterminated literals run to the end of input (a short string stops at its newline)
    "return 'TestUserA", "return [==[TestUserA", "return `TestUserA", "--[[ TestUserA", "-- TestUserA",
    "return 'TestUserA\nTestUserA", "return `a {TestUserA", "return \"TestUserA\\",
    # long strings, comments, escapes, ids (existing behaviour must stay equal)
    "local s = [[TestUserA]] -- TestUserA\n", "--[==[ TestUserA ]==] TestUserA\n", "local s = [[ID \\123456789]]\n",
    'local s = "ID \\123456789"\n', "local s = 'ID \\\\123456789'\n", "-- ID \\123456789\n",
    "x = 123456789 y = 'a 123456789 b' z = 0x123456789\n", "local t = {[1] = 'TestUserA', [2] = [[321]]}\n",
    # (5) 15-digit ids are masked, 16 are not
    "local s = '123456789012345'\n", "local s = '1234567890123456'\n",
    # round 2: hex/unicode escapes protect digits, \\z skips whitespace, comments and short strings end at CR or LF,
    # interpolation depth is unbounded
    "return `\\x321`", "return '\\x321'", "return `\\u{321}`", "return `\\\\x321`", "return -- \\x321\n",
    "return 'x\\z\nTestUserA'", "return 'x\\z\r\n  TestUserA'", "return 'x\\z\rTestUserA'",
    "-- TestUserA\rlocal TestUserA=1", "-- TestUserA\r\nlocal TestUserA=1", "local s = 'TestUserA\rlocal TestUserA=1",
    "return " + "`{" * 13 + "TestUserA" + "}`" * 13, "return " + "`{" * 50 + "TestUserA" + "}`" * 50,
    "return " + "`TestUserA{" * 300 + "TestUserA" + "}`" * 300,
    # (4) pathological nesting
    "[[" * 200 + "TestUserA", "`{" * 20 + "'TestUserA'", "[" * 50 + "TestUserA",
]
PLAIN_CASES = ["id 123456789012345 x", "id 1234567890123456 x", "id 123456789 x", "\\TestUserA", "rbxassetid://321"]


def lua_str(value):
    return '"' + "".join("\\x%02x" % b for b in value.encode("utf-8")) + '"'


def python_names():
    from potassium_ref_pkg import privacy as pv
    names = pv.PlayerNames()
    names.user_ids.update((123456789, 321, 123456789012345))
    names.add("TestUserA", local=True)
    return names


def parity_block():
    names = python_names()
    lines = ["-- parity: Python scrub_source_text / scrub vs exporter privacySource / privacyScrub",
             "privacy.nameList = {}", "privacy.userIds = {}",
             "privacy.userIds[123456789] = true", "privacy.userIds[321] = true", "privacy.userIds[123456789012345] = true",
             'privacyAddIdentity("TestUserA", "<LocalPlayer>", true)', "privacy.version += 1",
             "local sourceCases, plainCases = {}, {}"]
    for case in SOURCE_CASES:
        lines.append("table.insert(sourceCases, { %s, %s })" % (lua_str(case), lua_str(names.scrub_source_text(case))))
    for case in PLAIN_CASES:
        lines.append("table.insert(plainCases, { %s, %s })" % (lua_str(case), lua_str(names.scrub(case, ident=True, escapes=False))))
    lines += [
        "local function show(s) return (s:gsub('[\\r\\n\\\\]', { ['\\r'] = '<CR>', ['\\n'] = '<LF>', ['\\\\'] = '<BS>' })) end",
        "for index, case in ipairs(sourceCases) do",
        "\tlocal got = privacySource(case[1])",
        '\tassert(got == case[2], string.format("source case %d: input %s expected %s got %s", index, show(case[1]), show(case[2]), show(got)))',
        "end",
        "for index, case in ipairs(plainCases) do",
        '\tlocal got = privacyScrub(case[1], "LocalPlayer", "OtherPlayer", "UserId", false, false)',
        '\tassert(got == case[2], string.format("plain case %d: input %s expected %s got %s", index, show(case[1]), show(case[2]), show(got)))',
        "end",
        "print('EXPORTER_PARITY_OK')",
    ]
    return "\n".join(lines) + "\n"

HEAD = r'''
function property(obj, key) return obj[key] end
local realTask = task
'''

TEST = r'''
privacy.userIds[123456789] = true
privacy.version += 1
local function text(s) return privacyScrub(s, "<LocalPlayer>", "<OtherPlayer>", "<UserId>") end
local function src(s) return privacyScrub(s, "LocalPlayer", "OtherPlayer", "UserId", false, true) end
-- plain text: a backslash is punctuation
assert(text("ID \\123456789") == "ID \\<UserId>", text("ID \\123456789"))
assert(text("\\u{123456789}") == "\\u{<UserId>}")
-- source: an unescaped backslash starts an escape and keeps the digits; an escaped backslash does not
assert(src("\\123456789") == "\\123456789")
assert(src("\\u{123456789}") == "\\u{123456789}")
assert(src("\\\\123456789") == "\\\\UserId", src("\\\\123456789"))
assert(src("x = 1234567890") == "x = 1234567890")
assert(text("0x123456789") == "0x123456789")
-- names after a backslash: masked in plain text (like Python), still protected as an escape inside source strings
privacy.nameList = {}
privacyAddIdentity("TestUserA", "<LocalPlayer>", true)
privacyAddIdentity("Lucky", "<OtherPlayer>", false)
assert(text("\\TestUserA") == "\\<LocalPlayer>", text("\\TestUserA"))
assert(text("\\Lucky") == "\\<OtherPlayer>", text("\\Lucky"))
-- escape protection only inside short-quoted strings; comments and long brackets treat a backslash as plain text
assert(privacySource("-- ID \\123456789\n") == "-- ID \\UserId\n", privacySource("-- ID \\123456789\n"))
assert(privacySource("--[[ ID \\123456789 ]]\n") == "--[[ ID \\UserId ]]\n")
assert(privacySource("local s = [[ID \\123456789]]\n") == "local s = [[ID \\UserId]]\n")
assert(privacySource("local s = [==[ID \\123456789]==]\n") == "local s = [==[ID \\UserId]==]\n")
assert(privacySource('local s = "ID \\123456789"\n') == 'local s = "ID \\123456789"\n')
assert(privacySource("local s = 'ID \\123456789'\n") == "local s = 'ID \\123456789'\n")
assert(privacySource("-- see \\TestUserA\n") == "-- see \\LocalPlayer\n", privacySource("-- see \\TestUserA\n"))
-- long backslash runs: parity decides
assert(src(string.rep("\\", 47) .. "u{123456789}") == string.rep("\\", 47) .. "u{123456789}")
assert(src(string.rep("\\", 46) .. "u{123456789}") == string.rep("\\", 46) .. "u{UserId}")
-- 3-digit ids (>= 100) are masked
privacy.userIds[321] = true
assert(text("rbxassetid://321") == "rbxassetid://<UserId>")
print("EXPORTER_BOUNDARY_OK")
'''


def privacy_block(text):
    return text.split("-- PRIVACY-BEGIN")[1].split("-- PRIVACY-END")[0]


class ExporterPrivacyBoundary(unittest.TestCase):
    def test_lexer_parity_with_python_under_luau(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        block = privacy_block(LUAU.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.luau"
            path.write_text(HEAD + block + parity_block(), encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("EXPORTER_PARITY_OK", r.stdout, r.stdout + r.stderr)

    def test_userid_backslash_boundary_under_luau(self):
        luau = shutil.which("luau")
        if not luau:
            self.skipTest("luau CLI not installed")
        block = privacy_block(LUAU.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.luau"
            path.write_text(HEAD + block + TEST, encoding="utf-8")
            r = subprocess.run([luau, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("EXPORTER_BOUNDARY_OK", r.stdout, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
