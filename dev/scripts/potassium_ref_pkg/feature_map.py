"""Named game features ("systems") built from the finished graph: Shop, Combat, Quest, Data ...

Folder clusters (`featureClusters`) answer "what is in ServerScriptService/Services"; this answers "what systems does
the game have, which client and server scripts make each one, which buttons/keys start it, which remotes carry it
and which features it leans on". Scripts are joined when they talk over the same remote (busy "bus" remotes excluded)
or when a module is required by exactly one script and owns no remote. Each feature is named from the words its
member scripts, ScreenGuis and remotes share, and says how sure that name is and why.

Reads only the finished (privacy-scrubbed) graph dict, so the query side can rebuild it for workspaces exported before
`features` existed. Keep this file byte-identical in potassium_ref_pkg/ and potassium_ref_query_pkg/
(tests/reference_analysis.py pins them equal).
"""
from __future__ import annotations
import collections
import re

LIB_SEGMENTS = {"packages", "_index", "devpackages", "wallypackages", "node_modules", "roblox_packages"}
BUS_REMOTE_SCRIPTS = 12
MAX_FEATURES = 60
MAX_MEMBERS = 12
MAX_ACTION_LINES = 8
_TOKEN_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+")
_STOP = {
    "service", "services", "controller", "controllers", "client", "clients", "server", "servers", "handler", "handlers",
    "manager", "managers", "module", "modules", "remote", "remotes", "event", "events", "function", "functions", "gui",
    "ui", "main", "script", "scripts", "local", "init", "core", "util", "utils", "utility", "shared", "system", "systems",
    "base", "new", "get", "set", "update", "updated", "fire", "request", "requests", "on", "the", "of", "to", "and", "for",
    "screen", "frame", "button", "btn", "menu", "replicated", "storage", "starter", "player", "players", "local",
    "rf", "re", "be", "bf", "lib", "library", "src", "config", "configs", "settings", "constants",
    "network", "net", "packet", "packets", "signal", "signals", "bindable", "invoke", "callback", "do", "is", "can",
}


def _tokens(name: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(name or "") if len(t) > 1 and t.lower() not in _STOP]


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "feature"


def _is_lib(node: dict) -> bool:
    return any(s.lower() in LIB_SEGMENTS for s in node.get("pathSegments") or [])


def _side(node: dict, an: dict) -> str:
    cls = node.get("className")
    ctx = an.get("executionContext") or ""
    if cls == "Script" or ctx == "server":
        return "server"
    if cls == "LocalScript" or ctx == "client-only":
        return "client"
    segs = node.get("pathSegments") or []
    top = segs[0] if segs else ""
    if top in {"ServerScriptService", "ServerStorage"}:
        return "server"
    if top in {"StarterGui", "StarterPlayer", "StarterPack"} or (top == "Players" and len(segs) > 2 and segs[2] in {"PlayerGui", "PlayerScripts", "Backpack"}):
        return "client"
    return "shared"


def _gui_of(segs: list) -> str | None:
    if len(segs) >= 2 and segs[0] == "StarterGui":
        return segs[1]
    if len(segs) >= 4 and segs[0] == "Players" and segs[2] == "PlayerGui":
        return segs[3]
    return None


