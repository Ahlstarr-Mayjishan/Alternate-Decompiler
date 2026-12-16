"""Carry chosen names into a newer decompile of the same game.

After a game update every script is decompiled again and names you (or the
renamer, or an agent) chose come back as ``v1``/``u1``/``p1``. This tool copies
them over where the code did not change:

* the two files are lined up token by token, ignoring local names, and each
  unchanged stretch gives its names back; a function that only moved lines up
  on its own;
* a generated variable (a name in one function scope) gets an old name only
  when every use of it lines up with the same old variable, and no other new
  variable lines up with that old one;
* a carried name may sit next to another variable of the same name only when
  the old file had that very pair of variables too.

Field names (``.Health``, ``:Connect``), strings, numbers, keywords and globals
must match exactly. Only generated names in the new file are replaced
(``--generated`` sets the pattern). Anything unsure keeps its generated name.

Files are paired by relative path (as in a Rojo project). Inputs are never
changed; the result goes to OUT_DIR. stdout prints counts only.

Usage:
    python -I dev/scripts/luau_names.py carry OLD_DIR NEW_DIR OUT_DIR [--report names.json]
        [--generated REGEX]
"""

from __future__ import annotations

import argparse
import difflib
import importlib.util
import json
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "luau_names_lexer", Path(__file__).resolve().parent / "potassium_ref_pkg" / "luau_parser.py"
)
_lexer = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lexer
_spec.loader.exec_module(_lexer)  # only the lexer; the package __init__ pulls in the analyzer
lex, SyntaxIssue = _lexer.lex, _lexer.SyntaxIssue

GENERATED = r"^(?:[vupal]|var|arg|upv|upval|param|local)_?\d+$"
SUFFIXES = (".luau", ".lua")
KEYWORDS = {
    "and", "break", "continue", "do", "else", "elseif", "end", "false", "for", "function", "if", "in",
    "local", "nil", "not", "or", "repeat", "return", "then", "true", "until", "while", "self",
}  # fmt: skip
# After these tokens an "if" starts an if-expression, which has no matching "end".
# (After then/else it is taken as a statement; a nested if-expression there is rare.)
EXPR_BEFORE = {
    "=", "(", ",", "return", "{", "[", "and", "or", "not", "..", "+", "-", "*", "/", "//", "%", "^",
    "==", "~=", "<", ">", "<=", ">=", "+=", "-=", "*=", "/=", "//=", "%=", "^=", "..=", "#", "in",
}  # fmt: skip


@dataclass
class Unit:
    """A token span (whole file or one function) with its name-free fingerprint."""

    start: int  # token index, inclusive
    end: int  # token index, exclusive
    key: tuple = ()
    names: list[str] = field(default_factory=list)  # local-name tokens in order of first use


def _is_name(tokens, i: int) -> bool:
    """A variable reference: a name token that is not a keyword or a field name."""
    t = tokens[i]
    if t.kind != "name" or t.value in KEYWORDS:
        return False
    if i > 0 and tokens[i - 1].kind == "symbol" and tokens[i - 1].value in (".", ":", "::"):
        return False
    return True


def _declared(tokens) -> set[int]:
    """Token indices where a local name is introduced (local, params, for variables)."""
    out: set[int] = set()
    n = len(tokens)
    i = 0
    while i < n:
        t = tokens[i]
        if t.kind == "name" and t.value == "local":
            j = i + 1
            if j < n and tokens[j].value == "function":
                if j + 1 < n and _is_name(tokens, j + 1):
                    out.add(j + 1)
            else:
                while j < n and _is_name(tokens, j):
                    out.add(j)
                    j += 1
                    while j < n and tokens[j].value in (":", "<"):  # skip type annotation or attribute
                        depth = 0
                        j += 1
                        while j < n and (depth or tokens[j].value not in (",", "=")) and tokens[j].kind != "eof":
                            if tokens[j].value in ("(", "{", "<"):
                                depth += 1
                            elif tokens[j].value in (")", "}", ">"):
                                depth = max(0, depth - 1)
                            if not depth and tokens[j].kind == "name" and tokens[j].value in KEYWORDS - {"nil", "true", "false"}:
                                break
                            j += 1
                    if j < n and tokens[j].value == ",":
                        j += 1
                    else:
                        break
        elif t.kind == "name" and t.value == "function":
            j = i + 1
            while j < n and tokens[j].value != "(":
                j += 1
            depth = 0
            j += 1
            while j < n and tokens[j].kind != "eof":
                v = tokens[j].value
                if v == ")" and depth == 0:
                    break
                if v in ("(", "{"):
                    depth += 1
                elif v in (")", "}"):
                    depth -= 1
                elif depth == 0 and _is_name(tokens, j) and tokens[j - 1].value in ("(", ","):
                    out.add(j)
                j += 1
        elif t.kind == "name" and t.value == "for":
            j = i + 1
            while j < n and tokens[j].value not in ("=", "in", "do"):
                if _is_name(tokens, j) and tokens[j - 1].value in ("for", ","):
                    out.add(j)
                j += 1
        i += 1
    return out


