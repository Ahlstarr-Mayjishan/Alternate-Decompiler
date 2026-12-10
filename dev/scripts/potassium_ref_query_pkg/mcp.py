"""Zero-dependency Stdio MCP Server (JSON-RPC 2.0, newline & Content-Length framing)."""
from __future__ import annotations
import json
from pathlib import Path
import sys
from .index import MCP_PROTOCOL_VERSION, VERSION, GameRefIndex, QueryError

_ALL_TOOLS = [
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
    {
        "name": "get_feature_clusters",
        "description": "Group non-library, non-clone game scripts into functional feature/subsystem clusters (Combat, Inventory, Shop, UI, Boss, etc.) with entry scripts, core modules, and active remotes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Max clusters to return (default 16).", "default": 16},
            },
        },
    },
    {
        "name": "find_remote_callers_deep",
        "description": "Trace multi-hop transitive callers backwards (up to 4 hops) from a Remote/Bindable through intermediate modules all the way to UI/Input/Loop entry scripts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Remote/Bindable path, name, or command substring."},
                "depth": {"type": "integer", "description": "Max upstream hop depth 1..4 (default 3).", "default": 3},
            },
            "required": ["query"],
        },
    },
    {
        "name": "inspect_data_table",
        "description": "Extract structured top-level key/value entries and scalar fields directly from a pure-data/config ModuleScript (e.g. ItemDatabase, StatusEffectDatabase, Skins) without reading thousands of raw lines.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "ModuleScript name or logicalPath substring."},
                "key_filter": {"type": "string", "description": "Optional case-insensitive substring filter on keys or scalar fields.", "default": ""},
                "limit": {"type": "integer", "description": "Max entries to return (default 30, max 80).", "default": 30},
            },
            "required": ["script"],
        },
    },
    {
        "name": "get_state_bus",
        "description": "Query the reactive State Bus XREF matrix linking Writers (SetAttribute/AddTag) -> Readers (GetAttribute/HasTag) and Listeners (GetAttributeChangedSignal/GetInstanceAddedSignal) across scripts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional attribute/tag key or script path substring filter.", "default": ""},
                "limit": {"type": "integer", "description": "Max entries per category (default 30, max 80).", "default": 30},
            },
        },
    },
    {
        "name": "get_classes",
        "description": "Query the OOP Metatable Class Catalog (constructors, methods, fields, inheritance, and instantiating scripts) recovered from .__index / setmetatable patterns.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional class name, __type, method, field, or script substring filter.", "default": ""},
                "limit": {"type": "integer", "description": "Max classes to return (default 30, max 80).", "default": 30},
            },
        },
    },
    {
        "name": "get_script_dossier",
        "description": "Return a one-shot complete dossier for any script: context (client/server/shared), decompiler provenance & readability score, dependencies, remotes sent/listened, attributes/tags touched, OOP classes, and function outline.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "Script name or logicalPath substring."},
            },
            "required": ["script"],
        },
    },
    {
        "name": "get_decompile_health",
        "description": "Audit decompilation coverage, provenance breakdown (native/Tovek/Pass-4/missing), anonymous variable density, and critical high-centrality scripts with low readability or fallback disassembly.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional path or provenance filter.", "default": ""},
                "limit": {"type": "integer", "description": "Max items per list (default 30, max 80).", "default": 30},
            },
        },
    },
    {
        "name": "render_subgraph",
        "description": "Draw a verified, token-minimal N-hop subgraph (compact 1-line arrows and syntax-safe Mermaid flowchart) around ANY Script, Remote/Bindable, Attribute, or Tag across require, remote, and state-bus edges.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Script, Remote, Attribute, or Tag name/path substring."},
                "depth": {"type": "integer", "description": "Neighborhood hop depth 1..4 (default 2).", "default": 2},
                "format": {"type": "string", "enum": ["compact", "mermaid", "json"], "description": "Output format (default 'compact' for lowest token usage).", "default": "compact"},
                "max_nodes": {"type": "integer", "description": "Max nodes to include (4..60, default 24).", "default": 24},
                "include_libraries": {"type": "boolean", "description": "Include Packages/React library nodes (default false).", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "find_shortest_path",
        "description": "Find the exact shortest causal/dependency path between ANY two entities (Script, Remote, Attribute, or Tag) across require, remote, and state-bus edges, with compact steps and syntax-safe Mermaid diagram.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Starting entity name or path substring."},
                "target": {"type": "string", "description": "Destination entity name or path substring."},
                "max_hops": {"type": "integer", "description": "Maximum hop budget 1..10 (default 6).", "default": 6},
                "undirected": {"type": "boolean", "description": "Allow traversing edges in either direction immediately (default false; auto-falls back if directed path missing).", "default": False},
            },
            "required": ["source", "target"],
        },
    },
    {
        "name": "analyze_impact",
        "description": "Compute exact upstream callers and downstream dependencies/remotes/state-bus blast radius for any Script, Remote, Attribute, or Tag, layered by hop distance with a compact Mermaid diagram.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Target Script, Remote, Attribute, or Tag substring."},
                "depth": {"type": "integer", "description": "Max hop depth 1..5 (default 3).", "default": 3},
                "direction": {"type": "string", "enum": ["both", "upstream", "downstream"], "description": "Impact direction (default 'both').", "default": "both"},
                "include_libraries": {"type": "boolean", "description": "Include Packages/ library nodes (default false).", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_ui_map",
        "description": "Query the ScreenGui -> Button -> Handler Script -> Outbound Remote map (fusing static StarterGui/PlayerGui scripts with live captured uiButtons).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional ScreenGui, button label, script, or remote substring filter.", "default": ""},
                "limit": {"type": "integer", "description": "Max ScreenGuis to return (default 30, max 80).", "default": 30},
            },
        },
    },
    {
        "name": "get_update_diff",
        "description": "Compute a semantic game update diff against an older converted workspace: added/removed Remotes & commands, State Bus Attributes/Tags, OOP Class method changes, and Data/Balance Table field diffs (e.g. Damage 55 -> 62).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "old_workspace": {"type": "string", "description": "Path to older converted workspace (leave empty to read embedded CHANGES snapshot).", "default": ""},
                "as_markdown": {"type": "boolean", "description": "Include formatted Markdown report string (default false).", "default": False},
            },
        },
    },
    {
        "name": "get_packet_protocol",
        "description": "Binary packet protocol (Family #6: Blink/ByteNet/Zap/custom buffer codecs): PacketID -> event name -> direction C->S / S->C -> typed field schema, with the scripts that read or write it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional packet name, namespace or numeric id.", "default": ""},
                "direction": {"type": "string", "description": "Optional: C->S, S->C, both.", "default": ""},
                "limit": {"type": "integer", "description": "Max packets (default 30, max 80).", "default": 30},
            },
        },
    },
    {
        "name": "get_anti_cheat_map",
        "description": "Client/server integrity checks with script:line evidence: Kick, WalkSpeed/CFrame watchers, Heartbeat/dt watchdogs, debug.info/getfenv hook traps, cooldowns and nonces, plus server scripts that re-validate and the per-domain script counts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "kick | property-watch | property-compare | movement-delta | heartbeat-watchdog | time-delta | hook-trap | log-watch | instance-watch | rate-limit", "default": ""},
                "side": {"type": "string", "description": "client | server | shared", "default": ""},
                "query": {"type": "string", "description": "Optional evidence or script path substring.", "default": ""},
                "limit": {"type": "integer", "description": "Max findings (default 40, max 120).", "default": 40},
            },
        },
    },
    {
        "name": "get_interaction_surface",
        "description": "Query the AI Action & Control Surface: ready-to-call C->S remote entrypoints grouped by gameplay domain (Combat, Loot, Shop, Quest, Movement, Inventory) with live spy payloads and pitfall warnings, plus Input Keybinds -> Remotes, Frame/Tick loops, and Character/Humanoid/Camera physics mutators.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Optional domain filter (Combat, Loot, Shop, Quest, Movement, Inventory, UI, General, or all).", "default": ""},
                "query": {"type": "string", "description": "Optional remote, keybind, physics property, or script substring filter.", "default": ""},
                "limit": {"type": "integer", "description": "Max items per section (default 30, max 80).", "default": 30},
            },
        },
    },
]


