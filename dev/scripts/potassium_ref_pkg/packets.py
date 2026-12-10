"""Family #6 binary packet codec parser (Blink / ByteNet / Zap / generic `buffer` dispatchers).

Produces a deterministic packet table: ``PacketID -> Event -> Direction -> Field schema``.

Evidence rules (to keep false positives at zero):
* ByteNet packets come from declarative ``definePacket`` calls inside a script that also names ByteNet.
* Generic codecs are only parsed in scripts that contain Roblox networking markers, and only for
  functions/branches whose first buffer access is a constant integer packet id.
* IDs found from declaration order (ByteNet) are marked ``idSource = declaration-order`` because the
  runtime may assign them differently; IDs read straight from write/read sites are ``constant``.
"""

from __future__ import annotations

import re

from .model import PAGE_BYTES, md

_NET_MARKERS = (
    "FireServer", "FireClient", "FireAllClients", "OnServerEvent", "OnClientEvent",
    "InvokeServer", "OnServerInvoke", "RemoteEvent", "RemoteFunction", "UnreliableRemoteEvent",
)
_WRITE_RE = re.compile(r"buffer\.write(u8|u16|u32|i8|i16|i32|f32|f64|string)\s*\((.*)\)")
_ID_WRITE_RE = re.compile(r"buffer\.write(u8|u16|u32)\s*\(\s*[\w.]+\s*,\s*[^,]+,\s*(\d+)\s*\)")
_READ_RE = re.compile(r"buffer\.read(u8|u16|u32|i8|i16|i32|f32|f64|string)\s*\(")
_FUNC_RE = re.compile(r"^(\s*)(?:local\s+)?(?:function\s+([\w.:]+)\s*\(|([\w.]+)\s*=\s*function\s*\()")
_DISPATCH_RE = re.compile(r"^(\s*)local\s+(\w+)\s*=\s*buffer\.read(u8|u16|u32)\s*\(")
_BRANCH_RE = re.compile(r"^(\s*)(?:if|elseif)\s+(\w+)\s*==\s*(\d+)\s+then\b")
_DEFINE_PACKET_RE = re.compile(r"([A-Za-z_]\w*)\s*=\s*[\w.]*definePacket\s*\(")
_NAMESPACE_RE = re.compile(r"defineNamespace\s*\(\s*[\"']([^\"']+)[\"']")
_END_RE = re.compile(r"(?:end|until)\b")
_ONE_LINE_END_RE = re.compile(r"\bend\s*[,)]*\s*;?\s*(?:--.*)?$")
_NET_CALL_RE = re.compile(r"(?:FireServer|FireClient|FireAllClients|OnServerEvent|OnClientEvent|InvokeServer|OnServerInvoke|OnClientInvoke)\b")
_CALL_RE = re.compile(r"([A-Za-z_][\w.]*)\s*\(")
_SKIP_CALLS = {"buffer", "if", "local", "return", "print", "warn", "table", "math", "string", "ipairs", "pairs", "elseif", "task", "typeof"}

_CLIENT_ROOTS = {"StarterPlayer", "StarterPlayerScripts", "StarterGui", "StarterPack", "ReplicatedFirst", "StarterCharacterScripts"}
_SERVER_ROOTS = {"ServerScriptService", "ServerStorage"}


def script_side(node) -> str:
    """Execution side of a script from class and location: client / server / shared."""
    if node.cls == "LocalScript":
        return "client"
    segments = set(node.segments)
    if segments & _SERVER_ROOTS:
        return "server"
    if segments & _CLIENT_ROOTS:
        return "client"
    if node.cls == "Script":
        return "server"
    return "shared"


_LONG_OPEN_RE = re.compile(r"\[(=*)\[")


