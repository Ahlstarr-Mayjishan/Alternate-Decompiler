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
        by_sha = {}
        total = 0
        for node in self.scripts:
            path = source_path(self.root, node.rojo, self.checked)
            if path not in loaded:
                raw = read_bytes(path, self.checked)
                total += len(raw)
                if total > MAX_INPUT:
                    raise RefError("Total unique source files exceed 512 MiB")
                sha = digest(raw)
                if sha in by_sha:
                    loaded[path] = by_sha[sha]
                else:
                    try:
                        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                    except UnicodeError as error:
                        raise RefError(f"Non-UTF-8 source: {node.rojo}") from error
                    entry = (raw, text, sha)
                    by_sha[sha] = entry
                    loaded[path] = entry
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
        if char in escapes:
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
    return result.decode("utf-8")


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
            if text[pos + 1] == "\n":
                line += 1
            pos += 2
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
        self.calls = []
        self.members = []
        self.assignments = []
        self.functions = []
        self.returns = []
        self.opaque = []
        self.depth = 0
        self.function_depth = 0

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
        if method:
            params["self"] = Binding("self")
            param_names.append("self")
        while self.current.syntax != ")":
            if self.accept("..."):
                param_names.append("...")
                if self.accept(":"):
                    self.skip_type({")"})
                break
            param = self.name()
            params[param.value] = Binding(param.value)
            param_names.append(param.value)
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
        return Expr("function", param_names, token, end.end)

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
        if left.kind == "binding":
            binding = left.data
            if (not compound and not binding.mutated and binding.value is not None
                    and self.function_depth == binding.func_depth
                    and self._is_self_child_refinement(binding, right)):
                binding.refinements.append((right.end, right))
            else:
                binding.mutated = True
                binding.refinements.clear()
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
                binding.value = self.function(token)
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
                self.scopes[-1][name.value] = Binding(
                    name.value,
                    values[index] if index < len(values) else None,
                    func_depth=self.function_depth,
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
            elif owner.kind == "global":
                self.top_globals[owner.data] = None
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
            elif self.current.syntax in {"(", "{"} or self.current.kind in {"string", "interp_start"}:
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
            right = self.expression(precedence if op in {"^", ".."} else precedence + 1)
            expr = Expr("computed", None, expr.token, right.end)
        self.depth -= 1
        return expr

    def arguments(self):
        if self.accept("("):
            args = [] if self.current.syntax == ")" else self.exprlist()
            return args, self.expect(")").end
        if self.current.kind in {"string", "interp_start"} or self.current.syntax == "{":
            expr = self.expression(9)
            return [expr], expr.end
        raise SyntaxIssue("Expected function arguments", self.current)


@dataclasses.dataclass(slots=True)
class Resolved:
    kind: str
    value: object = None
    reason: str = ""


class Resolver:
    def __init__(self, export, script, parser):
        self.export, self.script, self.parser = export, script, parser
        self.cache = {}

    def child(self, owner, name):
        if owner.kind == "missing_child":
            parent_id, parts = owner.value
            if len(parts) < 8:
                return Resolved("missing_child", (parent_id, parts + (name,)), reason=f"Child {name!r}: not present in export")
            return Resolved("unknown", reason=owner.reason)
        if owner.kind not in {"node", "game"}:
            return Resolved("unknown", reason=owner.reason or "Owner is not a known Instance")
        parent = owner.value if owner.kind == "node" else None
        candidates = self.export.by_name[parent, name]
        if len(candidates) == 1:
            return Resolved("node", candidates[0])
        if candidates:
            return Resolved("unknown", reason=f"Child {name!r}: ambiguous duplicate names")
        return Resolved("missing_child", (parent, (name,)), reason=f"Child {name!r}: not present in export")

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
                if owner.kind not in {"node", "game"}:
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
            if data.refinements:
                chosen = None
                for ref_end, ref_expr in data.refinements:
                    if ref_end < expr.token.start:
                        chosen = ref_expr
                    else:
                        break
                if chosen is not None:
                    return follow(chosen)
            if data.value is None:
                return Resolved("unknown", reason=f"Variable/parameter {data.name!r} has no statically known value")
            return follow(data.value)
        if kind == "global":
            if data in self.parser.global_writes:
                top_expr = None if self.parser.uses_setfenv else self.parser.top_globals.get(data)
                if top_expr is not None and expr.token.start > top_expr.end:
                    return follow(top_expr)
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
                if name == "LocalPlayer" and node.cls == "Players":
                    player_nodes = [cid for cid in self.export.children[node.id] if self.export.nodes[cid].cls == "Player"]
                    if len(player_nodes) == 1:
                        return Resolved("node", player_nodes[0])
                if name in EVENT_APIS and node.cls in EVENT_APIS[name][0]:
                    return Resolved("event", (node.id, name))
                return self.child(owner, name)
            if owner.kind == "missing_child":
                if name in {"Parent", "Name", "ClassName"}:
                    return Resolved("unknown", reason=owner.reason)
                if name in EVENT_APIS:
                    return Resolved("inferred_event", (owner.value, name))
                return self.child(owner, name)
            if owner.kind == "local_bindable":
                if name == "Event":
                    return Resolved("local_bindable", owner.value)
                return Resolved("unknown", reason="Local BindableEvent member")
            if owner.kind == "module":
                return Resolved("module_member", (owner.value, name))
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
                if (not method and name == "new" and owner_expr.kind == "global"
                        and owner_expr.data == "Instance" and args):
                    cls_arg = follow(args[0])
                    if cls_arg.kind == "string" and cls_arg.value in {"BindableEvent", "BindableFunction"}:
                        return Resolved("local_bindable", cls_arg.value)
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


_TAG_APIS = {"GetTagged", "HasTag", "AddTag", "RemoveTag", "GetInstanceAddedSignal", "GetInstanceRemovedSignal"}
_ATTR_APIS = {"GetAttribute", "SetAttribute", "GetAttributeChangedSignal"}
_LOOP_EVENTS = {"Heartbeat", "RenderStepped", "Stepped", "PreRender", "PostSimulation"}
_TRIGGER_EVENTS = {"MouseButton1Click", "MouseButton1Down", "MouseButton2Click", "Activated", "FocusLost", "Triggered", "Touched", "TouchEnded", "CharacterAdded", "PlayerAdded", "PromptButtonHoldBegan"}
_GAMEPLAY_SIGNALS = {"WalkSpeed", "JumpPower", "JumpHeight", "Health", "MaxHealth", "TakeDamage", "Raycast", "Spherecast", "Blockcast", "ApplyImpulse", "AssemblyLinearVelocity", "MoveTo", "LoadAnimation", "ChangeState", "EquipTool", "UnequipTools"}
_MARKETPLACE_APIS = {"UserOwnsGamePassAsync", "PromptGamePassPurchase", "PromptProductPurchase", "GetProductInfo", "PlayerOwnsAsset"}
_NOTABLE_SERVICES = {
    "CollectionService", "UserInputService", "ContextActionService", "RunService",
    "MarketplaceService", "DataStoreService", "TeleportService", "ProximityPromptService",
    "BadgeService", "SoundService", "TweenService", "PhysicsService", "PathfindingService",
    "HttpService", "TextChatService", "GuiService", "MemoryStoreService", "MessagingService",
}
_CMD_FIELD_KEYS = {"action", "type", "command", "cmd", "event", "kind", "op", "method", "name", "id", "request"}
_CTOR_OWNERS = {"Vector3", "Vector2", "CFrame", "Color3", "UDim2", "UDim", "BrickColor", "Rect", "NumberRange", "NumberSequence", "ColorSequence", "TweenInfo", "RaycastParams", "OverlapParams", "Instance", "buffer", "vector"}


def _clean_inline(text, limit=64):
    """Sanitize arbitrary code/identifier text for inline markdown/mermaid without breaking links."""
    s = str(text).replace("\r", " ").replace("\n", " ").replace("`", "'").replace("](", "] (")
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= limit else s[:limit - 3] + "..."


def _enum_chain(expr):
    """Return ('KeyCode', 'E') if expr is Enum.KeyCode.E, else None."""
    if expr.kind != "member":
        return None
    owner, leaf = expr.data
    if not isinstance(leaf, str) or owner.kind != "member":
        return None
    root, enum_type = owner.data
    if isinstance(enum_type, str) and root.kind == "global" and root.data == "Enum":
        return (enum_type, leaf)
    return None


def _summarize_expr(expr, resolver, depth=0):
    if depth > 2:
        return "expr"
    if expr.kind == "string":
        return json.dumps(shorten(expr.data, 24), ensure_ascii=False)
    if expr.kind == "literal":
        val = expr.data
        if val in {"true", "false"}:
            return val
        if val == "nil":
            return "nil"
        return str(val)[:16]
    if expr.kind == "function":
        params = expr.data if isinstance(expr.data, list) else []
        return "fn(" + ", ".join(params[:4]) + (", ..." if len(params) > 4 else "") + ")"
    if expr.kind == "table":
        fields, total = expr.data if isinstance(expr.data, tuple) else ([], 0)
        named = [k for k, _ in fields if isinstance(k, str)]
        if named:
            shown = ", ".join(named[:4]) + (", ..." if len(named) > 4 or total > len(named) else "")
            return "{" + shown + "}"
        return f"table[{total}]" if total else "{}"
    enum_hit = _enum_chain(expr)
    if enum_hit:
        return f"Enum.{enum_hit[0]}.{enum_hit[1]}"
    if expr.kind == "call":
        callee, _, _ = expr.data
        if callee.kind == "member":
            owner, name = callee.data
            if owner.kind == "global" and owner.data in _CTOR_OWNERS:
                return owner.data
            if isinstance(name, str) and name == "GetPlayers":
                return "Players[]"
        return "call"
    res = resolver.resolve(expr)
    if res.kind == "string":
        return json.dumps(shorten(res.value, 24), ensure_ascii=False)
    if res.kind == "literal":
        return str(res.value)[:16]
    if res.kind == "node":
        return f"Instance({resolver.export.nodes[res.value].cls})"
    if res.kind == "table" and isinstance(res.value, Expr) and res.value is not expr:
        return _summarize_expr(res.value, resolver, depth + 1)
    if res.kind == "function" and isinstance(res.value, Expr) and res.value is not expr:
        return _summarize_expr(res.value, resolver, depth + 1)
    if expr.kind == "binding":
        return expr.data.name[:20]
    if expr.kind == "global":
        return expr.data[:20]
    if expr.kind == "member":
        _, name = expr.data
        if isinstance(name, str):
            return f".{name[:20]}"
    return "expr"


def _extract_command_literal(args, api, resolver):
    start_idx = 1 if api in {"FireClient", "InvokeClient"} else 0
    if len(args) <= start_idx:
        return None
    first = args[start_idx]
    res = resolver.resolve(first)
    if res.kind == "string" and 1 <= len(res.value) <= 48 and all(ord(c) >= 32 for c in res.value):
        return res.value
    if res.kind == "table" and isinstance(res.value, Expr) and isinstance(res.value.data, tuple):
        fields, _ = res.value.data
        for k, v_expr in fields:
            if isinstance(k, str) and k.lower() in _CMD_FIELD_KEYS:
                vr = resolver.resolve(v_expr)
                if vr.kind == "string" and 1 <= len(vr.value) <= 48 and all(ord(c) >= 32 for c in vr.value):
                    return f"{k}={vr.value}"
    return None


def _extract_func_params(expr, resolver):
    if expr is None:
        return None
    if expr.kind == "function" and isinstance(expr.data, list):
        return list(expr.data)
    res = resolver.resolve(expr)
    if res.kind == "function" and isinstance(res.value, Expr) and isinstance(res.value.data, list):
        return list(res.value.data)
    return None


def _ensure_inferred_remote(export, parent_id, parts, accepted):
    """Register or look up a deterministic virtual endpoint for a statically proven child path absent from snapshot."""
    if parent_id is not None and parent_id in export.nodes:
        parent_node = export.nodes[parent_id]
        segments = tuple(parent_node.segments) + tuple(parts)
        base_ancestry = tuple(parent_node.ancestry)
    else:
        segments = tuple(parts)
        base_ancestry = ()
    logical = "/".join(segments)
    ident = "inf-" + digest(logical.encode("utf-8"))[:12]
    cls = (
        "RemoteEvent" if "RemoteEvent" in accepted else
        "RemoteFunction" if "RemoteFunction" in accepted else
        "BindableEvent" if "BindableEvent" in accepted else
        "BindableFunction"
    )
    existing = export.nodes.get(ident)
    if existing is None:
        ancestry = base_ancestry + ("Folder",) * max(0, len(parts) - 1) + (cls,)
        export.nodes[ident] = Node(
            id=ident,
            parent=parent_id if len(parts) == 1 else None,
            name=parts[-1],
            cls=cls,
            rojo=None,
            status="inferred-child",
            error=None,
            segments=segments,
            ancestry=ancestry,
        )
    elif existing.status == "inferred-child" and existing.cls.startswith("Bindable") and cls.startswith("Remote"):
        existing.cls = cls
        existing.ancestry = existing.ancestry[:-1] + (cls,)
    return ident


def analyze_script(export, node, parse_cache=None):
    result = {"requires": [], "requiredBy": [], "remotes": [], "exports": [],
              "parseStatus": "missing-source" if node.missing else "ok", "exportsStatus": "not-module",
              "requireSites": 0, "remoteSites": 0, "unresolved": []}
    mech = {"tags": [], "attributes": [], "keybinds": [], "loops": [], "marketplaceIds": [],
            "services": set(), "dataTable": None, "triggers": [], "gameplaySignals": [], "moduleCalls": []}
    proto_events = []
    lines = node.text.split("\n")

    def issue(kind, line, reason):
        result["unresolved"].append({"script": node.id, "kind": kind, "line": line,
                                     "code": lines[line - 1] if 0 < line <= len(lines) else "", "reason": reason})

    if node.missing:
        issue("source", 1, node.error or "Source is missing; this file is an export placeholder")
        if node.cls == "ModuleScript":
            result["exportsStatus"] = "unknown"
        return result, proto_events, mech

    parser = None
    cached_error = None
    if parse_cache is not None and node.sha in parse_cache:
        parser, cached_error = parse_cache[node.sha]
    else:
        try:
            parser = Parser(node.text)
            parser.block()
            # Drop heavy token & scope buffers once AST collections are built.
            parser.tokens = []
            parser.scopes = []
        except (SyntaxIssue, RecursionError) as error:
            cached_error = error
        if parse_cache is not None:
            parse_cache[node.sha] = (parser, cached_error)

    if cached_error is not None:
        result["parseStatus"] = "unsupported-syntax"
        result["exportsStatus"] = "unknown" if node.cls == "ModuleScript" else "not-module"
        line = cached_error.token.line if isinstance(cached_error, SyntaxIssue) else 1
        issue("syntax", line, str(cached_error) or "Syntax recursion limit reached")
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
        return result, proto_events, mech
    resolver = Resolver(export, node, parser)
    for token in parser.opaque:
        issue("syntax", token.line, "Interpolated string expressions are not analyzed")
    if parser.opaque:
        result["parseStatus"] = "partial-interpolation"

    def edge(kind, target, line, **extra):
        return {"kind": kind, "source": node.id, "target": target, "line": line,
                "code": lines[line - 1] if line <= len(lines) else "", "evidence": "static-source", **extra}

    def remote(owner_expr, api, line, mode, accepted, direction, proto_extra=None):
        owner = resolver.resolve(owner_expr)
        if owner.kind in {"table", "module", "module_member", "literal", "string", "function", "builtin", "game", "local_bindable"}:
            return
        # Proven ordinary Instance methods called Fire/Invoke/Event are not remotes.
        if api in {"Fire", "Invoke", "Event", "OnInvoke"} and owner.kind == "node" and export.nodes[owner.value].cls not in accepted:
            return
        # Bare `.Event` field reads on unknown tables (e.g. `x = tbl.Event` without :Connect) are not proven BindableEvents.
        if mode == "reference" and api == "Event" and owner.kind not in {"node", "missing_child"}:
            return
        result["remoteSites"] += 1
        if owner.kind == "node" and export.nodes[owner.value].cls in accepted:
            result["remotes"].append(edge("remote", owner.value, line, api=api, mode=mode, direction=direction))
            if proto_extra is not None:
                proto_events.append({"remote": owner.value, "script": node.id, "line": line,
                                     "api": api, "mode": mode, "direction": direction, **proto_extra})
        elif owner.kind == "missing_child":
            parent_id, parts = owner.value
            ident = _ensure_inferred_remote(export, parent_id, parts, accepted)
            result["remotes"].append(edge("remote", ident, line, api=api, mode=mode, direction=direction, evidence="static-inferred-child"))
            if proto_extra is not None:
                proto_events.append({"remote": ident, "script": node.id, "line": line,
                                     "api": api, "mode": mode, "direction": direction, **proto_extra})
        else:
            reason = owner.reason if owner.kind != "node" else f"Target class is {export.nodes[owner.value].cls}, incompatible with {api}"
            issue("remote", line, f"{api}: {reason or 'remote target is unknown'}")

    consumed_events = set()
    called_members = {call.data[0] for call in parser.calls if call.data[0].kind == "member"}
    for call in sorted(parser.calls, key=lambda expr: expr.token.start):
        callee, args, method = call.data
        value = resolver.resolve(callee)
        if value.kind == "module_member":
            target_mod, sym = value.value
            if isinstance(sym, str):
                mech["moduleCalls"].append((target_mod, sym, call.token.line))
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
        if api == "GetService" and method and len(args) == 1:
            svc = resolver.resolve(args[0])
            if svc.kind == "string" and svc.value in _NOTABLE_SERVICES:
                mech["services"].add(svc.value)
        elif api in _TAG_APIS and method and args:
            tag_idx = 1 if api in {"HasTag", "AddTag", "RemoveTag"} else 0
            if len(args) > tag_idx:
                tr = resolver.resolve(args[tag_idx])
                if tr.kind == "string" and 1 <= len(tr.value) <= 80:
                    mech["tags"].append((tr.value, call.token.line, api))
        elif api in _ATTR_APIS and method and args:
            ar = resolver.resolve(args[0])
            if ar.kind == "string" and 1 <= len(ar.value) <= 80:
                mech["attributes"].append((ar.value, call.token.line, api))
        elif api in {"BindAction", "BindActionAtPriority"} and method and args:
            act = resolver.resolve(args[0])
            if act.kind == "string" and 1 <= len(act.value) <= 80:
                mech["keybinds"].append((f"Action:{act.value}", call.token.line, api))
                mech["triggers"].append((f"Action:{act.value}", call.token.line))
        elif api == "BindToRenderStep" and method and args:
            lbl = resolver.resolve(args[0])
            label = lbl.value if lbl.kind == "string" and 1 <= len(lbl.value) <= 80 else "<dynamic>"
            mech["loops"].append(("BindToRenderStep", call.token.line, label))
        elif api in _MARKETPLACE_APIS and method and args:
            id_idx = 0 if api == "GetProductInfo" else 1
            if len(args) > id_idx:
                ir = resolver.resolve(args[id_idx])
                if ir.kind == "literal" and re.fullmatch(r"\d{4,15}", str(ir.value)):
                    mech["marketplaceIds"].append((str(ir.value), call.token.line, api))
        elif api in _GAMEPLAY_SIGNALS:
            mech["gameplaySignals"].append((api, call.token.line))
        if api in SEND_APIS:
            accepted, direction = SEND_APIS[api]
            if method:
                send_args = args
                shapes = [_summarize_expr(a, resolver) for a in send_args[:6]]
                cmd_lit = _extract_command_literal(send_args, api, resolver)
                remote(owner, api, call.token.line, "send", accepted, direction,
                       {"argCount": len(send_args), "argShapes": shapes, "command": cmd_lit})
            else:
                # Dot-call form is accepted only with an explicit matching receiver.
                lhs = resolver.resolve(owner)
                rhs = resolver.resolve(args[0]) if args else Resolved("unknown")
                if lhs.kind == rhs.kind == "node" and lhs.value == rhs.value:
                    send_args = args[1:]
                    shapes = [_summarize_expr(a, resolver) for a in send_args[:6]]
                    cmd_lit = _extract_command_literal(send_args, api, resolver)
                    remote(owner, api, call.token.line, "send", accepted, direction,
                           {"argCount": len(send_args), "argShapes": shapes, "command": cmd_lit})
                elif api in {"Fire", "Invoke"} and not (lhs.kind == "node" and export.nodes[lhs.value].cls in accepted):
                    # Generic dot-calls like `Weapon.Fire(true)` on non-Bindable owners are ordinary Lua functions.
                    pass
                else:
                    result["remoteSites"] += 1
                    issue("remote", call.token.line, f"{api}: dot call has no proven matching receiver")
        elif api in {"Connect", "Once", "Wait"}:
            event = resolver.resolve(owner)
            fn_params = _extract_func_params(args[0], resolver) if args and api != "Wait" else None
            if event.kind == "local_bindable":
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif event.kind == "event" and method:
                ident, event_api = event.value
                _, direction = EVENT_APIS[event_api]
                result["remoteSites"] += 1
                result["remotes"].append(edge("remote", ident, call.token.line, api=f"{event_api}:{api}", mode="listen", direction=direction))
                proto_events.append({"remote": ident, "script": node.id, "line": call.token.line,
                                     "api": f"{event_api}:{api}", "mode": "listen", "direction": direction,
                                     "params": fn_params})
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif event.kind == "inferred_event" and method:
                (parent_id, parts), event_api = event.value
                accepted, direction = EVENT_APIS[event_api]
                ident = _ensure_inferred_remote(export, parent_id, parts, accepted)
                result["remoteSites"] += 1
                result["remotes"].append(edge("remote", ident, call.token.line, api=f"{event_api}:{api}", mode="listen", direction=direction, evidence="static-inferred-child"))
                proto_events.append({"remote": ident, "script": node.id, "line": call.token.line,
                                     "api": f"{event_api}:{api}", "mode": "listen", "direction": direction,
                                     "params": fn_params})
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif owner.kind == "member" and owner.data[1] in EVENT_APIS:
                base, event_api = owner.data
                accepted, direction = EVENT_APIS[event_api]
                remote(base, event_api, call.token.line, "listen", accepted, direction, {"params": fn_params})
                consumed_events.add(owner)
            elif owner.kind == "member" and method:
                ev_name = owner.data[1]
                if ev_name in _LOOP_EVENTS:
                    mech["loops"].append((f"{ev_name}:{api}", call.token.line, ""))
                elif ev_name in {"InputBegan", "InputEnded", "InputChanged"}:
                    mech["keybinds"].append((f"UIS.{ev_name}", call.token.line, api))
                    mech["triggers"].append((f"UIS.{ev_name}", call.token.line))
                elif ev_name in _TRIGGER_EVENTS:
                    mech["triggers"].append((ev_name, call.token.line))
    for left, right in parser.assignments:
        owner, api = left.data
        if api in _GAMEPLAY_SIGNALS:
            mech["gameplaySignals"].append((api, left.token.line))
        if api in CALLBACK_APIS:
            accepted, direction = CALLBACK_APIS[api]
            clear = right.kind in {"nil", "literal"} and right.data in {None, "nil"}
            fn_params = None if clear else _extract_func_params(right, resolver)
            remote(owner, api, left.token.line, "clear-handler" if clear else "handler", accepted, direction,
                   None if clear else {"params": fn_params})
    for member in parser.members:
        owner, api = member.data
        enum_hit = _enum_chain(member)
        if enum_hit and enum_hit[0] in {"KeyCode", "UserInputType"}:
            mech["keybinds"].append((f"{enum_hit[0]}.{enum_hit[1]}", member.token.line, "Enum"))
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
            if isinstance(table.data, tuple):
                t_fields, t_total = table.data
                fn_names = {f["name"] for f in functions}
                data_keys = [k for k, v in t_fields if isinstance(k, str) and k not in fn_names and v.kind != "function"]
                if (t_total >= 2 and not functions) or (t_total >= 5 and len(data_keys) >= 4):
                    mech["dataTable"] = {"entries": t_total, "sampleKeys": data_keys[:12]}
        elif all(value.kind in {"literal", "string", "function"} for value in returned):
            result["exportsStatus"] = "non-table"
        else:
            result["exportsStatus"] = "unknown"
            issue("exports", parser.returns[0][0].token.line if parser.returns[0] else 1, "Returned value/table is dynamic or re-exported; exports are not guessed")
    return result, proto_events, mech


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


_LIBRARY_SEGMENTS = {
    "packages", "_index", "devpackages", "wallypackages",
    "node_modules", "roblox_packages", "lune_packages",
}
_LIBRARY_PREFIXES = (
    "jsdotlua_", "sleitnick_", "evaera_", "lukas_", "elttob_",
    "luau-polyfill", "react-reconciler", "react-roblox", "es7-types",
)


def _is_library_node(node):
    """True for third-party/vendor package modules (e.g. Wally Packages/, _Index/, React/LuauPolyfill)."""
    for seg in node.segments:
        low = seg.lower()
        if low in _LIBRARY_SEGMENTS or low.startswith(_LIBRARY_PREFIXES):
            return True
    return False


def _is_template_script_path(segments):
    if not segments:
        return False
    return segments[0] in {"StarterGui", "StarterPlayer", "StarterPack", "ReplicatedStorage", "ReplicatedFirst"}


def _is_runtime_clone_path(segments):
    if len(segments) >= 3 and segments[0] == "Players" and segments[2] in {"PlayerGui", "PlayerScripts", "Backpack"}:
        return True
    if len(segments) >= 2 and segments[0] == "Workspace":
        return True
    return False


def _classify_runtime_clones(export):
    """Map runtime-cloned scripts (PlayerGui/Workspace/Backpack/PlayerScripts) to their canonical template node."""
    by_sig = collections.defaultdict(list)
    for node in export.scripts:
        if node.missing or not node.sha:
            continue
        by_sig[(node.sha, node.cls, node.name)].append(node)
    clone_to_canonical = {}
    clone_counts = collections.Counter()
    for group in by_sig.values():
        if len(group) < 2:
            continue
        templates = sorted(
            [n for n in group if _is_template_script_path(n.segments)],
            key=lambda n: (n.logical, n.id),
        )
        runtime_copies = sorted(
            [n for n in group if _is_runtime_clone_path(n.segments)],
            key=lambda n: (n.logical, n.id),
        )
        if templates and runtime_copies:
            canonical = templates[0]
            for copy in runtime_copies:
                if copy.id != canonical.id:
                    clone_to_canonical[copy.id] = canonical.id
                    clone_counts[canonical.id] += 1
        elif len(runtime_copies) >= 2 and len(runtime_copies) == len(group):
            canonical = runtime_copies[0]
            for copy in runtime_copies[1:]:
                clone_to_canonical[copy.id] = canonical.id
                clone_counts[canonical.id] += 1
    return clone_to_canonical, clone_counts


def compute_pagerank(export, scripts, clone_to_canonical=None):
    """Deterministic PageRank + fan-in centrality over the static require graph (separating gameplay vs library hubs)."""
    clone_set = set(clone_to_canonical or {})
    module_ids = sorted(node.id for node in export.scripts if node.cls == "ModuleScript" and node.id not in clone_set)
    if not module_ids:
        return []
    module_set = set(module_ids)
    # Build outgoing unique require edges from non-clone scripts -> modules, and module -> module.
    all_ids = sorted(sid for sid in scripts.keys() if sid not in clone_set)
    n = len(all_ids)
    if n == 0:
        return []
    outgoing = {sid: sorted({e["target"] for e in scripts[sid]["requires"] if e["target"] in module_set}) for sid in all_ids}
    incoming = collections.defaultdict(list)
    for sid, targets in outgoing.items():
        for tgt in targets:
            incoming[tgt].append(sid)
    d = 0.85
    ranks = {sid: 1.0 / n for sid in all_ids}
    for _ in range(20):
        sink = sum(ranks[sid] for sid in all_ids if not outgoing[sid])
        base = (1.0 - d) / n + d * sink / n
        next_ranks = {}
        for sid in all_ids:
            acc = base
            for src in incoming.get(sid, ()):
                acc += d * ranks[src] / len(outgoing[src])
            next_ranks[sid] = acc
        ranks = next_ranks
    gameplay_hubs = []
    library_hubs = []
    for mid in module_ids:
        node = export.nodes[mid]
        item = scripts[mid]
        is_lib = _is_library_node(node)
        unique_callers = [c for c in item["requiredBy"] if c not in clone_set]
        entry = {
            "id": mid,
            "logicalPath": node.logical,
            "readableFile": node.readable,
            "pageRank": round(ranks[mid], 6),
            "requiredByCount": len(unique_callers),
            "requiresCount": len({e["target"] for e in item["requires"]}),
            "exports": [fn["name"] for fn in item["exports"][:12]],
            "exportCount": len(item["exports"]),
            "isLibrary": is_lib,
        }
        (library_hubs if is_lib else gameplay_hubs).append(entry)
    key_fn = lambda h: (-h["pageRank"], -h["requiredByCount"], h["logicalPath"], h["id"])
    gameplay_hubs.sort(key=key_fn)
    library_hubs.sort(key=key_fn)
    return gameplay_hubs[:25] + library_hubs[:12]


def _subsystem_name(node):
    if not node.segments:
        return "[detached]"
    if len(node.segments) >= 2 and node.segments[0] in {"ReplicatedStorage", "StarterPlayer", "ServerScriptService", "ServerStorage", "Workspace", "StarterGui"}:
        return f"{node.segments[0]}/{node.segments[1]}"
    return node.segments[0]


def load_spy_log(path):
    """Load optional runtime Remote Spy observations (JSON array or JSONL, read-only, <=32 MiB)."""
    if path is None:
        return []
    target = Path(os.path.abspath(path))
    info = regular(target)
    if info.st_size > 32 * 1024 * 1024:
        raise RefError("Remote spy log exceeds 32 MiB safety budget")
    try:
        text = read_bytes(target).decode("utf-8-sig")
    except UnicodeError as error:
        raise RefError("Remote spy log must be UTF-8") from error
    stripped = text.strip()
    if not stripped:
        return []
    raw_items = []
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                raw_items = parsed
        except ValueError as error:
            raise RefError(f"Invalid JSON in spy log: {error}") from error
    else:
        for line in stripped.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    raw_items.append(item)
            except ValueError:
                continue
    normalized = []
    for item in raw_items[:50_000]:
        if not isinstance(item, dict):
            continue
        remote_path = str(item.get("path") or item.get("remote") or item.get("fullName") or "").replace(".", "/").strip("/")
        remote_name = str(item.get("name") or (remote_path.split("/")[-1] if remote_path else "")).strip()
        if not remote_path and not remote_name:
            continue
        api = str(item.get("api") or item.get("method") or "FireServer").strip()
        direction = str(item.get("direction") or ("server->client" if "Client" in api else "client->server")).strip()
        args = item.get("args")
        if isinstance(args, list):
            arg_summary = ", ".join(_clean_inline(json.dumps(a, ensure_ascii=False) if not isinstance(a, str) else a, 40) for a in args[:6])
            if len(args) > 6:
                arg_summary += ", ..."
        elif args is not None:
            arg_summary = _clean_inline(str(args), 120)
        else:
            arg_summary = ""
        caller = _clean_inline(str(item.get("caller") or item.get("script") or ""), 80)
        normalized.append({
            "path": remote_path,
            "name": remote_name,
            "api": _clean_inline(api, 32),
            "direction": _clean_inline(direction, 24),
            "args": arg_summary,
            "caller": caller,
        })
    return normalized


def build_graph(export, watch, previous, spy_events=None):
    scripts = {}
    parse_cache = {}
    all_proto = collections.defaultdict(list)
    mech_tags = collections.defaultdict(list)
    mech_attrs = collections.defaultdict(list)
    mech_keys = collections.defaultdict(list)
    mech_loops = []
    mech_market = collections.defaultdict(list)
    mech_services = collections.defaultdict(list)
    mech_tables = []
    mech_signals = collections.defaultdict(list)
    all_module_calls = []
    per_script_mech = {}

    for node in export.scripts:
        analysis, proto_events, mech = analyze_script(export, node, parse_cache)
        scripts[node.id] = analysis
        per_script_mech[node.id] = mech
        for ev in proto_events:
            all_proto[ev["remote"]].append(ev)
        for tag, line, api in mech["tags"]:
            mech_tags[tag].append({"script": node.id, "line": line, "api": api})
        for attr, line, api in mech["attributes"]:
            mech_attrs[attr].append({"script": node.id, "line": line, "api": api})
        for key, line, src in mech["keybinds"]:
            mech_keys[key].append({"script": node.id, "line": line, "source": src})
        for api, line, label in mech["loops"]:
            mech_loops.append({"script": node.id, "line": line, "api": api, "label": label})
        for mid, line, api in mech["marketplaceIds"]:
            mech_market[mid].append({"script": node.id, "line": line, "api": api})
        for svc in sorted(mech["services"]):
            mech_services[svc].append(node.id)
        for sig, line in mech["gameplaySignals"]:
            mech_signals[sig].append({"script": node.id, "line": line})
        for target_mod, sym, line in mech["moduleCalls"]:
            all_module_calls.append({"source": node.id, "target": target_mod, "symbol": sym, "line": line})
        if mech["dataTable"] is not None:
            mech_tables.append({"id": node.id, "logicalPath": node.logical, "readableFile": node.readable, "isLibrary": _is_library_node(node), **mech["dataTable"]})
    parse_cache.clear()
    clone_to_canonical, clone_counts = _classify_runtime_clones(export)
    clone_set = set(clone_to_canonical)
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
    all_module_calls.sort(key=lambda item: (item["target"], item["symbol"], item["source"], item["line"]))
    remote_users = collections.defaultdict(list)
    for edge in edges:
        if edge["kind"] == "remote":
            remote_users[edge["target"]].append(edge)
    have_server_scripts = any(node.cls == "Script" and not node.missing for node in export.scripts)

    # Index remotes by logical path & unique short name for optional [observed-runtime] spy / getconnections correlation.
    remote_by_path = {}
    remote_by_name = collections.defaultdict(list)
    for ident in sorted(export.nodes):
        node = export.nodes[ident]
        if node.cls in REMOTES:
            remote_by_path[node.logical.lower()] = ident
            remote_by_name[node.name.lower()].append(ident)
    observed_by_remote = collections.defaultdict(list)
    seen_obs = collections.defaultdict(set)
    if spy_events:
        for ev in spy_events:
            matched = remote_by_path.get(ev["path"].lower())
            if matched is None and ev["name"]:
                cands = remote_by_name.get(ev["name"].lower(), [])
                if len(cands) == 1:
                    matched = cands[0]
            if matched is not None:
                sig = (ev["api"], ev["direction"], ev["args"], ev["caller"])
                if sig not in seen_obs[matched] and len(observed_by_remote[matched]) < 12:
                    seen_obs[matched].add(sig)
                    observed_by_remote[matched].append({
                        "api": ev["api"],
                        "direction": ev["direction"],
                        "args": ev["args"],
                        "caller": ev["caller"],
                        "evidence": "observed-runtime",
                    })
    # Also fuse live `getconnections` snapshots captured in `gameContext.runtimeConnections`.
    live_ctx_raw = export.manifest.get("gameContext") if isinstance(export.manifest, dict) else None
    if isinstance(live_ctx_raw, dict) and isinstance(live_ctx_raw.get("runtimeConnections"), list):
        for conn in live_ctx_raw["runtimeConnections"]:
            if not isinstance(conn, dict):
                continue
            rpath = str(conn.get("remotePath") or "").replace(".", "/").strip("/")
            rname = rpath.split("/")[-1] if rpath else str(conn.get("remoteName") or "")
            matched = remote_by_path.get(rpath.lower())
            if matched is None and rname:
                cands = remote_by_name.get(rname.lower(), [])
                if len(cands) == 1:
                    matched = cands[0]
            if matched is not None:
                api_s = str(conn.get("signal") or "OnClientEvent") + ":Connect"
                caller_s = str(conn.get("script") or conn.get("source") or "")
                fn_s = str(conn.get("funcName") or "")
                line_s = conn.get("line")
                detail = f"{fn_s}" + (f":{line_s}" if line_s else "")
                if conn.get("constants"):
                    consts = ", ".join(str(c)[:24] for c in conn["constants"][:4])
                    detail = (detail + " " if detail else "") + f"consts=[{consts}]"
                dir_s = "local" if export.nodes[matched].cls.startswith("Bindable") else "server->client"
                sig = (api_s, dir_s, detail, caller_s)
                if sig not in seen_obs[matched] and len(observed_by_remote[matched]) < 16:
                    seen_obs[matched].add(sig)
                    observed_by_remote[matched].append({
                        "api": api_s,
                        "direction": dir_s,
                        "args": detail or "live connection",
                        "caller": caller_s,
                        "evidence": "observed-runtime",
                    })

    remotes = []
    protocol = []
    for ident in sorted(export.nodes):
        node = export.nodes[ident]
        if node.cls not in REMOTES:
            continue
        uses = remote_users[ident]
        is_inferred = node.status == "inferred-child"
        server_handlers = [edge for edge in uses if edge["mode"] in {"listen", "handler"} and edge["api"].startswith(("OnServerEvent", "OnServerInvoke"))]
        server = "local bindable; no client/server boundary" if node.cls.startswith("Bindable") else (
            "server: có handler trong source đã phân tích" if server_handlers else
            "server: chưa nối được handler; không kết luận là không có" if have_server_scripts else
            "server: không có source phía server được xác nhận trong bản export")
        rem_rec = {"id": ident, "senders": sorted({edge["source"] for edge in uses if edge["mode"] == "send"}),
                   "listeners": sorted({edge["source"] for edge in uses if edge["mode"] in {"listen", "handler"}}),
                   "references": sorted({edge["source"] for edge in uses if edge["mode"] == "reference"}), "server": server}
        if is_inferred:
            rem_rec["inferred"] = True
        remotes.append(rem_rec)
        # Deduplicate runtime-cloned scripts in PROTOCOL/GAME-BRAIN so GUI/character clones don't 2x inflate call counts.
        pevs = [ev for ev in sorted(all_proto.get(ident, []), key=lambda x: (x["script"], x["line"], x["api"])) if ev["script"] not in clone_set]
        if not pevs and all_proto.get(ident):
            pevs = sorted(all_proto.get(ident, []), key=lambda x: (x["script"], x["line"], x["api"]))
        obs = sorted(observed_by_remote.get(ident, []), key=lambda x: (x["api"], x["args"], x["caller"]))
        if pevs or obs:
            commands = sorted({ev["command"] for ev in pevs if ev.get("command")})
            sends = [{"script": ev["script"], "line": ev["line"], "api": ev["api"], "direction": ev["direction"],
                      "argCount": ev.get("argCount", 0), "argShapes": ev.get("argShapes", []), "command": ev.get("command")}
                     for ev in pevs if ev["mode"] == "send"]
            listeners = [{"script": ev["script"], "line": ev["line"], "api": ev["api"], "direction": ev["direction"],
                          "params": ev.get("params")}
                         for ev in pevs if ev["mode"] in {"listen", "handler"}]
            entry_proto = {"id": ident, "logicalPath": node.logical, "className": node.cls,
                           "server": server, "commands": commands, "sends": sends, "listeners": listeners}
            if is_inferred:
                entry_proto["inferred"] = True
            if obs:
                entry_proto["observedSamples"] = obs
            protocol.append(entry_proto)
    protocol.sort(key=lambda p: (-(len(p["sends"]) + len(p["listeners"]) + len(p.get("observedSamples", []))), p["logicalPath"], p["id"]))

    # Synthesize deduplicated per-script execution flows (Triggers/Inputs/Loops -> Remotes & Cross-Module Calls).
    flows = []
    for node in export.scripts:
        if node.id in clone_set:
            continue
        m = per_script_mech[node.id]
        an = scripts[node.id]
        triggers = sorted({t[0] for t in m["triggers"]} | {k[0] for k in m["keybinds"] if k[0].startswith(("KeyCode.", "Action:", "UIS."))} | {l[0] for l in m["loops"]})
        rem_sent = sorted({export.nodes[e["target"]].logical for e in an["remotes"] if e["mode"] == "send"})
        rem_list = sorted({export.nodes[e["target"]].logical for e in an["remotes"] if e["mode"] in {"listen", "handler"}})
        mod_syms = sorted({f"{export.nodes[t].name}.{sym}" for t, sym, _ in m["moduleCalls"] if not _is_library_node(export.nodes[t])})
        attrs_t = sorted({a[0] for a in m["attributes"]})
        sigs_t = sorted({s[0] for s in m["gameplaySignals"]})
        if (triggers and (rem_sent or mod_syms or sigs_t)) or rem_sent:
            fl_entry = {
                "script": node.id,
                "logicalPath": node.logical,
                "readableFile": node.readable,
                "triggers": triggers[:12],
                "remotesSent": rem_sent[:12],
                "remotesListened": rem_list[:12],
                "moduleCalls": mod_syms[:12],
                "attributes": attrs_t[:10],
                "gameplaySignals": sigs_t[:10],
            }
            if clone_counts.get(node.id, 0) > 0:
                fl_entry["runtimeClones"] = clone_counts[node.id]
            flows.append(fl_entry)
    flows.sort(key=lambda f: (-(1 if (f["triggers"] and f["remotesSent"]) else 0), -(len(f["remotesSent"]) * 3 + len(f["triggers"]) + len(f["moduleCalls"])), f["logicalPath"]))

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
             "partialOrUnsupportedFiles": sum(item["parseStatus"] not in {"ok", "missing-source"} for item in scripts.values()),
             "runtimeClonesDeduped": len(clone_to_canonical)}
    for name, collection, field in (("require", "requires", "requireSites"), ("remote", "remotes", "remoteSites")):
        total = sum(item[field] for item in scripts.values())
        resolved = sum(len(item[collection]) for item in scripts.values())
        stats[name] = {"resolved": resolved, "total": total, "percent": round(100 * resolved / total, 2) if total else None}
    # Transparent breakdown of exact vs inferred-child and network remotes vs local bindables.
    net_apis = ("FireServer", "InvokeServer", "FireClient", "FireAllClients", "OnClientEvent", "OnServerEvent", "OnClientInvoke", "OnServerInvoke")
    rem_exact = sum(1 for e in edges if e["kind"] == "remote" and e.get("evidence") == "static-source")
    rem_inferred = sum(1 for e in edges if e["kind"] == "remote" and e.get("evidence") == "static-inferred-child")
    net_res = sum(1 for e in edges if e["kind"] == "remote" and e.get("api", "").startswith(net_apis))
    net_unres = sum(1 for u in unresolved if u["kind"] == "remote" and u.get("reason", "").startswith(net_apis))
    bind_res = sum(1 for e in edges if e["kind"] == "remote" and not e.get("api", "").startswith(net_apis))
    bind_unres = sum(1 for u in unresolved if u["kind"] == "remote" and not u.get("reason", "").startswith(net_apis))
    stats["remoteBreakdown"] = {
        "exact": rem_exact,
        "inferred": rem_inferred,
        "network": {"resolved": net_res, "total": net_res + net_unres, "percent": round(100 * net_res / (net_res + net_unres), 2) if (net_res + net_unres) else None},
        "bindable": {"resolved": bind_res, "total": bind_res + bind_unres, "percent": round(100 * bind_res / (bind_res + bind_unres), 2) if (bind_res + bind_unres) else None},
    }
    nodes = []
    for node in sorted(export.nodes.values(), key=lambda node: node.id):
        nrec = {**identity(node), "parentId": node.parent, "name": node.name, "logicalPath": node.logical,
                "rojoFile": node.rojo.replace("\\", "/") if node.rojo else None, "readableFile": node.readable,
                "sourceMissing": node.missing, "status": node.status, "error": node.error}
        if node.status == "inferred-child":
            nrec["inferred"] = True
        if node.id in clone_to_canonical:
            nrec["runtimeCloneOf"] = clone_to_canonical[node.id]
        nodes.append(nrec)
    hubs = compute_pagerank(export, scripts, clone_to_canonical)
    mech_loops.sort(key=lambda x: (x["api"], export.nodes[x["script"]].logical, x["line"]))
    mech_tables.sort(key=lambda x: (x["isLibrary"], -x["entries"], x["logicalPath"], x["id"]))
    mechanics = {
        "tags": {k: sorted(v, key=lambda x: (x["script"], x["line"], x["api"])) for k, v in sorted(mech_tags.items())},
        "attributes": {k: sorted(v, key=lambda x: (x["script"], x["line"], x["api"])) for k, v in sorted(mech_attrs.items())},
        "keybinds": {k: sorted(v, key=lambda x: (x["script"], x["line"], x["source"])) for k, v in sorted(mech_keys.items())},
        "loops": mech_loops,
        "marketplaceIds": {k: sorted(v, key=lambda x: (x["script"], x["line"], x["api"])) for k, v in sorted(mech_market.items())},
        "services": {k: sorted(set(v)) for k, v in sorted(mech_services.items())},
        "gameplaySignals": {k: sorted(v, key=lambda x: (x["script"], x["line"])) for k, v in sorted(mech_signals.items())},
        "dataTables": mech_tables,
        "gameContext": export.manifest.get("gameContext") if isinstance(export.manifest, dict) else None,
    }
    graph = {"format": FORMAT, "formatVersion": 1, "analyzerVersion": VERSION, "sourceSchemaVersion": 2,
             "headerLines": HEADER_LINES, "nodes": nodes, "scripts": scripts, "edges": edges,
             "remotes": remotes, "protocol": protocol, "hubs": hubs, "mechanics": mechanics,
             "moduleCalls": all_module_calls, "flows": flows,
             "dedup": {"runtimeClones": len(clone_to_canonical), "canonicalMap": clone_to_canonical},
             "unresolved": unresolved, "stats": stats, "watch": watch,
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
    tovek_meta = export.manifest.get("tovek") if isinstance(export.manifest, dict) else None
    if isinstance(tovek_meta, dict) and tovek_meta.get("uniqueBytecodes", 0) > 0:
        t_strict = tovek_meta.get("recoveredStrict", 0)
        t_disp = tovek_meta.get("recoveredDispatcher", 0)
        t_fb = tovek_meta.get("recoveredFallback", 0)
        t_disasm = tovek_meta.get("recoveredDisasm", 0)
        t_unpacked = tovek_meta.get("unpackedContainers", 0)
        t_fail = tovek_meta.get("failed", 0)
        t_hits = (tovek_meta.get("cache") or {}).get("hits", 0)
        t_ver = tovek_meta.get("toolVersion") or tovek_meta.get("mode") or "offline"
        extra_bits = []
        if t_disasm:
            extra_bits.append(f"{t_disasm} bytecode-disasm")
        if t_unpacked:
            extra_bits.append(f"{t_unpacked} RSB1/Zstd unpacked")
        extra_str = (", " + ", ".join(extra_bits)) if extra_bits else ""
        index += f"Offline decompiler ({md(str(t_ver))}): recovered {t_strict} strict, {t_disp} dispatcher, {t_fb} fallback{extra_str}; failed {t_fail}; cache hits {t_hits}.\n\n"
    index += "AI Agent Start Here: [GAME-BRAIN.md](GAME-BRAIN.md) · [FLOWS.md](FLOWS.md) · [PROTOCOL.md](PROTOCOL.md) · [MECHANICS.md](MECHANICS.md) · [AGENT-QUICKSTART.md](AGENT-QUICKSTART.md).\n\n"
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

    # --- AI-Agent Suite: PROTOCOL.md + protocol/list*.md ---
    proto_entries = []
    for pitem in graph["protocol"]:
        entry = f"## {md(pitem['logicalPath'])}\n\n"
        entry += f"Class: {md(pitem['className'])} — {md(pitem['server'])}.\n\n"
        if pitem["commands"]:
            cmds = ", ".join(f"`{_clean_inline(c, 48)}`" for c in pitem["commands"][:24])
            entry += f"Detected literal commands/actions ({len(pitem['commands'])}): {cmds}\n\n"
        if pitem["sends"]:
            entry += "Senders & static payload shapes:\n\n"
            for s in pitem["sends"][:40]:
                args_str = ", ".join(_clean_inline(a, 36) for a in s["argShapes"])
                if s["argCount"] > len(s["argShapes"]):
                    args_str += ", ..."
                src_node = export.nodes[s["script"]]
                entry += f"- {md(src_node.logical)}:{s['line']} — `{md(s['api'])}({md(args_str)})` ({s['direction']})\n"
            if len(pitem["sends"]) > 40:
                entry += f"- ... and {len(pitem['sends']) - 40} more call sites.\n"
            entry += "\n"
        if pitem["listeners"]:
            entry += "Listeners & handler parameter signatures:\n\n"
            for l in pitem["listeners"][:40]:
                src_node = export.nodes[l["script"]]
                sig = f"function({', '.join(_clean_inline(x, 24) for x in l['params'])})" if l["params"] is not None else "callback ref"
                entry += f"- {md(src_node.logical)}:{l['line']} — `{md(l['api'])}` -> `{md(sig)}` ({l['direction']})\n"
            if len(pitem["listeners"]) > 40:
                entry += f"- ... and {len(pitem['listeners']) - 40} more listener sites.\n"
            entry += "\n"
        if pitem.get("observedSamples"):
            entry += "Observed runtime samples `[observed-runtime]`:\n\n"
            for obs in pitem["observedSamples"]:
                caller_s = f" from {md(obs['caller'])}" if obs.get("caller") else ""
                entry += f"- `{md(obs['api'])}({md(obs['args'])})` ({md(obs['direction'])}{caller_s})\n"
            entry += "\n"
        proto_entries.append(entry.strip())
    proto_pages = pages(
        directory,
        "protocol/list",
        "Static Remote Protocol Specification",
        proto_entries,
        "Statically inferred argument shapes, literal action strings, and handler parameter names from source code. Runtime spy samples, when provided via --spy-log, are explicitly marked [observed-runtime].",
    )
    cmd_remotes = [p for p in graph["protocol"] if p["commands"]]
    obs_remotes = [p for p in graph["protocol"] if p.get("observedSamples")]
    obs_note = f"; {len(obs_remotes)} enriched with `[observed-runtime]` spy samples" if obs_remotes else ""
    proto_doc = (
        "# Remote Protocol Specification\n\n"
        f"{len(graph['protocol'])}/{len(graph['remotes'])} remotes/bindables have linked call/listener contracts; "
        f"{len(cmd_remotes)} carry literal string command/action discriminators{obs_note}.\n\n"
        f"[Full per-remote protocol contracts]({quote(proto_pages[0])}) ({len(proto_pages)} page(s)) · "
        "[Game Brain](GAME-BRAIN.md) · [Flows](FLOWS.md) · [Mechanics](MECHANICS.md) · [Remotes](REMOTES.md).\n\n"
        "## Top Active Remotes & Detected Commands\n\n"
    )
    proto_preview = []
    for pitem in graph["protocol"][:25]:
        cmd_note = ""
        if pitem["commands"]:
            shown = ", ".join(_clean_inline(c, 28) for c in pitem["commands"][:5])
            more = f" +{len(pitem['commands']) - 5}" if len(pitem["commands"]) > 5 else ""
            cmd_note = f"; commands: `{md(shown)}{more}`"
        proto_preview.append(
            f"- **{md(shorten(pitem['logicalPath'], 110))}** ({md(pitem['className'])}) — "
            f"{len(pitem['sends'])} send, {len(pitem['listeners'])} listen{cmd_note}"
        )
    if not proto_preview:
        proto_preview.append("- No statically linked remote protocol contracts detected in this export.")
    write_file(directory, "PROTOCOL.md", bounded_preview(proto_doc, proto_preview))

    # --- AI-Agent Suite: MECHANICS.md + mechanics/list*.md ---
    mech = graph["mechanics"]
    live_ctx = mech.get("gameContext") if isinstance(mech.get("gameContext"), dict) else None
    mech_entries = []
    if mech["tags"]:
        lines_out = ["## CollectionService Tags (Static Code)\n"]
        for tag, uses in sorted(mech["tags"].items(), key=lambda kv: (-len(kv[1]), kv[0])):
            locs = ", ".join(f"{md(shorten(export.nodes[u['script']].logical, 70))}:{u['line']} ({u['api']})" for u in uses[:6])
            extra = f" +{len(uses) - 6} more" if len(uses) > 6 else ""
            lines_out.append(f"- `{md(_clean_inline(tag, 60))}` ({len(uses)}): {locs}{extra}")
        mech_entries.append("\n".join(lines_out))
    if mech["attributes"]:
        lines_out = ["## Runtime Attributes (GetAttribute / SetAttribute)\n"]
        for attr, uses in sorted(mech["attributes"].items(), key=lambda kv: (-len(kv[1]), kv[0])):
            locs = ", ".join(f"{md(shorten(export.nodes[u['script']].logical, 70))}:{u['line']} ({u['api']})" for u in uses[:5])
            extra = f" +{len(uses) - 5} more" if len(uses) > 5 else ""
            lines_out.append(f"- `{md(_clean_inline(attr, 60))}` ({len(uses)}): {locs}{extra}")
        mech_entries.append("\n".join(lines_out))
    if mech["keybinds"]:
        lines_out = ["## Player Inputs & Keybinds\n"]
        for key, uses in sorted(mech["keybinds"].items(), key=lambda kv: (-len(kv[1]), kv[0])):
            locs = ", ".join(f"{md(shorten(export.nodes[u['script']].logical, 70))}:{u['line']}" for u in uses[:5])
            extra = f" +{len(uses) - 5} more" if len(uses) > 5 else ""
            lines_out.append(f"- `{md(_clean_inline(key, 60))}` ({len(uses)}): {locs}{extra}")
        mech_entries.append("\n".join(lines_out))
    if mech["loops"]:
        lines_out = ["## Active Game Loops (RunService)\n"]
        for item in mech["loops"][:120]:
            lbl = f" (`{md(_clean_inline(item['label'], 48))}`)" if item["label"] else ""
            lines_out.append(f"- {md(export.nodes[item['script']].logical)}:{item['line']} — `{md(item['api'])}`{lbl}")
        if len(mech["loops"]) > 120:
            lines_out.append(f"- ... and {len(mech['loops']) - 120} more loop bindings.")
        mech_entries.append("\n".join(lines_out))
    if mech["marketplaceIds"]:
        lines_out = ["## MarketplaceService Product / GamePass IDs\n"]
        for mid, uses in sorted(mech["marketplaceIds"].items(), key=lambda kv: (-len(kv[1]), kv[0])):
            locs = ", ".join(f"{md(shorten(export.nodes[u['script']].logical, 70))}:{u['line']} ({u['api']})" for u in uses[:5])
            lines_out.append(f"- `{mid}`: {locs}")
        mech_entries.append("\n".join(lines_out))
    if mech["dataTables"]:
        lines_out = ["## Pure-Data / Config Table Modules\n"]
        for tbl in mech["dataTables"][:80]:
            keys_s = ", ".join(_clean_inline(k, 24) for k in tbl["sampleKeys"][:8])
            lines_out.append(f"- [{md(shorten(tbl['logicalPath'], 90))}](../{quote(tbl['readableFile'])}) — {tbl['entries']} entries" + (f"; keys: `{md(keys_s)}`" if keys_s else ""))
        mech_entries.append("\n".join(lines_out))
    if mech["services"]:
        lines_out = ["## Core Roblox Services Used\n"]
        for svc, sids in sorted(mech["services"].items(), key=lambda kv: (-len(kv[1]), kv[0])):
            sample = ", ".join(md(shorten(export.nodes[s].logical, 60)) for s in sids[:6])
            more = f" +{len(sids) - 6} more" if len(sids) > 6 else ""
            lines_out.append(f"- **{md(svc)}** ({len(sids)} scripts): {sample}{more}")
        mech_entries.append("\n".join(lines_out))
    mech_pages = pages(
        directory,
        "mechanics/list",
        "Game Mechanics Surface Index",
        mech_entries,
        "Static code inventory of CollectionService tags, instance attributes, player controls, RunService loops, Marketplace IDs, data tables, and core Roblox services.",
    )
    mech_doc = (
        "# Game Mechanics Surface Index\n\n"
        f"Static inventory: **{len(mech['tags'])}** CollectionService tags, **{len(mech['attributes'])}** runtime attributes, "
        f"**{len(mech['keybinds'])}** input/keybind signals, **{len(mech['loops'])}** RunService loops, "
        f"**{len(mech['marketplaceIds'])}** Marketplace IDs, **{len(mech['dataTables'])}** config/data modules.\n\n"
        f"[Full mechanics index]({quote(mech_pages[0])}) ({len(mech_pages)} page(s)) · "
        "[Game Brain](GAME-BRAIN.md) · [Protocol](PROTOCOL.md) · [Index](INDEX.md).\n\n"
    )
    mech_preview = []
    if live_ctx:
        live_tags = live_ctx.get("collectionTags") if isinstance(live_ctx.get("collectionTags"), list) else []
        live_attrs = live_ctx.get("playerAttributes") if isinstance(live_ctx.get("playerAttributes"), dict) else {}
        live_ls = live_ctx.get("leaderstats") if isinstance(live_ctx.get("leaderstats"), list) else []
        if live_tags or live_attrs or live_ls:
            mech_preview.append("## Live Export Context Snapshot\n")
            if live_ls:
                ls_s = ", ".join(f"{md(_clean_inline(x.get('name', '?'), 32))} ({md(str(x.get('className', '?')))})" for x in live_ls[:15] if isinstance(x, dict))
                mech_preview.append(f"- **leaderstats**: {ls_s}")
            if live_attrs:
                at_s = ", ".join(f"{md(_clean_inline(k, 32))}:{md(str(v.get('type', '?')))}" for k, v in sorted(live_attrs.items())[:15] if isinstance(v, dict))
                mech_preview.append(f"- **LocalPlayer attributes ({len(live_attrs)})**: {at_s}")
            if live_tags:
                tg_s = ", ".join(f"{md(_clean_inline(t.get('tag', '?'), 32))} ({t.get('count', 0)})" for t in live_tags[:15] if isinstance(t, dict))
                mech_preview.append(f"- **Live CollectionService tags ({len(live_tags)})**: {tg_s}")
            mech_preview.append("")
    if mech["tags"]:
        mech_preview.append("## Top CollectionService Tags (Static)\n")
        for tag, uses in sorted(mech["tags"].items(), key=lambda kv: (-len(kv[1]), kv[0]))[:12]:
            mech_preview.append(f"- `{md(_clean_inline(tag, 50))}` — {len(uses)} reference(s)")
        mech_preview.append("")
    if mech["attributes"]:
        mech_preview.append("## Top Instance Attributes (Static)\n")
        for attr, uses in sorted(mech["attributes"].items(), key=lambda kv: (-len(kv[1]), kv[0]))[:12]:
            mech_preview.append(f"- `{md(_clean_inline(attr, 50))}` — {len(uses)} reference(s)")
        mech_preview.append("")
    if mech["keybinds"]:
        mech_preview.append("## Top Controls & Keybinds\n")
        for key, uses in sorted(mech["keybinds"].items(), key=lambda kv: (-len(kv[1]), kv[0]))[:12]:
            mech_preview.append(f"- `{md(_clean_inline(key, 50))}` — {len(uses)} reference(s)")
        mech_preview.append("")
    if mech["dataTables"]:
        mech_preview.append("## Largest Data / Config Modules\n")
        for tbl in mech["dataTables"][:10]:
            keys_s = ", ".join(_clean_inline(k, 20) for k in tbl["sampleKeys"][:6])
            mech_preview.append(f"- [{md(shorten(tbl['logicalPath'], 80))}]({quote(tbl['readableFile'])}) — {tbl['entries']} entries" + (f" (`{md(keys_s)}`)" if keys_s else ""))
    write_file(directory, "MECHANICS.md", bounded_preview(mech_doc, mech_preview))

    # --- AI-Agent Suite: GAME-BRAIN.md (llms.txt-style Executive Onboarding) ---
    clone_set = set((graph.get("dedup") or {}).get("canonicalMap") or {})
    place_id = export.manifest.get("placeId") if isinstance(export.manifest, dict) else None
    place_line = f"PlaceId `{place_id}` · " if isinstance(place_id, int) and place_id > 0 else ""
    module_count = sum(n.cls == "ModuleScript" for n in export.scripts)
    local_count = sum(n.cls == "LocalScript" for n in export.scripts)
    server_count = sum(n.cls == "Script" for n in export.scripts)
    rb = graph["stats"].get("remoteBreakdown") or {}
    net_m = rb.get("network")
    bind_m = rb.get("bindable")
    remote_detail = ""
    if isinstance(net_m, dict) and net_m.get("total"):
        remote_detail += f" (network **{rate(net_m)}**"
        if isinstance(bind_m, dict) and bind_m.get("total"):
            remote_detail += f", bindables **{rate(bind_m)}**"
        if rb.get("inferred"):
            remote_detail += f", {rb['inferred']} inferred-child"
        remote_detail += ")"
    dedup_note = f", {len(clone_set)} runtime clones collapsed" if clone_set else ""
    brain = (
        "# Game Brain — AI Architecture Overview\n\n"
        f"{place_line}{len(export.scripts)} scripts ({module_count} ModuleScript, {local_count} LocalScript, {server_count} Script{dedup_note}) · "
        f"{len(graph['remotes'])} remotes/bindables.\n\n"
        f"- **Static link coverage**: requires **{rate(graph['stats']['require'])}**, remotes **{rate(graph['stats']['remote'])}**{remote_detail}.\n"
        f"- **Parse health**: {graph['stats']['fullyParsedFiles']} fully parsed, {graph['stats']['partialOrUnsupportedFiles']} partial/unsupported, {graph['stats']['missingSources']} missing source.\n"
    )
    if isinstance(tovek_meta, dict) and tovek_meta.get("uniqueBytecodes", 0) > 0:
        t_rec = (
            tovek_meta.get("recoveredStrict", 0)
            + tovek_meta.get("recoveredDispatcher", 0)
            + tovek_meta.get("recoveredFallback", 0)
            + tovek_meta.get("recoveredDisasm", 0)
        )
        t_dis = tovek_meta.get("recoveredDisasm", 0)
        t_unp = tovek_meta.get("unpackedContainers", 0)
        extra_t = []
        if t_dis:
            extra_t.append(f"{t_dis} disasm")
        if t_unp:
            extra_t.append(f"{t_unp} unpacked")
        extra_t_s = (", " + ", ".join(extra_t)) if extra_t else ""
        brain += (
            f"- **Offline decompiler**: {md(str(tovek_meta.get('toolVersion') or tovek_meta.get('mode') or 'Tovek'))} "
            f"recovered {t_rec}/{tovek_meta.get('uniqueBytecodes', 0)} unique bytecodes (failed {tovek_meta.get('failed', 0)}{extra_t_s}).\n"
        )
    brain += (
        "\n## Start Here (Recommended Agent Reading Order)\n\n"
        "1. [GAME-BRAIN.md](GAME-BRAIN.md) — Core hub modules, subsystem map, top remotes, and data tables (this file).\n"
        "2. [FLOWS.md](FLOWS.md) — End-to-end Input/UI/Loop -> Remote chains, cross-module call graph hotspots, and combat/physics signals.\n"
        "3. [PROTOCOL.md](PROTOCOL.md) — Client/server remote contracts, literal command strings, payload shapes, and handler signatures.\n"
        "4. [MECHANICS.md](MECHANICS.md) — CollectionService tags, runtime attributes, controls/keybinds, RunService loops, and config tables.\n"
        "5. [AGENT-QUICKSTART.md](AGENT-QUICKSTART.md) — Instant CLI `--query` & MCP server (`--mcp`) setup for AI coding agents.\n"
        "6. [REMOTES.md](REMOTES.md) · [INDEX.md](INDEX.md) · [CHANGES.md](CHANGES.md) · [UNRESOLVED.md](UNRESOLVED.md).\n\n"
    )
    brain_lines = []
    # Subsystem Mermaid Flowchart (top 14 deduplicated edges by traffic)
    sub_edges = collections.Counter()
    for e in graph["edges"]:
        if e["source"] in clone_set:
            continue
        src_n = export.nodes.get(e["source"])
        tgt_n = export.nodes.get(e["target"])
        if src_n is None or tgt_n is None:
            continue
        s_sub = _subsystem_name(src_n)
        t_sub = _subsystem_name(tgt_n)
        if s_sub != t_sub:
            sub_edges[(s_sub, t_sub, e["kind"])] += 1
    if sub_edges:
        top_sub = sorted(sub_edges.items(), key=lambda kv: (-kv[1], kv[0]))[:14]
        sub_names = sorted({k[0] for k, _ in top_sub} | {k[1] for k, _ in top_sub})
        sub_ids = {name: f"S{idx}" for idx, name in enumerate(sub_names)}
        brain_lines.append("## Subsystem Dependency Map\n")
        brain_lines.append("```mermaid")
        brain_lines.append("flowchart LR")
        for name, sid in sub_ids.items():
            safe_lbl = _clean_inline(name, 40).replace('"', "'").replace("[", "(").replace("]", ")")
            brain_lines.append(f'    {sid}["{safe_lbl}"]')
        for (s_sub, t_sub, kind), cnt in top_sub:
            arrow = f"-->|{cnt} req|" if kind == "require" else f"-.->|{cnt} rem|"
            brain_lines.append(f"    {sub_ids[s_sub]} {arrow} {sub_ids[t_sub]}")
        brain_lines.append("```\n")
    gameplay_hubs = [h for h in graph["hubs"] if not h.get("isLibrary")]
    library_hubs = [h for h in graph["hubs"] if h.get("isLibrary")]
    if gameplay_hubs or library_hubs:
        brain_lines.append("## Core Hub Modules (Gameplay — Ranked by PageRank & Fan-In)\n")
        shown_hubs = gameplay_hubs[:15] if gameplay_hubs else library_hubs[:15]
        for hub in shown_hubs:
            exps = ", ".join(_clean_inline(fn, 24) for fn in hub["exports"][:5])
            more_e = f" +{hub['exportCount'] - 5}" if hub["exportCount"] > 5 else ""
            exp_txt = f" — exports: `{md(exps)}{more_e}`" if exps else ""
            brain_lines.append(
                f"- [{md(shorten(hub['logicalPath'], 85))}]({quote(hub['readableFile'])}) "
                f"(used by **{hub['requiredByCount']}**, req {hub['requiresCount']}){exp_txt}"
            )
        if gameplay_hubs and library_hubs:
            lib_brief = ", ".join(
                f"`{md(shorten(h['logicalPath'].split('/')[-1], 24))}` ({h['requiredByCount']})"
                for h in sorted(library_hubs, key=lambda x: (-x["requiredByCount"], x["logicalPath"]))[:6]
            )
            brain_lines.append(f"\n> Library/Package hubs separated from gameplay list ({len(library_hubs)}): {lib_brief}")
        brain_lines.append("")
    if graph["protocol"]:
        brain_lines.append("## Top Active Remotes\n")
        for pitem in graph["protocol"][:10]:
            cmd_txt = ""
            if pitem["commands"]:
                cmds = ", ".join(_clean_inline(c, 22) for c in pitem["commands"][:4])
                cmd_txt = f" — cmds: `{md(cmds)}`"
            inf_tag = " [inferred]" if pitem.get("inferred") else ""
            brain_lines.append(
                f"- **{md(shorten(pitem['logicalPath'], 85))}** ({md(pitem['className'])}{inf_tag}, "
                f"{len(pitem['sends'])} send / {len(pitem['listeners'])} listen){cmd_txt}"
            )
        brain_lines.append("")
    gameplay_tables = [t for t in mech["dataTables"] if not t.get("isLibrary")]
    if gameplay_tables:
        brain_lines.append("## Key Data / Config Modules\n")
        for tbl in gameplay_tables[:8]:
            keys_s = ", ".join(_clean_inline(k, 20) for k in tbl["sampleKeys"][:5])
            brain_lines.append(
                f"- [{md(shorten(tbl['logicalPath'], 85))}]({quote(tbl['readableFile'])}) "
                f"({tbl['entries']} entries" + (f": `{md(keys_s)}`" if keys_s else "") + ")"
            )
        brain_lines.append("")
    if live_ctx and isinstance(live_ctx.get("services"), dict):
        svc_lines = []
        for sname in ("ReplicatedStorage", "Workspace", "StarterGui"):
            sinfo = live_ctx["services"].get(sname)
            if isinstance(sinfo, dict) and sinfo.get("childCount", 0) > 0:
                tops = [c.get("name", "") for c in (sinfo.get("topChildren") or [])[:8] if isinstance(c, dict) and c.get("name")]
                svc_lines.append(f"- **{sname}** ({sinfo.get('childCount', 0)} children): `{md(_clean_inline(', '.join(tops), 100))}`")
        if svc_lines:
            brain_lines.append("## Live World & Service Layout\n")
            brain_lines.extend(svc_lines)
            brain_lines.append("")
    write_file(directory, "GAME-BRAIN.md", bounded_preview(brain, brain_lines))

    # --- AI-Agent Suite: FLOWS.md + flows/list*.md ---
    gameplay_call_counts = collections.Counter()
    gameplay_call_callers = collections.defaultdict(set)
    lib_call_counts = collections.Counter()
    lib_call_callers = collections.defaultdict(set)
    for mc in graph["moduleCalls"]:
        if mc["source"] in clone_set:
            continue
        tgt_node = export.nodes[mc["target"]]
        key = (tgt_node.logical, mc["symbol"])
        if _is_library_node(tgt_node):
            lib_call_counts[key] += 1
            lib_call_callers[key].add(mc["source"])
        else:
            gameplay_call_counts[key] += 1
            gameplay_call_callers[key].add(mc["source"])
    top_gameplay_calls = sorted(gameplay_call_counts.items(), key=lambda kv: (-len(gameplay_call_callers[kv[0]]), -kv[1], kv[0]))
    top_lib_calls = sorted(lib_call_counts.items(), key=lambda kv: (-len(lib_call_callers[kv[0]]), -kv[1], kv[0]))

    dedup_signals = {}
    for sig, uses in mech["gameplaySignals"].items():
        filtered = [u for u in uses if u["script"] not in clone_set]
        dedup_signals[sig] = filtered if filtered else uses

    flow_entries = []
    for fl in graph["flows"][:120]:
        clone_badge = f" *(+{fl['runtimeClones']} runtime clone)*" if fl.get("runtimeClones") else ""
        parts = [f"## [{md(fl['logicalPath'])}](../{quote(fl['readableFile'])}){clone_badge}\n"]
        if fl["triggers"]:
            parts.append("- **Triggers**: " + ", ".join(f"`{md(_clean_inline(t, 40))}`" for t in fl["triggers"]))
        if fl["remotesSent"]:
            parts.append("- **Sends Remotes**: " + ", ".join(f"`{md(_clean_inline(r, 60))}`" for r in fl["remotesSent"]))
        if fl["remotesListened"]:
            parts.append("- **Listens Remotes**: " + ", ".join(f"`{md(_clean_inline(r, 60))}`" for r in fl["remotesListened"]))
        if fl["moduleCalls"]:
            parts.append("- **Calls Module Symbols**: " + ", ".join(f"`{md(_clean_inline(c, 45))}`" for c in fl["moduleCalls"]))
        if fl["gameplaySignals"]:
            parts.append("- **Gameplay/Physics Signals**: " + ", ".join(f"`{md(_clean_inline(s, 32))}`" for s in fl["gameplaySignals"]))
        if fl["attributes"]:
            parts.append("- **Attributes Touched**: " + ", ".join(f"`{md(_clean_inline(a, 32))}`" for a in fl["attributes"]))
        flow_entries.append("\n".join(parts))
    if top_gameplay_calls:
        call_block = ["## Cross-Module Function Call Hotspots (Gameplay)\n"]
        for (mod_path, sym), total_c in top_gameplay_calls[:60]:
            call_block.append(f"- `{md(shorten(mod_path, 70))}.{md(_clean_inline(sym, 40))}` — {total_c} call(s) across {len(gameplay_call_callers[(mod_path, sym)])} script(s)")
        flow_entries.append("\n".join(call_block))
    if top_lib_calls:
        lib_block = ["## Library / Package Symbol Calls\n"]
        for (mod_path, sym), total_c in top_lib_calls[:25]:
            lib_block.append(f"- `{md(shorten(mod_path, 70))}.{md(_clean_inline(sym, 40))}` — {total_c} call(s) across {len(lib_call_callers[(mod_path, sym)])} script(s)")
        flow_entries.append("\n".join(lib_block))
    if dedup_signals:
        sig_block = ["## Gameplay, Combat & Physics Signals\n"]
        for sig, uses in sorted(dedup_signals.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            sample = ", ".join(f"{md(shorten(export.nodes[u['script']].logical, 60))}:{u['line']}" for u in uses[:6])
            extra = f" +{len(uses) - 6} more" if len(uses) > 6 else ""
            sig_block.append(f"- `{md(sig)}` ({len(uses)}): {sample}{extra}")
        flow_entries.append("\n".join(sig_block))
    flow_pages = pages(
        directory,
        "flows/list",
        "Execution Flows & Cross-Module Call Graph",
        flow_entries,
        "Static correlation of UI/input/loop triggers, outbound remotes, cross-module function calls, and character/combat signals (runtime GUI/character clones deduplicated).",
    )
    trigger_remote_count = sum(1 for f in graph["flows"] if f["triggers"] and f["remotesSent"])
    total_gameplay_calls = sum(gameplay_call_counts.values())
    clone_flow_note = f" ({len(clone_set)} runtime clones collapsed)" if clone_set else ""
    flows_doc = (
        "# Execution Flows & Cross-Module Call Graph\n\n"
        f"**{len(graph['flows'])}** unique flow scripts{clone_flow_note} (**{trigger_remote_count}** directly link Input/UI/Loop triggers to outbound Remotes); "
        f"**{total_gameplay_calls}** gameplay cross-module calls (**{len(gameplay_call_counts)}** symbols, plus {sum(lib_call_counts.values())} library calls); "
        f"**{len(dedup_signals)}** gameplay/physics signal types.\n\n"
        f"[Full execution flows & call graph]({quote(flow_pages[0])}) ({len(flow_pages)} page(s)) · "
        "[Game Brain](GAME-BRAIN.md) · [Protocol](PROTOCOL.md) · [Mechanics](MECHANICS.md).\n\n"
    )
    flows_preview = []
    if graph["flows"]:
        flows_preview.append("## Top Input / UI / Loop -> Remote Chains\n")
        for fl in graph["flows"][:14]:
            trig_s = ", ".join(_clean_inline(t, 24) for t in fl["triggers"][:3]) or "direct"
            rem_s = ", ".join(_clean_inline(r.split("/")[-1], 24) for r in fl["remotesSent"][:3]) or "none"
            c_tag = f" (+{fl['runtimeClones']}c)" if fl.get("runtimeClones") else ""
            flows_preview.append(
                f"- [{md(shorten(fl['logicalPath'], 64))}]({quote(fl['readableFile'])}){c_tag} — "
                f"`{md(trig_s)}` -> `{md(rem_s)}`"
            )
        flows_preview.append("")
    if top_gameplay_calls or top_lib_calls:
        flows_preview.append("## Most-Called Cross-Module Symbols (Gameplay)\n")
        shown_calls = top_gameplay_calls[:14] if top_gameplay_calls else top_lib_calls[:14]
        shown_callers = gameplay_call_callers if top_gameplay_calls else lib_call_callers
        for (mod_path, sym), total_c in shown_calls:
            flows_preview.append(
                f"- `{md(shorten(mod_path.split('/')[-1], 32))}.{md(_clean_inline(sym, 32))}` "
                f"— **{total_c}** call(s) from {len(shown_callers[(mod_path, sym)])} script(s)"
            )
        if top_gameplay_calls and top_lib_calls:
            lib_s = ", ".join(
                f"`{md(shorten(mp.split('/')[-1], 20))}.{md(_clean_inline(s, 20))}` ({c})"
                for (mp, s), c in top_lib_calls[:5]
            )
            flows_preview.append(f"\n> Library/Package symbols separated ({len(top_lib_calls)}): {lib_s}")
        flows_preview.append("")
    if dedup_signals:
        flows_preview.append("## Gameplay / Combat / Physics Signals\n")
        for sig, uses in sorted(dedup_signals.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:10]:
            flows_preview.append(f"- `{md(sig)}` — {len(uses)} reference(s)")
    write_file(directory, "FLOWS.md", bounded_preview(flows_doc, flows_preview))

    # --- AI-Agent Suite: AGENT-QUICKSTART.md ---
    quickstart = (
        "# AI Agent Quickstart (MCP & CLI Query)\n\n"
        "This workspace includes an indexed static knowledge graph (`graph.json`) and line-mapped readable scripts (`readable/`).\n\n"
        "## 1. Fast Reading Order (Zero Tooling Needed)\n\n"
        "- [GAME-BRAIN.md](GAME-BRAIN.md) — Architecture map, PageRank core hub modules, top remotes, data tables.\n"
        "- [FLOWS.md](FLOWS.md) — Input/UI/Loop -> Remote chains and cross-module call graph hotspots.\n"
        "- [PROTOCOL.md](PROTOCOL.md) — Remote payload shapes, literal command strings, and handler parameter names.\n"
        "- [MECHANICS.md](MECHANICS.md) — CollectionService tags, attributes, keybinds, RunService loops, services.\n\n"
        "## 2. Native MCP Server (Claude Code / Cursor / Antigravity / Windsurf)\n\n"
        "Add a stdio MCP server pointing `potassium-rojo-tui.exe` at this converted workspace folder:\n\n"
        "```json\n"
        "{\n"
        "  \"mcpServers\": {\n"
        "    \"roblox-game-ref\": {\n"
        "      \"command\": \"potassium-rojo-tui.exe\",\n"
        "      \"args\": [\"--mcp\", \"<path-to-this-converted-workspace>\"]\n"
        "    }\n"
        "  }\n"
        "}\n"
        "```\n\n"
        "Exposed MCP tools: `get_game_brain`, `get_remote_protocol`, `trace_dependencies`, `get_mechanics`, "
        "`get_execution_flows`, `find_symbol`, `search_scripts`, `read_script_lines`.\n\n"
        "## 3. Instant CLI Queries (Sub-Second, No Full-Repo Grep)\n\n"
        "```powershell\n"
        "potassium-rojo-tui.exe --query <workspace> overview\n"
        "potassium-rojo-tui.exe --query <workspace> remote <name-substring>\n"
        "potassium-rojo-tui.exe --query <workspace> trace <script-substring> 2\n"
        "potassium-rojo-tui.exe --query <workspace> symbol <ExportedFunction>\n"
        "potassium-rojo-tui.exe --query <workspace> flows <filter>\n"
        "potassium-rojo-tui.exe --query <workspace> mechanic attributes <filter>\n"
        "potassium-rojo-tui.exe --query <workspace> search \"FireServer\\(\"\n"
        "potassium-rojo-tui.exe --query <workspace> slice <script-substring> 1 80\n"
        "```\n\n"
        "## 4. Correlating Runtime Remote Spy Logs\n\n"
        "Run `potassium_ref.py <workspace> --spy-log <remote_spy_log.jsonl>` to attach `[observed-runtime]` payloads "
        "from Potassium Remote Spy / SimpleSpy / Cobalt onto matched remotes in `PROTOCOL.md`.\n"
    )
    write_file(directory, "AGENT-QUICKSTART.md", quickstart)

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
    for name in ("INDEX.md", "REMOTES.md", "CHANGES.md", "GAME-BRAIN.md", "PROTOCOL.md", "MECHANICS.md", "FLOWS.md", "AGENT-QUICKSTART.md"):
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


def run(directory, previous=None, watch=None, progress=None, spy_log=None):
    progress = progress or (lambda text: None)
    start = time.perf_counter()
    progress("Kiểm tra export và source...")
    export = Export(directory)
    watch_path = Path(os.path.abspath(watch)) if watch is not None else None
    if watch_path is not None and watch_path.is_relative_to(export.ref):
        raise RefError("Keep the editable watchlist outside _ref; --watch is read-only")
    watchlist = load_watch(watch_path)
    spy_path = Path(os.path.abspath(spy_log)) if spy_log is not None else None
    if spy_path is not None and spy_path.is_relative_to(export.ref):
        raise RefError("Keep the remote spy log outside _ref; --spy-log is read-only")
    spy_events = load_spy_log(spy_path)
    # A same-folder --previous must see the last complete generation after a crash.
    if export.ref.exists() and any((export.ref / name).exists() for name in (".journal.json", ".journal.json.tmp")):
        with reference_lock(export.ref):
            recover(export.ref)
    # Load comparison before any generated files can be replaced, including same-folder baselines.
    previous_hashes = load_previous(previous)
    progress(f"Phân tích {len(export.scripts)} file; không thực thi Luau...")
    graph, hashes = build_graph(export, watchlist, previous_hashes, spy_events=spy_events)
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
    parser.add_argument("--spy-log", type=Path, help="Optional JSON/JSONL Remote Spy capture log to correlate [observed-runtime] payloads")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        report = run(args.export, args.previous, args.watch, lambda text: print(text, flush=True), spy_log=args.spy_log)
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
