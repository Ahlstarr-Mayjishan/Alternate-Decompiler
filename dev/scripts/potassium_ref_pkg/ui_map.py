"""UI Hierarchy -> Button -> Script -> Remote mapping (`_ref/UI-MAP.md` and `get_ui_map`).

Correlates:
- Deduplicated GUI scripts under StarterGui / PlayerGui grouped by owning ScreenGui,
- Static UI button references & input triggers (`MouseButton1Click`, `Activated`, `WaitForChild("BuyButton")`),
- Live `gameContext.uiButtons` captured by Potassium Decompiler (screenGui, path, visible label text),
- Outbound Remotes/Bindables fired & State Bus Attributes/Tags touched by each UI controller.
"""
from __future__ import annotations
from collections import defaultdict
import re

_BUTTON_REF_RE = re.compile(
    r"(?:WaitForChild|FindFirstChild)\s*\(\s*[\"']([^\"'\r\n]{1,48}(?:Btn|Button|Tab|Close|Buy|Equip|Play|Shop|Claim|Upgrade|Toggle|Confirm|Cancel|Craft|Sell|Open|Back|Next)[^\"'\r\n]{0,24})[\"']"
    r"|\b([A-Za-z_][A-Za-z0-9_]*(?:Btn|Button|Tab))\s*\.\s*(?:MouseButton1Click|MouseButton1Down|Activated)\b",
    re.IGNORECASE,
)


_UI_CONTAINER_NAMES = {"interface", "ui", "gui", "hud", "screens", "menus"}
_LIB_SEGMENTS = {"packages", "_index", "devpackages", "wallypackages", "node_modules"}


def _screen_gui_of(segments: list[str]) -> str | None:
    """Extract owning ScreenGui or framework UI controller group from script path segments."""
    if not segments:
        return None
    if segments[0] == "StarterGui" and len(segments) >= 2:
        return segments[1]
    if len(segments) >= 4 and segments[0] == "Players" and segments[2] == "PlayerGui":
        return segments[3]
    if any(seg.lower() in _LIB_SEGMENTS for seg in segments):
        return None
    # Framework-driven UI controllers (e.g. PlayerScripts/Client/Interface/ShopController)
    for idx in range(1, len(segments) - 1):
        if segments[idx].lower() in _UI_CONTAINER_NAMES:
            return f"{segments[idx]}/{segments[idx + 1]}"
    return None


def build_ui_map(export, scripts_map, flows, state_bus, clone_to_canonical) -> list[dict]:
    """Build structured ScreenGui -> scripts -> buttons -> remotes mapping."""
    clone_set = set(clone_to_canonical.keys())
    clone_counts = defaultdict(int)
    for _, canon in clone_to_canonical.items():
        clone_counts[canon] += 1

    flow_by_script = {f["script"]: f for f in flows}
    live_ctx = export.manifest.get("gameContext") if isinstance(export.manifest, dict) else None
    live_buttons_by_gui: dict[str, list[dict]] = defaultdict(list)
    if isinstance(live_ctx, dict) and isinstance(live_ctx.get("uiButtons"), list):
        for btn in live_ctx["uiButtons"]:
            if not isinstance(btn, dict):
                continue
            sg = str(btn.get("screenGui") or "").strip()
            if not sg:
                p = str(btn.get("path") or "").replace(".", "/")
                parts = [s for s in p.split("/") if s]
                sg = _screen_gui_of(parts) or (parts[0] if parts else "UnknownGui")
            live_buttons_by_gui[sg].append({
                "name": str(btn.get("name") or ""),
                "text": str(btn.get("text") or ""),
                "path": str(btn.get("path") or ""),
            })

    by_gui: dict[str, dict] = {}
    for node in export.scripts:
        if node.id in clone_set:
            continue
        sg = _screen_gui_of(list(node.segments))
        code_ui = (scripts_map.get(node.id) or {}).get("codeUi")
        if code_ui and any(seg.lower() in _LIB_SEGMENTS for seg in node.segments):
            code_ui = None
        if not sg and code_ui:  # UI built in code (React/Fusion/Vide/Iris): group by its mount name, else by framework
            named = [r["name"] for r in code_ui["roots"] if r.get("name")]
            sg = named[0] if named else f"{'/'.join(code_ui['frameworks'])} UI (code)"
        if not sg:
            continue
        bucket = by_gui.setdefault(
            sg,
            {
                "screenGui": sg,
                "scripts": [],
                "remotesSent": set(),
                "remotesListened": set(),
                "triggers": set(),
                "staticButtons": set(),
                "attributes": set(),
                "frameworks": set(),
                "liveButtons": live_buttons_by_gui.get(sg, [])[:30],
            },
        )
        an = scripts_map.get(node.id, {})
        fl = flow_by_script.get(node.id) or {}
        rem_sent = sorted({export.nodes[e["target"]].logical for e in an.get("remotes", []) if e.get("mode") == "send"})
        rem_list = sorted({export.nodes[e["target"]].logical for e in an.get("remotes", []) if e.get("mode") in {"listen", "handler"}})
        trigs = list(fl.get("triggers", []))
        attrs = list(fl.get("attributes", []))

        found_btns = set()
        if not node.missing and node.text:
            for m in _BUTTON_REF_RE.finditer(node.text):
                bname = (m.group(1) or m.group(2) or "").strip()
                if bname and len(found_btns) < 20:
                    found_btns.add(bname)

        code_entry = None
        if code_ui:
            bucket["frameworks"].update(code_ui["frameworks"])
            code_btns = []
            for b in code_ui["buttons"]:
                rec = {"label": b["label"], "class": b["class"], "line": b["line"]}
                if b.get("remotes"):
                    rec["remotes"] = sorted(export.nodes[t].logical for t in b["remotes"] if t in export.nodes)
                code_btns.append(rec)
                if len(found_btns) < 20:
                    found_btns.add(b["label"])
            code_entry = {"frameworks": code_ui["frameworks"], "elements": code_ui["elements"],
                          "components": code_ui["components"], "buttons": code_btns[:16], "roots": code_ui["roots"]}
        bucket["remotesSent"].update(rem_sent)
        bucket["remotesListened"].update(rem_list)
        bucket["triggers"].update(trigs)
        bucket["staticButtons"].update(found_btns)
        bucket["attributes"].update(attrs)
        bucket["scripts"].append({
            "id": node.id,
            "logicalPath": node.logical,
            "readableFile": node.readable,
            "className": node.cls,
            "runtimeClones": clone_counts.get(node.id, 0),
            "buttons": sorted(found_btns)[:12],
            "triggers": trigs[:8],
            "remotesSent": rem_sent[:12],
            "remotesListened": rem_list[:8],
            **({"codeUi": code_entry} if code_entry else {}),
        })

    # Include ScreenGuis that only appeared in live uiButtons snapshot
    for sg, btns in live_buttons_by_gui.items():
        if sg not in by_gui and btns:
            by_gui[sg] = {
                "screenGui": sg,
                "scripts": [],
                "remotesSent": set(),
                "remotesListened": set(),
                "triggers": set(),
                "staticButtons": set(),
                "attributes": set(),
                "frameworks": set(),
                "liveButtons": btns[:30],
            }

    out = []
    for sg, data in by_gui.items():
        data["scripts"].sort(key=lambda s: (-len(s["remotesSent"]), s["logicalPath"]))
        out.append({
            "screenGui": sg,
            "scriptCount": len(data["scripts"]),
            "remotesSent": sorted(data["remotesSent"])[:24],
            "remotesListened": sorted(data["remotesListened"])[:16],
            "triggers": sorted(data["triggers"])[:16],
            "staticButtons": sorted(data["staticButtons"])[:24],
            "liveButtons": data["liveButtons"],
            "attributes": sorted(data["attributes"])[:16],
            **({"builtWith": sorted(data["frameworks"])} if data["frameworks"] else {}),
            "scripts": data["scripts"][:24],
        })
    out.sort(key=lambda x: (-(len(x["remotesSent"]) * 3 + x["scriptCount"] + len(x["liveButtons"])), x["screenGui"]))
    return out