_CONSOLIDATED = {
    "get_remote_protocol": "get_protocol(kind=remote)",
    "get_packet_protocol": "get_protocol(kind=packet)",
    "trace_dependencies": "trace(mode=dependencies)",
    "find_remote_callers_deep": "trace(mode=callers)",
    "analyze_impact": "trace(mode=impact)",
    "find_shortest_path": "trace(mode=path)",
    "find_symbol": "search(mode=symbol)",
    "search_scripts": "search(mode=text)",
    "get_script_dossier": "get_script(view=dossier)",
    "read_script_lines": "get_script(view=lines)",
}

_COMPOSITE_TOOLS = [
    {
        "name": "get_protocol",
        "description": "Network protocol lookup. kind=remote: RemoteEvent/Function/Bindable senders, argument shapes, commands, handlers, spy samples. kind=packet: binary buffer packets (Blink/ByteNet/Zap/custom) as PacketID -> event -> direction -> field schema.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["remote", "packet"], "default": "remote"},
                "query": {"type": "string", "description": "Remote/command substring, or packet name/namespace/id.", "default": ""},
                "direction": {"type": "string", "description": "kind=packet only: C->S, S->C, both.", "default": ""},
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "trace",
        "description": "Graph tracing. mode=dependencies: N-hop requires/requiredBy. mode=callers: deep remote callers. mode=impact: blast radius of changing a script. mode=path: shortest path from query to target.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["dependencies", "callers", "impact", "path"], "default": "dependencies"},
                "query": {"type": "string", "description": "Script/remote name, logical path or id (source for mode=path)."},
                "target": {"type": "string", "description": "mode=path only: destination.", "default": ""},
                "depth": {"type": "integer", "default": 2},
                "direction": {"type": "string", "description": "mode=impact: upstream | downstream | both.", "default": "both"},
                "max_hops": {"type": "integer", "default": 6},
                "undirected": {"type": "boolean", "default": False},
                "include_libraries": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search",
        "description": "Find code. mode=symbol: exported function/module symbols by name. mode=text: regex/text search over readable scripts with line hits.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["symbol", "text"], "default": "symbol"},
                "query": {"type": "string", "description": "Symbol name, or pattern for mode=text."},
                "limit": {"type": "integer", "default": 25},
                "ignore_case": {"type": "boolean", "default": True},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_script",
        "description": "One script. view=dossier: structured summary (requires, remotes, exports, health, domain). view=lines: exact source line range.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {"type": "string", "enum": ["dossier", "lines"], "default": "dossier"},
                "query": {"type": "string", "description": "Script name, logical path or id."},
                "start_line": {"type": "integer", "default": 1},
                "end_line": {"type": "integer", "default": 80},
            },
            "required": ["query"],
        },
    },
]