def _functions(tokens) -> list[tuple[int, int]]:
    """Spans of every ``function ... end``, found by keyword nesting."""
    spans = []
    stack: list[tuple[str, int]] = []
    for i, t in enumerate(tokens):
        if t.kind != "name":
            continue
        v = t.value
        prev = tokens[i - 1].value if i else ""
        if v == "function":
            stack.append(("function", i))
        elif v in ("do", "repeat") or (v == "if" and prev not in EXPR_BEFORE):
            stack.append((v, i))
        elif v in ("end", "until") and stack:
            kind, start = stack.pop()
            if kind == "function":
                spans.append((start, i + 1))
    return spans


def _unit(tokens, start: int, end: int) -> Unit:
    numbering: dict[str, int] = {}
    key = []
    names = []
    for i in range(start, end):
        t = tokens[i]
        if t.kind == "eof":
            continue
        if _is_name(tokens, i):
            if t.value not in numbering:
                numbering[t.value] = len(numbering)
                names.append(t.value)
            key.append(("n", numbering[t.value]))
        else:
            key.append((t.kind, t.value))
    return Unit(start, end, tuple(key), names)


Scope = tuple  # (start, end) token span of the declaring function, or () for file level


@dataclass
class Source:
    text: str
    tokens: list
    whole: Unit
    functions: list[Unit]
    scopes: dict[int, Scope]  # name token index -> scope of the variable it refers to

    @classmethod
    def parse(cls, text: str) -> Source:
        tokens = lex(text)
        spans = _functions(tokens)
        return cls(
            text,
            tokens,
            _unit(tokens, 0, len(tokens)),
            [_unit(tokens, s, e) for s, e in spans],
            _scopes(tokens, spans, _declared(tokens)),
        )

    def var(self, i: int) -> tuple[str, Scope]:
        return self.tokens[i].value, self.scopes[i]


def _scopes(tokens, spans: list[tuple[int, int]], declared: set[int]) -> dict[int, Scope]:
    """Bind each name to the innermost enclosing function that declares it.

    Decompilers reuse names such as ``p1`` in every function, so a name alone is
    not a variable. Order inside a function is ignored: a name declared anywhere
    in it belongs to it.
    """
    decl_in: dict[tuple[int, int], set[str]] = {sp: set() for sp in spans}
    starts: dict[int, list[tuple[int, int]]] = {}
    for sp in spans:
        starts.setdefault(sp[0], []).append(sp)
    stack: list[tuple[int, int]] = []
    for i in range(len(tokens)):  # first pass: declarations per innermost function
        while stack and stack[-1][1] <= i:
            stack.pop()
        for sp in sorted(starts.get(i, ()), key=lambda sp: -sp[1]):
            stack.append(sp)
        if i in declared:
            owner = _owner(stack, i)
            if owner:
                decl_in[owner].add(tokens[i].value)
    out: dict[int, Scope] = {}
    stack = []
    for i in range(len(tokens)):
        while stack and stack[-1][1] <= i:
            stack.pop()
        for sp in sorted(starts.get(i, ()), key=lambda sp: -sp[1]):
            stack.append(sp)
        if _is_name(tokens, i):
            name = tokens[i].value
            inner = stack if not (stack and stack[-1][0] == i - 1) else stack[:-1]
            out[i] = next((sp for sp in reversed(inner) if name in decl_in[sp]), ())
    return out


def _owner(stack: list[tuple[int, int]], i: int) -> Scope:
    """The function a declaration at token ``i`` belongs to. The name right after
    ``function`` (``local function f``) belongs to the enclosing scope."""
    inner = stack[:-1] if stack and stack[-1][0] == i - 1 else stack
    return inner[-1] if inner else ()


def _overlap(a: Scope, b: Scope) -> bool:
    if not a or not b:
        return True
    return a[0] < b[1] and b[0] < a[1]


def _align(old: Source, new: Source, pairs: list[tuple[int, int]]) -> None:
    """Token index pairs (old, new) of names inside code that matches token for token."""
    def shape(src: Source) -> list:
        return [("n",) if _is_name(src.tokens, i) else (t.kind, t.value) for i, t in enumerate(src.tokens)]

    sm = difflib.SequenceMatcher(None, shape(old), shape(new), autojunk=False)
    for a, b, size in sm.get_matching_blocks():
        pairs.extend((a + k, b + k) for k in range(size) if _is_name(new.tokens, b + k))