def _mask(text: str) -> str:
    """Same-length copy of Luau source with string bodies and comments blanked, so bracket matching ignores them."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "-" and text.startswith("--", i):
            lm = _LONG_OPEN_RE.match(text, i + 2)
            if lm:
                close = "]" + lm.group(1) + "]"
                end = text.find(close, lm.end())
                end = n if end < 0 else end + len(close)
            else:
                end = text.find("\n", i)
                end = n if end < 0 else end
            for k in range(i, end):
                if out[k] != "\n":
                    out[k] = " "
            i = end
        elif ch in "\"'":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                out[k] = " "
            i = j + 1
        elif ch == "[" and _LONG_OPEN_RE.match(text, i):
            lm = _LONG_OPEN_RE.match(text, i)
            close = "]" + lm.group(1) + "]"
            end = text.find(close, lm.end())
            end = n if end < 0 else end + len(close)
            for k in range(lm.end(), max(lm.end(), end - len(close))):
                if out[k] != "\n":
                    out[k] = " "
            i = end
        else:
            i += 1
    return "".join(out)


_SEND_SITE_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\.\s*(send|sendTo\w*|listen)\s*\(")


def _balanced(text: str, open_idx: int, opener: str, closer: str) -> int:
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_top(text: str) -> list[str]:
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append("".join(cur))
    return parts


def _norm_type(expr: str) -> str:
    expr = re.sub(r"\s+", " ", expr.strip())
    expr = re.sub(r"\b\w+\.(?=(?:uint|int|float|string|bool|optional|array|map|struct|vec|cframe|inst|nothing|unknown|buff))", "", expr)
    return expr[:48]


def _bytenet_packets(node) -> list[dict]:
    text = node.text or ""
    if "definePacket" not in text or "ByteNet" not in text and "bytenet" not in node.logical.lower():
        return []
    found = []
    original = text
    text = _mask(text)
    namespaces = []
    for m in _NAMESPACE_RE.finditer(original):
        if text[m.start():m.start() + 13] != "defineNamespa":
            continue  # inside a comment or string
        paren = original.find("(", m.start())
        close_ns = _balanced(text, paren, "(", ")") if paren >= 0 else -1
        namespaces.append((m.start(), close_ns if close_ns > 0 else len(text), m.group(1)))
    for m in _DEFINE_PACKET_RE.finditer(text):
        open_idx = m.end() - 1
        close = _balanced(text, open_idx, "(", ")")
        if close < 0:
            continue
        arg = text[open_idx + 1:close]
        arg_original = original[open_idx + 1:close]
        namespace = None
        for pos, end_pos, ns in namespaces:
            if pos < m.start() < end_pos:
                namespace = ns
        fields: list[dict] = []
        value_expr = None
        for part in _split_top(arg.strip()[1:-1] if arg.strip().startswith("{") and arg.strip().endswith("}") else arg):
            vm0 = re.match(r"\s*value\s*=\s*(.+)$", part, re.S)
            if vm0:
                value_expr = vm0.group(1).strip()
        struct = re.match(r"(?:[\w.]*\.)?struct\s*\(\s*\{", value_expr) if value_expr else None
        if struct:
            brace = value_expr.index("{")
            end = _balanced(value_expr, brace, "{", "}")
            if end > 0:
                for i, part in enumerate(_split_top(value_expr[brace + 1:end])):
                    part = part.strip()
                    if not part:
                        continue
                    km = re.match(r"([A-Za-z_]\w*)\s*=\s*(.+)$", part, re.S)
                    fields.append({"name": km.group(1), "type": _norm_type(km.group(2))} if km else {"name": f"f{i + 1}", "type": _norm_type(part)})
        else:
            if value_expr and _norm_type(value_expr) not in {"nothing", "ByteNet.nothing"}:
                fields.append({"name": "value", "type": _norm_type(value_expr)})
        rel = re.search(r"reliabilityType\s*=\s*[\"'](\w+)[\"']", arg_original)
        found.append({
            "name": m.group(1), "namespace": namespace, "framework": "ByteNet", "fields": fields,
            "reliability": rel.group(1) if rel else "reliable", "script": node.id, "evidence": "declaration",
        })
    return found


def _func_blocks(lines: list[str]):
    """Yield (name, start_idx, end_idx) using indentation-matched `end` (decompiler output is regular)."""
    i = 0
    n = len(lines)
    while i < n:
        m = _FUNC_RE.match(lines[i])
        if not m:
            i += 1
            continue
        indent = len(m.group(1))
        name = (m.group(2) or m.group(3) or "").split(".")[-1].split(":")[-1]
        one_line = bool(_ONE_LINE_END_RE.search(lines[i]))
        j = i if one_line else i + 1
        while j < n and not one_line:
            line = lines[j]
            if line.strip() and len(line) - len(line.lstrip()) <= indent and _END_RE.match(line.lstrip()):
                break
            j += 1
        yield name, i, min(j, n - 1)
        i += 1


_CODEC_FN_RE = re.compile(r"^(?:Write|Read)(?:EVENT|FUNCTION|REQUEST|RESPONSE)_(.+)$")
_READ_ASSIGN_RE = re.compile(r"(?:\w+)\.(\w+)\s*=\s*\(?\s*buffer\.read(u8|u16|u32|i8|i16|i32|f32|f64|string)")


def _clean_name(name):
    if not name:
        return name
    m = _CODEC_FN_RE.match(name)
    return m.group(1) if m else name


def _read_fields_from(lines, blocks, fn_name):
    """Typed fields of a generated reader function (`Value.Field = buffer.readX(...)`)."""
    for name, start, end in blocks:
        if name != fn_name:
            continue
        fields = []
        for line in lines[start + 1:end]:
            m = _READ_ASSIGN_RE.search(line)
            if m:
                fields.append({"name": m.group(1), "type": m.group(2)})
        if fields:
            return fields
    return []


def _near_net(lines, start, end) -> bool:
    """True when a Remote send/listen call appears in the given line window (codec evidence, not just a buffer op)."""
    return any(_NET_CALL_RE.search(lines[k]) for k in range(max(0, start), min(len(lines), end + 1)))


def _write_fields(body: list[str], skip_id: bool) -> list[dict]:
    fields = []
    seen_id = not skip_id
    for line in body:
        m = _WRITE_RE.search(line.strip())
        if not m:
            continue
        if not seen_id:
            seen_id = True
            continue
        args = _split_top(m.group(2))
        value = args[2].strip() if len(args) >= 3 else ""
        simple = re.fullmatch(r"[A-Za-z_][\w.]*", value)
        fname = value.split(".")[-1] if simple else f"f{len(fields) + 1}"
        fields.append({"name": fname, "type": m.group(1)})
    return fields


_ZAP_MARKERS = ("outgoing_apos", "incoming_buff")
_ZAP_BRANCH_RE = re.compile(r"^\s*(?:if|elseif)\s+id\s*==\s*(\d+)\s+then(?:\s*--\s*(\w+))?")
_ZAP_QUEUE_NAME_RE = re.compile(r"queue for (\w+)\.")
_ZAP_READ_RE = re.compile(r"value\[\"(\w+)\"\]\s*=\s*(?:buffer\.read(u8|u16|u32|i8|i16|i32|f32|f64|string)|bit32\.btest)")
_ZAP_SIG_RE = re.compile(r"\[\"(\w+)\"\]\s*:\s*\(\s*([\w<>{}\[\], ]+?)\s*\)")
_ZAP_WRITE_RE = re.compile(r"buffer\.write(u8|u16|u32|i8|i16|i32|f32|f64|string)\s*\([^,]+,[^,]+,\s*Value\[\"(\w+)\"\]")
_ZAP_ID_RE = re.compile(r"buffer\.write(?:u8|u16)\s*\(\s*outgoing_buff\s*,\s*outgoing_apos\s*,\s*(\d+)\s*\)")
_ZAP_TABLE_RE = re.compile(r"^(\s*)(\w+)\s*=\s*\{\s*$")


def is_zap_codec(text: str) -> bool:
    return all(marker in text for marker in _ZAP_MARKERS) and "buffer." in text


def _zap_packets(node) -> list[dict]:
    """Zap compiler output: per-direction event ids, `if id == N then -- Name` readers and `Name = { Fire = function` senders."""
    text = node.text or ""
    side = script_side(node)
    lines = text.split("\n")
    found = []
    branches = [(i, _ZAP_BRANCH_RE.match(line)) for i, line in enumerate(lines)]
    branches = [(i, m) for i, m in branches if m]
    for k, (at, m) in enumerate(branches):
        stop = branches[k + 1][0] if k + 1 < len(branches) else min(len(lines), at + 80)
        body = lines[at + 1:stop]
        fields = []
        for b in body:
            rm = _ZAP_READ_RE.search(b)
            if rm:
                fields.append({"name": rm.group(1), "type": rm.group(2) or "boolean"})
        name = m.group(2)
        if not name:
            for b in body:
                qm = _ZAP_QUEUE_NAME_RE.search(b)
                if qm:
                    name = qm.group(1)
                    break
        found.append({
            "id": int(m.group(1)), "name": name, "framework": "Zap", "fields": fields, "script": node.id,
            "evidence": "read-site", "side": side, "role": "recv", "idSource": "constant",
        })
    for fname, start, end in _func_blocks(lines):
        if fname != "Fire":
            continue
        body = lines[start:end]
        idm = next((m for m in (_ZAP_ID_RE.search(b) for b in body) if m), None)
        if not idm:
            continue
        name = None
        indent = len(lines[start]) - len(lines[start].lstrip())
        for back in range(start - 1, -1, -1):
            tm = _ZAP_TABLE_RE.match(lines[back])
            if tm and len(tm.group(1)) < indent:
                name = tm.group(2)
                break
        written = {}
        for b in body:
            wm = _ZAP_WRITE_RE.search(b)
            if wm:
                written[wm.group(2)] = wm.group(1)
        sig_end = next((k for k in range(start, min(end, start + 40)) if "}))" in lines[k]), min(end, start + 40))
        sig = [(sm.group(1), sm.group(2)) for sm in _ZAP_SIG_RE.finditer("\n".join(lines[start:sig_end + 1]))]
        fields = [{"name": n, "type": written.get(n) or ("boolean" if t == "boolean" else t)} for n, t in sig]
        if not fields:
            fields = [{"name": n, "type": t} for n, t in written.items()]
        found.append({
            "id": int(idm.group(1)), "name": name, "framework": "Zap", "fields": fields, "script": node.id,
            "evidence": "write-site", "side": side, "role": "send", "idSource": "constant",
        })
    return found


def _generic_packets(node) -> list[dict]:
    text = node.text or ""
    if "buffer." not in text or not any(marker in text for marker in _NET_MARKERS):
        return []
    if is_zap_codec(text):
        return _zap_packets(node)
    side = script_side(node)
    lines = text.split("\n")
    found = []
    blocks = list(_func_blocks(lines))
    for name, start, end in blocks:
        body = lines[start + 1:end]
        first = next((_ID_WRITE_RE.search(b) for b in body if "buffer.write" in b), None)
        if not first:
            continue
        if not _CODEC_FN_RE.match(name or "") and not _near_net(lines, start, end):
            continue
        found.append({
            "id": int(first.group(2)), "name": _clean_name(name) or None, "framework": "buffer-codec",
            "fields": _write_fields(body, True), "script": node.id, "evidence": "write-site",
            "side": side, "role": "send", "idSource": "constant",
        })
    i = 0
    n = len(lines)
    while i < n:
        dm = _DISPATCH_RE.match(lines[i])
        if not dm:
            i += 1
            continue
        var = dm.group(2)
        if not _near_net(lines, max(0, i - 40), min(n, i + 120)):
            i += 1
            continue
        j = i + 1
        window_end = min(n, i + 400)
        branches = []
        while j < window_end:
            bm = _BRANCH_RE.match(lines[j])
            if bm and bm.group(2) == var:
                branches.append((int(bm.group(3)), j, len(bm.group(1))))
            j += 1
        for k, (pid, at, indent) in enumerate(branches):
            stop = branches[k + 1][1] if k + 1 < len(branches) else min(window_end, at + 60)
            body = lines[at + 1:stop]
            fields = [{"name": f"f{idx + 1}", "type": rm.group(1)} for idx, rm in enumerate(r for b in body for r in _READ_RE.finditer(b))]
            pname = None
            called = None
            for b in body:
                for cm in _CALL_RE.finditer(b):
                    cand = cm.group(1)
                    if cand.split(".")[0] in _SKIP_CALLS or cand.startswith("buffer"):
                        continue
                    called = cand.split(".")[-1]
                    pname = _clean_name(called)
                    break
                if pname:
                    break
            if called:
                fields = _read_fields_from(lines, blocks, called) or fields
            found.append({
                "id": pid, "name": pname, "framework": "buffer-codec", "fields": fields, "script": node.id,
                "evidence": "read-site", "side": side, "role": "recv", "idSource": "constant",
            })
        i += 1
    return found


def _direction(sites: list[tuple[str, str]]) -> str:
    dirs = set()
    for side, role in sites:
        if side == "shared":
            continue
        if (side, role) in {("client", "send"), ("server", "recv")}:
            dirs.add("C->S")
        else:
            dirs.add("S->C")
    if len(dirs) == 2:
        return "both"
    return next(iter(dirs)) if dirs else "unknown"


def extract_packets(export) -> dict:
    """Return the deterministic packet table for every script with binary-codec evidence."""
    scripts = sorted((n for n in export.scripts if not n.missing and n.text), key=lambda n: (n.segments, n.id))
    declared: list[dict] = []
    for node in scripts:
        declared.extend(_bytenet_packets(node))

    # ByteNet direction from call sites: Name.send(...) on the client, Name.sendTo*(...) on the server.
    by_name: dict[str, list[dict]] = {}
    for pk in declared:
        by_name.setdefault(pk["name"], []).append(pk)
    wanted = {pk["name"] for pk in declared}
    call_sites: dict[str, set[tuple[str, str]]] = {}
    if wanted:
        for node in scripts:
            if "." not in node.text:
                continue
            side = script_side(node)
            for sm in _SEND_SITE_RE.finditer(_mask(node.text)):
                if sm.group(1) not in wanted:
                    continue
                kind = sm.group(2)
                call_sites.setdefault(sm.group(1), set()).add(
                    (side, "send") if kind == "send" else (("server", "send") if kind.startswith("sendTo") else (side, "recv"))
                )
    for pk in declared:
        pk["direction"] = _direction(sorted(call_sites.get(pk["name"], ())))
    counter: dict[str | None, int] = {}
    packets: list[dict] = []
    for pk in sorted(declared, key=lambda p: (p["namespace"] or "", p["script"])):
        ns = pk["namespace"]
        counter[ns] = counter.get(ns, 0)
        packets.append({
            "id": counter[ns], "name": pk["name"], "namespace": ns, "framework": "ByteNet",
            "direction": pk["direction"], "fields": pk["fields"], "reliability": pk["reliability"],
            "scripts": [pk["script"]], "evidence": "declaration", "idSource": "declaration-order",
        })
        counter[ns] += 1

    generic: dict[tuple, list[dict]] = {}
    for node in scripts:
        for pk in _generic_packets(node):
            # Zap ids are per-direction, so identify its packets by event name; other codecs share one id space.
            if pk["framework"] == "Zap":
                key = ("Zap", pk["name"] or f"#{pk['id']}")
            else:
                key = ("buffer-codec", pk["id"], pk["name"] or "")
            generic.setdefault(key, []).append(pk)
    for key in sorted(generic, key=lambda kk: (kk[0], str(kk[1]), str(kk[2]) if len(kk) > 2 else "")):
        group = generic[key]
        pid = group[0]["id"]
        names = sorted({g["name"] for g in group if g["name"]})
        fields = max(
            (g["fields"] for g in group),
            key=lambda fl: (len(fl), sum(1 for f in fl if not re.fullmatch(r"f\d+", f["name"]))),
        )
        packets.append({
            "id": pid, "name": names[0] if names else f"Packet_{pid}", "namespace": None,
            "framework": group[0]["framework"], "direction": _direction([(g["side"], g["role"]) for g in group]),
            "fields": fields, "reliability": "unknown", "scripts": sorted({g["script"] for g in group}),
            "evidence": "+".join(sorted({g["evidence"] for g in group})), "idSource": "constant",
            "named": bool(names), "nameCandidates": names[1:4],
        })
    packets.sort(key=lambda p: (p["framework"], p["namespace"] or "", p["id"], p["name"]))
    edges = []
    for pk in packets:
        for sid in pk["scripts"]:
            edges.append({"kind": "packet", "packet": pk["name"], "id": pk["id"], "framework": pk["framework"], "script": sid, "direction": pk["direction"]})
    return {
        "packets": packets, "packetEdges": edges,
        "frameworks": sorted({p["framework"] for p in packets}),
        "note": "ByteNet ids follow declaration order and must be confirmed at runtime (Remote Spy); buffer-codec ids are constants read from code.",
    }


def render_packets_markdown(table: dict, name_for_script, max_bytes: int = PAGE_BYTES - 300) -> str:
    packets = table.get("packets") or []
    head = (
        "# Binary Packet Table (Family #6)\n\n"
        "[Game Brain](GAME-BRAIN.md) · [Protocol](PROTOCOL.md) · [Interaction Surface](INTERACTION-SURFACE.md).\n\n"
        f"{len(packets)} packet(s). Frameworks: {md(', '.join(table.get('frameworks') or ['none']))}. "
        f"{md(table.get('note', ''))}\n\n"
    )
    if not packets:
        return head + "No binary packet codec evidence found in available source.\n"
    head += "| ID | Event | Dir | Fields | Script |\n|---|---|---|---|---|\n"
    rows = []
    for pk in packets:
        fields = ", ".join(f"{f['name']}:{f['type']}" for f in pk["fields"][:8]) or "-"
        if len(pk["fields"]) > 8:
            fields += f", +{len(pk['fields']) - 8}"
        ident = f"{pk['namespace']}#{pk['id']}" if pk.get("namespace") else str(pk["id"])
        rows.append(f"| {md(ident)} | {md(pk['name'])} | {pk['direction']} | {md(fields)} | {md(name_for_script(pk['scripts'][0]))} |")
    out = head
    for i, row in enumerate(rows):
        if len((out + row + "\n").encode("utf-8")) > max_bytes - 80:
            out += f"\n... {len(rows) - i} more row(s) in graph.json `packets`.\n"
            break
        out += row + "\n"
    return out