def action_line(action: dict, nodes_by_path: dict | None = None) -> str:
    """One readable line: trigger -> remote(payload) -> handler -> effects."""
    trig = action.get("trigger") or {}
    head = _trigger_label(trig)
    if trig.get("kind") == "button" and trig.get("gui"):
        head = f"{trig['gui']}/{head}"
    send = action.get("send") or {}
    remote = (action.get("remote") or "?").rsplit("/", 1)[-1]
    payload = ", ".join(f"{p['name']}:{p['type']}" if p.get("type") else p["name"] for p in action.get("payload") or [])
    cmd = f" [{send['command']}]" if send.get("command") else ""
    line = f"{head} -> {send.get('logicalPath', '?').rsplit('/', 1)[-1]}:{send.get('line', '?')} -> {remote}({payload}){cmd}"
    handlers = action.get("handlers") or []
    if handlers:
        h = handlers[0]
        tail = [f"{h.get('logicalPath', '?').rsplit('/', 1)[-1]}:{h.get('line', '?')}"]
        extra = list(h.get("calls") or [])[:3]
        extra += [f"reply {r.rsplit('/', 1)[-1]}" for r in (h.get("replies") or [])[:2]]
        extra += [f"DataStore {op}" for op in (h.get("dataStore") or [])[:2]]
        extra += [f"attr {a}" for a in (h.get("attributes") or [])[:2]]
        extra += list(h.get("effects") or [])[:2]
        line += " -> " + tail[0] + (" (" + ", ".join(extra) + ")" if extra else "")
        if len(handlers) > 1:
            line += f" +{len(handlers) - 1} handler(s)"
    else:
        line += " -> no server handler in this export"
    return line + f" [{action.get('confidence', 'low')}]"


def _trigger_label(trig: dict) -> str:
    kind = trig.get("kind", "code")
    if kind == "button":
        return f"{trig.get('name', '?')} {trig.get('event', 'click')}"
    if kind in {"input", "action"}:
        keys = trig.get("keys") or []
        return ("key " + "/".join(keys)) if keys else (trig.get("name") or trig.get("event", "input"))
    if kind in {"prompt", "click-detector", "touch"}:
        return f"{kind} {trig.get('name', '?')}"
    return "code"


def _flow_of(action: dict) -> dict:
    handlers = action.get("handlers") or []
    return {
        "trigger": _trigger_label(action.get("trigger") or {}),
        "client": ((action.get("send") or {}).get("logicalPath") or "?").rsplit("/", 1)[-1],
        "remote": (action.get("remote") or "?").rsplit("/", 1)[-1],
        "server": handlers[0].get("logicalPath", "").rsplit("/", 1)[-1] if handlers else "",
        "calls": list(handlers[0].get("calls") or [])[:3] if handlers else [],
    }


