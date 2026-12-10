"""Sub-second CLI query dispatcher and entrypoint."""
from __future__ import annotations
import json
from pathlib import Path
import sys
from .diff_engine import format_diff_markdown, semantic_diff_workspaces
from .index import GameRefIndex, QueryError
from .mcp import serve_mcp

def run_cli_query(workspace: str | Path, subargs: list[str]) -> int:
    compact = False
    as_md = False
    filtered = []
    for arg in subargs:
        if arg == "--compact":
            compact = True
        elif arg == "--md":
            as_md = True
        else:
            filtered.append(arg)
    subargs = filtered
    if not subargs or subargs[0] in {"-h", "--help", "help"}:
        print(
            "Commands: overview | surface [domain] [filter] [limit] | clusters [limit] | graph <target> [depth] [compact|mermaid|json] [max_nodes] | "
            "path <from> <to> [max_hops] | impact <target> [depth] [both|upstream|downstream] | "
            "uimap [filter] [limit] | diff <old-workspace> [--md] | "
            "remote [filter] | callers <remote> [depth] | trace <script> [depth] | symbol <name> | "
            "mechanic [category] [filter] | flows [filter] | statebus [filter] [limit] | classes [filter] [limit] | "
            "dossier <script> | health [filter] | table <module> [key-filter] [limit] | search <regex> [limit] | "
            "slice <script> [start] [end] [--compact]"
        )
        return 0
    index = GameRefIndex(workspace, fast=True)
    cmd = subargs[0].lower()
    rest = subargs[1:]
    if cmd in {"overview", "brain", "game-brain"}:
        out = index.get_game_brain()
    elif cmd in {"surface", "action", "actions", "controls"}:
        dom = rest[0] if rest else ""
        flt = rest[1] if len(rest) > 1 else ""
        lim = int(rest[2]) if len(rest) > 2 else 30
        out = index.get_interaction_surface(dom, flt, lim)
    elif cmd in {"cluster", "clusters", "features"}:
        out = index.get_feature_clusters(int(rest[0]) if rest else 16)
    elif cmd in {"graph", "subgraph", "mermaid"}:
        if not rest:
            raise QueryError("graph requires a script, remote, attribute, or tag substring")
        depth = int(rest[1]) if len(rest) > 1 else 2
        fmt = rest[2] if len(rest) > 2 else ("mermaid" if cmd == "mermaid" else "compact")
        max_n = int(rest[3]) if len(rest) > 3 else 24
        out = index.render_subgraph(rest[0], depth, fmt, max_n)
    elif cmd in {"path", "shortest-path", "route"}:
        if len(rest) < 2:
            raise QueryError("path requires <source> and <target> substrings")
        out = index.find_shortest_path(rest[0], rest[1], int(rest[2]) if len(rest) > 2 else 6)
    elif cmd in {"impact", "blast", "radius"}:
        if not rest:
            raise QueryError("impact requires a script, remote, attribute, or tag substring")
        depth = int(rest[1]) if len(rest) > 1 else 3
        direction = rest[2] if len(rest) > 2 else "both"
        out = index.analyze_impact(rest[0], depth, direction)
    elif cmd in {"uimap", "ui", "gui"}:
        out = index.get_ui_map(rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 30)
    elif cmd in {"diff", "update-diff"}:
        if not rest:
            out = index.get_update_diff("", as_md)
        else:
            out = semantic_diff_workspaces(rest[0], workspace)
            if as_md:
                print(format_diff_markdown(out))
                return 0
    elif cmd in {"remote", "remotes", "protocol"}:
        out = index.get_remote_protocol(rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 10)
    elif cmd in {"callers", "deep-callers", "chain"}:
        if not rest:
            raise QueryError("callers requires a remote/bindable name or path substring")
        out = index.find_remote_callers_deep(rest[0], int(rest[1]) if len(rest) > 1 else 3)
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
    elif cmd in {"statebus", "bus", "state"}:
        out = index.get_state_bus(rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 30)
    elif cmd in {"class", "classes", "oop"}:
        out = index.get_classes(rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 30)
    elif cmd in {"dossier", "info", "script"}:
        if not rest:
            raise QueryError("dossier requires a script name or path substring")
        out = index.get_script_dossier(rest[0])
    elif cmd in {"health", "audit", "quality"}:
        out = index.get_decompile_health(rest[0] if rest else "", int(rest[1]) if len(rest) > 1 else 30)
    elif cmd in {"table", "data", "db"}:
        if not rest:
            raise QueryError("table requires a ModuleScript name or path substring")
        flt = rest[1] if len(rest) > 1 else ""
        lim = int(rest[2]) if len(rest) > 2 else 30
        out = index.inspect_data_table(rest[0], flt, lim)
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
    if compact:
        print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    else:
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


