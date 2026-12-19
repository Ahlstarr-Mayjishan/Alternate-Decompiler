"""Bounded Luau lexer and recursive-descent AST parser."""
from __future__ import annotations

import dataclasses
import re

@dataclasses.dataclass(slots=True)
class Token:
    kind: str
    value: str
    line: int
    start: int
    end: int
    syntax: str = ""

    def __post_init__(self):
        if not self.syntax:
            self.syntax = self.value if self.kind not in {"string", "opaque", "number", "interp_start", "interp_mid", "interp_end"} else "<literal>"


class SyntaxIssue(Exception):
    def __init__(self, message, token):
        super().__init__(message)
        self.token = token


_WS = re.compile(r"[ \t\r\n\f\v]+")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_NUMBER = re.compile(r"(?:0[xX][\da-fA-F_]+(?:\.[\da-fA-F_]+)?(?:[pP][+-]?[\d_]+)?|0[bB][01_]+|(?:\d[\d_]*(?:\.(?!\.)[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?[\d_]+)?)")
_LONG = re.compile(r"\[(=*)\[")
_OP = re.compile(r"\.\.\.|\.\.=|//=|==|~=|<=|>=|\+=|-=|\*=|/=|%=|\^=|::|->|\.\.|//")
_FAST_LEX = re.compile(
    r"(?P<ws>[ \t\r\n\f\v]+)"
    r"|(?P<name>[A-Za-z_][A-Za-z_0-9]*)"
    r"|(?P<num>0[xX][\da-fA-F_]+(?:\.[\da-fA-F_]+)?(?:[pP][+-]?[\d_]+)?|0[bB][01_]+|(?:\d[\d_]*(?:\.(?!\.)[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?[\d_]+)?)"
    r"|(?P<lcom>--\[=*\[)"
    r"|(?P<com>--[^\n]*)"
    r"|(?P<lstr>\[=*\[)"
    r"|(?P<dstr>\"[^\"\\\r\n]*\")"
    r"|(?P<sstr>'[^'\\\r\n]*')"
    r"|(?P<op>\.\.\.|\.\.=|//=|==|~=|<=|>=|\+=|-=|\*=|/=|%=|\^=|::|->|\.\.|//)"
    r"|(?P<sym>[()\[\]{}.,:;+\-*/%^#<>~=|&?@])"
)
_SIMPLE_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\", '"': '"', "'": "'", "\n": "\n"}
_INTERP_ESCAPES = {**_SIMPLE_ESCAPES, "`": "`", "{": "{", "}": "}"}


def decode_string(raw, interpolated=False):
    if "\\" not in raw:
        if "\r" in raw or "\n" in raw:
            raise ValueError("Unescaped newline in quoted string")
        return raw
    result = bytearray()
    pos = 0
    escapes = _INTERP_ESCAPES if interpolated else _SIMPLE_ESCAPES
    length = len(raw)
    while pos < length:
        char = raw[pos]
        pos += 1
        if char != "\\":
            if char in "\r\n":
                raise ValueError("Unescaped newline in quoted string")
            result.extend(char.encode("utf-8"))
            continue
        if pos >= length:
            raise ValueError("Unfinished escape")
        char = raw[pos]
        pos += 1
        if char in "\r\n":
            # Escaped line break: \ followed by CR, LF, CRLF or LFCR is one "\n".
            if pos < length and raw[pos] in "\r\n" and raw[pos] != char:
                pos += 1
            result.extend(b"\n")
        elif char in escapes:
            result.extend(escapes[char].encode("utf-8"))
        elif char == "z":
            while pos < length and raw[pos] in " \t\n\r\v\f":
                pos += 1
        elif char == "x":
            value = raw[pos:pos + 2]
            if not re.fullmatch(r"[\da-fA-F]{2}", value):
                raise ValueError("Invalid hex escape")
            result.append(int(value, 16))
            pos += 2
        elif char == "u" and pos < length and raw[pos] == "{":
            end = raw.find("}", pos + 1)
            value = raw[pos + 1:end] if end >= 0 else ""
            if not re.fullmatch(r"[\da-fA-F]+", value):
                raise ValueError("Invalid Unicode escape")
            codepoint = int(value, 16)
            if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
                raise ValueError("Invalid Unicode codepoint")
            result.extend(chr(codepoint).encode("utf-8"))
            pos = end + 1
        elif char.isdigit() and char.isascii():
            digits = char
            while pos < length and len(digits) < 3 and raw[pos].isascii() and raw[pos].isdigit():
                digits += raw[pos]
                pos += 1
            if int(digits) > 255:
                raise ValueError("Invalid decimal escape")
            result.append(int(digits))
        else:
            raise ValueError(f"Unsupported string escape: \\{char}")
    # Luau strings are byte strings: "\255" is valid even though it is not UTF-8. Replace such
    # bytes instead of rejecting the whole script; "replace" (not "surrogateescape") keeps the
    # value encodable for the analyzer's UTF-8 JSON output.
    return result.decode("utf-8", errors="replace")