def build_features(graph: dict, limit: int = MAX_FEATURES) -> dict:
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    scripts = graph.get("scripts") or {}
    clone_set = set((graph.get("dedup") or {}).get("canonicalMap") or {})
    action_map = graph.get("actionMap") or {}
    library = set(action_map.get("library") or [])
    members = sorted(sid for sid in scripts if sid in nodes and sid not in clone_set and sid not in library and not _is_lib(nodes[sid]))
    member_set = set(members)
    parent = {sid: sid for sid in members}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            if rb < ra:
                ra, rb = rb, ra
            parent[rb] = ra

    remote_scripts = collections.defaultdict(set)
    remote_dirs = collections.defaultdict(set)
    for sid in members:
        for e in scripts[sid].get("remotes", []):
            if e.get("kind", "remote") == "remote" and e.get("target") in nodes:
                remote_scripts[e["target"]].add(sid)
                if e.get("direction") in {"client->server", "server->client"}:
                    remote_dirs[e["target"]].add("c2s" if e["direction"] == "client->server" else "s2c")
    bus = sorted(r for r, s in remote_scripts.items() if len(s) > BUS_REMOTE_SCRIPTS)
    bus_set = set(bus)
    for rid, sids in sorted(remote_scripts.items()):
        if rid in bus_set:
            continue
        ordered = sorted(sids)
        for other in ordered[1:]:
            union(ordered[0], other)
    has_remote = {sid for sids in remote_scripts.values() for sid in sids}
    fan_in = {}
    for sid in members:
        fan_in[sid] = len({x for x in scripts[sid].get("requiredBy", []) if x in member_set})
    for sid in members:
        for req in scripts[sid].get("requires", []):
            tgt = req.get("target")
            if tgt in member_set and tgt != sid and fan_in.get(tgt) == 1 and tgt not in has_remote:
                union(sid, tgt)

    comps = collections.defaultdict(list)
    for sid in members:
        comps[find(sid)].append(sid)

    actions = action_map.get("actions") or []
    actions_by_script = collections.defaultdict(list)
    for a in actions:
        actions_by_script[(a.get("send") or {}).get("script")].append(a)
    data_tables = {t.get("id") for t in (graph.get("mechanics") or {}).get("dataTables") or [] if not t.get("isLibrary")}

    def name_of(sids):
        weights = collections.Counter()
        sources = collections.defaultdict(set)
        display = {}
        for sid in sids:
            node = nodes[sid]
            for tok in set(_tokens(node["name"])):
                weights[tok.lower()] += 2
                sources[tok.lower()].add(node["name"])
                display.setdefault(tok.lower(), tok)
            gui = _gui_of(node.get("pathSegments") or [])
            if gui:
                for tok in set(_tokens(gui)):
                    weights[tok.lower()] += 2
                    sources[tok.lower()].add(gui)
                    display.setdefault(tok.lower(), tok)
            for e in scripts[sid].get("remotes", []):
                rnode = nodes.get(e.get("target"))
                if rnode and e["target"] not in bus_set:
                    for tok in set(_tokens(rnode["name"])):
                        weights[tok.lower()] += 1
                        sources[tok.lower()].add(rnode["name"])
                        display.setdefault(tok.lower(), tok)
        if not weights:
            first = sorted(sids, key=lambda s: (-fan_in.get(s, 0), nodes[s]["logicalPath"]))[0]
            return nodes[first]["name"], "low", f"no shared words; named after {nodes[first]['name']}"
        top = sorted(weights, key=lambda t: (-weights[t], -len(sources[t]), t))[0]
        src = sorted(sources[top])
        script_names = [nodes[s]["name"] for s in sids]
        in_scripts = sum(1 for n in script_names if top in {t.lower() for t in _tokens(n)})
        if len(src) >= 2 and in_scripts * 2 >= len(script_names):
            conf = "high"
        elif len(src) >= 2:
            conf = "medium"
        else:
            conf = "low"
        word = display[top]
        word = word[0].upper() + word[1:]
        return word, conf, f"'{word}' in {len(src)} name(s): " + ", ".join(src[:4])

    raw = []
    for root, sids in comps.items():
        sids = sorted(sids, key=lambda s: nodes[s]["logicalPath"])
        rems = sorted({rid for sid in sids for rid in (e.get("target") for e in scripts[sid].get("remotes", [])) if rid in remote_scripts})
        entries = [s for s in sids if nodes[s].get("className") in {"Script", "LocalScript"}]
        acts = [a for s in sids for a in actions_by_script.get(s, [])]
        if not rems and not entries and len(sids) < 3:
            continue
        raw.append({"sids": sids, "remotes": rems, "entries": entries, "actions": acts})

    comp_of = {}
    for idx, f in enumerate(raw):
        for sid in f["sids"]:
            comp_of[sid] = idx
    # Modules used from more than one feature (or unowned) are shared building blocks, listed on their own.
    shared_modules = []
    for sid in members:
        if sid in comp_of or nodes[sid].get("className") != "ModuleScript":
            continue
        users = {comp_of[x] for x in scripts[sid].get("requiredBy", []) if x in comp_of}
        if fan_in.get(sid, 0) >= 2 or len(users) >= 2:
            shared_modules.append((fan_in.get(sid, 0), sid, users))

    features = []
    used_names = collections.Counter()
    for idx, f in enumerate(raw):
        name, conf, why = name_of(f["sids"])
        used_names[name.lower()] += 1
        if used_names[name.lower()] > 1:
            name = f"{name} {used_names[name.lower()]}"
        uses_feat, uses_mod = set(), set()
        for sid in f["sids"]:
            for req in scripts[sid].get("requires", []):
                tgt = req.get("target")
                if tgt in comp_of and comp_of[tgt] != idx:
                    uses_feat.add(comp_of[tgt])
                elif tgt in member_set and tgt not in comp_of:
                    uses_mod.add(tgt)
        sides = collections.defaultdict(list)
        for sid in f["sids"]:
            sides[_side(nodes[sid], scripts[sid])].append(sid)
        guis = sorted({g for g in (_gui_of(nodes[s].get("pathSegments") or []) for s in f["sids"]) if g})
        triggers = []
        for a in f["actions"]:
            t = a.get("trigger") or {}
            if t.get("kind") == "button":
                label = f"button {(t.get('gui') + '/') if t.get('gui') else ''}{t.get('name')}"
            elif t.get("kind") in {"input", "action"} and (t.get("keys") or t.get("name")):
                label = "key " + "/".join(t.get("keys") or []) if t.get("keys") else f"action {t.get('name')}"
            elif t.get("kind") in {"prompt", "click-detector", "touch"}:
                label = f"{t['kind']} {t.get('name')}"
            else:
                continue
            if label not in triggers:
                triggers.append(label)
        rank_actions = sorted(f["actions"], key=lambda a: ({"high": 0, "medium": 1, "low": 2}.get(a.get("confidence"), 3), a.get("remote", "")))
        score = len(f["remotes"]) * 3 + len(f["sids"]) + len(f["actions"]) * 2 + len(f["entries"])
        rec = {
            "name": name, "slug": _slug(name), "confidence": conf, "why": why,
            "scriptCount": len(f["sids"]),
            "client": [nodes[s]["logicalPath"] for s in sides.get("client", [])][:MAX_MEMBERS],
            "server": [nodes[s]["logicalPath"] for s in sides.get("server", [])][:MAX_MEMBERS],
            "modules": [nodes[s]["logicalPath"] for s in sides.get("shared", [])][:MAX_MEMBERS],
            "dataModules": [nodes[s]["logicalPath"] for s in f["sids"] if s in data_tables][:6],
            "guis": guis[:6],
            "triggers": triggers[:8],
            "remotes": [{"path": nodes[r]["logicalPath"], "dir": "+".join(sorted(remote_dirs.get(r, set()))) or "bindable"} for r in f["remotes"]][:12],
            "actions": [action_line(a) for a in rank_actions[:MAX_ACTION_LINES]],
            "flow": [_flow_of(a) for a in rank_actions[:MAX_ACTION_LINES]],
            "actionCount": len(f["actions"]),
            "_uses": sorted(uses_feat), "usesModules": sorted(nodes[m]["logicalPath"] for m in uses_mod)[:8],
            "files": {nodes[s]["logicalPath"]: nodes[s].get("readableFile") for s in f["sids"][:MAX_MEMBERS * 3] if nodes[s].get("readableFile")},
            "_score": score, "_idx": idx,
        }
        features.append(rec)
    by_idx = {f["_idx"]: f for f in features}
    for f in features:
        f["uses"] = sorted(by_idx[i]["name"] for i in f.pop("_uses") if i in by_idx)
    for f in features:
        f["usedBy"] = sorted(g["name"] for g in features if f["name"] in g["uses"])
    features.sort(key=lambda f: (-f["_score"], f["name"]))
    total = len(features)
    features = features[: max(1, int(limit))]
    for f in features:
        f.pop("_score", None)
        f.pop("_idx", None)
    shared_modules.sort(key=lambda x: (-x[0], nodes[x[1]]["logicalPath"]))
    return {
        "featureCount": len(features),
        "totalFeatures": total,
        "features": features,
        "sharedModules": [{"path": nodes[sid]["logicalPath"], "fanIn": fi, "file": nodes[sid].get("readableFile")} for fi, sid, _ in shared_modules[:15]],
        "busRemotes": [nodes[r]["logicalPath"] for r in bus][:10],
        "method": "scripts joined by shared remotes (<= 12 scripts each) and single-user modules; named from shared words in script, ScreenGui and remote names",
    }