def render_ui_map_markdown(ui_map: list[dict], md_fn, quote_fn, shorten_path_fn, clean_fn, disambig_fn, bounded_preview_fn) -> str:
    total_scripts = sum(g["scriptCount"] for g in ui_map)
    total_live_btns = sum(len(g.get("liveButtons", [])) for g in ui_map)
    doc = (
        "# UI Hierarchy -> Button -> Script -> Remote Map\n\n"
        f"**{len(ui_map)}** ScreenGuis · **{total_scripts}** unique UI scripts (runtime clones deduped) · "
        f"**{total_live_btns}** live UI buttons captured.\n\n"
        "[Game Brain](GAME-BRAIN.md) · [Graphs](GRAPHS.md) · [Flows](FLOWS.md) · [Protocol](PROTOCOL.md) · [State Bus](STATE-BUS.md).\n\n"
    )
    lines = []
    for g in ui_map[:26]:
        rems = disambig_fn(g["remotesSent"])[:5]
        rem_s = ", ".join(rems) if rems else "none"
        live_labels = [
            f"{b['name']}({b['text'][:18]})" if b.get("text") else b["name"]
            for b in g.get("liveButtons", [])[:6]
            if b.get("name")
        ]
        btns = live_labels or g.get("staticButtons", [])[:6]
        btn_s = ", ".join(clean_fn(b, 26) for b in btns)
        lines.append(f"## {md_fn(g['screenGui'])} ({g['scriptCount']} scripts -> `{md_fn(rem_s)}`)\n")
        if btn_s:
            lines.append(f"- **Buttons**: `{md_fn(btn_s)}`")
        if g.get("builtWith"):
            code_scripts = [sc for sc in g["scripts"] if sc.get("codeUi")]
            n_el = sum(sum(sc["codeUi"]["elements"].values()) for sc in code_scripts)
            lines.append(f"- **Built in code**: {md_fn(', '.join(g['builtWith']))} ({n_el} elements in {len(code_scripts)} scripts)")
            for sc in code_scripts[:3]:
                for b in sc["codeUi"]["buttons"][:4]:
                    target = f" -> `{md_fn(', '.join(disambig_fn(b['remotes'])[:3]))}`" if b.get("remotes") else ""
                    lines.append(f"  - `{md_fn(clean_fn(b['label'], 26))}` ({b['class']}, line {b['line']}){target}")
        if g["attributes"]:
            lines.append("- **Attributes**: " + ", ".join(f"`{md_fn(clean_fn(a, 28))}`" for a in g["attributes"][:6]))
        for sc in g["scripts"][:4]:
            sc_rems = disambig_fn(sc["remotesSent"])[:4]
            sc_r = f" -> `{md_fn(', '.join(sc_rems))}`" if sc_rems else ""
            c_tag = f" (+{sc['runtimeClones']}c)" if sc.get("runtimeClones") else ""
            lines.append(f"- [{md_fn(shorten_path_fn(sc['logicalPath'], 64))}]({quote_fn(sc['readableFile'])}){c_tag}{sc_r}")
        lines.append("")
    if not lines:
        lines.append("- No StarterGui / PlayerGui scripts detected in this export.")
    return bounded_preview_fn(doc, lines)
