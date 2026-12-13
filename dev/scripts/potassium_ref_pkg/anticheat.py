"""Client-side integrity / anti-tamper map (`_ref/ANTI-CHEAT-MAP.md`).

Every finding is a literal line match with `script:line` evidence, so nothing is inferred beyond what the
source shows. Client-side checks are advisory only: a hostile client can remove them, so the map also
lists which server scripts re-validate (rate limits / nonces).
"""

from __future__ import annotations

import re

from .model import PAGE_BYTES, _site_rank, digest, is_roblox_core_segments, md, normalize_logical_path

MAX_PER_SCRIPT_CATEGORY = 6
MAX_LINE_CHARS = 20_000

_RULES = (
    ("kick", re.compile(r":Kick\s*\(")),
    ("property-watch", re.compile(r"GetPropertyChangedSignal\s*\(\s*[\"'](WalkSpeed|JumpPower|JumpHeight|Health|MaxHealth|CFrame|Position|Anchored|HipHeight|Gravity)[\"']")),
    ("property-compare", re.compile(r"\.(WalkSpeed|JumpPower|JumpHeight|MaxHealth)\s*(?:>|>=|~=|==)\s*[\w.]+")),
    ("movement-delta", re.compile(r"\.Magnitude\s*(?:>|>=)\s*[\w.*/ +-]+")),
    ("heartbeat-watchdog", re.compile(r"(?:Heartbeat|Stepped|RenderStepped)\s*:\s*Connect\s*\(")),
    ("time-delta", re.compile(r"(?:os\.clock|tick|os\.time)\s*\(\s*\)\s*-\s*\w+")),
    ("hook-trap", re.compile(r"\b(?:debug\.info|debug\.traceback|debug\.getinfo|getfenv|setfenv|checkcaller|islclosure|iscclosure|hookfunction|hookmetamethod|getrawmetatable|newcclosure|identifyexecutor|getgc|getconnections)\b")),
    ("log-watch", re.compile(r"(?:ScriptContext\.Error|LogService\.MessageOut|MessageOut\s*:\s*Connect)")),
    ("instance-watch", re.compile(r"(?:CoreGui|PlayerGui|game)\s*(?:\.|:)\s*(?:DescendantAdded|ChildAdded)\b")),
    ("rate-limit", re.compile(r"\b(?:cooldown|Cooldown|lastFire|lastCall|lastUsed|rateLimit|RateLimit|nonce|Nonce|sequence)\b")),
)

_CATEGORY_LABELS = {
    "kick": "Kick calls",
    "property-watch": "Property change watchers (WalkSpeed/CFrame/Health...)",
    "property-compare": "Speed/jump/health comparisons",
    "movement-delta": "Movement delta (.Magnitude) checks",
    "heartbeat-watchdog": "Heartbeat/Stepped loops",
    "time-delta": "Time-delta checks (os.clock/tick)",
    "hook-trap": "Hook/introspection traps (debug.info, getfenv, checkcaller...)",
    "log-watch": "Error/log tamper watchers",
    "instance-watch": "Instance tamper watchers (DescendantAdded)",
    "rate-limit": "Cooldowns, nonces, rate limits",
}


def _side(node) -> str:
    from .packets import script_side
    return script_side(node)


_CORE_SEGMENTS = {"corepackages", "coregui", "robloxgui", "robloxreplicatedstorage"}
_SCREEN_SPACE = re.compile(r"Vector2|MoveDirection|AbsolutePosition|AbsoluteSize|ViewportSize|GetMouseLocation|TouchPosition|input\.Position|\.Delta\b")
_TRAP_TOKEN = re.compile(r"\b(?:debug\.info|debug\.traceback|debug\.getinfo|getfenv|setfenv|checkcaller|islclosure|iscclosure|hookfunction|hookmetamethod|getrawmetatable|newcclosure|identifyexecutor|getgc|getconnections)\b")

# Reason -> what was left out. Excluded findings are counted per reason, never dropped silently.
EXCLUDE_REASONS = {
    "roblox-core-script": "Roblox-provided CoreScripts (PlayerModule and children, RbxCharacterSounds, camera/chat defaults)",
    "screen-space-magnitude": "`.Magnitude` comparisons on Vector2, MoveDirection, AbsolutePosition and other screen/input values",
    "traceback-only-hook": "hook-trap lines that only call `debug.traceback`",
    "generic-loop-timer": "generic Heartbeat/Stepped loops, os.clock/tick deltas and client-side cooldown variables",
}
_SIDE_NOTE = ("Columns: **Client** = LocalScripts and client-root scripts; **Server** = Scripts under server roots; "
              "**Shared** = ModuleScripts with no fixed side.")


def _is_roblox_core(node) -> bool:
    segments = tuple(getattr(node, "segments", ()) or ())
    return is_roblox_core_segments(segments) or any(str(seg).lower() in _CORE_SEGMENTS for seg in segments)


def _exclusion(category: str, line: str, context: str, side: str) -> str | None:
    if category == "movement-delta" and _SCREEN_SPACE.search(context):
        return "screen-space-magnitude"
    if category == "hook-trap":
        tokens = {m.group(0) for m in _TRAP_TOKEN.finditer(line)}
        if tokens == {"debug.traceback"}:
            return "traceback-only-hook"
    if category in {"heartbeat-watchdog", "time-delta"} or (category == "rate-limit" and side != "server"):
        return "generic-loop-timer"
    return None


