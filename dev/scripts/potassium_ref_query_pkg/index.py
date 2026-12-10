"""In-memory read-only graph & source query index over _ref/graph.json."""
from __future__ import annotations
import collections
import json
import os
from pathlib import Path
import re
from .diff_engine import format_diff_markdown, semantic_diff_workspaces
from .graph_ops import TypedGraph
import stat

VERSION = "1.0.0"
MCP_PROTOCOL_VERSION = "2024-11-05"
HEADER_LINES = 10
MAX_SLICE_LINES = 250


class QueryError(Exception):
    pass


def _resolve_ref_dir(workspace: str | Path) -> Path:
    root = Path(os.path.abspath(str(workspace)))
    ref = root if root.name == "_ref" and (root / "graph.json").is_file() else root / "_ref"
    if not ref.is_dir() or not (ref / "graph.json").is_file():
        raise QueryError(f"Missing _ref/graph.json under {root}. Convert the export first.")
    info = ref.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise QueryError("Refusing to read symlink/junction _ref directory")
    return ref.resolve(strict=True)


class GameRefIndex:
    """In-memory read-only index over _ref/graph.json and _ref/readable/."""

    def __init__(self, workspace: str | Path):
        self.ref = _resolve_ref_dir(workspace)
        self.workspace = self.ref.parent
        raw = (self.ref / "graph.json").read_text(encoding="utf-8")
        self.graph = json.loads(raw)
        self.header_lines = int(self.graph.get("headerLines", HEADER_LINES))
        self.nodes = {n["id"]: n for n in self.graph.get("nodes", [])}
        self.scripts = self.graph.get("scripts", {})
        self.protocol = self.graph.get("protocol", [])
        self.hubs = self.graph.get("hubs", [])
        self.mechanics = self.graph.get("mechanics", {})
        self.flows = self.graph.get("flows", [])
        self.module_calls = self.graph.get("moduleCalls", [])
        self.remotes = self.graph.get("remotes", [])

        self.edges_by_remote = collections.defaultdict(list)
        for edge in self.graph.get("edges", []):
            if edge.get("kind") == "remote":
                self.edges_by_remote[edge["target"]].append(edge)

        self.calls_by_source = collections.defaultdict(list)
        self.calls_by_target = collections.defaultdict(list)
        self.calls_by_symbol = collections.defaultdict(list)
        for mc in self.module_calls:
            self.calls_by_source[mc["source"]].append(mc)
            self.calls_by_target[mc["target"]].append(mc)
            self.calls_by_symbol[mc["symbol"].lower()].append(mc)

    def _safe_readable_path(self, rel: str | None) -> Path | None:
        if not rel:
            return None
        path = (self.ref / rel).resolve()
        if not path.is_relative_to(self.ref) or not path.is_file():
            return None
        return path

    def _match_scripts(self, query: str, limit: int = 10) -> list[dict]:
        q = query.strip().lower()
        if not q:
            return []
        exact, suffix, contains = [], [], []
        for sid in self.scripts:
            node = self.nodes.get(sid)
            if not node:
                continue
            lp = node["logicalPath"].lower()
            nm = node["name"].lower()
            if lp == q or sid.lower() == q:
                exact.append(node)
            elif nm == q or lp.endswith("/" + q):
                suffix.append(node)
            elif q in lp:
                contains.append(node)
        matches = exact + suffix + contains
        return matches[:limit]

    def get_game_brain(self) -> dict:
        clone_set = set((self.graph.get("dedup") or {}).get("canonicalMap") or {})
        lib_segs = {"packages", "_index", "devpackages", "wallypackages", "node_modules"}
        call_counts = collections.Counter()
        call_callers = collections.defaultdict(set)
        for mc in self.module_calls:
            if mc["source"] in clone_set:
                continue
            tgt_node = self.nodes.get(mc["target"], {})
            segs = [s.lower() for s in tgt_node.get("pathSegments", [])]
            if any(s in lib_segs for s in segs):
                continue
            tgt = tgt_node.get("logicalPath", mc["target"])
            key = f"{tgt}.{mc['symbol']}"
            call_counts[key] += 1
            call_callers[key].add(mc["source"])
        top_symbols = [
            {"symbol": sym, "calls": cnt, "callers": len(call_callers[sym])}
            for sym, cnt in sorted(call_counts.items(), key=lambda kv: (-len(call_callers[kv[0]]), -kv[1], kv[0]))[:15]
        ]
        gameplay_hubs = [h for h in self.hubs if not h.get("isLibrary")]
        mech_counts = {
            "tags": len(self.mechanics.get("tags", {})),
            "attributes": len(self.mechanics.get("attributes", {})),
            "keybinds": len(self.mechanics.get("keybinds", {})),
            "loops": len(self.mechanics.get("loops", [])),
            "marketplaceIds": len(self.mechanics.get("marketplaceIds", {})),
            "gameplaySignals": len(self.mechanics.get("gameplaySignals", {})),
            "dataTables": len([t for t in self.mechanics.get("dataTables", []) if not t.get("isLibrary")]),
            "services": sorted(self.mechanics.get("services", {}).keys()),
        }
        return {
            "workspace": str(self.workspace),
            "stats": self.graph.get("stats", {}),
            "topHubs": (gameplay_hubs or self.hubs)[:12],
            "topRemotes": [
                {
                    "logicalPath": p["logicalPath"],
                    "className": p["className"],
                    "inferred": bool(p.get("inferred")),
                    "sends": len(p.get("sends", [])),
                    "listeners": len(p.get("listeners", [])),
                    "commands": p.get("commands", [])[:12],
                    "observedSamples": len(p.get("observedSamples", [])),
                }
                for p in self.protocol[:12]
            ],
            "topFlows": self.flows[:10],
            "topCalledSymbols": top_symbols,
            "mechanicsSummary": mech_counts,
            "gameContext": self.mechanics.get("gameContext"),
        }

    def get_remote_protocol(self, query: str = "", limit: int = 10) -> dict:
        q = query.strip().lower()
        matches = []
        for p in self.protocol:
            lp = p["logicalPath"].lower()
            cmds = " ".join(p.get("commands", [])).lower()
            if not q or q in lp or q in cmds:
                item = dict(p)
                # Enrich sender/listener script IDs with readable logical paths & code lines.
                edge_lines = {(e["source"], e["line"], e.get("api")): e.get("code", "") for e in self.edges_by_remote.get(p["id"], [])}
                item["sends"] = [
                    {
                        **s,
                        "scriptPath": self.nodes.get(s["script"], {}).get("logicalPath", s["script"]),
                        "readableFile": self.nodes.get(s["script"], {}).get("readableFile"),
                        "code": edge_lines.get((s["script"], s["line"], s["api"]), "").strip(),
                    }
                    for s in p.get("sends", [])[:25]
                ]
                item["listeners"] = [
                    {
                        **l,
                        "scriptPath": self.nodes.get(l["script"], {}).get("logicalPath", l["script"]),
                        "readableFile": self.nodes.get(l["script"], {}).get("readableFile"),
                        "code": edge_lines.get((l["script"], l["line"], l["api"]), "").strip(),
                    }
                    for l in p.get("listeners", [])[:25]
                ]
                matches.append(item)
                if len(matches) >= limit:
                    break
        # Also include matched remotes that have zero linked protocol entries so caller sees them.
        if q and not matches:
            for r in self.remotes:
                node = self.nodes.get(r["id"])
                if node and q in node["logicalPath"].lower():
                    matches.append({
                        "id": r["id"],
                        "logicalPath": node["logicalPath"],
                        "className": node["className"],
                        "server": r["server"],
                        "commands": [],
                        "sends": [],
                        "listeners": [],
                    })
                    if len(matches) >= limit:
                        break
        return {"query": query, "count": len(matches), "remotes": matches}

    def trace_dependencies(self, query: str, depth: int = 2) -> dict:
        depth = max(1, min(int(depth), 4))
        matched = self._match_scripts(query, limit=5)
        if not matched:
            return {"query": query, "found": False, "matches": []}
        root_node = matched[0]
        root_id = root_node["id"]

        def bfs(direction: str) -> list[dict]:
            visited = {root_id}
            frontier = collections.deque([(root_id, 0)])
            out = []
            while frontier:
                cur, d = frontier.popleft()
                if d >= depth:
                    continue
                an = self.scripts.get(cur, {})
                neighbors = (
                    sorted({e["target"] for e in an.get("requires", [])})
                    if direction == "downstream"
                    else list(an.get("requiredBy", []))
                )
                for nb in neighbors:
                    if nb not in visited and nb in self.nodes:
                        visited.add(nb)
                        nd = self.nodes[nb]
                        out.append({"hop": d + 1, "id": nb, "logicalPath": nd["logicalPath"], "className": nd["className"], "readableFile": nd.get("readableFile")})
                        frontier.append((nb, d + 1))
                        if len(out) >= 80:
                            return out
            return out

        an = self.scripts.get(root_id, {})
        calls_out = [
            {
                "target": self.nodes.get(mc["target"], {}).get("logicalPath", mc["target"]),
                "symbol": mc["symbol"],
                "line": mc["line"],
            }
            for mc in self.calls_by_source.get(root_id, [])[:40]
        ]
        calls_in = [
            {
                "caller": self.nodes.get(mc["source"], {}).get("logicalPath", mc["source"]),
                "symbol": mc["symbol"],
                "line": mc["line"],
            }
            for mc in self.calls_by_target.get(root_id, [])[:40]
        ]
        flow = next((f for f in self.flows if f["script"] == root_id), None)
        return {
            "found": True,
            "script": {
                "id": root_id,
                "logicalPath": root_node["logicalPath"],
                "className": root_node["className"],
                "readableFile": root_node.get("readableFile"),
                "parseStatus": an.get("parseStatus"),
                "exports": an.get("exports", []),
                "remotes": [
                    {
                        "remote": self.nodes.get(e["target"], {}).get("logicalPath", e["target"]),
                        "api": e.get("api"),
                        "mode": e.get("mode"),
                        "direction": e.get("direction"),
                        "line": e.get("line"),
                    }
                    for e in an.get("remotes", [])
                ],
            },
            "downstreamRequires": bfs("downstream"),
            "upstreamRequiredBy": bfs("upstream"),
            "moduleCallsOut": calls_out,
            "moduleCallsIn": calls_in,
            "flow": flow,
            "otherMatches": [m["logicalPath"] for m in matched[1:]],
        }

    def find_symbol(self, query: str, limit: int = 30) -> dict:
        q = query.strip().lower()
        if not q:
            return {"query": query, "exports": [], "calls": []}
        exports = []
        for sid, an in self.scripts.items():
            for fn in an.get("exports", []):
                if q in fn["name"].lower():
                    nd = self.nodes.get(sid, {})
                    exports.append({
                        "module": nd.get("logicalPath", sid),
                        "readableFile": nd.get("readableFile"),
                        "name": fn["name"],
                        "line": fn["line"],
                        "method": fn.get("method", False),
                    })
                    if len(exports) >= limit:
                        break
            if len(exports) >= limit:
                break
        calls = []
        for sym_lower, items in self.calls_by_symbol.items():
            if q in sym_lower:
                for mc in items:
                    calls.append({
                        "caller": self.nodes.get(mc["source"], {}).get("logicalPath", mc["source"]),
                        "targetModule": self.nodes.get(mc["target"], {}).get("logicalPath", mc["target"]),
                        "symbol": mc["symbol"],
                        "line": mc["line"],
                    })
                    if len(calls) >= limit:
                        break
            if len(calls) >= limit:
                break
        return {"query": query, "exports": exports, "calls": calls}

    def get_mechanics(self, category: str = "all", query: str = "", limit: int = 30) -> dict:
        cat = category.strip().lower() or "all"
        q = query.strip().lower()
        mech = self.mechanics
        out = {}

        def filter_map(mapping, map_name):
            items = []
            for k, uses in sorted(mapping.items(), key=lambda kv: (-len(kv[1]), kv[0])):
                if q and q not in k.lower():
                    continue
                enriched = []
                for u in uses[:10]:
                    if isinstance(u, dict):
                        sid = u.get("script")
                        enriched.append({**u, "scriptPath": self.nodes.get(sid, {}).get("logicalPath", sid)})
                    else:
                        enriched.append(self.nodes.get(u, {}).get("logicalPath", u))
                items.append({"name": k, "count": len(uses), "samples": enriched})
                if len(items) >= limit:
                    break
            out[map_name] = items

        if cat in {"all", "tags", "tag"}:
            filter_map(mech.get("tags", {}), "tags")
        if cat in {"all", "attributes", "attr", "attrs"}:
            filter_map(mech.get("attributes", {}), "attributes")
        if cat in {"all", "keybinds", "keys", "key", "input", "inputs"}:
            filter_map(mech.get("keybinds", {}), "keybinds")
        if cat in {"all", "signals", "gameplay", "gameplaysignals", "combat"}:
            filter_map(mech.get("gameplaySignals", {}), "gameplaySignals")
        if cat in {"all", "marketplace", "marketplaceids", "shop"}:
            filter_map(mech.get("marketplaceIds", {}), "marketplaceIds")
        if cat in {"all", "services", "service"}:
            filter_map(mech.get("services", {}), "services")
        if cat in {"all", "loops", "loop"}:
            loops = []
            for l in mech.get("loops", []):
                sp = self.nodes.get(l["script"], {}).get("logicalPath", l["script"])
                if q and q not in sp.lower() and q not in l.get("api", "").lower() and q not in l.get("label", "").lower():
                    continue
                loops.append({**l, "scriptPath": sp})
                if len(loops) >= limit:
                    break
            out["loops"] = loops
        if cat in {"all", "tables", "table", "datatables", "data"}:
            tables = []
            for t in mech.get("dataTables", []):
                hay = (t["logicalPath"] + " " + " ".join(t.get("sampleKeys", []))).lower()
                if q and q not in hay:
                    continue
                tables.append(t)
                if len(tables) >= limit:
                    break
            out["dataTables"] = tables
        if cat in {"all", "context", "gamecontext", "live"}:
            out["gameContext"] = mech.get("gameContext")
        return {"category": cat, "query": query, "results": out}

    def get_execution_flows(self, query: str = "", limit: int = 25) -> dict:
        q = query.strip().lower()
        hits = []
        for fl in self.flows:
            if q:
                hay = " ".join([
                    fl["logicalPath"],
                    *fl.get("triggers", []),
                    *fl.get("remotesSent", []),
                    *fl.get("remotesListened", []),
                    *fl.get("moduleCalls", []),
                    *fl.get("gameplaySignals", []),
                    *fl.get("attributes", []),
                ]).lower()
                if q not in hay:
                    continue
            hits.append(fl)
            if len(hits) >= limit:
                break
        return {"query": query, "count": len(hits), "flows": hits}

    def search_scripts(self, pattern: str, limit: int = 25, ignore_case: bool = True) -> dict:
        limit = max(1, min(int(limit), 100))
        flags = re.IGNORECASE if ignore_case else 0
        try:
            rx = re.compile(pattern, flags)
        except re.error as err:
            raise QueryError(f"Invalid regex pattern: {err}") from err
        hits = []
        for sid in sorted(self.scripts):
            node = self.nodes.get(sid)
            if not node or node.get("sourceMissing"):
                continue
            path = self._safe_readable_path(node.get("readableFile"))
            if path is None:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if not rx.search(text):
                continue
            lines = text.splitlines()
            body = lines[self.header_lines:]
            for idx, line in enumerate(body, 1):
                if rx.search(line):
                    an = self.scripts[sid]
                    hits.append({
                        "script": node["logicalPath"],
                        "readableFile": node["readableFile"],
                        "line": idx,
                        "text": line.strip()[:180],
                        "requiresCount": len(an.get("requires", [])),
                        "remotesCount": len(an.get("remotes", [])),
                    })
                    if len(hits) >= limit:
                        return {"pattern": pattern, "truncated": True, "count": len(hits), "matches": hits}
        return {"pattern": pattern, "truncated": False, "count": len(hits), "matches": hits}

    def read_script_lines(self, script_query: str, start_line: int = 1, end_line: int = 80) -> dict:
        matched = self._match_scripts(script_query, limit=5)
        if not matched:
            return {"query": script_query, "found": False, "error": "No matching script found"}
        node = matched[0]
        path = self._safe_readable_path(node.get("readableFile"))
        if path is None:
            return {"query": script_query, "found": False, "error": "Readable file unavailable"}
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        body = lines[self.header_lines:]
        total = len(body)
        start = max(1, int(start_line))
        end = min(total, max(start, min(int(end_line), start + MAX_SLICE_LINES - 1)))
        sliced = [f"{ln:5d}: {body[ln - 1]}" for ln in range(start, end + 1)]
        an = self.scripts.get(node["id"], {})
        return {
            "found": True,
            "logicalPath": node["logicalPath"],
            "className": node["className"],
            "readableFile": node["readableFile"],
            "totalLines": total,
            "startLine": start,
            "endLine": end,
            "exports": [fn["name"] for fn in an.get("exports", [])[:20]],
            "content": "\n".join(sliced),
            "otherMatches": [m["logicalPath"] for m in matched[1:]],
        }

    def get_feature_clusters(self, limit: int = 16) -> dict:
        """Group non-library, non-clone scripts into functional feature/domain clusters for rapid AI onboarding."""
        clone_set = set((self.graph.get("dedup") or {}).get("canonicalMap") or {})
        lib_segs = {"packages", "_index", "devpackages", "wallypackages", "node_modules", "roblox_packages"}
        clusters = collections.defaultdict(lambda: {"scripts": [], "modules": [], "entries": [], "remotes": set(), "hubScore": 0})
        for sid, an in self.scripts.items():
            if sid in clone_set:
                continue
            node = self.nodes.get(sid)
            if not node:
                continue
            segs = node.get("pathSegments") or []
            if any(s.lower() in lib_segs for s in segs):
                continue
            # Build a meaningful 2- or 3-segment feature domain key.
            if len(segs) >= 3 and segs[0] == "ReplicatedStorage" and segs[1] in {"Shared", "Mods", "Modules", "Systems", "Controllers"}:
                domain = f"{segs[0]}/{segs[1]}/{segs[2]}"
            elif len(segs) >= 2 and segs[0] in {"ReplicatedStorage", "StarterGui", "StarterPlayer", "ServerScriptService", "ServerStorage", "Workspace"}:
                domain = f"{segs[0]}/{segs[1]}"
            elif len(segs) >= 4 and segs[0] == "Players" and segs[2] in {"PlayerGui", "PlayerScripts"}:
                domain = f"{segs[2]}/{segs[3]}"
            else:
                domain = segs[0] if segs else "[detached]"
            c = clusters[domain]
            c["scripts"].append(node)
            if node["className"] == "ModuleScript":
                fan_in = len([x for x in an.get("requiredBy", []) if x not in clone_set])
                c["modules"].append((fan_in, node["logicalPath"], node.get("readableFile")))
                c["hubScore"] += fan_in
            else:
                c["entries"].append(node["logicalPath"])
            for rem_edge in an.get("remotes", []):
                tgt = self.nodes.get(rem_edge["target"])
                if tgt:
                    c["remotes"].add(tgt["logicalPath"])
        ranked = sorted(
            clusters.items(),
            key=lambda kv: (-(len(kv[1]["remotes"]) * 3 + kv[1]["hubScore"] + len(kv[1]["scripts"])), kv[0]),
        )[: max(1, int(limit))]
        out = []
        for domain, c in ranked:
            mods_sorted = sorted(c["modules"], key=lambda x: (-x[0], x[1]))
            out.append({
                "cluster": domain,
                "scriptCount": len(c["scripts"]),
                "entryScripts": sorted(c["entries"])[:8],
                "topModules": [{"logicalPath": lp, "fanIn": fi, "readableFile": rf} for fi, lp, rf in mods_sorted[:6]],
                "remotes": sorted(c["remotes"])[:10],
            })
        return {"clusterCount": len(out), "totalDomains": len(clusters), "clusters": out}

    def find_remote_callers_deep(self, query: str, depth: int = 3) -> dict:
        """Trace multi-hop transitive callers backwards from a Remote/Bindable up to UI/Input/Loop entrypoints."""
        q = query.strip().lower()
        if not q:
            return {"query": query, "found": False, "chains": []}
        depth = max(1, min(int(depth), 4))
        clone_set = set((self.graph.get("dedup") or {}).get("canonicalMap") or {})
        flow_by_script = {f["script"]: f for f in self.flows}
        matched_protos = [p for p in self.protocol if q in p["logicalPath"].lower() or q in " ".join(p.get("commands", [])).lower()][:5]
        if not matched_protos:
            return {"query": query, "found": False, "chains": []}
        results = []
        for p in matched_protos:
            direct_sends = [s for s in p.get("sends", []) if s["script"] not in clone_set]
            direct_ids = sorted({s["script"] for s in direct_sends})
            # BFS backwards through requiredBy to find entry scripts and intermediate hops.
            visited = set(direct_ids)
            frontier = collections.deque([(sid, 0, [self.nodes.get(sid, {}).get("logicalPath", sid)]) for sid in direct_ids])
            paths = []
            while frontier and len(paths) < 40:
                cur, hop, chain = frontier.popleft()
                node = self.nodes.get(cur, {})
                fl = flow_by_script.get(cur)
                if hop > 0 or node.get("className") != "ModuleScript" or (fl and fl.get("triggers")):
                    paths.append({
                        "hops": hop,
                        "entryScript": node.get("logicalPath", cur),
                        "className": node.get("className"),
                        "triggers": (fl or {}).get("triggers", [])[:6],
                        "callChain": list(reversed(chain)),
                    })
                if hop >= depth:
                    continue
                an = self.scripts.get(cur, {})
                for caller_id in an.get("requiredBy", []):
                    if caller_id in clone_set or caller_id in visited:
                        continue
                    visited.add(caller_id)
                    cpath = self.nodes.get(caller_id, {}).get("logicalPath", caller_id)
                    # Annotate called symbols from caller -> cur if statically known.
                    syms = sorted({mc["symbol"] for mc in self.calls_by_source.get(caller_id, []) if mc["target"] == cur})
                    label = f"{cpath} [{', '.join(syms[:3])}]" if syms else cpath
                    frontier.append((caller_id, hop + 1, chain + [label]))
            paths.sort(key=lambda x: (0 if x["triggers"] else 1, x["hops"], x["entryScript"]))
            results.append({
                "remote": p["logicalPath"],
                "className": p["className"],
                "inferred": bool(p.get("inferred")),
                "commands": p.get("commands", [])[:12],
                "directSenders": [self.nodes.get(sid, {}).get("logicalPath", sid) for sid in direct_ids[:15]],
                "transitiveCallers": paths[:25],
            })
        return {"query": query, "found": True, "count": len(results), "chains": results}

    def inspect_data_table(self, script_query: str, key_filter: str = "", limit: int = 30) -> dict:
        """Extract structured top-level key/value entries from a pure-data/config ModuleScript."""
        matched = self._match_scripts(script_query, limit=5)
        if not matched:
            return {"query": script_query, "found": False, "error": "No matching script found"}
        node = matched[0]
        path = self._safe_readable_path(node.get("readableFile"))
        if path is None:
            return {"query": script_query, "found": False, "error": "Readable file unavailable"}
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        body = lines[self.header_lines:]
        kf = key_filter.strip().lower()
        lim = max(1, min(int(limit), 80))
        entries = []
        # Detect top-level key assignments inside the returned/main table (indent depth 1: 4 spaces or 1 tab).
        key_pat = re.compile(r'^(?:\t|    )(?:\[\s*"([^"]+)"\s*\]|([A-Za-z_][A-Za-z0-9_]*))\s*=\s*(.+?)\s*,?\s*$')
        sub_pat = re.compile(r'^(?:\t\t|        )(?:\[\s*"([^"]+)"\s*\]|([A-Za-z_][A-Za-z0-9_]*))\s*=\s*([^,{}\r\n]{1,60})')
        i = 0
        total_lines = len(body)
        while i < total_lines:
            m = key_pat.match(body[i])
            if m:
                kname = m.group(1) or m.group(2)
                rhs = m.group(3).rstrip(";,")
                start_ln = i + 1
                fields = {}
                if rhs.startswith("{") and not rhs.endswith("}"):
                    # Collect immediate scalar sub-fields up to 40 lines ahead.
                    j = i + 1
                    while j < min(total_lines, i + 45):
                        if re.match(r'^(?:\t|    )\}', body[j]):
                            break
                        sm = sub_pat.match(body[j])
                        if sm and len(fields) < 12:
                            sk = sm.group(1) or sm.group(2)
                            sv = sm.group(3).strip().rstrip(";,")
                            fields[sk] = sv
                        j += 1
                    i = j
                if not kf or kf in kname.lower() or any(kf in f"{fk}={fv}".lower() for fk, fv in fields.items()):
                    rec = {"key": kname, "line": start_ln}
                    if fields:
                        rec["fields"] = fields
                    else:
                        rec["value"] = rhs[:100]
                    entries.append(rec)
                    if len(entries) >= lim:
                        break
            i += 1
        schema_rec = next((s for s in (self.graph.get("dataSchemas") or []) if s.get("id") == node["id"]), None)
        return {
            "found": True,
            "logicalPath": node["logicalPath"],
            "readableFile": node.get("readableFile"),
            "keyFilter": key_filter,
            "count": len(entries),
            "unionSchema": schema_rec.get("unionSchema") if schema_rec else None,
            "entries": entries,
            "otherMatches": [m["logicalPath"] for m in matched[1:]],
        }

    def get_state_bus(self, query: str = "", limit: int = 30) -> dict:
        """Query reactive Attribute & CollectionService Tag Writer -> Reader/Listener XREFs."""
        sbus = self.graph.get("stateBus") or {"attributes": [], "tags": []}
        q = query.strip().lower()
        lim = max(1, min(int(limit), 80))

        def _match(items):
            if not q:
                return items[:lim]
            out = []
            for item in items:
                if q in item["key"].lower():
                    out.append(item)
                    continue
                if any(
                    q in x.get("logicalPath", "").lower()
                    for bucket in ("writers", "readers", "listeners")
                    for x in item.get(bucket, [])
                ):
                    out.append(item)
            return out[:lim]

        attrs = _match(sbus.get("attributes") or [])
        tags = _match(sbus.get("tags") or [])
        return {
            "query": query,
            "attributeTotal": len(sbus.get("attributes") or []),
            "tagTotal": len(sbus.get("tags") or []),
            "crossScriptAttributes": sum(1 for a in (sbus.get("attributes") or []) if a.get("crossScriptBus")),
            "crossScriptTags": sum(1 for t in (sbus.get("tags") or []) if t.get("crossScriptBus")),
            "attributes": attrs,
            "tags": tags,
        }

    def get_classes(self, query: str = "", limit: int = 30) -> dict:
        """Query OOP Metatable Class Catalog (constructors, methods, fields, inheritance, callers)."""
        classes = self.graph.get("classes") or []
        q = query.strip().lower()
        lim = max(1, min(int(limit), 80))
        matched = []
        for c in classes:
            if not q:
                matched.append(c)
                continue
            if (
                q in c.get("name", "").lower()
                or q in (c.get("typeName") or "").lower()
                or q in c.get("logicalPath", "").lower()
                or any(q in m.get("name", "").lower() for m in c.get("methods", []))
                or any(q in f.lower() for f in c.get("fields", []))
            ):
                matched.append(c)
        return {
            "query": query,
            "totalClasses": len(classes),
            "gameplayClasses": sum(1 for c in classes if not c.get("isLibrary")),
            "count": len(matched[:lim]),
            "classes": matched[:lim],
        }

    def get_decompile_health(self, query: str = "", limit: int = 30) -> dict:
        """Audit decompilation coverage, provenance, and critical low-readability / fallback scripts."""
        health = self.graph.get("decompileHealth") or {}
        q = query.strip().lower()
        lim = max(1, min(int(limit), 80))
        missing = health.get("missingOrFallback") or []
        low = health.get("lowReadabilityCritical") or []
        if q:
            missing = [x for x in missing if q in x.get("logicalPath", "").lower() or q in x.get("provenance", "").lower()]
            low = [x for x in low if q in x.get("logicalPath", "").lower() or q in x.get("provenance", "").lower()]
        return {
            "uniqueScripts": health.get("uniqueScripts", 0),
            "averageReadability": health.get("averageReadability", 0.0),
            "totalAnonLocals": health.get("totalAnonLocals", 0),
            "provenanceCounts": health.get("provenanceCounts") or {},
            "missingOrFallbackCount": health.get("missingOrFallbackCount", 0),
            "missingOrFallback": missing[:lim],
            "lowReadabilityCritical": low[:lim],
        }

    def get_script_dossier(self, script_query: str) -> dict:
        """One-shot complete dossier for any script: provenance, deps, remotes, state bus, classes, outline."""
        matched = self._match_scripts(script_query, limit=5)
        if not matched:
            return {"query": script_query, "found": False, "error": "No matching script found"}
        node = matched[0]
        sid = node["id"]
        an = self.scripts.get(sid, {})
        health_map = (self.graph.get("decompileHealth") or {}).get("perScript") or {}
        hinfo = health_map.get(sid) or {}

        requires = [
            {"logicalPath": self.nodes.get(e["target"], {}).get("logicalPath", e["target"]), "line": e["line"]}
            for e in an.get("requires", [])
        ]
        required_by = [
            self.nodes.get(cid, {}).get("logicalPath", cid)
            for cid in an.get("requiredBy", [])[:25]
        ]
        remotes_sent = []
        remotes_listened = []
        for e in an.get("remotes", []):
            rec = {
                "remote": self.nodes.get(e["target"], {}).get("logicalPath", e["target"]),
                "api": e.get("api"),
                "direction": e.get("direction"),
                "line": e.get("line"),
            }
            if e.get("mode") == "send":
                remotes_sent.append(rec)
            elif e.get("mode") in {"listen", "handler"}:
                remotes_listened.append(rec)

        # Gather state bus touches for this script
        sbus = self.graph.get("stateBus") or {"attributes": [], "tags": []}
        attrs_touched = []
        for item in sbus.get("attributes") or []:
            for role in ("writers", "readers", "listeners"):
                for hit in item.get(role, []):
                    if hit.get("script") == sid:
                        attrs_touched.append({"key": item["key"], "role": role[:-1], "api": hit.get("api"), "line": hit.get("line")})
        tags_touched = []
        for item in sbus.get("tags") or []:
            for role in ("writers", "readers", "listeners"):
                for hit in item.get(role, []):
                    if hit.get("script") == sid:
                        tags_touched.append({"key": item["key"], "role": role[:-1], "api": hit.get("api"), "line": hit.get("line")})

        defined_classes = [c for c in (self.graph.get("classes") or []) if c.get("script") == sid]

        # Extract compact function outline from readable file
        fn_outline = []
        path = self._safe_readable_path(node.get("readableFile"))
        if path is not None:
            body = path.read_text(encoding="utf-8", errors="replace").splitlines()[self.header_lines:]
            fn_re = re.compile(r"^\s*(?:local\s+)?function\s+([A-Za-z_][A-Za-z0-9_.:]*)\s*\(([^)\r\n]{0,100})\)")
            for idx, line in enumerate(body, 1):
                m = fn_re.match(line)
                if m and len(fn_outline) < 50:
                    fn_outline.append({"name": m.group(1), "params": m.group(2).strip(), "line": idx})

        pitfall_rec = next((p for p in (self.graph.get("pitfalls") or []) if p.get("id") == sid), None)
        return {
            "found": True,
            "id": sid,
            "logicalPath": node["logicalPath"],
            "className": node.get("className"),
            "readableFile": node.get("readableFile"),
            "context": hinfo.get("context"),
            "executionContext": an.get("executionContext"),
            "isLibrary": hinfo.get("isLibrary"),
            "health": {
                "provenance": hinfo.get("provenance"),
                "readabilityScore": hinfo.get("readabilityScore"),
                "lineCount": hinfo.get("lineCount"),
                "anonLocals": hinfo.get("anonLocals"),
            },
            "pitfalls": pitfall_rec,
            "exportsStatus": an.get("exportsStatus"),
            "exports": an.get("exports", [])[:40],
            "requires": requires[:30],
            "requiredByCount": len(an.get("requiredBy", [])),
            "requiredBy": required_by,
            "remotesSent": remotes_sent[:30],
            "remotesListened": remotes_listened[:30],
            "attributes": attrs_touched[:30],
            "tags": tags_touched[:30],
            "classes": defined_classes,
            "functionOutline": fn_outline,
            "otherMatches": [m["logicalPath"] for m in matched[1:]],
        }

    def _typed_graph(self) -> TypedGraph:
        tg = getattr(self, "_cached_typed_graph", None)
        if tg is None:
            tg = TypedGraph(self.graph)
            self._cached_typed_graph = tg
        return tg

    def render_subgraph(
        self,
        query: str,
        depth: int = 2,
        fmt: str = "compact",
        max_nodes: int = 24,
        include_libraries: bool = False,
    ) -> dict:
        return self._typed_graph().render_subgraph(query, depth, fmt, max_nodes, include_libraries)

    def find_shortest_path(
        self,
        src_query: str,
        dst_query: str,
        max_hops: int = 6,
        undirected: bool = False,
    ) -> dict:
        return self._typed_graph().find_shortest_path(src_query, dst_query, max_hops, undirected)

    def analyze_impact(
        self,
        query: str,
        depth: int = 3,
        direction: str = "both",
        include_libraries: bool = False,
    ) -> dict:
        return self._typed_graph().analyze_impact(query, depth, direction, include_libraries)

    def get_ui_map(self, query: str = "", limit: int = 30) -> dict:
        """Query ScreenGui -> Button -> Script -> Remote hierarchy."""
        ui_map = self.graph.get("uiMap") or []
        q = query.strip().lower()
        lim = max(1, min(int(limit), 80))
        matched = []
        for g in ui_map:
            if not q:
                matched.append(g)
                continue
            if (
                q in g.get("screenGui", "").lower()
                or any(q in r.lower() for r in g.get("remotesSent", []))
                or any(q in b.lower() for b in g.get("staticButtons", []))
                or any(q in (b.get("name", "") + " " + b.get("text", "")).lower() for b in g.get("liveButtons", []))
                or any(q in sc.get("logicalPath", "").lower() for sc in g.get("scripts", []))
            ):
                matched.append(g)
        return {
            "query": query,
            "screenGuiTotal": len(ui_map),
            "count": len(matched[:lim]),
            "screenGuis": matched[:lim],
        }

    def get_update_diff(self, old_workspace: str = "", as_markdown: bool = False) -> dict:
        """Compute semantic game update diff against an older converted workspace."""
        if not old_workspace.strip():
            # Fallback to current workspace's built-in CHANGES snapshot summary
            changes = self.graph.get("changes") or []
            return {
                "mode": "embedded-changes",
                "comparisonProvided": bool(self.graph.get("comparisonProvided")),
                "changeCount": len(changes),
                "changes": changes[:60],
            }
        diff = semantic_diff_workspaces(old_workspace, self.workspace)
        if as_markdown:
            diff["markdown"] = format_diff_markdown(diff)
        return diff