def _scan_interp_segment(text, pos, line, is_start):
    """Scan a Luau backtick string segment from after '`' or '}' until '{' or '`'."""
    length = len(text)
    seg_start = pos
    at_line = line
    while pos < length:
        ch = text[pos]
        if ch == "\\":
            if pos + 1 >= length:
                raise SyntaxIssue("Unterminated interpolated string", Token("bad", "", at_line, seg_start, length))
            nxt = text[pos + 1]
            pos += 2
            if nxt in "\r\n":
                line += 1
                if pos < length and text[pos] in "\r\n" and text[pos] != nxt:
                    pos += 1
        elif ch == "\n":
            raise SyntaxIssue("Unescaped newline in interpolated string", Token("bad", "", line, seg_start, pos))
        elif ch == "`":
            raw = text[seg_start:pos]
            try:
                value = decode_string(raw, interpolated=True)
            except ValueError as error:
                raise SyntaxIssue(str(error), Token("bad", "", at_line, seg_start, pos + 1)) from error
            kind = "string" if is_start else "interp_end"
            return Token(kind, value, at_line, seg_start, pos + 1), pos + 1, line, False
        elif ch == "{":
            if pos + 1 < length and text[pos + 1] == "{":
                raise SyntaxIssue("Double brace '{{' is invalid in interpolated string", Token("bad", "", line, pos, pos + 2))
            raw = text[seg_start:pos]
            try:
                value = decode_string(raw, interpolated=True)
            except ValueError as error:
                raise SyntaxIssue(str(error), Token("bad", "", at_line, seg_start, pos + 1)) from error
            kind = "interp_start" if is_start else "interp_mid"
            return Token(kind, value, at_line, seg_start, pos + 1), pos + 1, line, True
        else:
            pos += 1
    raise SyntaxIssue("Unterminated interpolated string", Token("bad", "", at_line, seg_start, length))


def lex(text):
    tokens = []
    pos = 0
    line = 1
    length = len(text)
    interp_stack = []
    fast_match = _FAST_LEX.match
    long_match = _LONG.match
    append = tokens.append
    tok_cls = Token
    if text.startswith("\ufeff"):
        pos = 1
    if text.startswith("#!", pos):
        newline = text.find("\n", pos)
        pos = length if newline < 0 else newline
    while pos < length:
        m = fast_match(text, pos)
        if m is not None:
            kind = m.lastgroup
            val = m.group()
            end = m.end()
            if kind == "ws":
                if "\n" in val:
                    line += val.count("\n")
                pos = end
                continue
            if kind == "name":
                append(tok_cls("name", val, line, pos, end, val))
                pos = end
                continue
            if kind == "num":
                append(tok_cls("number", val, line, pos, end, "<literal>"))
                pos = end
                continue
            if kind == "com":
                pos = end
                continue
            if kind == "dstr" or kind == "sstr":
                append(tok_cls("string", val[1:-1], line, pos, end, "<literal>"))
                pos = end
                continue
            if kind == "op":
                append(tok_cls("symbol", val, line, pos, end, val))
                pos = end
                continue
            if kind == "sym":
                if interp_stack:
                    if val == "{":
                        interp_stack[-1] += 1
                    elif val == "}":
                        if interp_stack[-1] > 0:
                            interp_stack[-1] -= 1
                        else:
                            interp_stack.pop()
                            tok, pos, line, opened = _scan_interp_segment(text, end, line, False)
                            append(tok)
                            if opened:
                                interp_stack.append(0)
                            continue
                append(tok_cls("symbol", val, line, pos, end, val))
                pos = end
                continue
            if kind == "lcom":
                eq = val[3:-1]
                closing = "]" + eq + "]"
                close_pos = text.find(closing, end)
                if close_pos < 0:
                    raise SyntaxIssue("Unterminated long string/comment", tok_cls("bad", "", line, pos, length))
                new_pos = close_pos + len(closing)
                line += text.count("\n", pos, new_pos)
                pos = new_pos
                continue
            if kind == "lstr":
                eq = val[1:-1]
                closing = "]" + eq + "]"
                close_pos = text.find(closing, end)
                if close_pos < 0:
                    raise SyntaxIssue("Unterminated long string/comment", tok_cls("bad", "", line, pos, length))
                new_pos = close_pos + len(closing)
                at_line = line
                line += text.count("\n", pos, new_pos)
                value = text[end:close_pos]
                if value.startswith("\n"):
                    value = value[1:]
                append(tok_cls("string", value, at_line, pos, new_pos, "<literal>"))
                pos = new_pos
                continue
        start, at_line = pos, line
        char = text[pos]
        if char == '"' or char == "'":
            pos += 1
            while pos < length:
                c = text[pos]
                if c == "\\":
                    pos += 2
                elif c == char:
                    break
                else:
                    pos += 1
            if pos >= length:
                raise SyntaxIssue("Unterminated string", tok_cls("bad", "", at_line, start, length))
            raw = text[start + 1:pos]
            pos += 1
            if "\n" in raw:
                line += raw.count("\n")
            try:
                value = decode_string(raw)
            except ValueError as error:
                raise SyntaxIssue(str(error), tok_cls("bad", "", at_line, start, pos)) from error
            append(tok_cls("string", value, at_line, start, pos, "<literal>"))
            continue
        if char == "`":
            tok, pos, line, opened = _scan_interp_segment(text, pos + 1, line, True)
            append(tok_cls(tok.kind, tok.value, at_line, start, tok.end, tok.syntax))
            if opened:
                interp_stack.append(0)
            continue
        pos += 1
        append(tok_cls("symbol", char, at_line, start, pos, char))
    if interp_stack:
        raise SyntaxIssue("Unterminated interpolated string expression", tok_cls("bad", "", line, length, length))
    append(tok_cls("eof", "<eof>", line, length, length, "<eof>"))
    return tokens


