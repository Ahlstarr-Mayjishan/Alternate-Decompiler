"""Regression tests for luau_parser.py cases from the decompiler bug-lessons review.

Each case used to raise SyntaxIssue, which drops the whole script from analysis
(remotes, graph, MCP). Run: python -I -B dev/tests/parser_lessons.py
"""
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from potassium_ref_pkg.luau_parser import Parser, lex  # noqa: E402


def parse(source):
    parser = Parser(source)
    parser.block()
    return parser


def call_names(parser):
    names = []
    for call in parser.calls:
        callee = call.data[0]
        names.append(callee.data[1] if callee.kind == "member" else callee.data)
    return names


def string_values(source):
    return [t.value for t in lex(source) if t.kind == "string"]


class NonUtf8Strings(unittest.TestCase):
    def test_decimal_escapes_above_127_keep_the_script(self):
        parser = parse('local a = "\\255\\254"\nlocal R = game.ReplicatedStorage.Remote\nR:FireServer(a)')
        self.assertEqual(call_names(parser), ["FireServer"])

    def test_invalid_bytes_become_replacement_characters(self):
        self.assertEqual(string_values('x = "A\\255B\\xC3"'), ["A�B�"])
        self.assertEqual(string_values('x = "\\xC3\\xA9"'), ["é"])  # valid UTF-8 stays exact

    def test_interpolated_segment_with_invalid_bytes(self):
        self.assertEqual(call_names(parse("print(`\\255{x}`)")), ["print"])


class LongRightAssociativeChains(unittest.TestCase):
    def test_long_concatenation_chain(self):
        for count in (119, 121, 1000):
            with self.subTest(count=count):
                source = "local s = " + " .. ".join(f'"p{i}"' for i in range(count)) + "\nprint(s)"
                self.assertEqual(call_names(parse(source)), ["print"])

    def test_long_power_chain(self):
        parse("local s = " + " ^ ".join("2" for _ in range(500)))

    def test_chain_is_folded_from_the_right(self):
        parser = parse("z = a .. b .. c")
        value = parser.writes[0][1]
        op, left, right = parser.expr_ops[value]
        self.assertEqual((op, left.data), ("..", "a"))
        inner_op, inner_left, inner_right = parser.expr_ops[right]
        self.assertEqual((inner_op, inner_left.data, inner_right.data), ("..", "b", "c"))

    def test_mixed_precedence_around_a_chain(self):
        parser = parse("z = a .. b + c .. d == e")
        op, left, right = parser.writes[0][1].data
        self.assertEqual((op, right.data), ("==", "e"))
        cat, first, rest = parser.expr_ops[left]
        self.assertEqual((cat, first.data), ("..", "a"))
        self.assertEqual(parser.expr_ops[parser.expr_ops[rest][1]][0], "+")

    def test_deep_parentheses_are_still_bounded(self):
        with self.assertRaisesRegex(Exception, "nesting exceeds 120"):
            parse("z = " + "(" * 200 + "1" + ")" * 200)


class ContextualKeywordsAndFileStart(unittest.TestCase):
    def test_continue_as_a_variable(self):
        parser = parse("local continue = 1\ncontinue = 2\ncontinue.x = 1\ncontinue, y = 3, 4\ncontinue += 1\nprint(continue)")
        self.assertEqual(call_names(parser), ["print"])

    def test_continue_as_a_call(self):
        self.assertEqual(call_names(parse('continue("x")\ncontinue "y"')), ["continue", "continue"])

    def test_continue_statement_still_exits_the_block(self):
        parser = parse("for i = 1, 3 do\nif i then continue end\nprint(i)\nend")
        self.assertEqual(len(parser.exits), 1)
        self.assertEqual(call_names(parser), ["print"])

    def test_assignment_to_continue_is_not_a_block_exit(self):
        parser = parse("for i = 1, 3 do\nlocal continue\ncontinue = i\nend")
        self.assertEqual(parser.exits, [])

    def test_byte_order_mark(self):
        self.assertEqual(call_names(parse("﻿print(1)")), ["print"])

    def test_shebang_line(self):
        parser = parse("#!/usr/bin/env luau\nprint(1)")
        self.assertEqual(call_names(parser), ["print"])
        self.assertEqual(parser.calls[0].token.line, 2)

    def test_bom_then_shebang(self):
        self.assertEqual(call_names(parse("﻿#!luau\nprint(1)")), ["print"])


class EscapedLineBreaks(unittest.TestCase):
    def test_backslash_before_crlf(self):
        self.assertEqual(string_values('x = "a\\\r\nb"'), ["a\nb"])
        self.assertEqual(string_values('x = "a\\\nb"'), ["a\nb"])
        self.assertEqual(string_values('x = "a\\\rb"'), ["a\nb"])

    def test_backslash_before_crlf_in_interpolated_string(self):
        tokens = lex("x = `a\\\r\nb{c}d`\ny = 1")
        self.assertEqual([t.line for t in tokens if t.kind == "name"], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
