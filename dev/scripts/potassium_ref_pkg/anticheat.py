"""Client-side integrity / anti-tamper map (`_ref/ANTI-CHEAT-MAP.md`).

Every finding is a literal line match with `script:line` evidence, so nothing is inferred beyond what the
source shows. Client-side checks are advisory only: a hostile client can remove them, so the map also
lists which server scripts re-validate (rate limits / nonces).
"""

from __future__ import annotations

import re

from .model import PAGE_BYTES, _site_rank, digest, md, normalize_logical_path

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


def build_anti_cheat_map(export) -> dict:
    raw: list[tuple[str, str, dict]] = []
    for node in sorted(export.scripts, key=lambda n: (n.segments, n.id)):
        if node.missing or not node.text:
            continue
        text = node.text
        if "Roblox" not in text and len(text) < 40:
            continue
        side = _side(node)
        src_key = digest(text.encode("utf-8", "surrogatepass"))
        per_cat: dict[str, int] = {}
        for lineno, line in enumerate(text.split("\n"), 1):
            if len(line) > MAX_LINE_CHARS or not line.strip() or line.lstrip().startswith("--"):
                continue
            for category, rule in _RULES:
                if per_cat.get(category, 0) >= MAX_PER_SCRIPT_CATEGORY:
                    continue
                if rule.search(line):
                    per_cat[category] = per_cat.get(category, 0) + 1
                    raw.append((node.logical, src_key, {
                        "category": category, "script": node.id, "line": lineno, "side": side,
                        "evidence": re.sub(r"\s+", " ", line.strip())[:100],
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
    findings = [chosen[k][1] for k in order]
    summary: dict[str, dict] = {}
    for f in findings:
        s = summary.setdefault(f["category"], {"count": 0, "client": 0, "server": 0, "shared": 0})
        s["count"] += 1
        s[f["side"]] += 1
    # Server scripts that re-validate = authoritative defence; clients alone are bypassable.
    server_validators = sorted({f["script"] for f in findings if f["side"] != "client" and f["category"] in {"rate-limit", "kick", "movement-delta", "property-compare"}})
    return {"findings": findings, "summary": dict(sorted(summary.items())), "serverValidators": server_validators}


def render_anti_cheat_markdown(table: dict, name_for_script, max_bytes: int = PAGE_BYTES - 300) -> str:
    findings = table.get("findings") or []
    head = (
        "# Anti-Cheat / Integrity Map\n\n"
        "[Game Brain](GAME-BRAIN.md) · [Protocol](PROTOCOL.md) · [Interaction Surface](INTERACTION-SURFACE.md).\n\n"
        "Literal source matches only (`script:line`). Client-side checks are advisory: a hostile client can delete them; "
        "authority comes from server-side validation.\n\n"
    )
    if not findings:
        return head + "No client or server integrity checks found in available source.\n"
    head += f"{len(findings)} finding(s); {len(table.get('serverValidators') or [])} server script(s) with validation signals.\n\n"
    head += "| Category | Total | Client | Server | Shared |\n|---|---|---|---|---|\n"
    for cat, s in (table.get("summary") or {}).items():
        head += f"| {md(_CATEGORY_LABELS.get(cat, cat))} | {s['count']} | {s['client']} | {s['server']} | {s['shared']} |\n"
    head += "\n## Findings (client-side first)\n\n"
    out = head
    order = {"client": 0, "shared": 1, "server": 2}
    shown = 0
    for f in sorted(findings, key=lambda f: (order[f["side"]], f["category"] in {"rate-limit", "heartbeat-watchdog", "time-delta"}, f["category"], f["script"], f["line"])):
        row = f"- `{f['category']}` ({f['side']}) {md(normalize_logical_path(name_for_script(f['script'])))}:{f['line']} — `{md(f['evidence'])}`\n"
        if len((out + row).encode("utf-8")) > max_bytes - 90:
            out += f"\n... {len(findings) - shown} more finding(s) in graph.json `antiCheat`.\n"
            break
        out += row
        shown += 1
    return out
