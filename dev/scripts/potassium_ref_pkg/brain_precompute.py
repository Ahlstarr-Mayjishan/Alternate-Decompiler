"""Summaries the analyzer precomputes into graph.json / query.sqlite so the MCP brain does not rebuild them per call.

Both functions read only the finished (privacy-scrubbed) graph dict, so the query side can recompute the same result
for workspaces exported before these keys existed. Keep this file byte-identical in potassium_ref_pkg/ and
potassium_ref_query_pkg/: the two packages ship separately, tests/reference_analysis.py pins them equal.
"""
from __future__ import annotations
import collections

from .feature_map import build_features

LIB_SEGMENTS = {"packages", "_index", "devpackages", "wallypackages", "node_modules", "roblox_packages"}
MAX_CLUSTERS = 100
MAX_SYMBOLS = 15


def _clone_set(graph: dict) -> set:
    return set((graph.get("dedup") or {}).get("canonicalMap") or {})


def _nodes_by_id(graph: dict) -> dict:
    return {n["id"]: n for n in graph.get("nodes", [])}


def feature_clusters(graph: dict, nodes: dict | None = None, limit: int = MAX_CLUSTERS) -> dict:
    """Group non-library, non-clone scripts into feature/domain clusters, ranked by remotes, module fan-in and size."""
    nodes = _nodes_by_id(graph) if nodes is None else nodes
    clone_set = _clone_set(graph)
    clusters = collections.defaultdict(lambda: {"scripts": [], "modules": [], "entries": [], "remotes": set(), "hubScore": 0})
    for sid, an in (graph.get("scripts") or {}).items():
        if sid in clone_set:
            continue
        node = nodes.get(sid)
        if not node:
            continue
        segs = node.get("pathSegments") or []
        if any(s.lower() in LIB_SEGMENTS for s in segs):
            continue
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
            tgt = nodes.get(rem_edge["target"])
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


def top_called_symbols(graph: dict, nodes: dict | None = None, limit: int = MAX_SYMBOLS) -> list:
    """Most-called non-library module symbols (by distinct callers, then calls), clones excluded."""
    nodes = _nodes_by_id(graph) if nodes is None else nodes
    clone_set = _clone_set(graph)
    call_counts = collections.Counter()
    call_callers = collections.defaultdict(set)
    for mc in graph.get("moduleCalls") or []:
        if mc["source"] in clone_set:
            continue
        tgt_node = nodes.get(mc["target"], {})
        segs = [s.lower() for s in tgt_node.get("pathSegments", [])]
        if any(s in LIB_SEGMENTS - {"roblox_packages"} for s in segs):  # same filter the brain always used
            continue
        key = f"{tgt_node.get('logicalPath', mc['target'])}.{mc['symbol']}"
        call_counts[key] += 1
        call_callers[key].add(mc["source"])
    return [
        {"symbol": sym, "calls": cnt, "callers": len(call_callers[sym])}
        for sym, cnt in sorted(call_counts.items(), key=lambda kv: (-len(call_callers[kv[0]]), -kv[1], kv[0]))[:limit]
    ]


def precompute(graph: dict) -> dict:
    """Add `featureClusters`, `topCalledSymbols` and named `features` to the finished graph and return it."""
    nodes = _nodes_by_id(graph)
    graph["featureClusters"] = feature_clusters(graph, nodes)
    graph["topCalledSymbols"] = top_called_symbols(graph, nodes)
    graph["features"] = build_features(graph)
    return graph