def _mid(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", text)[:48] or "n"


def _mlabel(text: str) -> str:
    return text.replace('"', "'").replace("[", "(").replace("]", ")")[:40]


def feature_mermaid(feature: dict, max_nodes: int = 18) -> str:
    """Client scripts -> remotes -> server scripts -> features/modules it uses, as a Mermaid flowchart."""
    lines = ["flowchart LR"]
    seen = set()
    edges = set()

    def edge(text):
        if text not in edges:
            edges.add(text)
            lines.append(f"    {text}")

    def node(nid, label, shape="box"):
        if nid in seen or len(seen) >= max_nodes:
            return nid in seen
        seen.add(nid)
        open_, close = {"box": ("[", "]"), "remote": ("([", "])"), "data": ("[(", ")]"), "feat": ("{{", "}}")}[shape]
        lines.append(f'    {nid}{open_}"{_mlabel(label)}"{close}')
        return True

    for fl in feature.get("flow", []):
        tid, cid, rid = "t_" + _mid(fl["trigger"]), "c_" + _mid(fl["client"]), "r_" + _mid(fl["remote"])
        if node(tid, fl["trigger"], "feat") and node(cid, fl["client"]) and node(rid, fl["remote"], "remote"):
            edge(f"{tid} --> {cid} --> {rid}")
            if fl.get("server"):
                sid = "s_" + _mid(fl["server"])
                if node(sid, fl["server"]):
                    edge(f"{rid} --> {sid}")
                    for call in fl.get("calls", [])[:2]:
                        mod = call.split(".")[0]
                        mid = "m_" + _mid(mod)
                        if node(mid, mod):
                            edge(f"{sid} -.-> {mid}")
    for rem in feature.get("remotes", []):
        rname = rem["path"].rsplit("/", 1)[-1]
        rid = "r_" + _mid(rname)
        node(rid, rname, "remote")
    for dm in feature.get("dataModules", []):
        node("d_" + _mid(dm.rsplit("/", 1)[-1]), dm.rsplit("/", 1)[-1], "data")
    for other in feature.get("uses", [])[:4]:
        oid = "f_" + _mid(other)
        if node(oid, other + " (feature)", "feat"):
            anchor = next((("s_" + _mid(p.rsplit("/", 1)[-1])) for p in feature.get("server", []) if ("s_" + _mid(p.rsplit("/", 1)[-1])) in seen), None)
            if anchor:
                edge(f"{anchor} -.-> {oid}")
    return "\n".join(lines)


def features_overview_mermaid(feats: list, max_nodes: int = 20) -> str:
    """Systems map: one node per feature (client/server script counts, remote count), arrows for "uses"."""
    shown = feats[:max_nodes]
    names = {f["name"] for f in shown}
    lines = ["## Systems Map", "", "```mermaid", "flowchart LR"]
    for f in shown:
        label = f"{f['name']}: {len(f.get('client') or [])}C/{len(f.get('server') or [])}S, {len(f.get('remotes') or [])} remotes"
        lines.append(f'    F_{_mid(f["slug"])}["{_mlabel(label)}"]')
    edges = 0
    for f in shown:
        for other in f.get("uses", []):
            if other in names and edges < 30:
                tgt = next(g["slug"] for g in shown if g["name"] == other)
                lines.append(f"    F_{_mid(f['slug'])} --> F_{_mid(tgt)}")
                edges += 1
    lines += ["```", "", "C/S = client/server scripts; an arrow means the system requires a module owned by the other one.", ""]
    return "\n".join(lines)


def render_features_markdown(fmap: dict, max_bytes: int = 9700) -> str:
    """`_ref/FEATURES.md`: one section per feature, best first, within the page budget."""
    feats = fmap.get("features") or []
    head = (
        "# Game Features (Systems)\n\n"
        f"**{fmap.get('totalFeatures', len(feats))}** features found"
        + (f" (top {len(feats)} shown)" if fmap.get("totalFeatures", 0) > len(feats) else "")
        + ". Each groups the client and server scripts that talk over the same remotes, with what starts it "
        "(button, key, prompt) and what the server does. Static evidence; `[high]` = trigger closure and server handler both found.\n\n"
        "[Game Brain](GAME-BRAIN.md) · [UI Map](UI-MAP.md) · [Flows](FLOWS.md) · [Protocol](PROTOCOL.md). "
        "MCP: `lookup {\"section\": \"features\", \"query\": \"<name>\"}` for one feature with its diagram, "
        "`get_feature_brief {\"query\": \"<name>\"}` for source slices.\n\n"
    )
    if feats:
        overview = ["## Overview", ""]
        for f in feats[:25]:
            bits = [f"{f['scriptCount']} scripts", f"{len(f['remotes'])} remotes"]
            if f.get("triggers"):
                bits.append("starts: " + ", ".join(f["triggers"][:3]))
            if f.get("uses"):
                bits.append("uses " + ", ".join(f["uses"][:3]))
            overview.append(f"- **{_md(f['name'])}** ({f['confidence']}) — " + _md("; ".join(bits)))
        head += "\n".join(overview) + "\n\n"
        head += features_overview_mermaid(feats) + "\n"
    body = []
    for f in feats:
        sec = [f"## {_md(f['name'])}", "", f"- **Why this name**: {_md(f['why'])} ({f['confidence']})."]

        def links(paths):
            files = f.get("files") or {}
            return ", ".join(f"[{_md(p.rsplit('/', 1)[-1])}]({_q(files[p])})" if files.get(p) else f"`{_md(p)}`" for p in paths[:6])

        if f.get("client"):
            sec.append("- **Client**: " + links(f["client"]))
        if f.get("server"):
            sec.append("- **Server**: " + links(f["server"]))
        if f.get("modules"):
            sec.append("- **Modules**: " + links(f["modules"]))
        if f.get("remotes"):
            sec.append("- **Remotes**: " + ", ".join(f"`{_md(r['path'].rsplit('/', 1)[-1])}` {r['dir']}" for r in f["remotes"][:8]))
        if f.get("uses") or f.get("usesModules"):
            sec.append("- **Uses**: " + ", ".join([_md(u) + " (feature)" for u in f.get("uses", [])[:4]] + [f"`{_md(m.rsplit('/', 1)[-1])}`" for m in f.get("usesModules", [])[:4]]))
        if f.get("actions"):
            sec.append("- **Actions** (trigger -> client -> remote(payload) -> server handler):")
            sec.extend(f"  - `{_md(line)}`" for line in f["actions"][:5])
        block = "\n".join(sec) + "\n\n"
        if len((head + "".join(body) + block).encode("utf-8")) > max_bytes - 300:
            body.append(f"_{len(feats) - len(body)} more feature(s): `lookup {{\"section\": \"features\"}}`._\n")
            break
        body.append(block)
    if fmap.get("sharedModules"):
        tail = "## Shared Modules (used by several features)\n\n" + "\n".join(
            f"- `{_md(m['path'])}` (used by {m['fanIn']})" for m in fmap["sharedModules"][:8]) + "\n"
        if len((head + "".join(body) + tail).encode("utf-8")) <= max_bytes:
            body.append(tail)
    if not feats:
        body.append("- No features found (no remotes or entry scripts in this export).\n")
    return head + "".join(body)


def _md(text) -> str:
    return str(text).replace("`", "'").replace("|", "/").replace("\n", " ")


def _q(path: str) -> str:
    return str(path).replace(" ", "%20").replace("(", "%28").replace(")", "%29")