def build_anti_cheat_map(export) -> dict:
    raw: list[tuple[str, str, dict]] = []
    for node in sorted(export.scripts, key=lambda n: (n.segments, n.id)):
        if node.missing or not node.text:
            continue
        text = node.text
        if "Roblox" not in text and len(text) < 40:
            continue
        side = _side(node)
        core = _is_roblox_core(node)
        src_key = digest(text.encode("utf-8", "surrogatepass"))
        per_cat: dict[tuple, int] = {}
        lines = text.split("\n")
        for lineno, line in enumerate(lines, 1):
            if len(line) > MAX_LINE_CHARS or not line.strip() or line.lstrip().startswith("--"):
                continue
            for category, rule in _RULES:
                if not rule.search(line):
                    continue
                context = "\n".join(lines[max(0, lineno - 3):lineno])
                reason = "roblox-core-script" if core else _exclusion(category, line, context, side)
                cap_key = (category, reason)
                if per_cat.get(cap_key, 0) >= MAX_PER_SCRIPT_CATEGORY:
                    continue
                per_cat[cap_key] = per_cat.get(cap_key, 0) + 1
                raw.append((node.logical, src_key, {
                    "category": category, "script": node.id, "line": lineno, "side": side,
                    "evidence": re.sub(r"\s+", " ", line.strip())[:100], "_reason": reason,
                }))
    # Collapse cloned scripts (identical siblings, Players/<Account>/... runtime clones) per (site, line, category).
    chosen: dict[tuple, tuple] = {}
    order: list[tuple] = []
    for logical, src_key, f in raw:
        key = (src_key, f["line"], f["category"])
        if key not in chosen:
            order.append(key)
            chosen[key] = (logical, f)
        elif _site_rank(logical) < _site_rank(chosen[key][0]):
            chosen[key] = (logical, f)
    findings: list[dict] = []
    excluded: dict[str, int] = {}
    for k in order:
        f = dict(chosen[k][1])
        reason = f.pop("_reason")
        if reason:
            excluded[reason] = excluded.get(reason, 0) + 1
        else:
            findings.append(f)
    summary: dict[str, dict] = {}
    for f in findings:
        s = summary.setdefault(f["category"], {"count": 0, "client": 0, "server": 0, "shared": 0})
        s["count"] += 1
        s[f["side"]] += 1
    # Scripts that re-validate = authoritative defence; clients alone are bypassable. Server = Script class / server
    # roots; ModuleScripts of unknown side are listed separately because they may run on either side.
    validating = {"rate-limit", "kick", "movement-delta", "property-compare"}
    server_validators = sorted({f["script"] for f in findings if f["side"] == "server" and f["category"] in validating})
    shared_validators = sorted({f["script"] for f in findings if f["side"] == "shared" and f["category"] in validating})
    return {"findings": findings, "summary": dict(sorted(summary.items())), "serverValidators": server_validators,
            "sharedValidators": shared_validators, "excluded": dict(sorted(excluded.items())), "excludedTotal": sum(excluded.values())}


def render_anti_cheat_markdown(table: dict, name_for_script, max_bytes: int = PAGE_BYTES - 300) -> str:
    findings = table.get("findings") or []
    excluded = table.get("excluded") or {}
    head = (
        "# Anti-Cheat / Integrity Map\n\n"
        "[Game Brain](GAME-BRAIN.md) · [Protocol](PROTOCOL.md) · [Interaction Surface](INTERACTION-SURFACE.md).\n\n"
        "Literal source matches only (`script:line`). Client-side checks are advisory: a hostile client can delete them; "
        "authority comes from server-side validation.\n\n"
    )
    tail = ""
    if excluded:
        tail = "\n## Excluded as noise (counts only)\n\n" + "".join(
            f"- `{reason}`: {count} — {md(EXCLUDE_REASONS.get(reason, reason))}\n" for reason, count in sorted(excluded.items()))
    if not findings:
        return head + "No client or server integrity checks found in available source.\n" + tail
    servers = len(table.get("serverValidators") or [])
    shared = len(table.get("sharedValidators") or [])
    head += (f"{len(findings)} finding(s) kept"
             + (f", {sum(excluded.values())} excluded as noise" if excluded else "")
             + f". Server validation signals: {servers} server script(s) (Script class under server roots) and "
             f"{shared} shared ModuleScript(s).\n\n{_SIDE_NOTE}\n\n")
    head += "| Category | Total | Client | Server | Shared |\n|---|---|---|---|---|\n"
    for cat, s in (table.get("summary") or {}).items():
        head += f"| {md(_CATEGORY_LABELS.get(cat, cat))} | {s['count']} | {s['client']} | {s['server']} | {s['shared']} |\n"
    head += "\n## Findings (client-side first)\n\n"
    out = head
    order = {"client": 0, "shared": 1, "server": 2}
    shown = 0
    reserve = len(tail.encode("utf-8")) + 120
    for f in sorted(findings, key=lambda f: (order[f["side"]], f["category"] in {"rate-limit", "heartbeat-watchdog", "time-delta"}, f["category"], f["script"], f["line"])):
        row = f"- `{f['category']}` ({f['side']}) {md(normalize_logical_path(name_for_script(f['script'])))}:{f['line']} — `{md(f['evidence'])}`\n"
        if len((out + row).encode("utf-8")) > max_bytes - reserve:
            out += f"\n... {len(findings) - shown} more finding(s) in graph.json `antiCheat`.\n"
            break
        out += row
        shown += 1
    return out + tail
