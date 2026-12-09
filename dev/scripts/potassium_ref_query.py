#!/usr/bin/env python3
"""Zero-dependency AI Query Engine & Stdio MCP Server for Potassium Rojo _ref workspaces.

Python 3.11+, standard library only. Strictly read-only: never executes Luau or mutates files.
Usage:
  python potassium_ref_query.py query <workspace> <command> [args...]
  python potassium_ref_query.py mcp <workspace>
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import collections
import json
import os
from pathlib import Path
import re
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


MCP_TOOLS = [
    {
        "name": "get_game_brain",
        "description": "Get an executive architectural overview of the exported Roblox game: stats, PageRank core hub modules, top active remotes, execution flows, most-called symbols, mechanics counts, and live gameContext.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_remote_protocol",
        "description": "Inspect two-way RemoteEvent/RemoteFunction/Bindable protocols: senders, static argument shapes, literal action/command strings, handler parameter names, observed spy samples, and source lines.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional remote path, name, or command substring filter."},
                "limit": {"type": "integer", "description": "Max remotes to return (default 10).", "default": 10},
            },
        },
    },
    {
        "name": "trace_dependencies",
        "description": "Trace N-hop upstream (requiredBy) and downstream (requires) dependencies, cross-module function calls, remotes, exports, and execution flow for a script or ModuleScript.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Script name, logicalPath substring, or node ID."},
                "depth": {"type": "integer", "description": "BFS hop depth 1..4 (default 2).", "default": 2},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_mechanics",
        "description": "Query indexed game mechanics surfaces: CollectionService tags, runtime attributes, controls/keybinds, RunService loops, Marketplace IDs, gameplay/combat signals, core services, data tables, and live gameContext.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "all | tags | attributes | keybinds | loops | signals | marketplace | services | tables | context",
                    "default": "all",
                },
                "query": {"type": "string", "description": "Optional substring filter."},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
    {
        "name": "get_execution_flows",
        "description": "Query end-to-end execution flows linking Input/UI/Loop triggers to scripts, outbound Remotes, cross-module function calls, attributes, and gameplay signals.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional filter by script, trigger, remote, symbol, or signal."},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "find_symbol",
        "description": "Find ModuleScripts exporting a function/symbol and every static cross-module call site invoking it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Symbol name substring (case-insensitive)."},
                "limit": {"type": "integer", "default": 30},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_scripts",
        "description": "Regex search across all readable exported Luau scripts, returning original source line numbers and script paths.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regular expression pattern."},
                "limit": {"type": "integer", "default": 25},
                "ignore_case": {"type": "boolean", "default": True},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "read_script_lines",
        "description": "Read a specific range of original source lines (up to 250 lines) from an exported script by logical path or name.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "Script name or logicalPath substring."},
                "start_line": {"type": "integer", "default": 1},
                "end_line": {"type": "integer", "default": 80},
            },
            "required": ["script"],
        },
    },
]


def _dispatch_tool(index: GameRefIndex, name: str, args: dict) -> dict:
    if name == "get_game_brain":
        return index.get_game_brain()
    if name == "get_remote_protocol":
        return index.get_remote_protocol(str(args.get("query", "")), int(args.get("limit", 10)))
    if name == "trace_dependencies":
        return index.trace_dependencies(str(args.get("query", "")), int(args.get("depth", 2)))
    if name == "get_mechanics":
        return index.get_mechanics(str(args.get("category", "all")), str(args.get("query", "")), int(args.get("limit", 30)))
    if name == "get_execution_flows":
        return index.get_execution_flows(str(args.get("query", "")), int(args.get("limit", 25)))
    if name == "find_symbol":
        return index.find_symbol(str(args.get("query", "")), int(args.get("limit", 30)))
    if name == "search_scripts":
        return index.search_scripts(str(args.get("pattern", "")), int(args.get("limit", 25)), bool(args.get("ignore_case", True)))
    if name == "read_script_lines":
        return index.read_script_lines(str(args.get("script", "")), int(args.get("start_line", 1)), int(args.get("end_line", 80)))
    raise QueryError(f"Unknown tool: {name}")


def _read_mcp_message(stream) -> tuple[dict | None, str]:
    """Read one JSON-RPC message supporting both newline-delimited and Content-Length framing."""
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None, "jsonl"
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith(b"{"):
            return json.loads(stripped.decode("utf-8")), "jsonl"
        headers = {}
        line = raw_line
        while line and line.strip():
            decoded = line.decode("ascii", errors="replace")
            if ":" in decoded:
                k, v = decoded.split(":", 1)
                headers[k.strip().lower()] = v.strip()
            line = stream.readline()
        length = int(headers.get("content-length", "0"))
        if length <= 0:
            continue
        payload = stream.read(length)
        if not payload:
            return None, "lsp"
        return json.loads(payload.decode("utf-8")), "lsp"


def _write_mcp_message(stream, msg: dict, framing: str) -> None:
    encoded = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "lsp":
        stream.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_mcp(workspace: str | Path) -> int:
    index = GameRefIndex(workspace)
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    doc_names = ("GAME-BRAIN.md", "FLOWS.md", "PROTOCOL.md", "MECHANICS.md", "REMOTES.md", "INDEX.md", "AGENT-QUICKSTART.md")

    while True:
        try:
            req, framing = _read_mcp_message(stdin)
        except Exception as err:
            sys.stderr.write(f"MCP read error: {err}\n")
            sys.stderr.flush()
            return 1
        if req is None:
            return 0
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}
        if req_id is None:
            # JSON-RPC notification (no response expected).
            continue
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "potassium-rojo-ref", "version": VERSION},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": MCP_TOOLS}
            elif method == "tools/call":
                tname = params.get("name", "")
                targs = params.get("arguments") or {}
                data = _dispatch_tool(index, tname, targs)
                result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False}
            elif method == "resources/list":
                resources = []
                for dname in doc_names:
                    if (index.ref / dname).is_file():
                        resources.append({
                            "uri": f"ref:///{dname}",
                            "name": dname,
                            "mimeType": "text/markdown",
                        })
                result = {"resources": resources}
            elif method == "resources/read":
                uri = str(params.get("uri", ""))
                dname = uri.removeprefix("ref:///")
                if dname not in doc_names or not (index.ref / dname).is_file():
                    raise QueryError(f"Unknown resource: {uri}")
                text = (index.ref / dname).read_text(encoding="utf-8")
                result = {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}
            else:
                _write_mcp_message(stdout, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}, framing)
                continue
            _write_mcp_message(stdout, {"jsonrpc": "2.0", "id": req_id, "result": result}, framing)
        except Exception as err:
            if method == "tools/call":
                _write_mcp_message(stdout, {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": str(err)}], "isError": True}}, framing)
            else:
                _write_mcp_message(stdout, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(err)}}, framing)


def run_cli_query(workspace: str | Path, subargs: list[str]) -> int:
    if not subargs or subargs[0] in {"-h", "--help", "help"}:
        print(
            "Commands: overview | remote [filter] | trace <script> [depth] | symbol <name> | "
            "mechanic [category] [filter] | flows [filter] | search <regex> [limit] | slice <script> [start] [end]"
        )
        return 0
    index = GameRefIndex(workspace)
    cmd = subargs[0].lower()
    rest = subargs[1:]
    if cmd in {"overview", "brain", "game-brain"}:
        out = index.get_game_brain()
    elif cmd in {"remote", "remotes", "protocol"}:
        out = index.get_remote_protocol(rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 10)
    elif cmd == "trace":
        if not rest:
            raise QueryError("trace requires a script name or path substring")
        out = index.trace_dependencies(rest[0], int(rest[1]) if len(rest) > 1 else 2)
    elif cmd in {"symbol", "sym"}:
        if not rest:
            raise QueryError("symbol requires a function/export name substring")
        out = index.find_symbol(rest[0], int(rest[1]) if len(rest) > 1 else 30)
    elif cmd in {"mechanic", "mechanics"}:
        cat = rest[0] if rest else "all"
        flt = rest[1] if len(rest) > 1 else ""
        out = index.get_mechanics(cat, flt)
    elif cmd in {"flow", "flows"}:
        out = index.get_execution_flows(rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 25)
    elif cmd == "search":
        if not rest:
            raise QueryError("search requires a regex pattern")
        out = index.search_scripts(rest[0], int(rest[1]) if len(rest) > 1 else 25)
    elif cmd in {"slice", "read"}:
        if not rest:
            raise QueryError("slice requires a script name or path substring")
        start = int(rest[1]) if len(rest) > 1 else 1
        end = int(rest[2]) if len(rest) > 2 else start + 79
        out = index.read_script_lines(rest[0], start, end)
    else:
        raise QueryError(f"Unknown query command: {cmd}")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if len(args) < 2 or args[0] not in {"query", "mcp"}:
        sys.stderr.write("Usage:\n  potassium_ref_query.py query <workspace> <command> [args...]\n  potassium_ref_query.py mcp <workspace>\n")
        return 2
    mode, workspace = args[0], args[1]
    try:
        if mode == "mcp":
            return serve_mcp(workspace)
        return run_cli_query(workspace, args[2:])
    except (QueryError, OSError, ValueError) as err:
        sys.stderr.write(f"ERROR: {err}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