# Visible tools: everything not folded into a composite, plus the composites. Folded names stay callable (deprecated aliases).
MCP_TOOLS = [t for t in _ALL_TOOLS if t["name"] not in _CONSOLIDATED] + _COMPOSITE_TOOLS


def _dispatch_tool(index: GameRefIndex, name: str, args: dict) -> dict:
    if name == "get_protocol":
        if str(args.get("kind", "remote")) == "packet":
            return _dispatch_legacy(index, "get_packet_protocol", {"query": args.get("query", ""), "direction": args.get("direction", ""), "limit": args.get("limit", 30)})
        return _dispatch_legacy(index, "get_remote_protocol", {"query": args.get("query", ""), "limit": args.get("limit", 10)})
    if name == "trace":
        mode = str(args.get("mode", "dependencies"))
        query = args.get("query", "")
        if mode == "callers":
            return _dispatch_legacy(index, "find_remote_callers_deep", {"query": query, "depth": args.get("depth", 3)})
        if mode == "impact":
            return _dispatch_legacy(index, "analyze_impact", {"query": query, "depth": args.get("depth", 3), "direction": args.get("direction", "both"), "include_libraries": args.get("include_libraries", False)})
        if mode == "path":
            return _dispatch_legacy(index, "find_shortest_path", {"source": query, "target": args.get("target", ""), "max_hops": args.get("max_hops", 6), "undirected": args.get("undirected", False)})
        if mode != "dependencies":
            raise QueryError(f"Unknown trace mode: {mode}")
        return _dispatch_legacy(index, "trace_dependencies", {"query": query, "depth": args.get("depth", 2)})
    if name == "search":
        mode = str(args.get("mode", "symbol"))
        if mode == "text":
            return _dispatch_legacy(index, "search_scripts", {"pattern": args.get("query", ""), "limit": args.get("limit", 25), "ignore_case": args.get("ignore_case", True)})
        if mode != "symbol":
            raise QueryError(f"Unknown search mode: {mode}")
        return _dispatch_legacy(index, "find_symbol", {"query": args.get("query", ""), "limit": args.get("limit", 30)})
    if name == "get_script":
        view = str(args.get("view", "dossier"))
        if view == "lines":
            return _dispatch_legacy(index, "read_script_lines", {"script": args.get("query", ""), "start_line": args.get("start_line", 1), "end_line": args.get("end_line", 80)})
        if view != "dossier":
            raise QueryError(f"Unknown get_script view: {view}")
        return _dispatch_legacy(index, "get_script_dossier", {"script": args.get("query", "")})
    return _dispatch_legacy(index, name, args)


