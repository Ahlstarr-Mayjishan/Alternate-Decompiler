#!/usr/bin/env python3
"""Read-only Luau reference analysis. Python 3.11+, standard library only.

Input code is data: this program never imports, evaluates or runs Luau.
All runtime writes are confined to the validated export/_ref directory.
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import collections
import contextlib
import dataclasses
import hashlib
import html
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import time
import unicodedata
from urllib.parse import quote
import uuid

VERSION = "1.0.0"
FORMAT = "potassium-reference"
SCRIPTS = {"Script": ".server.luau", "LocalScript": ".client.luau", "ModuleScript": ".luau"}
REMOTES = {"RemoteEvent", "UnreliableRemoteEvent", "RemoteFunction", "BindableEvent", "BindableFunction"}
SERVICES = set("Workspace Players Lighting MaterialService ReplicatedFirst ReplicatedStorage "
               "ServerScriptService ServerStorage StarterGui StarterPack StarterPlayer SoundService "
               "Teams TextChatService Chat LocalizationService TestService RunService HttpService "
               "CollectionService TweenService UserInputService GuiService CoreGui CorePackages "
               "RobloxReplicatedStorage NetworkClient NetworkServer JointsService InsertService "
               "Debris PhysicsService PathfindingService ContextActionService ContentProvider".split())
SEND_APIS = {
    "FireServer": ({"RemoteEvent", "UnreliableRemoteEvent"}, "client->server"),
    "FireClient": ({"RemoteEvent", "UnreliableRemoteEvent"}, "server->client"),
    "FireAllClients": ({"RemoteEvent", "UnreliableRemoteEvent"}, "server->clients"),
    "InvokeServer": ({"RemoteFunction"}, "client->server"),
    "InvokeClient": ({"RemoteFunction"}, "server->client"),
    "Fire": ({"BindableEvent"}, "local"),
    "Invoke": ({"BindableFunction"}, "local"),
}
EVENT_APIS = {
    "OnClientEvent": ({"RemoteEvent", "UnreliableRemoteEvent"}, "server->client"),
    "OnServerEvent": ({"RemoteEvent", "UnreliableRemoteEvent"}, "client->server"),
    "Event": ({"BindableEvent"}, "local"),
}
CALLBACK_APIS = {
    "OnClientInvoke": ({"RemoteFunction"}, "server->client"),
    "OnServerInvoke": ({"RemoteFunction"}, "client->server"),
    "OnInvoke": ({"BindableFunction"}, "local"),
}
HEADER_LINES = 10
PATH_BUDGET = 240
PAGE_BYTES = 10_000  # Conservative document budget; not a model-specific token count.
MAX_INPUT = 512 * 1024 * 1024


class RefError(Exception):
    pass


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def reparse(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def no_links(path, checked=None):
    """Check every existing component before any resolve/open/delete operation."""
    last = None
    for item in reversed((path, *path.parents)):
        if checked is not None and item in checked:
            continue
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise RefError(f"Link/junction is not allowed here: {item}")
        if checked is not None and stat.S_ISDIR(info.st_mode):
            checked.add(item)
        if item == path:
            last = info
    return last


def regular(path, checked=None):
    info = no_links(path, checked)
    if info is None:
        info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise RefError(f"Not a regular file: {path}")
    if info.st_size > MAX_INPUT:
        raise RefError(f"Input exceeds 512 MiB: {path}")
    return info


def read_bytes(path, checked=None):
    before = regular(path, checked)
    with path.open("rb") as handle:
        # BufferedReader.read(n) can reserve n bytes even for a tiny file.
        # The extra byte detects growth without allocating the global budget.
        data = handle.read(min(before.st_size + 1, MAX_INPUT + 1))
    after = regular(path, checked)
    if len(data) != before.st_size or len(data) > MAX_INPUT or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RefError(f"Input changed or exceeds 512 MiB: {path}")
    return data


def read_json(path):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"Duplicate JSON key {key!r}")
            value[key] = item
        return value
    try:
        return json.loads(read_bytes(path).decode("utf-8-sig"), object_pairs_hook=unique)
    except (UnicodeError, ValueError) as error:
        raise RefError(f"Invalid UTF-8 JSON in {path.name}: {error}") from error


def source_path(root, value, checked=None):
    if not isinstance(value, str) or not value or PureWindowsPath(value).drive or value.startswith(("/", "\\")):
        raise RefError(f"rojoFile must be a relative path inside src/: {value!r}")
    parts = value.replace("\\", "/").split("/")
    if parts[0] != "src" or any(p in ("", ".", "..") or ":" in p or "\x00" in p for p in parts):
        raise RefError(f"Invalid rojoFile path: {value!r}")
    path = root.joinpath(*parts)
    regular(path, checked)
    return path


def md(value):
    value = str(value)
    value = "".join(c if ord(c) >= 32 else f"\\u{ord(c):04x}" for c in value)
    return html.escape(value, quote=False).replace("|", "&#124;").replace("`", "&#96;").replace("[", "&#91;").replace("]", "&#93;")


def utf16_len(value):
    return len(str(value).encode("utf-16-le")) // 2


def shorten(value, limit):
    result = []
    used = 0
    for char in value:
        cost = 2 if ord(char) > 0xFFFF else 1
        if used + cost > limit:
            break
        used += cost
        result.append(char)
    return "".join(result)


def safe_name(value):
    name = unicodedata.normalize("NFC", value)
    name = "".join("_" if ord(c) < 32 or c in '<>:"/\\|?*' else c for c in name).rstrip(" .") or "_"
    reserved = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{n}" for p in ("COM", "LPT") for n in "123456789¹²³"}
    if name.split(".")[0].upper() in reserved:
        name = "_" + name
    if utf16_len(name) > 60:
        name = shorten(name, 47).rstrip(" .") + "~" + digest(value.encode("utf-8"))[:12]
    return name


@dataclasses.dataclass
class Node:
    id: str
    parent: str | None
    name: str
    cls: str
    rojo: str | None
    status: str | None = None
    error: str | None = None
    segments: tuple = ()
    ancestry: tuple = ()
    readable: str | None = None
    raw: bytes | None = None
    text: str | None = None
    sha: str | None = None
    missing: bool = False

    @property
    def logical(self):
        return "/".join(self.segments)


class Export:
    def __init__(self, directory):
        raw_root = Path(os.path.abspath(directory))
        no_links(raw_root)
        self.root = raw_root.resolve(strict=True)
        if not self.root.is_dir():
            raise RefError("Export path is not a directory")
        self.ref = self.root / "_ref"
        no_links(self.ref)
        project = read_json(self.root / "default.project.json")
        if not isinstance(project, dict) or not isinstance(project.get("tree"), dict) or project["tree"].get("$path") != "src":
            raise RefError("default.project.json must contain tree.$path = src")
        no_links(self.root / "src")
        if not (self.root / "src").is_dir():
            raise RefError("Missing src/ directory")
        self.manifest = read_json(self.root / "studio-import-manifest.json")
        if not isinstance(self.manifest, dict) or type(self.manifest.get("schemaVersion")) is not int or self.manifest["schemaVersion"] != 2:
            raise RefError("Unsupported studio-import manifest: expected schemaVersion 2")
        entries = self.manifest.get("nodes")
        if not isinstance(entries, list) or len(entries) > 200_000:
            raise RefError("Manifest nodes must be an array of at most 200000 nodes")
        self.nodes = {}
        for entry in entries:
            if not isinstance(entry, dict) or any(not isinstance(entry.get(k), str) for k in ("id", "name", "className")):
                raise RefError("Each node needs string id, name and className")
            ident = entry["id"]
            if not ident or ident in self.nodes:
                raise RefError(f"Duplicate/empty node id: {ident!r}")
            parent = entry.get("parentId")
            rojo = entry.get("rojoFile")
            if parent is not None and not isinstance(parent, str):
                raise RefError(f"Invalid parentId in {ident}")
            if rojo is not None and (not isinstance(rojo, str) or entry["className"] not in SCRIPTS):
                raise RefError(f"Invalid script rojoFile in {ident}")
            for field in ("status", "error"):
                if entry.get(field) is not None and not isinstance(entry[field], str):
                    raise RefError(f"Invalid {field} in {ident}")
            self.nodes[ident] = Node(ident, parent, entry["name"], entry["className"], rojo, entry.get("status"), entry.get("error"),
                                     missing=entry["className"] in SCRIPTS and rojo is None)
        self.children = collections.defaultdict(list)
        self.by_name = collections.defaultdict(list)
        for node in self.nodes.values():
            if node.parent is not None and node.parent not in self.nodes:
                raise RefError(f"Missing parent {node.parent!r} for {node.id}")
            self.children[node.parent].append(node.id)
            self.by_name[node.parent, node.name].append(node.id)
        for children in self.children.values():
            children.sort()
        pending = collections.deque(self.children[None])
        processed = 0
        while pending:
            ident = pending.popleft()
            node = self.nodes[ident]
            parent = self.nodes.get(node.parent)
            node.segments = (parent.segments if parent else ()) + (node.name,)
            node.ancestry = (parent.ancestry if parent else ()) + (node.cls,)
            processed += 1
            pending.extend(self.children[ident])
        if processed != len(self.nodes):
            raise RefError("Cycle in manifest parent graph")
        self.scripts = [self.nodes[i] for i in sorted(self.nodes) if self.nodes[i].rojo is not None]
        self.checked = set()
        self.stamps = {}
        for path in (self.root / "default.project.json", self.root / "studio-import-manifest.json"):
            info = regular(path)
            self.stamps[path] = (info.st_size, info.st_mtime_ns)
        loaded = {}
        total = 0
        for node in self.scripts:
            path = source_path(self.root, node.rojo, self.checked)
            if path not in loaded:
                raw = read_bytes(path, self.checked)
                total += len(raw)
                if total > MAX_INPUT:
                    raise RefError("Total unique source files exceed 512 MiB")
                try:
                    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                except UnicodeError as error:
                    raise RefError(f"Non-UTF-8 source: {node.rojo}") from error
                loaded[path] = raw, text, digest(raw)
                info = regular(path, self.checked)
                self.stamps[path] = (info.st_size, info.st_mtime_ns)
            node.raw, node.text, node.sha = loaded[path]
            node.missing = node.status in {"failed", "missing", "unavailable"} or node.raw == b"-- Source unavailable in export.\n"
        self.allocate_paths()

    def allocate_paths(self):
        directories = {None: ()}
        pending = collections.deque([None])
        for_probe = self.ref / "readable" / "_p" / ("x" * 16 + ".server.luau")
        if utf16_len(for_probe) > PATH_BUDGET:
            raise RefError("Export path is too long for _ref output; move the export to a shorter path")
        outputs = set()
        while pending:
            parent = pending.popleft()
            occupied = {"_p"} if parent is None else set()
            for ident in self.children[parent]:
                node = self.nodes[ident]
                base = safe_name(node.name)
                number = 1
                while True:
                    name = base if number == 1 else f"{base}~{number}"
                    names = {name.casefold()}
                    if node.rojo is not None:
                        names.add((name + SCRIPTS[node.cls]).casefold())
                    if not occupied.intersection(names):
                        occupied.update(names)
                        break
                    number += 1
                directories[ident] = directories[parent] + (name,)
                if node.rojo is not None:
                    relative = Path("readable", *directories[parent], name + SCRIPTS[node.cls])
                    if utf16_len(self.ref / relative) > PATH_BUDGET:
                        relative = Path("readable", "_p", digest(json_bytes([node.segments, node.ancestry, node.id]))[:16] + SCRIPTS[node.cls])
                    key = relative.as_posix().casefold()
                    if key in outputs:
                        raise RefError("Readable-path collision (including shortened paths)")
                    outputs.add(key)
                    node.readable = relative.as_posix()
                pending.append(ident)

    def unchanged(self):
        # Parent checks are shared during reads, then rechecked once per phase.
        for directory in self.checked:
            if reparse(directory):
                raise RefError("Input parent changed into a link/junction")
        for path, stamp in self.stamps.items():
            info = regular(path, self.checked)
            if (info.st_size, info.st_mtime_ns) != stamp:
                raise RefError(f"Input changed during analysis: {path.name}")


@dataclasses.dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int
    start: int
    end: int

    @property
    def syntax(self):
        return self.value if self.kind not in {"string", "opaque", "number"} else "<literal>"


class SyntaxIssue(Exception):
    def __init__(self, message, token):
        super().__init__(message)
        self.token = token


_IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_NUMBER = re.compile(r"(?:0[xX][\da-fA-F_]+(?:\.[\da-fA-F_]+)?(?:[pP][+-]?[\d_]+)?|0[bB][01_]+|(?:\d[\d_]*(?:\.(?!\.)[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?[\d_]+)?)")
_LONG = re.compile(r"\[(=*)\[")


def decode_string(raw):
    result = bytearray()
    pos = 0
    escapes = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\", '"': '"', "'": "'", "\n": "\n"}
    while pos < len(raw):
        char = raw[pos]
        pos += 1
        if char != "\\":
            if char in "\r\n":
                raise ValueError("Unescaped newline in quoted string")
            result.extend(char.encode("utf-8"))
            continue
        if pos >= len(raw):
            raise ValueError("Unfinished escape")
        char = raw[pos]
        pos += 1
        if char in escapes:
            result.extend(escapes[char].encode("utf-8"))
        elif char == "z":
            while pos < len(raw) and raw[pos] in " \t\n\r\v\f":
                pos += 1
        elif char == "x":
            value = raw[pos:pos + 2]
            if not re.fullmatch(r"[\da-fA-F]{2}", value):
                raise ValueError("Invalid hex escape")
            result.append(int(value, 16))
            pos += 2
        elif char == "u" and pos < len(raw) and raw[pos] == "{":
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
            while pos < len(raw) and len(digits) < 3 and raw[pos].isascii() and raw[pos].isdigit():
                digits += raw[pos]
                pos += 1
            if int(digits) > 255:
                raise ValueError("Invalid decimal escape")
            result.append(int(digits))
        else:
            raise ValueError(f"Unsupported string escape: \\{char}")
    return result.decode("utf-8")


def lex(text):
    tokens = []
    pos = 0
    line = 1
    while pos < len(text):
        start, at_line = pos, line
        char = text[pos]
        if char.isspace():
            line += char == "\n"
            pos += 1
            continue
        comment = text.startswith("--", pos)
        content = pos + 2 if comment else pos
        long = _LONG.match(text, content)
        if long:
            closing = "]" + long[1] + "]"
            end = text.find(closing, long.end())
            if end < 0:
                raise SyntaxIssue("Unterminated long string/comment", Token("bad", "", at_line, start, len(text)))
            pos = end + len(closing)
            line += text[start:pos].count("\n")
            if not comment:
                value = text[long.end():end]
                if value.startswith("\n"):
                    value = value[1:]
                tokens.append(Token("string", value, at_line, start, pos))
            continue
        if comment:
            pos = text.find("\n", content)
            if pos < 0:
                pos = len(text)
            continue
        if char in ('"', "'", "`"):
            pos += 1
            while pos < len(text):
                if text[pos] == "\\":
                    pos += 2
                elif text[pos] == char:
                    break
                else:
                    pos += 1
            if pos >= len(text):
                raise SyntaxIssue("Unterminated string", Token("bad", "", at_line, start, len(text)))
            raw = text[start + 1:pos]
            pos += 1
            line += text[start:pos].count("\n")
            try:
                value = raw if char == "`" else decode_string(raw)
            except ValueError as error:
                raise SyntaxIssue(str(error), Token("bad", "", at_line, start, pos)) from error
            tokens.append(Token("opaque" if char == "`" else "string", value, at_line, start, pos))
            continue
        match = _IDENT.match(text, pos) or _NUMBER.match(text, pos)
        if match:
            pos = match.end()
            tokens.append(Token("name" if char.isalpha() or char == "_" else "number", match[0], at_line, start, pos))
            continue
        operator = next((op for op in ("...", "..=", "//=", "==", "~=", "<=", ">=", "+=", "-=", "*=", "/=", "%=", "^=", "::", "->", "..", "//") if text.startswith(op, pos)), char)
        pos += len(operator)
        tokens.append(Token("symbol", operator, at_line, start, pos))
    tokens.append(Token("eof", "<eof>", line, len(text), len(text)))
    return tokens


@dataclasses.dataclass(eq=False)
class Binding:
    name: str
    value: Expr | None = None
    mutated: bool = False


@dataclasses.dataclass(eq=False)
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
        self.scopes = [{}]
        self.global_writes = set()
        self.calls = []
        self.members = []
        self.assignments = []
        self.functions = []
        self.returns = []
        self.opaque = []
        self.depth = 0
        self.function_depth = 0

    @property
    def current(self):
        return self.tokens[self.pos]

    def take(self):
        token = self.current
        if token.kind != "eof":
            self.pos += 1
        return token

    def accept(self, value):
        if self.current.syntax == value:
            return self.take()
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
                return Expr("binding", scope[token.value], token, token.end)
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
        while self.current.kind != "eof" and self.current.syntax not in stops:
            before = self.pos
            self.statement()
            self.accept(";")
            if self.pos == before:
                raise SyntaxIssue("Unsupported statement", self.current)
        self.depth -= 1

    def scoped_block(self, stops):
        self.scopes.append({})
        self.block(stops)
        self.scopes.pop()

    def function(self, token, method=False):
        if self.accept("<"):
            self.skip_type({">"})
            self.expect(">")
        self.expect("(")
        params = {}
        if method:
            params["self"] = Binding("self")
        while self.current.syntax != ")":
            if self.accept("..."):
                if self.accept(":"):
                    self.skip_type({")"})
                break
            param = self.name()
            params[param.value] = Binding(param.value)
            if self.accept(":"):
                self.skip_type({",", ")"})
            if not self.accept(","):
                break
        self.expect(")")
        if self.accept(":"):
            self.skip_type({"return", "local", "if", "for", "while", "do", "repeat", "end", "function"}, newline=True)
        self.scopes.append(params)
        self.function_depth += 1
        self.block({"end"})
        end = self.expect("end")
        self.function_depth -= 1
        self.scopes.pop()
        return Expr("function", None, token, end.end)

    def assigned(self, left, right, compound=False):
        if left.kind == "binding":
            left.data.mutated = True
        elif left.kind == "global":
            self.global_writes.add(left.data)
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
        if self.accept("local") or self.accept("const"):
            if self.accept("function"):
                name = self.name()
                binding = Binding(name.value)
                self.scopes[-1][name.value] = binding
                binding.value = self.function(token)
                return
            names = []
            while True:
                names.append(self.name())
                if self.accept(":"):
                    self.skip_type({",", "="})
                if not self.accept(","):
                    break
            values = self.exprlist() if self.accept("=") else []
            for index, name in enumerate(names):
                self.scopes[-1][name.value] = Binding(name.value, values[index] if index < len(values) else None)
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
            elif owner.kind == "global":
                self.global_writes.add(owner.data)
            return
        if self.accept("return"):
            values = [] if self.current.syntax in {"end", "else", "elseif", "until", ";", "<eof>"} else self.exprlist()
            if self.function_depth == 0:
                self.returns.append(values)
            return
        if self.accept("if"):
            self.expression()
            self.expect("then")
            self.scoped_block({"elseif", "else", "end"})
            while self.accept("elseif"):
                self.expression()
                self.expect("then")
                self.scoped_block({"elseif", "else", "end"})
            if self.accept("else"):
                self.scoped_block({"end"})
            self.expect("end")
            return
        if self.accept("while"):
            self.expression()
            self.expect("do")
            self.scoped_block({"end"})
            self.expect("end")
            return
        if self.accept("repeat"):
            self.scopes.append({})
            self.block({"until"})
            self.expect("until")
            self.expression()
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
            if not (self.accept("=") or self.accept("in")):
                raise SyntaxIssue("Unsupported for binding", self.current)
            self.exprlist()
            self.expect("do")
            self.scopes.append({name.value: Binding(name.value) for name in names})
            self.block({"end"})
            self.expect("end")
            self.scopes.pop()
            return
        if self.accept("do"):
            self.scoped_block({"end"})
            self.expect("end")
            return
        if self.accept("break") or self.accept("continue"):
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
        if value in {"not", "#", "-"}:
            operand = self.expression(7)
            expr = Expr("computed", None, token, operand.end)
        elif value == "function":
            expr = self.function(token)
        elif value == "(":
            expr = self.expression()
            self.expect(")")
        elif value == "{":
            expr = Expr("table", None, token, token.end)
            while self.current.syntax != "}":
                name = None
                field_token = self.current
                if self.accept("["):
                    key = self.expression()
                    name = key.data if key.kind == "string" else None
                    self.expect("]")
                    self.expect("=")
                elif self.current.kind == "name" and self.tokens[self.pos + 1].syntax == "=":
                    name = self.take().value
                    self.take()
                field = self.expression()
                if name is not None and field.kind == "function":
                    self.functions.append((expr, name, field_token.line, False))
                if not (self.accept(",") or self.accept(";")):
                    break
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
        while True:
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
                expr = Expr("call", (callee, args, True), expr.token, end)
                self.calls.append(expr)
            elif self.current.syntax in {"(", "{"} or self.current.kind == "string":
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
            right = self.expression(precedence if op in {"^", ".."} else precedence + 1)
            expr = Expr("computed", None, expr.token, right.end)
        self.depth -= 1
        return expr

    def arguments(self):
        if self.accept("("):
            args = [] if self.current.syntax == ")" else self.exprlist()
            return args, self.expect(")").end
        if self.current.kind == "string" or self.current.syntax == "{":
            expr = self.expression(9)
            return [expr], expr.end
        raise SyntaxIssue("Expected function arguments", self.current)


@dataclasses.dataclass
class Resolved:
    kind: str
    value: object = None
    reason: str = ""


class Resolver:
    def __init__(self, export, script, parser):
        self.export, self.script, self.parser = export, script, parser
        self.cache = {}

    def child(self, owner, name):
        if owner.kind not in {"node", "game"}:
            return Resolved("unknown", reason=owner.reason or "Owner is not a known Instance")
        parent = owner.value if owner.kind == "node" else None
        candidates = self.export.by_name[parent, name]
        if len(candidates) != 1:
            return Resolved("unknown", reason=f"Child {name!r}: {'ambiguous duplicate names' if candidates else 'not present in export'}")
        return Resolved("node", candidates[0])

    def parent(self, owner):
        if owner.kind != "node":
            return Resolved("unknown", reason="Parent is outside the captured Instance tree")
        node = self.export.nodes[owner.value]
        if node.parent is not None:
            return Resolved("node", node.parent)
        return Resolved("game") if node.cls in SERVICES else Resolved("unknown", reason="Parent of detached root is not available")

    def module_target(self, expr, depth=0):
        target = self.resolve(expr, depth + 1)
        if target.kind != "string":
            return target
        path = target.value
        owner = Resolved("node", self.script.id)
        # Roblox require-by-string, not filesystem/Luau CLI module resolution.
        # No implicit Init/init ModuleScript, extension stripping or custom alias.
        if path.startswith("@self/"):
            rest = path[6:]
        elif path.startswith("@game/"):
            owner, rest = Resolved("game"), path[6:]
        elif path.startswith("./"):
            owner, rest = self.parent(owner), path[2:]
        elif path.startswith("../"):
            owner, rest = self.parent(self.parent(owner)), path[3:]
        else:
            return Resolved("unknown", reason="Unsupported require string prefix/custom alias")
        if rest:
            for component in rest.split("/"):
                if not component:
                    return Resolved("unknown", reason="Empty component in require string path")
                owner = self.parent(owner) if component == ".." else self.child(owner, component)
                if owner.kind == "unknown":
                    break
        return owner

    def resolve(self, expr, depth=0):
        if depth > 64:
            return Resolved("unknown", reason="Reference/alias nesting exceeds 64 levels")
        if expr in self.cache:
            return self.cache[expr]
        result = self._resolve(expr, depth)
        self.cache[expr] = result
        return result

    def _resolve(self, expr, depth):
        kind, data = expr.kind, expr.data
        follow = lambda item: self.resolve(item, depth + 1)
        if kind in {"string", "literal"}:
            return Resolved(kind, data)
        if kind == "binding":
            if data.mutated:
                return Resolved("unknown", reason=f"Variable {data.name!r} is reassigned; runtime value is not proven")
            if data.value is None:
                return Resolved("unknown", reason=f"Variable/parameter {data.name!r} has no statically known value")
            return follow(data.value)
        if kind == "global":
            if data in self.parser.global_writes:
                return Resolved("unknown", reason=f"Global {data!r} is overwritten")
            if data == "game":
                return Resolved("game")
            if data == "script":
                return Resolved("node", self.script.id)
            if data == "workspace":
                candidates = [ident for ident in self.export.children[None] if self.export.nodes[ident].cls == "Workspace"]
                return Resolved("node", candidates[0]) if len(candidates) == 1 else Resolved("unknown", reason="Workspace is absent or ambiguous")
            if data in {"require", "setmetatable", "table"}:
                return Resolved("builtin", data)
            return Resolved("unknown", reason=f"Unknown global {data!r}")
        if kind == "table":
            return Resolved("table", expr)
        if kind == "function":
            return Resolved("function", expr)
        if kind == "member":
            owner_expr, name = data
            owner = follow(owner_expr)
            if name is None:
                return Resolved("unknown", reason="Computed child/member name")
            if owner.kind == "node":
                node = self.export.nodes[owner.value]
                if name == "Parent":
                    return self.parent(owner)
                if name in {"Name", "ClassName"}:
                    return Resolved("string", node.name if name == "Name" else node.cls)
                if name in EVENT_APIS and node.cls in EVENT_APIS[name][0]:
                    return Resolved("event", (node.id, name))
                return self.child(owner, name)
            if owner.kind == "game":
                return self.child(owner, name)
            if owner.kind == "builtin" and owner.value == "table" and name == "freeze":
                return Resolved("builtin", "table.freeze")
            return Resolved("unknown", reason=owner.reason or "Member owner is not a known Instance/table")
        if kind == "call":
            callee, args, method = data
            target = follow(callee)
            if target.kind == "builtin" and target.value == "require":
                if len(args) == 1:
                    module = self.module_target(args[0], depth + 1)
                    if module.kind == "node" and self.export.nodes[module.value].cls == "ModuleScript":
                        return Resolved("module", module.value)
                return Resolved("unknown", reason="require target is not a uniquely resolved exported ModuleScript")
            if target.kind == "builtin" and target.value in {"setmetatable", "table.freeze"} and args:
                table = follow(args[0])
                return table if table.kind == "table" else Resolved("unknown", reason="Returned table shape is unknown")
            if callee.kind == "member":
                owner_expr, name = callee.data
                owner = follow(owner_expr)
                if name == "GetService" and owner.kind == "game" and method and len(args) == 1:
                    service = follow(args[0])
                    if service.kind == "string":
                        candidates = [i for i in self.export.children[None] if self.export.nodes[i].cls == service.value]
                        if len(candidates) == 1:
                            return Resolved("node", candidates[0])
                        return Resolved("unknown", reason=f"Service {service.value!r} absent or ambiguous in export")
                if name in {"WaitForChild", "FindFirstChild"} and method and args:
                    child = follow(args[0])
                    if child.kind != "string":
                        return Resolved("unknown", reason="Computed child name")
                    if name == "FindFirstChild" and len(args) > 1:
                        recursive = follow(args[1])
                        if recursive.kind != "literal" or recursive.value not in {"false", "nil"}:
                            return Resolved("unknown", reason="Recursive/dynamic FindFirstChild is outside the supported subset")
                    return self.child(owner, child.value)
            return Resolved("unknown", reason="Call result is not statically known (no code is executed)")
        return Resolved("unknown", reason="Computed/dynamic expression")


def analyze_script(export, node):
    result = {"requires": [], "requiredBy": [], "remotes": [], "exports": [],
              "parseStatus": "missing-source" if node.missing else "ok", "exportsStatus": "not-module",
              "requireSites": 0, "remoteSites": 0, "unresolved": []}
    lines = node.text.split("\n")

    def issue(kind, line, reason):
        result["unresolved"].append({"script": node.id, "kind": kind, "line": line,
                                     "code": lines[line - 1] if 0 < line <= len(lines) else "", "reason": reason})

    if node.missing:
        issue("source", 1, node.error or "Source is missing; this file is an export placeholder")
        if node.cls == "ModuleScript":
            result["exportsStatus"] = "unknown"
        return result
    parser = None
    try:
        parser = Parser(node.text)
        parser.block()
    except (SyntaxIssue, RecursionError) as error:
        result["parseStatus"] = "unsupported-syntax"
        result["exportsStatus"] = "unknown" if node.cls == "ModuleScript" else "not-module"
        line = error.token.line if isinstance(error, SyntaxIssue) else 1
        issue("syntax", line, str(error) or "Syntax recursion limit reached")
        # Count lexically visible candidates even when semantic analysis failed.
        # Comments and strings are not scanned as executable code.
        if parser is not None:
            for index, token in enumerate(parser.tokens[:-1]):
                nxt = parser.tokens[index + 1]
                if token.kind == "name" and token.value == "require" and (nxt.syntax == "(" or nxt.kind == "string"):
                    result["requireSites"] += 1
                    issue("require", token.line, "File syntax was not fully analyzed; target is not asserted")
                if token.kind == "name" and token.value in SEND_APIS | EVENT_APIS | CALLBACK_APIS and index and parser.tokens[index - 1].syntax in {".", ":"}:
                    result["remoteSites"] += 1
                    issue("remote", token.line, "File syntax was not fully analyzed; remote is not asserted")
        return result
    resolver = Resolver(export, node, parser)
    for token in parser.opaque:
        issue("syntax", token.line, "Interpolated string expressions are not analyzed")
    if parser.opaque:
        result["parseStatus"] = "partial-interpolation"

    def edge(kind, target, line, **extra):
        return {"kind": kind, "source": node.id, "target": target, "line": line,
                "code": lines[line - 1] if line <= len(lines) else "", "evidence": "static-source", **extra}

    def remote(owner_expr, api, line, mode, accepted, direction):
        owner = resolver.resolve(owner_expr)
        if owner.kind in {"table", "module", "literal", "string", "function", "builtin", "game"}:
            return
        # Proven ordinary Instance methods called Fire/Invoke/Event are not remotes.
        if api in {"Fire", "Invoke", "Event", "OnInvoke"} and owner.kind == "node" and export.nodes[owner.value].cls not in accepted:
            return
        result["remoteSites"] += 1
        if owner.kind == "node" and export.nodes[owner.value].cls in accepted:
            result["remotes"].append(edge("remote", owner.value, line, api=api, mode=mode, direction=direction))
        else:
            reason = owner.reason if owner.kind != "node" else f"Target class is {export.nodes[owner.value].cls}, incompatible with {api}"
            issue("remote", line, f"{api}: {reason or 'remote target is unknown'}")

    consumed_events = set()
    called_members = {call.data[0] for call in parser.calls if call.data[0].kind == "member"}
    for call in sorted(parser.calls, key=lambda expr: expr.token.start):
        callee, args, method = call.data
        value = resolver.resolve(callee)
        looks_require = callee.kind == "global" and callee.data == "require" or callee.kind == "binding" and callee.data.name == "require"
        if value.kind == "builtin" and value.value == "require" or looks_require:
            result["requireSites"] += 1
            if value.kind != "builtin" or value.value != "require":
                issue("require", call.token.line, value.reason or "require is shadowed")
            elif len(args) != 1:
                issue("require", call.token.line, "require expects one statically resolvable module argument")
            else:
                target = resolver.module_target(args[0])
                if target.kind == "node" and export.nodes[target.value].cls == "ModuleScript":
                    result["requires"].append(edge("require", target.value, call.token.line))
                else:
                    reason = target.reason or (f"Target has class {export.nodes[target.value].cls}, not ModuleScript" if target.kind == "node" else f"Target is {target.kind}, not an exported ModuleScript")
                    issue("require", call.token.line, reason)
        if callee.kind != "member":
            continue
        owner, api = callee.data
        if api in SEND_APIS:
            accepted, direction = SEND_APIS[api]
            if method:
                remote(owner, api, call.token.line, "send", accepted, direction)
            else:
                # Dot-call form is accepted only with an explicit matching receiver.
                lhs = resolver.resolve(owner)
                rhs = resolver.resolve(args[0]) if args else Resolved("unknown")
                if lhs.kind == rhs.kind == "node" and lhs.value == rhs.value:
                    remote(owner, api, call.token.line, "send", accepted, direction)
                else:
                    result["remoteSites"] += 1
                    issue("remote", call.token.line, f"{api}: dot call has no proven matching receiver")
        elif api in {"Connect", "Once", "Wait"}:
            event = resolver.resolve(owner)
            if event.kind == "event" and method:
                ident, event_api = event.value
                _, direction = EVENT_APIS[event_api]
                result["remoteSites"] += 1
                result["remotes"].append(edge("remote", ident, call.token.line, api=f"{event_api}:{api}", mode="listen", direction=direction))
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif owner.kind == "member" and owner.data[1] in EVENT_APIS:
                base, event_api = owner.data
                accepted, direction = EVENT_APIS[event_api]
                remote(base, event_api, call.token.line, "listen", accepted, direction)
                consumed_events.add(owner)
    for left, right in parser.assignments:
        owner, api = left.data
        if api in CALLBACK_APIS:
            accepted, direction = CALLBACK_APIS[api]
            clear = right.kind in {"nil", "literal"} and right.data in {None, "nil"}
            remote(owner, api, left.token.line, "clear-handler" if clear else "handler", accepted, direction)
    for member in parser.members:
        owner, api = member.data
        if api in EVENT_APIS and member not in consumed_events and member not in called_members:
            accepted, direction = EVENT_APIS[api]
            remote(owner, api, member.token.line, "reference", accepted, direction)
    if node.cls == "ModuleScript":
        returned = [resolver.resolve(values[0]) for values in parser.returns if len(values) == 1]
        if len(returned) != len(parser.returns) or not returned:
            result["exportsStatus"] = "unknown"
            issue("exports", 1, "No single returned table could be established")
        elif all(value.kind == "table" and value.value is returned[0].value for value in returned):
            table = returned[0].value
            functions = []
            uncertain = set()
            removed = set()
            for left, right in parser.assignments:
                owner, name = left.data
                resolved = resolver.resolve(owner)
                if resolved.kind == "table" and resolved.value is table and right.kind != "function":
                    if right.kind == "literal" and right.data == "nil":
                        removed.add(name)
                    else:
                        uncertain.add(name)
            for owner, name, line, method in parser.functions:
                resolved = resolver.resolve(owner)
                if resolved.kind == "table" and resolved.value is table:
                    if name in removed or name in uncertain:
                        issue("exports", line, f"Export {name!r} is overwritten/deleted; it is not asserted")
                    else:
                        functions.append({"name": name, "line": line, "method": method})
            result["exports"] = sorted(functions, key=lambda value: (value["name"], value["line"]))
            result["exportsStatus"] = "partial-table" if any(item["kind"] == "exports" for item in result["unresolved"]) else "static-table"
        elif all(value.kind in {"literal", "string", "function"} for value in returned):
            result["exportsStatus"] = "non-table"
        else:
            result["exportsStatus"] = "unknown"
            issue("exports", parser.returns[0][0].token.line if parser.returns[0] else 1, "Returned value/table is dynamic or re-exported; exports are not guessed")
    return result


def logical_key(node):
    return json.dumps([list(node.segments), list(node.ancestry)], ensure_ascii=False, separators=(",", ":"))


def load_watch(path):
    if path is None:
        return []
    try:
        text = read_bytes(Path(os.path.abspath(path))).decode("utf-8-sig")
    except UnicodeError as error:
        raise RefError("watch.txt must be UTF-8") from error
    return sorted({line.strip().replace("\\", "/").strip("/") for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")})


def watched(segments, watch):
    return any(len(parts := tuple(item.split("/"))) <= len(segments) and tuple(segments[-len(parts):]) == parts for item in watch)


def load_previous(path):
    if path is None:
        return None
    directory = Path(os.path.abspath(path))
    no_links(directory)
    if (directory / "_ref").is_dir():
        directory /= "_ref"
    graph = read_json(directory / "graph.json")
    hashes = read_json(directory / "hashes.json")
    if not isinstance(graph, dict) or graph.get("format") != FORMAT or graph.get("formatVersion") != 1:
        raise RefError("Previous graph is not a supported Potassium reference snapshot")
    if not isinstance(hashes, dict) or hashes.get("format") != FORMAT + "-hashes" or hashes.get("formatVersion") != 1:
        raise RefError("Previous hashes are not a supported Potassium reference snapshot")
    if hashes.get("analyzerVersion") != VERSION or graph.get("analyzerVersion") != VERSION:
        raise RefError("Previous snapshot uses a different analyzer version; regenerate it before comparison")
    for collection in ("scripts", "remotes"):
        if not isinstance(hashes.get(collection), list):
            raise RefError(f"Previous snapshot has no valid {collection} list")
        for item in hashes[collection]:
            if not isinstance(item, dict) or not isinstance(item.get("pathSegments"), list) or not isinstance(item.get("classPath"), list) or not all(isinstance(x, str) for x in item["pathSegments"] + item["classPath"]):
                raise RefError(f"Invalid identity in previous {collection}")
            if collection == "scripts" and (not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"]) or not isinstance(item.get("exports"), list) or not all(isinstance(name, str) for name in item["exports"]) or type(item.get("exportsKnown")) is not bool):
                raise RefError("Invalid previous script hash/exports")
            if collection == "remotes":
                if not isinstance(item.get("users"), list) or not all(isinstance(user, str) for user in item["users"]):
                    raise RefError("Invalid previous remote users")
                for user in item["users"]:
                    try:
                        value = json.loads(user)
                        identity = json.loads(value["source"])
                        if not isinstance(identity, list) or len(identity) != 2 or any(not isinstance(parts, list) or not all(isinstance(part, str) for part in parts) for parts in identity):
                            raise ValueError("Invalid user identity")
                    except (ValueError, TypeError, KeyError) as error:
                        raise RefError("Invalid previous remote user identity") from error
    return hashes


def compare(hashes, previous, watch):
    changes = []
    if previous is None:
        return changes

    def key(item):
        return json.dumps([item["pathSegments"], item["classPath"]], ensure_ascii=False, separators=(",", ":"))

    for collection in ("scripts", "remotes"):
        old = collections.defaultdict(list)
        new = collections.defaultdict(list)
        for item in previous[collection]:
            old[key(item)].append(item)
        for item in hashes[collection]:
            new[key(item)].append(item)
        for identity in sorted(old.keys() | new.keys()):
            before, after = old[identity], new[identity]
            sample = (after or before)[0]

            def changed(kind, detail):
                affected_watch = False
                if collection == "remotes":
                    for item in before + after:
                        for user in item["users"]:
                            parts = json.loads(json.loads(user)["source"])[0]
                            affected_watch |= watched(parts, watch)
                changes.append({"kind": kind, "pathSegments": sample["pathSegments"],
                                "path": "/".join(sample["pathSegments"]), "collection": collection,
                                "watch": watched(sample["pathSegments"], watch) or affected_watch, "detail": detail})

            if len(before) > 1 or len(after) > 1:
                fields = ("sha256", "exports", "exportsKnown") if collection == "scripts" else ("users",)
                signature = lambda items: sorted(json.dumps([item.get(field) for field in fields], ensure_ascii=False, sort_keys=True) for item in items)
                if signature(before) != signature(after):
                    changed("ambiguous", f"Duplicate logical identity: {len(before)} before, {len(after)} now; individual nodes are not guessed")
                continue
            if not before:
                changed("added", "New module/script" if collection == "scripts" else "New remote/bindable")
            elif not after:
                changed("removed", "Removed module/script" if collection == "scripts" else "Removed remote/bindable")
            elif collection == "scripts":
                if before[0]["sha256"] != after[0]["sha256"]:
                    changed("content", "Original source SHA-256 changed")
                if before[0].get("exportsKnown") and after[0].get("exportsKnown"):
                    removed = sorted(set(before[0]["exports"]) - set(after[0]["exports"]))
                    added = sorted(set(after[0]["exports"]) - set(before[0]["exports"]))
                    if removed or added:
                        changed("exports", {"removed": removed, "added": added})
                elif before[0].get("exportsKnown") != after[0].get("exportsKnown"):
                    changed("exports-unverified", "Exported API could not be compared reliably on both snapshots")
            elif before[0]["users"] != after[0]["users"]:
                changed("remote-users", "Static sender/listener/reference list changed")
    return sorted(changes, key=lambda item: (not item["watch"], item["path"], item["collection"], item["kind"]))


def build_graph(export, watch, previous):
    scripts = {}
    for node in export.scripts:
        scripts[node.id] = analyze_script(export, node)
    edges = []
    unresolved = []
    for ident, analysis in scripts.items():
        edges.extend(analysis["requires"] + analysis["remotes"])
        unresolved.extend(analysis["unresolved"])
        for dependency in analysis["requires"]:
            target = scripts.get(dependency["target"])
            if target is not None:
                target["requiredBy"].append(ident)
    for node in export.nodes.values():
        if node.cls in SCRIPTS and node.rojo is None:
            unresolved.append({"script": node.id, "kind": "source", "line": 0, "code": "",
                               "reason": node.error or "Script node has no rojoFile/source in this export"})
    for analysis in scripts.values():
        analysis["requiredBy"] = sorted(set(analysis["requiredBy"]))
    edges.sort(key=lambda item: (item["source"], item["line"], item["kind"], item["target"], item.get("api", "")))
    unresolved.sort(key=lambda item: (item["script"], item["line"], item["kind"], item["reason"]))
    remote_users = collections.defaultdict(list)
    for edge in edges:
        if edge["kind"] == "remote":
            remote_users[edge["target"]].append(edge)
    have_server_scripts = any(node.cls == "Script" and not node.missing for node in export.scripts)
    remotes = []
    for ident in sorted(export.nodes):
        node = export.nodes[ident]
        if node.cls not in REMOTES:
            continue
        uses = remote_users[ident]
        server_handlers = [edge for edge in uses if edge["mode"] in {"listen", "handler"} and edge["api"].startswith(("OnServerEvent", "OnServerInvoke"))]
        server = "local bindable; no client/server boundary" if node.cls.startswith("Bindable") else (
            "server: có handler trong source đã phân tích" if server_handlers else
            "server: chưa nối được handler; không kết luận là không có" if have_server_scripts else
            "server: không có source phía server được xác nhận trong bản export")
        remotes.append({"id": ident, "senders": sorted({edge["source"] for edge in uses if edge["mode"] == "send"}),
                        "listeners": sorted({edge["source"] for edge in uses if edge["mode"] in {"listen", "handler"}}),
                        "references": sorted({edge["source"] for edge in uses if edge["mode"] == "reference"}), "server": server})

    def identity(node):
        return {"id": node.id, "pathSegments": list(node.segments), "classPath": list(node.ancestry), "className": node.cls}

    hashes = {"format": FORMAT + "-hashes", "formatVersion": 1, "analyzerVersion": VERSION, "scripts": [], "remotes": []}
    for node in export.scripts:
        analysis = scripts[node.id]
        hashes["scripts"].append({**identity(node), "sha256": node.sha,
                                  "exports": sorted({item["name"] for item in analysis["exports"]}),
                                  "exportsKnown": analysis["exportsStatus"] in {"static-table", "non-table"}})
    for remote in remotes:
        node = export.nodes[remote["id"]]
        users = {json.dumps({"source": logical_key(export.nodes[edge["source"]]), "api": edge["api"], "mode": edge["mode"], "direction": edge["direction"]}, ensure_ascii=False, sort_keys=True) for edge in remote_users[node.id]}
        hashes["remotes"].append({**identity(node), "users": sorted(users)})
    stats = {"files": len(export.scripts), "availableSources": sum(not node.missing for node in export.scripts),
             "missingSources": sum(node.missing for node in export.nodes.values() if node.cls in SCRIPTS),
             "fullyParsedFiles": sum(item["parseStatus"] == "ok" for item in scripts.values()),
             "partialOrUnsupportedFiles": sum(item["parseStatus"] not in {"ok", "missing-source"} for item in scripts.values())}
    for name, collection, field in (("require", "requires", "requireSites"), ("remote", "remotes", "remoteSites")):
        total = sum(item[field] for item in scripts.values())
        resolved = sum(len(item[collection]) for item in scripts.values())
        stats[name] = {"resolved": resolved, "total": total, "percent": round(100 * resolved / total, 2) if total else None}
    nodes = [{**identity(node), "parentId": node.parent, "name": node.name, "logicalPath": node.logical,
              "rojoFile": node.rojo.replace("\\", "/") if node.rojo else None, "readableFile": node.readable,
              "sourceMissing": node.missing, "status": node.status, "error": node.error} for node in sorted(export.nodes.values(), key=lambda node: node.id)]
    graph = {"format": FORMAT, "formatVersion": 1, "analyzerVersion": VERSION, "sourceSchemaVersion": 2,
             "headerLines": HEADER_LINES, "nodes": nodes, "scripts": scripts, "edges": edges,
             "remotes": remotes, "unresolved": unresolved, "stats": stats, "watch": watch,
             "comparisonProvided": previous is not None,
             "limitations": ["Static source references are not runtime observations.",
                             "Dynamic paths, reassigned bindings, missing source and unsupported syntax remain unresolved.",
                             "Client exports do not establish unseen server handlers.",
                             "Sequential export IDs are not cross-snapshot identities.",
                             "Markdown budgets are measured in UTF-8 bytes, not exact model tokens."]}
    graph["changes"] = compare(hashes, previous, watch)
    return graph, hashes


def write_file(directory, relative, data):
    path = directory / relative
    if utf16_len(path.parent.parent / path.name) > 32000:
        raise RefError("Output path exceeds the filesystem budget")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(data.encode("utf-8") if isinstance(data, str) else data)


def pages(directory, stem, title, entries, preface=""):
    chunks = []
    current = []
    used = 0
    for entry in entries:
        size = len(entry.encode("utf-8"))
        if current and used + size > PAGE_BYTES - 1500:
            chunks.append(current)
            current, used = [], 0
        current.append(entry)
        used += size
    if current or not chunks:
        chunks.append(current)
    paths = [f"{stem}{'-' + str(index + 1) if index else ''}.md" for index in range(len(chunks))]
    for index, chunk in enumerate(chunks):
        navigation = []
        if index:
            navigation.append(f"[Trước]({quote(Path(paths[index - 1]).name)})")
        if index + 1 < len(chunks):
            navigation.append(f"[Tiếp]({quote(Path(paths[index + 1]).name)})")
        text = f"# {title}\n\n{preface}\n\nTrang {index + 1}/{len(chunks)}. " + " | ".join(navigation) + "\n\n" + "\n\n".join(chunk) + "\n"
        write_file(directory, paths[index], text)
    return paths


def rate(metric):
    return f"{metric['resolved']}/{metric['total']} ({metric['percent']}%)" if metric["total"] else "0/0 (N/A)"


def bounded_preview(prefix, entries):
    text = prefix
    for entry in entries:
        if len((text + entry + "\n").encode("utf-8")) > PAGE_BYTES - 100:
            break
        text += entry + "\n"
    return text


def render(directory, export, graph, hashes):
    groups = collections.defaultdict(list)
    for node in export.scripts:
        key = node.segments[0] if len(node.segments) > 1 else "[detached scripts]"
        groups[key].append(node)
    details = {}
    summaries = []
    for group in sorted(groups):
        nodes = sorted(groups[group], key=lambda node: (node.segments, node.cls, node.id))
        stem = "index/" + safe_name(group)[:32] + "~" + digest(group.encode("utf-8"))[:10]
        entries = []
        for node in nodes:
            item = graph["scripts"][node.id]
            anchor = "s-" + digest(node.id.encode("utf-8"))[:12]
            entry = f'<a id="{anchor}"></a>\n\n## {md(node.logical)}\n\n'
            entry += f"Class: {md(node.cls)}; ID: {md(node.id)}; source: {'missing' if node.missing else 'available'}; analysis: {item['parseStatus']}.\n\n"
            entry += f"[Source đọc được](../{quote(node.readable)}) — `{md(node.rojo)}`; offset +{HEADER_LINES}.\n\n"
            for heading, edges in (("REQUIRES", item["requires"]), ("REMOTES", item["remotes"])):
                entry += heading + ":\n\n"
                entry += "\n".join(f"- {md(export.nodes[edge['target']].logical)} — dòng gốc {edge['line']}" + (f"; {md(edge['api'])}; {edge['mode']}; {edge['direction']}" if heading == "REMOTES" else "") for edge in edges) or "- Không có liên kết đã xác định."
                entry += "\n\n"
            entry += "REQUIRED BY:\n\n" + ("\n".join(f"- {md(export.nodes[ident].logical)}" for ident in item["requiredBy"]) or "- Không có.") + "\n\n"
            entry += "EXPORTS: " + (", ".join(f"{md(fn['name'])} (dòng {fn['line']})" for fn in item["exports"]) or "không có hàm xác định") + f"; trạng thái {item['exportsStatus']}."
            entries.append(entry)
        paths = pages(directory, stem, md(group), entries)
        # Locate sections without guessing which pagination page owns the anchor.
        for path in paths:
            text = (directory / path).read_text(encoding="utf-8")
            for anchor in re.findall(r'<a id="(s-[a-f0-9]+)"></a>', text):
                details[anchor] = path
        modules = sum(node.cls == "ModuleScript" for node in nodes)
        summaries.append(f"- [{md(shorten(group, 100))}]({quote(paths[0])}) — {len(nodes)} script, {modules} ModuleScript; {len(paths)} trang chi tiết.")
    overview = pages(directory, "index/overview", "Các nhóm thư mục", [entry.replace("](index/", "](") for entry in summaries])
    index = "# Potassium reference\n\n"
    index += f"{len(export.scripts)} file đọc được; {sum(n.cls == 'ModuleScript' for n in export.scripts)} ModuleScript; {len(graph['remotes'])} remote/bindable.\n\n"
    index += f"Require đã nối: **{rate(graph['stats']['require'])}**. Remote usage đã nối: **{rate(graph['stats']['remote'])}**.\n\n"
    index += f"Source thiếu: {graph['stats']['missingSources']}; file phân tích đầy đủ: {graph['stats']['fullyParsedFiles']}; một phần/không hỗ trợ: {graph['stats']['partialOrUnsupportedFiles']}.\n\n"
    index += "Đọc [CHANGES.md](CHANGES.md) trước, rồi [REMOTES.md](REMOTES.md), [UNRESOLVED.md](UNRESOLVED.md) hoặc header source.\n\n"
    index += f"[Toàn bộ nhóm thư mục]({quote(overview[0])}).\n\n"
    index += "Bản sao chỉ phục vụ đọc. Số dòng source = số dòng bản sao − 10. Tên hậu tố không làm mất tên gốc trong graph.json.\n\n"
    index += "Liên kết là bằng chứng tĩnh trong source, không chứng minh nhánh đã chạy. File lỗi cú pháp/nguồn thiếu được ghi riêng; phần đó có thể chứa thêm tham chiếu chưa đếm được. Mục tiêu 95% không phải bảo đảm độ chính xác hay độ bao phủ runtime.\n"
    write_file(directory, "INDEX.md", bounded_preview(index + "\n", summaries[:20]))

    grouped_edges = collections.defaultdict(list)
    for edge in graph["edges"]:
        if edge["kind"] == "remote":
            grouped_edges[edge["target"]].append(edge)
    remote_entries = []
    for remote in graph["remotes"]:
        node = export.nodes[remote["id"]]
        entry = f"## {md(node.logical)}\n\n{md(node.cls)} — {md(remote['server'])}.\n\n"
        for mode, label in (("send", "Gửi/gọi"), ("listen", "Nghe"), ("handler", "Gán callback"), ("reference", "Chỉ tham chiếu"), ("clear-handler", "Gỡ callback")):
            edges = [edge for edge in grouped_edges[node.id] if edge["mode"] == mode]
            entry += f"{label}:\n\n" + ("\n".join(f"- {md(export.nodes[edge['source']].logical)}:{edge['line']} — {md(edge['api'])}; {edge['direction']}" for edge in edges) or "- Chưa xác định.") + "\n\n"
        remote_entries.append(entry)
    remote_pages = pages(directory, "remotes/list", "Chi tiết remote và bindable", remote_entries, "Các dòng bên dưới là dòng ở source gốc. Chỉ tham chiếu event không được tính là đã đăng ký nghe.")
    remote_doc = f"# Remotes\n\n{len(graph['remotes'])} remote/bindable; usage nối được {rate(graph['stats']['remote'])}.\n\n[Danh sách đầy đủ]({quote(remote_pages[0])}) ({len(remote_pages)} trang).\n\n"
    preview = [f"- {md(shorten(export.nodes[item['id']].logical, 160))} — gửi {len(item['senders'])}, nghe/callback {len(item['listeners'])}; {md(item['server'])}." for item in graph["remotes"][:20]]
    write_file(directory, "REMOTES.md", bounded_preview(remote_doc, preview))

    unresolved_entries = [f"## {md(export.nodes[item['script']].logical)}:{item['line']}\n\n{item['kind']}: {md(item['reason'])}\n\n<pre>{html.escape(item['code'])}</pre>" for item in graph["unresolved"]]
    unresolved_pages = pages(directory, "unresolved/list", "Tham chiếu chưa nối được", unresolved_entries)
    write_file(directory, "UNRESOLVED.md", f"# Unresolved\n\n{len(graph['unresolved'])} mục. [Tất cả, kèm code và dòng gốc]({quote(unresolved_pages[0])}).\n\nKhông đoán đích; không chạy mã để tìm đích.\n")

    change_entries = []
    for item in graph["changes"]:
        detail = json.dumps(item["detail"], ensure_ascii=False, sort_keys=True) if not isinstance(item["detail"], str) else item["detail"]
        change_entries.append(f"## {'CẢNH BÁO WATCH — ' if item['watch'] else ''}{md(item['path'])}\n\n{item['kind']} ({item['collection']}): {md(detail)}")
    change_pages = pages(directory, "changes/list", "Chi tiết thay đổi", change_entries)
    message = "Không có thay đổi đã xác định." if graph["comparisonProvided"] else "Chưa cung cấp snapshot cũ. Lần này tạo baseline; không diễn giải tất cả file thành mới thêm."
    change_doc = f"# Changes\n\n{message if not graph['changes'] else str(len(graph['changes'])) + ' thay đổi; watchlist được xếp trước.'}\n\n[Chi tiết đầy đủ]({quote(change_pages[0])}).\n\n"
    change_preview = []
    for item in graph["changes"][:20]:
        detail = json.dumps(item["detail"], ensure_ascii=False, sort_keys=True) if not isinstance(item["detail"], str) else item["detail"]
        change_preview.append(f"- {'**CẢNH BÁO WATCH** ' if item['watch'] else ''}{md(shorten(item['path'], 160))}: {item['kind']} — {md(detail[:300])}")
    write_file(directory, "CHANGES.md", bounded_preview(change_doc, change_preview))
    write_file(directory, "watch.txt", "# Effective watchlist; supply --watch from outside _ref to preserve manual edits.\n" + "\n".join(graph["watch"]) + ("\n" if graph["watch"] else ""))

    def brief(values):
        text = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
        return f"{len(values)}; " + (text if len(text) <= 300 else text[:297] + "...")

    for node in export.scripts:
        item = graph["scripts"][node.id]
        anchor = "s-" + digest(node.id.encode("utf-8"))[:12]
        detail = details[anchor] + "#" + anchor
        relative_detail = os.path.relpath(export.ref / details[anchor], (export.ref / node.readable).parent).replace("\\", "/") + "#" + anchor
        header = [f"-- Potassium reference {VERSION}; offset +{HEADER_LINES}; static evidence, not runtime observation",
                  "-- PATH: " + json.dumps(node.logical, ensure_ascii=False),
                  "-- SOURCE: " + json.dumps(node.rojo.replace("\\", "/"), ensure_ascii=False),
                  "-- REQUIRES: " + brief([export.nodes[edge["target"]].logical for edge in item["requires"]]),
                  "-- REQUIRED BY: " + brief([export.nodes[ident].logical for ident in item["requiredBy"]]),
                  "-- REMOTES: " + brief([export.nodes[edge["target"]].logical + " [" + edge["api"] + "]" for edge in item["remotes"]]),
                  "-- EXPORTS: " + brief([fn["name"] for fn in item["exports"]]),
                  f"-- STATUS: {'missing source' if node.missing else 'source available'}; parse={item['parseStatus']}; exports={item['exportsStatus']}",
                  "-- DETAILS: " + relative_detail,
                  f"-- Original line = this file line - {HEADER_LINES}; full lists: {detail}"]
        assert len(header) == HEADER_LINES and all("\n" not in line and "\r" not in line for line in header)
        prefix = ("\n".join(header) + "\n").encode("utf-8")
        bom = b"\xef\xbb\xbf"
        body = bom + prefix + node.raw[3:] if node.raw.startswith(bom) else prefix + node.raw
        write_file(directory, node.readable, body)
    write_file(directory, "graph.json", json_bytes(graph))
    write_file(directory, "hashes.json", json_bytes(hashes))
    for name in ("INDEX.md", "REMOTES.md", "CHANGES.md"):
        if (directory / name).stat().st_size > PAGE_BYTES:
            raise RefError(f"Summary {name} exceeds the 10000-byte document budget")
    actual = sum(1 for path in (directory / "readable").rglob("*.luau") if path.is_file()) if export.scripts else 0
    if actual != len(export.scripts):
        raise RefError(f"Readable file count mismatch: {actual}/{len(export.scripts)}")
    files = sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file())
    write_file(directory, ".generation.json", json_bytes({"format": FORMAT, "formatVersion": 1, "files": files}))


def validate_owned_tree(directory):
    no_links(directory)
    if not directory.is_dir():
        raise RefError("_ref must be a directory, not a file")
    pending = [directory]
    while pending:
        parent = pending.pop()
        for item in parent.iterdir():
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise RefError(f"Refusing to follow link/junction in _ref: {item.name}")
            if stat.S_ISDIR(info.st_mode):
                pending.append(item)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise RefError(f"Refusing special/hard-linked file in _ref: {item.name}")


def remove_owned(path, root):
    root = root.resolve(strict=True)
    no_links(path)
    target = path.resolve(strict=True)
    if target == root or not target.is_relative_to(root):
        raise RefError("Refusing to remove a path outside _ref")
    if path.is_dir():
        validate_owned_tree(path)
        shutil.rmtree(path)
    else:
        path.unlink()


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    if temporary.exists():
        no_links(temporary)
        temporary.unlink()
    write_file(path.parent, temporary.name, json_bytes(value))
    os.replace(temporary, path)


@contextlib.contextmanager
def reference_lock(root):
    if root.exists():
        validate_owned_tree(root)
        marker = root / ".potassium-ref.json"
        if not marker.is_file() or read_json(marker) != {"format": FORMAT, "formatVersion": 1}:
            raise RefError("Existing _ref is not owned by this tool; it will not be deleted")
    else:
        root.mkdir()
        write_file(root, ".potassium-ref.json", json_bytes({"format": FORMAT, "formatVersion": 1}))
    lock = root / ".lock"
    with lock.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RefError("Another reference analysis is using this _ref directory") from error
        if lock.stat().st_size == 0:
            handle.write(b"0")
            handle.flush()
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def recover(root):
    journal_path = root / ".journal.json"
    temporary = root / ".journal.json.tmp"
    if temporary.exists():
        if journal_path.exists():
            temporary.unlink()  # Last durable journal wins; recover its complete generation.
        else:
            try:
                read_json(temporary)
            except RefError:
                backups = [item for item in root.iterdir() if re.fullmatch(r"\.backup-[a-f0-9]{32}", item.name)]
                if any(any(item.iterdir()) for item in backups):
                    raise RefError("Incomplete recovery journal with a nonempty backup; preserving all results")
                temporary.unlink()
            else:
                os.replace(temporary, journal_path)
    if not journal_path.exists():
        return
    journal = read_json(journal_path)
    if not isinstance(journal, dict) or journal.get("format") != FORMAT or journal.get("state") not in {"publishing", "committed"}:
        raise RefError("Invalid recovery journal in _ref; previous results are preserved")
    for key, prefix in (("stage", ".stage-"), ("backup", ".backup-")):
        value = journal.get(key)
        if not isinstance(value, str) or not re.fullmatch(re.escape(prefix) + r"[a-f0-9]{32}", value):
            raise RefError("Invalid recovery directory name")
    old, new = journal.get("old"), journal.get("new")
    if not isinstance(old, list) or not isinstance(new, list) or any(not isinstance(name, str) or name in {"", ".", "..", ".lock", ".potassium-ref.json", ".journal.json"} or "/" in name or "\\" in name or ":" in name for name in old + new):
        raise RefError("Invalid recovery entry names")
    backup, stage = root / journal["backup"], root / journal["stage"]
    if journal["state"] == "publishing":
        for name in new:
            path = root / name
            if path.exists() and (name not in old or (backup / name).exists()):
                remove_owned(path, root)
        for name in old:
            saved = backup / name
            if saved.exists():
                if (root / name).exists():
                    raise RefError("Recovery would overwrite an existing result")
                os.replace(saved, root / name)
            elif not (root / name).exists():
                raise RefError("Recovery is incomplete; backup is preserved")
    for directory in (stage, backup):
        if directory.exists():
            remove_owned(directory, root)
    journal_path.unlink()


def publish(root, stage):
    validate_owned_tree(root)
    backup = root / (".backup-" + uuid.uuid4().hex)
    controls = {".lock", ".potassium-ref.json", stage.name}
    old = sorted(item.name for item in root.iterdir() if item.name not in controls)
    if any(name.startswith((".stage-", ".backup-")) or name.startswith(".journal") for name in old):
        raise RefError("Unfinished staging directory found; previous results are preserved")
    new = sorted(item.name for item in stage.iterdir())
    journal = {"format": FORMAT, "state": "publishing", "stage": stage.name, "backup": backup.name, "old": old, "new": new}
    backup.mkdir()
    atomic_json(root / ".journal.json", journal)
    try:
        for name in old:
            os.replace(root / name, backup / name)
        for name in new:
            os.replace(stage / name, root / name)
        journal["state"] = "committed"
        atomic_json(root / ".journal.json", journal)
    except BaseException:
        recover(root)
        raise
    recover(root)


def run(directory, previous=None, watch=None, progress=None):
    progress = progress or (lambda text: None)
    start = time.perf_counter()
    progress("Kiểm tra export và source...")
    export = Export(directory)
    watch_path = Path(os.path.abspath(watch)) if watch is not None else None
    if watch_path is not None and watch_path.is_relative_to(export.ref):
        raise RefError("Keep the editable watchlist outside _ref; --watch is read-only")
    watchlist = load_watch(watch_path)
    # A same-folder --previous must see the last complete generation after a crash.
    if export.ref.exists() and any((export.ref / name).exists() for name in (".journal.json", ".journal.json.tmp")):
        with reference_lock(export.ref):
            recover(export.ref)
    # Load comparison before any generated files can be replaced, including same-folder baselines.
    previous_hashes = load_previous(previous)
    progress(f"Phân tích {len(export.scripts)} file; không thực thi Luau...")
    graph, hashes = build_graph(export, watchlist, previous_hashes)
    export.unchanged()
    with reference_lock(export.ref):
        recover(export.ref)
        # Leftovers from an interrupted pre-publication render are owned, never inputs.
        for item in export.ref.iterdir():
            if re.fullmatch(r"\.stage-[a-f0-9]{32}", item.name):
                remove_owned(item, export.ref)
            elif re.fullmatch(r"\.backup-[a-f0-9]{32}", item.name):
                if any(item.iterdir()):
                    raise RefError("Untracked nonempty backup is preserved; no results will be replaced")
                remove_owned(item, export.ref)
        stage = export.ref / (".stage-" + uuid.uuid4().hex)
        stage.mkdir()
        try:
            progress("Tạo bản sao, chỉ mục, đồ thị và báo cáo thay đổi...")
            render(stage, export, graph, hashes)
            export.unchanged()
            publish(export.ref, stage)
        except BaseException:
            if stage.exists() and not (export.ref / ".journal.json").exists():
                remove_owned(stage, export.ref)
            raise
    return {"output": str(export.ref), "elapsedSeconds": round(time.perf_counter() - start, 4), "stats": graph["stats"], "changes": len(graph["changes"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Tạo _ref đọc được và bản đồ require/remote, không chạy source.")
    parser.add_argument("export", type=Path, help="Thư mục có default.project.json, studio-import-manifest.json và src/")
    parser.add_argument("--previous", type=Path, help="Export cũ hoặc _ref cũ, chỉ đọc")
    parser.add_argument("--watch", type=Path, help="Watchlist UTF-8 bên ngoài _ref, mỗi dòng một đường dẫn gốc")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        report = run(args.export, args.previous, args.watch, lambda text: print(text, flush=True))
    except (RefError, OSError, UnicodeError, ValueError, RecursionError) as error:
        print(f"DỪNG: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Đã hủy; source gốc không thay đổi. Kết quả cũ được giữ hoặc có journal để phục hồi.", file=sys.stderr)
        return 130
    print(f"Hoàn tất: {report['output']}")
    print(f"Require: {rate(report['stats']['require'])}; remote usage: {rate(report['stats']['remote'])}")
    print(f"Source thiếu: {report['stats']['missingSources']}; file một phần/không hỗ trợ: {report['stats']['partialOrUnsupportedFiles']}; thay đổi: {report['changes']}")
    print(f"Thời gian: {report['elapsedSeconds']:.3f}s. Chi tiết: INDEX.md / CHANGES.md / UNRESOLVED.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