def carry_file(old_text: str, new_text: str, generated: re.Pattern) -> tuple[str, Counter]:
    """Return the new text with names carried over, and counts of what happened."""
    stats: Counter = Counter()
    try:
        old, new = Source.parse(old_text), Source.parse(new_text)
    except SyntaxIssue:
        stats["unparsed"] += 1
        return new_text, stats
    stats["filesUnchanged" if old.whole.key == new.whole.key else "filesChanged"] += 1

    # Every use of a generated variable must line up with one and the same old name.
    pairs: list[tuple[int, int]] = []
    _align(old, new, pairs)
    by_key = {}
    for u in old.functions:
        by_key.setdefault(u.key, []).append(u)
    for u in new.functions:  # unchanged functions that moved still line up
        matches = by_key.get(u.key, [])
        if len(matches) == 1:
            m = matches[0]
            pairs.extend((m.start + k, u.start + k) for k in range(u.end - u.start) if _is_name(new.tokens, u.start + k))
    old_of: dict[tuple[str, Scope], set[tuple[str, Scope]]] = {}
    aligned: dict[tuple[str, Scope], set[int]] = {}
    for oi, ni in pairs:
        var = new.var(ni)
        old_of.setdefault(var, set()).add(old.var(oi))
        aligned.setdefault(var, set()).add(ni)
    uses: Counter = Counter(new.var(i) for i in new.scopes)
    claims: Counter = Counter(next(iter(o)) for o in old_of.values() if len(o) == 1)
    plan: dict[tuple[str, Scope], str] = {}
    for var, olds in old_of.items():
        gen = var[0]
        if not generated.match(gen):
            continue
        if len(olds) != 1 or len(aligned[var]) != uses[var] or claims[next(iter(olds))] != 1:
            stats["skippedChanged"] += 1
            continue
        chosen = next(iter(olds))[0]
        if chosen != gen and not generated.match(chosen):
            plan[var] = chosen

    # A carried name may share a scope with another variable of that name only
    # when the old file had the very same pair of distinct variables.
    final: dict[tuple[str, Scope], str] = {}
    for var, chosen in plan.items():
        mine = next(iter(old_of[var]))
        clash = chosen in KEYWORDS
        for other in uses:
            if clash:
                break
            if other == var or plan.get(other, other[0]) != chosen or not _overlap(other[1], var[1]):
                continue
            theirs = old_of.get(other, set())
            clash = len(theirs) != 1 or next(iter(theirs)) == mine or next(iter(theirs))[0] != chosen
        if clash:
            stats["skippedConflict"] += 1
            continue
        final[var] = chosen
    stats["namesCarried"] += len(final)
    if not final:
        return new_text, stats
    parts = []
    pos = 0
    for i in sorted(new.scopes):
        chosen = final.get(new.var(i))
        if chosen:
            t = new.tokens[i]
            parts.append(new_text[pos : t.start])
            parts.append(chosen)
            pos = t.end
    parts.append(new_text[pos:])
    return "".join(parts), stats


def carry(old_dir: Path, new_dir: Path, out_dir: Path, generated: re.Pattern) -> dict:
    if out_dir.exists() and any(out_dir.iterdir()):
        raise SystemExit(f"{out_dir} is not empty")
    totals: Counter = Counter()
    files = []
    for src in sorted(new_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(new_dir)
        dst = out_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        old = old_dir / rel
        if src.suffix.lower() not in SUFFIXES or not old.is_file():
            shutil.copy2(src, dst)
            totals["filesWithoutOldCopy" if src.suffix.lower() in SUFFIXES else "otherFiles"] += 1
            continue
        new_text = src.read_text("utf-8", errors="surrogateescape")
        text, stats = carry_file(old.read_text("utf-8", errors="surrogateescape"), new_text, generated)
        totals.update(stats)
        totals["filesPaired"] += 1
        if text != new_text:
            totals["filesRenamed"] += 1
            dst.write_bytes(text.encode("utf-8", errors="surrogateescape"))
            shutil.copystat(src, dst)
        else:
            shutil.copy2(src, dst)
        files.append({"file": rel.as_posix(), **dict(stats)})
    return {"schema": "luau-names/1", "totals": dict(sorted(totals.items())), "files": files}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("carry", help="copy chosen names from OLD_DIR into NEW_DIR, writing OUT_DIR")
    c.add_argument("old", type=Path)
    c.add_argument("new", type=Path)
    c.add_argument("out", type=Path)
    c.add_argument("--report", type=Path)
    c.add_argument("--generated", default=GENERATED, help=f"regex for generated names (default {GENERATED})")
    args = ap.parse_args(argv)
    for folder in (args.old, args.new):
        if not folder.is_dir():
            print(f"not a folder: {folder}", file=sys.stderr)
            return 2
    if args.out.resolve() in (args.old.resolve(), args.new.resolve()):
        print("OUT_DIR must be a new folder", file=sys.stderr)
        return 2
    report = carry(args.old, args.new, args.out, re.compile(args.generated))
    for key, value in report["totals"].items():
        print(f"{key}: {value}")
    if args.report:
        args.report.write_text(json.dumps(report, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