def _dispatch_legacy(index: GameRefIndex, name: str, args: dict) -> dict:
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
    if name == "get_feature_clusters":
        return index.get_feature_clusters(int(args.get("limit", 16)))
    if name == "find_remote_callers_deep":
        return index.find_remote_callers_deep(str(args.get("query", "")), int(args.get("depth", 3)))
    if name == "inspect_data_table":
        return index.inspect_data_table(str(args.get("script", "")), str(args.get("key_filter", "")), int(args.get("limit", 30)))
    if name == "get_state_bus":
        return index.get_state_bus(str(args.get("query", "")), int(args.get("limit", 30)))
    if name == "get_classes":
        return index.get_classes(str(args.get("query", "")), int(args.get("limit", 30)))
    if name == "get_script_dossier":
        return index.get_script_dossier(str(args.get("script", "")))
    if name == "get_decompile_health":
        return index.get_decompile_health(str(args.get("query", "")), int(args.get("limit", 30)))
    if name == "render_subgraph":
        return index.render_subgraph(
            str(args.get("query", "")),
            int(args.get("depth", 2)),
            str(args.get("format", "compact")),
            int(args.get("max_nodes", 24)),
            bool(args.get("include_libraries", False)),
        )
    if name == "find_shortest_path":
        return index.find_shortest_path(
            str(args.get("source", "")),
            str(args.get("target", "")),
            int(args.get("max_hops", 6)),
            bool(args.get("undirected", False)),
        )
    if name == "analyze_impact":
        return index.analyze_impact(
            str(args.get("query", "")),
            int(args.get("depth", 3)),
            str(args.get("direction", "both")),
            bool(args.get("include_libraries", False)),
        )
    if name == "get_ui_map":
        return index.get_ui_map(str(args.get("query", "")), int(args.get("limit", 30)))
    if name == "get_update_diff":
        return index.get_update_diff(str(args.get("old_workspace", "")), bool(args.get("as_markdown", False)))
    if name == "get_interaction_surface":
        return index.get_interaction_surface(str(args.get("domain", "")), str(args.get("query", "")), int(args.get("limit", 30)))
    if name == "get_packet_protocol":
        return index.get_packet_protocol(str(args.get("query", "")), str(args.get("direction", "")), int(args.get("limit", 30)))
    if name == "get_anti_cheat_map":
        return index.get_anti_cheat_map(
            str(args.get("category", "")), str(args.get("side", "")), str(args.get("query", "")), int(args.get("limit", 40))
        )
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
    doc_names = ("GAME-BRAIN.md", "INTERACTION-SURFACE.md", "GRAPHS.md", "UI-MAP.md", "DATA-SCHEMAS.md", "WORLD-TREE.md", "UI-TREE.md", "FLOWS.md", "PROTOCOL.md", "STATE-BUS.md", "CLASSES.md", "MECHANICS.md", "REMOTES.md", "INDEX.md", "AGENT-QUICKSTART.md")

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
                # Use compact JSON encoding to minimize LLM token consumption per MCP tool call.
                result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}], "isError": False}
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


