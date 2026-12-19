"""Animation event hooks table (`_ref/ANIMATION-HOOKS.md`): every `GetMarkerReachedSignal("<name>")` and `KeyframeReached` hook.

One regex pass per script that mentions either name (O(N) in source; newline offsets are built once and only for
scripts with a hit). The animation is resolved from the same script only (`track = animator:LoadAnimation(anim)`,
`anim.AnimationId = "rbxassetid://..."`); anything else stays `?`. Handler hint = first remote fired, else first call.
"""

from __future__ import annotations

import bisect
import re

from .model import PAGE_BYTES, canonical_site_key, md

_NAME = r"[A-Za-z_][\w.]*"
_HOOK = re.compile(
    rf"(?:({_NAME})|LoadAnimation\s*\(\s*([^()\n]{{1,80}}?)\s*\))\s*:\s*GetMarkerReachedSignal\s*\(\s*([\"'])(.{{1,80}}?)\3\s*\)"
    rf"|({_NAME})\s*\.\s*KeyframeReached\b")
_LOAD = re.compile(rf"({_NAME})\s*=\s*{_NAME}\s*:\s*LoadAnimation\s*\(\s*([^()\n]{{1,80}}?)\s*\)")
_ID = re.compile(rf"({_NAME})\s*\.\s*AnimationId\s*=\s*([\"'])(.{{1,120}}?)\2")
_CONNECT = re.compile(r"\s*[:.]\s*(?:Connect|Once|Wait)\s*\(\s*")
_REMOTE = re.compile(rf"({_NAME})\s*:\s*(FireServer|InvokeServer|FireAllClients|FireClient|Fire|Invoke)\s*\(")
_CALL = re.compile(rf"({_NAME}(?::{_NAME})?)\s*\(")
_NOT_CALLS = frozenset({"function", "if", "elseif", "while", "return", "and", "or", "not", "until", "for"})
_WINDOW = 500


def _handler_hint(text: str, start: int, stop: int) -> str:
    m = _CONNECT.match(text, start)
    if not m:
        return ""
    body = text[m.end():min(stop, m.end() + _WINDOW)]
    if not body.startswith("function"):
        name = re.match(_NAME, body)
        return name.group(0) if name else ""
    end = body.find("end)")
    if end >= 0:
        body = body[:end]
    remote = _REMOTE.search(body)
    if remote:
        return f"{remote.group(1)}:{remote.group(2)}"
    body = body[body.find(")") + 1:]
    for call in _CALL.finditer(body):
        if call.group(1) not in _NOT_CALLS:
            return call.group(1)
    return ""


def build_animation_hooks(export) -> list[dict]:
    rows: dict[tuple, dict] = {}
    for node in export.scripts:
        text = node.text
        if node.missing or not text or ("GetMarkerReachedSignal" not in text and "KeyframeReached" not in text):
            continue
        loads = {}
        for m in _LOAD.finditer(text):
            loads.setdefault(m.group(1), m.group(2))
        ids = {}
        for m in _ID.finditer(text):
            ids.setdefault(m.group(1), m.group(3))
        newlines = [i for i, ch in enumerate(text) if ch == "\n"]
        hits = list(_HOOK.finditer(text))
        path = canonical_site_key(node.logical)
        for i, m in enumerate(hits):
            line_start = text.rfind("\n", 0, m.start()) + 1
            if text.startswith("--", line_start) or text[line_start:m.start()].lstrip().startswith("--"):
                continue
            recv = m.group(1) or m.group(5)
            arg = m.group(2) or loads.get(recv or "")
            anim = ids.get(arg or "") or ids.get(recv or "") or arg or "?"
            marker = m.group(4) if m.group(4) is not None else "KeyframeReached"
            row = {"script": node.id, "path": path, "line": bisect.bisect_left(newlines, m.start()) + 1,
                   "marker": marker, "animation": anim[:80],
                   "calls": _handler_hint(text, m.end(), hits[i + 1].start() if i + 1 < len(hits) else len(text))}
            rows.setdefault((path, row["line"], marker, row["animation"], row["calls"]), row)
    return [rows[k] for k in sorted(rows)]


def render_animation_hooks_markdown(hooks: list[dict]) -> str:
    head = ("# Animation Event Hooks\n\n"
            "[Game Brain](GAME-BRAIN.md) · [Interaction Surface](INTERACTION-SURFACE.md).\n\n"
            "Literal `GetMarkerReachedSignal(\"name\")` and `KeyframeReached` matches. Animation = AnimationId or "
            "`LoadAnimation` argument when visible in the same script, else `?`. Calls = first remote fired (or first "
            "function called) in the handler.\n\n")
    if not hooks:
        return head + "No animation event hooks found in available source.\n"
    head += f"{len(hooks)} hook(s).\n\n| Script | Line | Marker | Animation | Calls |\n|---|---|---|---|---|\n"
    entries = [f"| {md(h['path'])} | {h['line']} | {md(h['marker'])} | {md(h['animation'])} | {md(h['calls'])} |" for h in hooks]
    out = head
    shown = 0
    for entry in entries:
        if len((out + entry + "\n").encode("utf-8")) > PAGE_BYTES - 200:
            break
        out += entry + "\n"
        shown += 1
    if shown < len(entries):
        out += f"\n... {len(entries) - shown} more hook(s) in graph.json `animationHooks`.\n"
    return out
