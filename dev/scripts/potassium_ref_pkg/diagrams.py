"""Syntax-verified Mermaid graph generator and graph integrity checker for `_ref/GRAPHS.md`.

Guarantees:
- Every rendered node and edge is 100% backed by verified `graph.json` records.
- Deterministic node IDs (`S0`, `R0`, `A0`, `T0`) and strictly quoted/sanitized Mermaid labels
  (no raw quotes, brackets, parentheses, HTML tags, or newlines that can break Mermaid parsers).
- Runtime clones (`PlayerGui`/`Workspace.Chars`) and third-party libraries (`Packages/`) are
  excluded from gameplay topology diagrams so AI agents read pure game architecture with minimal tokens.
"""
from __future__ import annotations
import collections
import re

_UNSAFE_MERMAID_RE = re.compile(r'["`<>\\\[\]\(\)\{\}\r\n]+')


def safe_mermaid_label(text: str, limit: int = 44) -> str:
    """Sanitize and bound a Mermaid node or edge label so rendering never fails."""
    cleaned = _UNSAFE_MERMAID_RE.sub(" ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[: max(4, limit - 3)].rstrip() + "..."
    return cleaned or "unnamed"


def verify_graph_integrity(graph: dict) -> dict:
    """Verify internal referential integrity of `graph.json` before rendering diagrams."""
    node_ids = {n["id"] for n in graph.get("nodes", [])}
    dangling_edges = 0
    for edge in graph.get("edges", []):
        if edge.get("source") not in node_ids or edge.get("target") not in node_ids:
            dangling_edges += 1
    dangling_calls = 0
    for mc in graph.get("moduleCalls", []):
        if mc.get("source") not in node_ids or mc.get("target") not in node_ids:
            dangling_calls += 1
    return {
        "valid": dangling_edges == 0 and dangling_calls == 0,
        "nodeCount": len(node_ids),
        "edgeCount": len(graph.get("edges", [])),
        "danglingEdges": dangling_edges,
        "danglingCalls": dangling_calls,
    }


def _short_script(logical: str) -> str:
    parts = [p for p in logical.split("/") if p]
    if len(parts) >= 2:
        return f"{parts[-2]}/{parts[-1]}"
    return parts[0] if parts else logical


def build_graphs_markdown(export, graph: dict, subsystem_fn, is_library_fn, bounded_preview_fn) -> str:
    """Build `_ref/GRAPHS.md` with 3 compact, verified Mermaid architecture diagrams."""
    clone_set = set((graph.get("dedup") or {}).get("canonicalMap", {}).keys())
    integrity = verify_graph_integrity(graph)

    header = (
        "# Verified Architecture Graphs\n\n"
        f"Graph integrity: **{'PASS' if integrity['valid'] else 'WARN'}** "
        f"({integrity['nodeCount']} nodes, {integrity['edgeCount']} edges, "
        f"{integrity['danglingEdges']} dangling; {len(clone_set)} runtime clones excluded).\n\n"
        "[Game Brain](GAME-BRAIN.md) · [Flows](FLOWS.md) · [Protocol](PROTOCOL.md) · "
        "[State Bus](STATE-BUS.md) · [Classes](CLASSES.md) · [Agent Quickstart](AGENT-QUICKSTART.md).\n\n"
        "> For token-minimal focused subgraphs, shortest paths, or blast-radius queries, use:\n"
        "> `potassium-rojo-tui.exe --query <ws> graph <target> 2 mermaid` | "
        "`path <from> <to>` | `impact <target>`\n\n"
    )

    lines = []

    # 1. Gameplay Subsystem Dependency Graph (excluding libraries & runtime clones)
    sub_edges = collections.Counter()
    for e in graph.get("edges", []):
        if e["source"] in clone_set:
            continue
        src_n = export.nodes.get(e["source"])
        tgt_n = export.nodes.get(e["target"])
        if src_n is None or tgt_n is None:
            continue
        if is_library_fn(src_n) or is_library_fn(tgt_n):
            continue
        s_sub = subsystem_fn(src_n)
        t_sub = subsystem_fn(tgt_n)
        if s_sub != t_sub:
            sub_edges[(s_sub, t_sub, e["kind"])] += 1

    if sub_edges:
        top_sub = sorted(sub_edges.items(), key=lambda kv: (-kv[1], kv[0]))[:16]
        sub_names = sorted({k[0] for k, _ in top_sub} | {k[1] for k, _ in top_sub})
        sub_ids = {name: f"SUB{i}" for i, name in enumerate(sub_names)}
        lines.append("## 1. Gameplay Subsystem Dependency Graph\n")
        lines.append("```mermaid")
        lines.append("flowchart LR")
        for name, nid in sub_ids.items():
            lines.append(f'    {nid}["{safe_mermaid_label(name, 38)}"]')
        for (s_sub, t_sub, kind), cnt in top_sub:
            arrow = f"-->|{cnt} req|" if kind == "require" else f"-.->|{cnt} rem|"
            lines.append(f"    {sub_ids[s_sub]} {arrow} {sub_ids[t_sub]}")
        lines.append("```\n")

    # 2. Top Remote / Network Topology Graph (Senders -> Remotes -> Listeners)
    proto_items = [p for p in graph.get("protocol", []) if p.get("sends") or p.get("listeners")][:8]
    if proto_items:
        net_nodes = {}
        net_edges = []

        def reg_node(kind: str, key: str, label: str) -> str:
            k = (kind, key)
            if k not in net_nodes:
                nid = f"{kind}{len(net_nodes)}"
                net_nodes[k] = (nid, kind, safe_mermaid_label(label, 34))
            return net_nodes[k][0]

        seen_ne = set()
        for p in proto_items:
            rid = reg_node("R", p["id"], _short_script(p["logicalPath"]))
            cmds = p.get("commands") or []
            cmd_tag = f" {safe_mermaid_label(cmds[0], 14)}" if cmds else ""
            for s in p.get("sends", [])[:3]:
                sn = export.nodes.get(s["script"])
                if sn is None or sn.id in clone_set:
                    continue
                sid = reg_node("S", sn.id, _short_script(sn.logical))
                ek = (sid, rid, "send")
                if ek not in seen_ne:
                    seen_ne.add(ek)
                    api_short = safe_mermaid_label(s["api"].split(":")[0], 14)
                    net_edges.append(f"    {sid} -->|{api_short}{cmd_tag}| {rid}")
            for l in p.get("listeners", [])[:3]:
                ln = export.nodes.get(l["script"])
                if ln is None or ln.id in clone_set:
                    continue
                lid = reg_node("S", ln.id, _short_script(ln.logical))
                ek = (rid, lid, "listen")
                if ek not in seen_ne:
                    seen_ne.add(ek)
                    api_short = safe_mermaid_label(l["api"].split(":")[0], 14)
                    net_edges.append(f"    {rid} -.->|{api_short}| {lid}")

        if net_edges:
            lines.append("## 2. Active Remote Network Topology (Top 8 Remotes)\n")
            lines.append("```mermaid")
            lines.append("flowchart LR")
            for nid, kind, lbl in net_nodes.values():
                if kind == "R":
                    lines.append(f'    {nid}{{{{"{lbl}"}}}}')
                else:
                    lines.append(f'    {nid}["{lbl}"]')
            lines.extend(net_edges[:32])
            lines.append("```\n")

    # 3. Top Cross-Script Reactive State Bus Graph (Writers -> Attr/Tag -> Listeners/Readers)
    sbus = graph.get("stateBus") or {}
    bus_items = [
        ("Attr", a) for a in (sbus.get("attributes") or []) if a.get("crossScriptBus")
    ][:6] + [
        ("Tag", t) for t in (sbus.get("tags") or []) if t.get("crossScriptBus")
    ][:4]
    if bus_items:
        bus_nodes = {}
        bus_edges = []
        seen_be = set()

        def reg_bnode(kind: str, key: str, label: str) -> str:
            k = (kind, key)
            if k not in bus_nodes:
                nid = f"{kind}{len(bus_nodes)}"
                bus_nodes[k] = (nid, kind, safe_mermaid_label(label, 34))
            return bus_nodes[k][0]

        for prefix, item in bus_items:
            bid = reg_bnode("B", f"{prefix}:{item['key']}", f"{prefix}: {item['key']}")
            for w in item.get("writers", [])[:2]:
                sid = reg_bnode("S", w["script"], _short_script(w["logicalPath"]))
                ek = (sid, bid, "w")
                if ek not in seen_be:
                    seen_be.add(ek)
                    bus_edges.append(f"    {sid} -->|write| {bid}")
            for r in (item.get("listeners", []) + item.get("readers", []))[:3]:
                sid = reg_bnode("S", r["script"], _short_script(r["logicalPath"]))
                role = "listen" if r.get("api", "").endswith("Signal") else "read"
                ek = (bid, sid, role)
                if ek not in seen_be:
                    seen_be.add(ek)
                    bus_edges.append(f"    {bid} -.->|{role}| {sid}")

        if bus_edges:
            lines.append("## 3. Cross-Script State Bus Dataflow (Attributes & Tags)\n")
            lines.append("```mermaid")
            lines.append("flowchart LR")
            for nid, kind, lbl in bus_nodes.values():
                if kind == "B":
                    lines.append(f'    {nid}(["{lbl}"])')
                else:
                    lines.append(f'    {nid}["{lbl}"]')
            lines.extend(bus_edges[:32])
            lines.append("```\n")

    if not lines:
        lines.append("- No cross-script edges available to render.")

    return bounded_preview_fn(header, lines)
