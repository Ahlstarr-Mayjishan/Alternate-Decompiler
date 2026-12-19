"""Exporter privacy: backslash boundary for known UserIds (mirror of `mask_ids` in potassium_ref_pkg/privacy.py).

Runs the real PRIVACY block of `Potassium Decompiler.luau` under the `luau` CLI with mocked Roblox globals; skipped when
`luau` is not on PATH. Run: python -I dev\\tests\\exporter_privacy_boundary.py
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LUAU = ROOT / "dev" / "Potassium Decompiler.luau"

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