@dataclasses.dataclass(eq=False, slots=True)
class Binding:
    name: str
    value: Expr | None = None
    mutated: bool = False
    func_depth: int = 0
    refinements: list = dataclasses.field(default_factory=list)
    assigned_values: list = dataclasses.field(default_factory=list)
    owner_fn: object = None
    param_index: int = -1
    child_of: object = None
    name_guards: list = dataclasses.field(default_factory=list)
    read_count: int = 0
    loop_kind: str = ""  # "num" numeric for, "ipairs-index" first var of `for i, v in ipairs(..)`, "other" any other loop variable
    bare: bool = False  # `local x` declared without any `=`: starts as nil


@dataclasses.dataclass(eq=False, slots=True)
class Expr:
    kind: str
    data: object
    token: Token
    end: int


class Parser:
    """Bounded Luau syntax reader, not an interpreter or a complete type checker."""
    PRECEDENCE = {"or": 1, "and": 2, "<": 3, ">": 3, "<=": 3, ">=": 3, "~=": 3, "==": 3, "..": 4, "+": 5, "-": 5, "*": 6, "/": 6, "//": 6, "%": 6, "^": 8}

    def __init__(self, text):
        self.tokens = lex(text)
        self.text = text
        self.pos = 0
        self.current = self.tokens[0]
        self.scopes = [{}]
        self.global_writes = set()
        self.top_globals = {}
        self.uses_setfenv = False
        self.named_field_offsets = None  # optional set for source rewriting
        self.calls = []
        self.literal_arg = False  # next expression() is a `f "x"` / `f {...}` argument: no call/index suffixes
        self.computed_keys = {}  # table field value -> its `[key]` expression when the key is not a string
        self.members = []
        self.assignments = []
        self.functions = []
        self.returns = []
        self.opaque = []
        self.fn_param_bindings = {}
        self.local_fn_bindings = []
        self.depth = 0
        self.function_depth = 0
        # Operator info for non-structural expressions: expr -> (op, left, right). Used only by static type inference.
        self.expr_ops = {}
        # Control-flow facts for client pacing (pacing.py): O(N) bookkeeping done in the same pass.
        self.cur_fn = None
        self.fn_list = []  # function Exprs in start order
        self.fn_parent = {}  # function Expr -> enclosing function Expr (None at chunk level)
        self.fn_body_blk = {}  # function Expr -> body block id
        self.blk_start, self.blk_end, self.blk_parent, self.blk_fn = [], [], [], []  # per block id
        self.blk_cond = {}  # block id -> condition Expr of the if/elseif whose `then` branch this block is
        self.blk_guards = {}  # block id -> [(cond Expr, if-statement end)] single-branch ifs whose branch ends in return/break/continue
        self.blk_calls = {}  # block id -> [call Expr] expression-statement calls, in order
        self.blk_loop = {}  # block id -> (kind, cond Expr | None) for loop bodies
        self.exits = []  # (position, function Expr) of every return/break/continue statement, in source order
        self.writes = []  # (target Expr, value Expr, position, function Expr) for every plain assignment
        self._blk_stack = []
        self._block_exit = False
        self._last_continue = False
        self._pending_cond = None
        self._pending_loop = None
        self.last_blk = -1

    def take(self):
        token = self.current
        if token.kind != "eof":
            self.pos += 1
            self.current = self.tokens[self.pos]
        return token

    def accept(self, value):
        token = self.current
        if token.syntax == value:
            if token.kind != "eof":
                self.pos += 1
                self.current = self.tokens[self.pos]
            return token
        return None

    def expect(self, value):
        token = self.accept(value)
        if token is None:
            raise SyntaxIssue(f"Expected {value!r}, found {self.current.syntax!r}", self.current)
        return token

    def name(self):
        if self.current.kind != "name":
            raise SyntaxIssue("Expected an identifier", self.current)
        return self.take()

    def variable(self, token):
        for scope in reversed(self.scopes):
            if token.value in scope:
                b = scope[token.value]
                b.read_count += 1
                return Expr("binding", b, token, token.end)
        return Expr("global", token.value, token, token.end)

    def member(self, owner, token, name, end):
        expr = Expr("member", (owner, name), token, end)
        self.members.append(expr)
        return expr

    def skip_type(self, stops, newline=False):
        stack = []
        first_line = self.current.line
        pairs = {"(": ")", "{": "}", "[": "]", "<": ">"}
        consumed = False
        while self.current.kind != "eof":
            value = self.current.syntax
            if not stack and (value in stops or (newline and consumed and self.current.line > first_line)):
                return
            if value in pairs:
                stack.append(pairs[value])
            elif stack and value == stack[-1]:
                stack.pop()
            self.take()
            consumed = True
        if stack:
            raise SyntaxIssue("Unfinished type annotation", self.current)

    def block(self, stops=()):
        self.depth += 1
        if self.depth > 120:
            raise SyntaxIssue("Syntax nesting exceeds 120 levels", self.current)
        bid = len(self.blk_start)
        self.blk_start.append(self.current.start)
        self.blk_end.append(self.current.start)
        self.blk_parent.append(self._blk_stack[-1] if self._blk_stack else -1)
        self.blk_fn.append(self.cur_fn)
        if self._pending_cond is not None:
            self.blk_cond[bid] = self._pending_cond
            self._pending_cond = None
        if self._pending_loop is not None:
            self.blk_loop[bid] = self._pending_loop
            self._pending_loop = None
        self._blk_stack.append(bid)
        exits = False
        while self.current.kind != "eof" and self.current.syntax not in stops:
            before = self.pos
            first = self.current.syntax
            self._last_continue = first == "continue" and self._continue_statement()
            self.statement()
            self.accept(";")
            if self.pos == before:
                raise SyntaxIssue("Unsupported statement", self.current)
            exits = first in {"return", "break"} or (first == "continue" and self._last_continue)
        self._blk_stack.pop()
        self.blk_end[bid] = self.current.start
        self._block_exit = exits
        self.last_blk = bid
        self.depth -= 1

    _CONTINUE_EXPR_NEXT = frozenset({"=", ",", ".", "[", ":", "{", "::", "+=", "-=", "*=", "/=", "//=", "%=", "^=", "..="})

    def _continue_statement(self):
        """`continue` is a keyword only as a statement of its own: Luau reads `continue = 2`,
        `continue.x = 1` and `continue(x)` as a variable named continue."""
        if self.current.syntax != "continue":
            return False
        nxt = self.tokens[self.pos + 1]
        if nxt.kind in {"string", "interp_start"} or nxt.syntax in self._CONTINUE_EXPR_NEXT:
            return False
        return not (nxt.syntax == "(" and nxt.line == self.current.line)

    def scoped_block(self, stops):
        self.scopes.append({})
        self.block(stops)
        self.scopes.pop()

    def consume_attributes(self, first_at_taken=False):
        """Consume Luau function attribute decorators: @native, @checked, @[attr1, attr2]."""
        first = True
        while True:
            if first and first_at_taken:
                first = False
            elif self.accept("@"):
                first = False
            else:
                break
            if self.accept("["):
                while self.current.syntax != "]":
                    self.name()
                    if self.accept("("):
                        if self.current.syntax != ")":
                            self.exprlist()
                        self.expect(")")
                    if not self.accept(","):
                        break
                self.expect("]")
            else:
                self.name()

    def function(self, token, method=False):
        if self.accept("<"):
            self.skip_type({">"})
            self.expect(">")
        self.expect("(")
        params = {}
        param_names = []
        param_bindings = []
        if method:
            sb = Binding("self", param_index=0)
            params["self"] = sb
            param_names.append("self")
            param_bindings.append(sb)
        while self.current.syntax != ")":
            if self.accept("..."):
                param_names.append("...")
                if self.accept(":"):
                    self.skip_type({")"})
                break
            param = self.name()
            pb = Binding(param.value, param_index=len(param_bindings))
            params[param.value] = pb
            param_names.append(param.value)
            param_bindings.append(pb)
            if self.accept(":"):
                self.skip_type({",", ")"})
            if not self.accept(","):
                break
        self.expect(")")
        if self.accept(":"):
            self.skip_type({"return", "local", "if", "for", "while", "do", "repeat", "end", "function"}, newline=True)
        self.scopes.append(params)
        self.function_depth += 1
        fn_expr = Expr("function", param_names, token, token.end)
        self.fn_list.append(fn_expr)
        self.fn_parent[fn_expr] = self.cur_fn
        outer_fn, self.cur_fn = self.cur_fn, fn_expr
        self.block({"end"})
        self.fn_body_blk[fn_expr] = self.last_blk
        self.cur_fn = outer_fn
        end = self.expect("end")
        self.function_depth -= 1
        self.scopes.pop()
        fn_expr.end = end.end
        for pb in param_bindings:
            pb.owner_fn = fn_expr
        self.fn_param_bindings[fn_expr] = param_bindings
        return fn_expr

    _RESERVED_GLOBALS = {"game", "script", "workspace", "require", "setmetatable", "table", "Enum"}

    @staticmethod
    def _is_self_child_refinement(binding, right):
        """True when RHS is `binding:FindFirstChild(...)`, `binding:WaitForChild(...)`, or `binding.Child`."""
        if right.kind == "call":
            callee, args, method = right.data
            if method and args and callee.kind == "member":
                owner, name = callee.data
                if name in {"FindFirstChild", "WaitForChild"} and owner.kind == "binding" and owner.data is binding:
                    return True
        elif right.kind == "member":
            owner, name = right.data
            if isinstance(name, str) and owner.kind == "binding" and owner.data is binding:
                return True
        return False

    def assigned(self, left, right, compound=False):
        if not compound:
            self.writes.append((left, right, left.token.start, self.cur_fn))
        if left.kind == "binding":
            binding = left.data
            if (not compound and not binding.mutated and binding.value is not None
                    and self.function_depth == binding.func_depth
                    and self._is_self_child_refinement(binding, right)):
                binding.refinements.append((right.end, right))
            else:
                binding.mutated = True
                binding.refinements.clear()
                if not compound and len(binding.assigned_values) < 16:
                    binding.assigned_values.append(right)
                elif compound:
                    binding.assigned_values.append(Expr("computed", None, left.token, left.end))
        elif left.kind == "global":
            gname = left.data
            if (not compound and self.depth == 1 and self.function_depth == 0
                    and gname not in self._RESERVED_GLOBALS and gname not in self.global_writes):
                self.top_globals[gname] = right
            else:
                self.top_globals[gname] = None
            self.global_writes.add(gname)
        elif left.kind == "member":
            self.assignments.append((left, right))
            if not compound and right.kind == "function":
                owner, name = left.data
                if isinstance(name, str):
                    self.functions.append((owner, name, left.token.line, False))
        else:
            raise SyntaxIssue("Unsupported assignment target", left.token)

    def statement(self):
        token = self.current
        if self.accept(";"):
            return
        if self.current.syntax == "@":
            self.consume_attributes()
            if self.current.syntax == "local" and self.tokens[self.pos + 1].syntax == "function":
                self.take()
                self.take()
                name = self.name()
                binding = Binding(name.value)
                self.scopes[-1][name.value] = binding
                fn_e = self.function(token)
                binding.value = fn_e
                self.local_fn_bindings.append((binding, fn_e))
                return
            if self.current.syntax == "function":
                self.take()
                owner = self.variable(self.name())
                while self.accept("."):
                    name = self.name()
                    owner = self.member(owner, name, name.value, name.end)
                method = False
                if self.accept(":"):
                    name = self.name()
                    owner = self.member(owner, name, name.value, name.end)
                    method = True
                self.function(token, method)
                if owner.kind == "member":
                    base, name = owner.data
                    self.functions.append((base, name, token.line, method))
                elif owner.kind == "binding":
                    owner.data.mutated = True
                    owner.data.assigned_values.append(Expr("computed", None, token, token.end))  # `function f()` on a local: not a typed value
                elif owner.kind == "global":
                    self.top_globals[owner.data] = None
                    self.global_writes.add(owner.data)
                return
            raise SyntaxIssue("Unsupported attribute target; expected function declaration", token)
        if self.accept("local") or self.accept("const"):
            if self.accept("function"):
                name = self.name()
                binding = Binding(name.value)
                self.scopes[-1][name.value] = binding
                fn_e = self.function(token)
                binding.value = fn_e
                self.local_fn_bindings.append((binding, fn_e))
                return
            names = []
            while True:
                names.append(self.name())
                if self.accept(":"):
                    self.skip_type({",", "="})
                if not self.accept(","):
                    break
            has_values = self.accept("=")
            values = self.exprlist() if has_values else []
            for index, name in enumerate(names):
                self.scopes[-1][name.value] = Binding(
                    name.value,
                    values[index] if index < len(values) else None,
                    func_depth=self.function_depth,
                    bare=not values and not has_values,
                )
            return
        if self.accept("function"):
            owner = self.variable(self.name())
            while self.accept("."):
                name = self.name()
                owner = self.member(owner, name, name.value, name.end)
            method = False
            if self.accept(":"):
                name = self.name()
                owner = self.member(owner, name, name.value, name.end)
                method = True
            self.function(token, method)
            if owner.kind == "member":
                base, name = owner.data
                self.functions.append((base, name, token.line, method))
            elif owner.kind == "binding":
                owner.data.mutated = True
                owner.data.assigned_values.append(Expr("computed", None, token, token.end))  # `function f()` on a local: not a typed value
            elif owner.kind == "global":
                self.top_globals[owner.data] = None
                self.global_writes.add(owner.data)
            return
        if self.accept("return"):
            self.exits.append((self.tokens[self.pos - 1].start, self.cur_fn))
            values = [] if self.current.syntax in {"end", "else", "elseif", "until", ";", "<eof>"} else self.exprlist()
            if self.function_depth == 0:
                self.returns.append(values)
            return
        if self.accept("if"):
            cond = self.expression()
            then_tok = self.expect("then")
            then_start = then_tok.end
            self._pending_cond = cond
            self.scoped_block({"elseif", "else", "end"})
            exits = self._block_exit
            single = True
            self._record_name_guards(cond, then_start, self.current.start)
            while self.accept("elseif"):
                single = False
                econd = self.expression()
                ethen = self.expect("then")
                ethen_start = ethen.end
                self._pending_cond = econd
                self.scoped_block({"elseif", "else", "end"})
                self._record_name_guards(econd, ethen_start, self.current.start)
            if self.accept("else"):
                single = False
                self.scoped_block({"end"})
            if_end = self.expect("end").end
            if single and exits:
                self.blk_guards.setdefault(self._blk_stack[-1], []).append((cond, if_end))
            return
        if self.accept("while"):
            wcond = self.expression()
            self.expect("do")
            self._pending_loop = ("while", wcond)
            self.scoped_block({"end"})
            self.expect("end")
            return
        if self.accept("repeat"):
            self.scopes.append({})
            self._pending_loop = ("repeat", None)
            self.block({"until"})
            body_blk = self.last_blk
            self.expect("until")
            self.blk_loop[body_blk] = ("repeat", self.expression())
            self.scopes.pop()
            return
        if self.accept("for"):
            names = []
            while True:
                names.append(self.name())
                if self.accept(":"):
                    self.skip_type({",", "=", "in"})
                if not self.accept(","):
                    break
            numeric = self.accept("=")
            if not (numeric or self.accept("in")):
                raise SyntaxIssue("Unsupported for binding", self.current)
            iter_exprs = self.exprlist()
            self.expect("do")
            ipairs_loop = (not numeric and len(iter_exprs) == 1 and iter_exprs[0].kind == "call"
                           and iter_exprs[0].data[0].kind == "global" and iter_exprs[0].data[0].data == "ipairs"
                           and not iter_exprs[0].data[2])
            loop_bindings = {}
            for index, name in enumerate(names):
                kind = "num" if numeric else "ipairs-index" if ipairs_loop and index == 0 else "other"
                loop_bindings[name.value] = Binding(name.value, loop_kind=kind)
            self.scopes.append(loop_bindings)
            self._pending_loop = ("for", None)
            self.block({"end"})
            self.expect("end")
            self.scopes.pop()
            return
        if self.accept("do"):
            self.scoped_block({"end"})
            self.expect("end")
            return
        if self.accept("break") or (self._continue_statement() and self.accept("continue")):
            self.exits.append((self.tokens[self.pos - 1].start, self.cur_fn))
            return
        if self.current.syntax == "export" and self.tokens[self.pos + 1].syntax == "type":
            self.take()
        if self.current.syntax == "type" and self.tokens[self.pos + 1].kind == "name":
            self.take()
            if self.accept("function"):
                self.name()
                raise SyntaxIssue("Type functions are outside the supported analysis subset", token)
            self.name()
            if self.accept("<"):
                self.skip_type({">"})
                self.expect(">")
            self.expect("=")
            self.skip_type({";", "end"}, newline=True)
            return
        left = self.exprlist()
        if self.accept("="):
            right = self.exprlist()
            for index, target in enumerate(left):
                self.assigned(target, right[index] if index < len(right) else Expr("nil", None, target.token, target.end))
        elif self.current.syntax in {"+=", "-=", "*=", "/=", "//=", "%=", "^=", "..="}:
            self.take()
            self.assigned(left[0], self.expression(), True)
        elif len(left) != 1 or left[0].kind != "call":
            raise SyntaxIssue("Expected a call or assignment", token)
        else:
            self.blk_calls.setdefault(self._blk_stack[-1], []).append(left[0])

    def exprlist(self):
        result = [self.expression()]
        while self.accept(","):
            result.append(self.expression())
        return result

    def expression(self, minimum=0):
        self.depth += 1
        if self.depth > 120:
            raise SyntaxIssue("Expression nesting exceeds 120 levels", self.current)
        token = self.take()
        value = token.syntax
        suffixes, self.literal_arg = not self.literal_arg, False
        if value in {"not", "#", "-"}:
            operand = self.expression(7)
            expr = Expr("computed", None, token, operand.end)
            self.expr_ops[expr] = ("unary" + value, operand, None)
        elif value == "@":
            self.consume_attributes(first_at_taken=True)
            self.expect("function")
            expr = self.function(token)
        elif value == "function":
            expr = self.function(token)
        elif value == "(":
            expr = self.expression()
            self.expect(")")
        elif value == "{":
            fields = []
            total_fields = 0
            expr = Expr("table", (fields, 0), token, token.end)
            while self.current.syntax != "}":
                name = key = None
                field_token = self.current
                if self.accept("["):
                    key = self.expression()
                    name = key.data if key.kind == "string" else None
                    self.expect("]")
                    self.expect("=")
                elif self.current.kind == "name" and self.tokens[self.pos + 1].syntax == "=":
                    if self.named_field_offsets is not None:
                        self.named_field_offsets.add(field_token.start)
                    name = self.take().value
                    self.take()
                field = self.expression()
                if key is not None and name is None:
                    self.computed_keys[field] = key
                total_fields += 1
                if len(fields) < 48:
                    fields.append((name, field))
                if name is not None and field.kind == "function":
                    self.functions.append((expr, name, field_token.line, False))
                if not (self.accept(",") or self.accept(";")):
                    break
            expr.data = (fields, total_fields)
            expr.end = self.expect("}").end
        elif value == "if":
            self.expression()
            self.expect("then")
            self.expression()
            while self.accept("elseif"):
                self.expression()
                self.expect("then")
                self.expression()
            self.expect("else")
            last = self.expression()
            expr = Expr("computed", None, token, last.end)
        elif token.kind == "string":
            expr = Expr("string", token.value, token, token.end)
        elif token.kind == "interp_start":
            end_pos = token.end
            while True:
                self.expression()
                if self.current.kind == "interp_mid":
                    self.take()
                elif self.current.kind == "interp_end":
                    end_pos = self.take().end
                    break
                else:
                    raise SyntaxIssue("Expected closing '}' in interpolated string", self.current)
            expr = Expr("computed", None, token, end_pos)
            self.expr_ops[expr] = ("interp", None, None)
        elif token.kind == "number" or value in {"true", "false", "nil"}:
            expr = Expr("literal", token.value, token, token.end)
        elif token.kind == "opaque":
            expr = Expr("computed", None, token, token.end)
            self.opaque.append(token)
        elif value == "...":
            expr = Expr("computed", None, token, token.end)
        elif token.kind == "name" and value not in {"end", "else", "elseif", "then", "do", "until", "return", "local", "in"}:
            expr = self.variable(token)
        else:
            raise SyntaxIssue(f"Unsupported expression: {value!r}", token)
        while suffixes:
            if self.accept("."):
                name = self.name()
                expr = self.member(expr, name, name.value, name.end)
            elif self.accept("["):
                key = self.expression()
                end = self.expect("]")
                expr = self.member(expr, key.token, key.data if key.kind == "string" else None, end.end)
            elif self.accept(":"):
                name = self.name()
                callee = self.member(expr, name, name.value, name.end)
                args, end = self.arguments()
                call_expr = Expr("call", (callee, args, True), expr.token, end)
                self.calls.append(call_expr)
                # Tag `parent.ChildAdded:Connect(function(child) ... end)` parameter ownership
                if (name.value in {"Connect", "Once"} and args and args[0].kind == "function"
                        and expr.kind == "member" and expr.data[1] in {"ChildAdded", "DescendantAdded"}):
                    pbs = self.fn_param_bindings.get(args[0])
                    if pbs:
                        pbs[0].child_of = expr.data[0]
                expr = call_expr
            elif (self.current.syntax in {"(", "{"} or self.current.kind in {"string", "interp_start"}) and not (
                expr.kind == "literal" and self.current.syntax == "(" and self.current.line > expr.token.line
            ):
                if expr.kind == "global" and expr.data in {"setfenv", "getfenv"}:
                    self.uses_setfenv = True
                args, end = self.arguments()
                expr = Expr("call", (expr, args, False), expr.token, end)
                self.calls.append(expr)
            elif self.accept("::"):
                self.skip_type({",", ")", "]", ";", "=", "end", "then", "do", "else"}, newline=True)
            else:
                break
        while self.current.syntax in self.PRECEDENCE and self.PRECEDENCE[self.current.syntax] >= minimum:
            op = self.take().value
            precedence = self.PRECEDENCE[op]
            if op in {"^", ".."}:
                # Right-associative: read `a .. b .. c ...` as a flat list of operands (each bound
                # tighter than `op`), then fold from the right. Recursing once per operand would hit
                # the nesting limit on long decompiled concatenation chains.
                operands = [expr, self.expression(precedence + 1)]
                while self.current.syntax == op:
                    self.take()
                    operands.append(self.expression(precedence + 1))
                right = operands.pop()
                while len(operands) > 1:
                    left = operands.pop()
                    folded = Expr("computed", None, left.token, right.end)
                    self.expr_ops[folded] = (op, left, right)
                    right = folded
                left_operand = expr
            else:
                left_operand = expr
                right = self.expression(precedence + 1)
            if op in {"and", "or", "=="}:
                expr = Expr("binop", (op, expr, right), expr.token, right.end)
                if op == "==":
                    self.expr_ops[expr] = (op, left_operand, right)
            else:
                expr = Expr("computed", None, expr.token, right.end)
                self.expr_ops[expr] = (op, left_operand, right)
        self.depth -= 1
        return expr

    @staticmethod
    def _record_name_guards(cond, block_start, block_end):
        """Extract conjunctive `param.Name == "<literal>"` guards from an `if` condition."""
        stack = [cond]
        while stack:
            node = stack.pop()
            if node is None or node.kind != "binop":
                continue
            op, left, right = node.data
            if op == "and":
                stack.append(left)
                stack.append(right)
            elif op == "==":
                pair = None
                if left.kind == "member" and left.data[1] == "Name" and right.kind == "string":
                    pair = (left.data[0], right.data)
                elif right.kind == "member" and right.data[1] == "Name" and left.kind == "string":
                    pair = (right.data[0], left.data)
                if pair is not None:
                    owner_expr, name_lit = pair
                    if owner_expr.kind == "binding" and len(owner_expr.data.name_guards) < 8:
                        owner_expr.data.name_guards.append((block_start, block_end, name_lit))

    def arguments(self):
        if self.accept("("):
            args = [] if self.current.syntax == ")" else self.exprlist()
            return args, self.expect(")").end
        if self.current.kind in {"string", "interp_start"} or self.current.syntax == "{":
            self.literal_arg = True  # `New "Frame" {...}` is `New("Frame")({...})`, not `New(("Frame")({...}))`
            expr = self.expression(9)
            return [expr], expr.end
        raise SyntaxIssue("Expected function arguments", self.current)


