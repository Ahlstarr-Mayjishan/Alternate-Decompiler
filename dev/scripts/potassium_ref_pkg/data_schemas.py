"""Auto Data/Config Module Union Schema extractor + Live WORLD-TREE / UI-TREE Markdown renderers.

- Extracts union field schemas (including nested sub-table fields like `Price = { Buy: number }`)
  and 2 representative sample entries for large Data/Config tables (`ItemDatabase`, `StatusEffectDatabase`, etc.).
- Renders `_ref/DATA-SCHEMAS.md`, `_ref/WORLD-TREE.md`, and `_ref/UI-TREE.md` within strict 10KB AI context budgets.
"""
from __future__ import annotations
from collections import OrderedDict
import re

_TOP_ENTRY_RE = re.compile(r'^(?:\t|    )(?:\[\s*"([^"]+)"\s*\]|([A-Za-z_][A-Za-z0-9_]*))\s*=\s*\{\s*$')
_SUB_TABLE_RE = re.compile(r'^(?:\t\t|        )(?:\[\s*"([^"]+)"\s*\]|([A-Za-z_][A-Za-z0-9_]*))\s*=\s*\{\s*$')
def _top_level_value(rhs: str) -> str:
    """Cut a field's right-hand side at the first `,`/`;`/`--` outside brackets and strings."""
    depth = 0
    quote = ""
    i = 0
    n = len(rhs)
    while i < n:
        ch = rhs[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth = max(0, depth - 1)
        elif depth == 0 and (ch in ",;" or rhs.startswith("--", i)):
            return rhs[:i].strip()
        i += 1
    return rhs.strip()


_SUB_FIELD_RE = re.compile(r'^(?:\t\t|        )(?:\[\s*"([^"]+)"\s*\]|([A-Za-z_][A-Za-z0-9_]*))\s*=\s*(.+)')
_NESTED_FIELD_RE = re.compile(r'^(?:\t\t\t|            )(?:\[\s*"([^"]+)"\s*\]|([A-Za-z_][A-Za-z0-9_]*))\s*=\s*(.+)')


def _infer_value_type(raw_rhs: str) -> str:
    s = raw_rhs.strip().rstrip(";,")
    if s in {"true", "false"}:
        return "boolean"
    if s == "nil":
        return "nil"
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return "string"
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return "number"
    if s.startswith("{"):
        return "table"
    for ctor in ("Vector3", "Vector2", "CFrame", "Color3", "UDim2", "NumberRange", "Enum"):
        if s.startswith(ctor + "."):
            return ctor
    return "any"


def extract_table_schema(text: str) -> dict | None:
    """Parse a Luau data table module into `{ entryCount, unionSchema, samples }`."""
    if not text:
        return None
    lines = text.splitlines()
    n = len(lines)
    union_fields: dict[str, set[str]] = {}
    nested_schemas: dict[str, dict[str, set[str]]] = {}
    samples: list[dict] = []
    entry_count = 0
    i = 0
    while i < n and entry_count < 300:
        m = _TOP_ENTRY_RE.match(lines[i])
        if m:
            entry_key = m.group(1) or m.group(2)
            entry_count += 1
            sample_fields: OrderedDict[str, object] = OrderedDict()
            j = i + 1
            nested_name: str | None = None
            while j < min(n, i + 72):
                if re.match(r"^(?:\t|    )\}", lines[j]):
                    break
                if nested_name is not None:
                    if re.match(r"^(?:\t\t|        )\}", lines[j]):
                        nested_name = None
                    else:
                        nm = _NESTED_FIELD_RE.match(lines[j])
                        if nm:
                            nk = nm.group(1) or nm.group(2)
                            nv = _top_level_value(nm.group(3))
                            nested_schemas.setdefault(nested_name, {}).setdefault(nk, set()).add(_infer_value_type(nv))
                            if len(samples) < 2 and isinstance(sample_fields.get(nested_name), dict) and len(sample_fields[nested_name]) < 8:
                                sample_fields[nested_name][nk] = nv[:36]
                    j += 1
                    continue
                tm = _SUB_TABLE_RE.match(lines[j])
                if tm:
                    nested_name = tm.group(1) or tm.group(2)
                    union_fields.setdefault(nested_name, set()).add("table")
                    if len(samples) < 2 and len(sample_fields) < 12:
                        sample_fields[nested_name] = {}
                else:
                    sm = _SUB_FIELD_RE.match(lines[j])
                    if sm:
                        fk = sm.group(1) or sm.group(2)
                        fv = _top_level_value(sm.group(3))
                        union_fields.setdefault(fk, set()).add(_infer_value_type(fv))
                        if len(samples) < 2 and len(sample_fields) < 12:
                            sample_fields[fk] = fv[:42]
                j += 1
            if len(samples) < 2 and sample_fields:
                samples.append({"key": entry_key, "fields": dict(sample_fields)})
            i = j
        i += 1
    if not union_fields:
        return None
    schema_out: dict[str, object] = {}
    for fk in sorted(union_fields)[:28]:
        if fk in nested_schemas and nested_schemas[fk]:
            sub_map = {nk: "|".join(sorted(nt)) for nk, nt in sorted(nested_schemas[fk].items())[:12]}
            schema_out[fk] = sub_map
        else:
            schema_out[fk] = "|".join(sorted(union_fields[fk]))
    return {
        "entryCount": entry_count,
        "unionSchema": schema_out,
        "samples": samples,
    }


def build_data_schemas(export, data_tables: list[dict]) -> list[dict]:
    """Compute union field schemas + 2 sample entries for top gameplay Data/Config modules."""
    out = []
    for dt in data_tables:
        if dt.get("isLibrary"):
            continue
        node = export.nodes.get(dt["id"])
        if node is None or node.missing:
            continue
        parsed = extract_table_schema(node.text)
        if not parsed:
            continue
        out.append({
            "id": dt["id"],
            "logicalPath": dt["logicalPath"],
            "readableFile": dt["readableFile"],
            "entries": dt.get("entries", parsed["entryCount"]),
            "unionSchema": parsed["unionSchema"],
            "samples": parsed["samples"],
        })
        if len(out) >= 24:
            break
    return out


def _fmt_schema(schema: dict) -> str:
    parts = []
    for k, v in list(schema.items())[:14]:
        if isinstance(v, dict):
            sub = ", ".join(f"{sk}: {sv}" for sk, sv in list(v.items())[:6])
            parts.append(f"{k}: {{ {sub} }}")
        else:
            parts.append(f"{k}: {v}")
    if len(schema) > 14:
        parts.append(f"+{len(schema) - 14} more")
    return "{ " + ", ".join(parts) + " }"


def render_data_schemas_markdown(schemas: list[dict], md_fn, quote_fn, shorten_path_fn, clean_fn, bounded_preview_fn) -> str:
    doc = (
        "# Data & Config Module Schemas\n\n"
        f"**{len(schemas)}** gameplay data tables profiled with union field schemas + 2 complete sample entries each "
        "(so agents never have to read 3,000-line tables to learn field names).\n\n"
        "[Game Brain](GAME-BRAIN.md) · [Mechanics](MECHANICS.md) · [Protocol](PROTOCOL.md) · [State Bus](STATE-BUS.md).\n\n"
    )
    lines = []
    for item in schemas[:18]:
        title = shorten_path_fn(item["logicalPath"], 58)
        lines.append(f"## [{md_fn(title)}]({quote_fn(item['readableFile'])}) ({item['entries']} entries)\n")
        lines.append(f"- **Schema**: `{md_fn(clean_fn(_fmt_schema(item['unionSchema']), 220))}`")
        for s in item.get("samples", [])[:2]:
            fparts = []
            for fk, fv in list(s["fields"].items())[:8]:
                if isinstance(fv, dict):
                    sub = ", ".join(f"{sk}={sv}" for sk, sv in list(fv.items())[:4])
                    fparts.append(f"{fk}={{{sub}}}")
                else:
                    fparts.append(f"{fk}={fv}")
            lines.append(f"- **Sample `{md_fn(clean_fn(s['key'], 36))}`**: `{md_fn(clean_fn(', '.join(fparts), 180))}`")
        lines.append("")
    if not lines:
        lines.append("No structured multi-entry gameplay data tables were detected.\n")
    return bounded_preview_fn(doc, lines)


def _render_tree_lines(nodes: list[dict], clean_fn, md_fn, is_ui: bool) -> list[str]:
    lines: list[str] = []

    def walk(node: dict, depth: int) -> None:
        indent = "  " * depth
        cls = node.get("className", "Instance")
        nm = clean_fn(node.get("name", "?"), 36)
        tags = [cls]
        if node.get("groupCount", 1) > 1:
            tags.append(f"x{node['groupCount']} sample")
        elif node.get("childCount"):
            tags.append(f"{node['childCount']} children")
        if node.get("equippedSample"):
            tags.append("Equipped Tool Sample")
        if is_ui:
            if node.get("enabled") is not None:
                tags.append("Enabled" if node["enabled"] else "Disabled")
            elif node.get("visible") is not None and not node["visible"]:
                tags.append("Hidden")
        extra = []
        if node.get("text"):
            extra.append(f'text="{clean_fn(node["text"], 32)}"')
        attrs = node.get("attributes")
        if isinstance(attrs, dict) and attrs:
            ap = ", ".join(f"{k}={clean_fn(v, 18)}" for k, v in list(attrs.items())[:6])
            extra.append(f"attrs={{{ap}}}")
        tail = f" — `{' | '.join(extra)}`" if extra else ""
        lines.append(f"{indent}- **`{md_fn(nm)}`** ({', '.join(tags)}){tail}")
        for child in (node.get("children") or [])[:12]:
            walk(child, depth + 1)

    for top in nodes[:24]:
        walk(top, 0)
    return lines


def render_world_tree_markdown(game_context: dict | None, md_fn, clean_fn, bounded_preview_fn) -> str:
    wtree = (game_context or {}).get("worldTree") if isinstance(game_context, dict) else None
    ws_attrs = (game_context or {}).get("workspaceAttributes") if isinstance(game_context, dict) else None
    rs_attrs = (game_context or {}).get("replicatedStorageAttributes") if isinstance(game_context, dict) else None
    char_attrs = (game_context or {}).get("characterAttributes") if isinstance(game_context, dict) else None
    doc = (
        "# Live World Hierarchy & Archetype Snapshot\n\n"
        "Top-level Workspace structure with **1 representative sample archetype per repeating group** "
        "(plus equipped Tool sample and live container attributes).\n\n"
        "[Game Brain](GAME-BRAIN.md) · [UI Tree](UI-TREE.md) · [Mechanics](MECHANICS.md) · [State Bus](STATE-BUS.md).\n\n"
    )
    lines: list[str] = []
    for title, amap in (
        ("ReplicatedStorage Attributes", rs_attrs),
        ("Workspace Attributes", ws_attrs),
        ("Character Attributes", char_attrs),
    ):
        if isinstance(amap, dict) and amap:
            pairs = ", ".join(f"`{md_fn(k)}={md_fn(clean_fn(v, 24))}`" for k, v in sorted(amap.items())[:18])
            lines.append(f"- **{title}** ({len(amap)}): {pairs}")
    if lines:
        lines.append("")
    if isinstance(wtree, list) and wtree:
        lines.append("## Workspace Archetypes\n")
        lines.extend(_render_tree_lines(wtree, clean_fn, md_fn, is_ui=False))
    else:
        lines.append("No live Workspace tree snapshot was captured in this export (re-export with the latest `Potassium Decompiler.luau` to capture live archetypes).\n")
    return bounded_preview_fn(doc, lines)


def render_ui_tree_markdown(game_context: dict | None, md_fn, clean_fn, bounded_preview_fn) -> str:
    utree = (game_context or {}).get("uiTree") if isinstance(game_context, dict) else None
    doc = (
        "# Live PlayerGui / StarterGui Hierarchy Snapshot\n\n"
        "ScreenGui -> Frame/ScrollingFrame -> Button/Label structure captured from live PlayerGui "
        "(with `Enabled`/`Visible` state, sample `Text`, and sibling template grouping).\n\n"
        "[Game Brain](GAME-BRAIN.md) · [UI Map](UI-MAP.md) · [World Tree](WORLD-TREE.md) · [Flows](FLOWS.md).\n\n"
    )
    if isinstance(utree, list) and utree:
        lines = _render_tree_lines(utree, clean_fn, md_fn, is_ui=True)
    else:
        lines = ["No live PlayerGui tree snapshot was captured in this export (re-export with the latest `Potassium Decompiler.luau` to capture `uiTree`).\n"]
    return bounded_preview_fn(doc, lines)
