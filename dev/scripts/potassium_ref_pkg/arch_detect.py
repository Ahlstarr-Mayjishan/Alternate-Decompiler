"""Universal Roblox Network Architecture Detector + Family #5 (Knit RPC & OOP Remote Wrappers).

Covers all 6 major Roblox networking families without game-specific hardcoding:
1. Direct Instance Remotes (`ReplicatedStorage.Remotes.X:FireServer(...)`)
2. Module Table / Barrel Export Remotes
3. Metatable `__index` Proxy Registry (`setmetatable` autoloader/registry)
4. Centralized Function Dispatcher (`Events.ClientCall("X", ...)`)
5. Knit / Service-Proxy RPC (`Services/<Svc>/RF|RE/*`) & OOP Remote Wrappers (`BridgeNet2`, `Net`, `Comm`, `Red`)
6. Single-Channel Buffer / Packet Multiplexers (`ByteNet`, `Zap`, `Blink`, `buffer.writeu8` over 1-3 shared remotes)
"""
from __future__ import annotations
from collections import defaultdict
from .model import REMOTES
from .resolver import Resolver

_NET_API_MARKERS = (
    "FireServer",
    "InvokeServer",
    "FireClient",
    "FireAllClients",
    "InvokeClient",
    "OnClientEvent",
    "OnClientInvoke",
    "OnServerEvent",
    "OnServerInvoke",
)

_OOP_CTOR_NAMES = {
    "new",
    "get",
    "create",
    "bridge",
    "referencebridge",
    "clientbridge",
    "serverbridge",
    "remoteevent",
    "remotefunction",
    "getremote",
    "getevent",
    "getfunction",
    "getsignal",
    "getproperty",
    "event",
    "function",
}

_DEFAULT_OOP_SEND_METHODS = {"Fire", "FireServer", "Invoke", "InvokeServer", "Send", "Call", "Emit"}
_DEFAULT_OOP_LISTEN_METHODS = {"Connect", "Once", "Wait", "OnClientEvent", "OnClientInvoke", "Listen", "Observe"}


def extract_service_rpc_map(export) -> dict[str, dict]:
    """Scan the instance hierarchy for Knit/Aero-style `<ServiceName>/(RF|RE)/<Remote>` layouts."""
    services: dict[str, dict] = {}
    for nid, node in export.nodes.items():
        kids = export.children.get(nid, ())
        if not kids:
            continue
        rf_map: dict[str, str] = {}
        re_map: dict[str, str] = {}
        for cid in kids:
            cnode = export.nodes[cid]
            if cnode.name == "RF":
                for rid in export.children.get(cid, ()):
                    rnode = export.nodes[rid]
                    if rnode.cls in {"RemoteFunction", "BindableFunction"}:
                        rf_map.setdefault(rnode.name, rid)
            elif cnode.name == "RE":
                for rid in export.children.get(cid, ()):
                    rnode = export.nodes[rid]
                    if rnode.cls in {"RemoteEvent", "UnreliableRemoteEvent", "BindableEvent"}:
                        re_map.setdefault(rnode.name, rid)
        if rf_map or re_map:
            # Prefer the service with more remotes if two services somehow share a name
            prev = services.get(node.name)
            total = len(rf_map) + len(re_map)
            if prev is None or total > (len(prev["rf"]) + len(prev["re"])):
                services[node.name] = {"root": nid, "rf": rf_map, "re": re_map}
    return services


def build_unique_remote_name_map(export) -> dict[str, str]:
    """Map uniquely-named network RemoteEvent/RemoteFunction instances for OOP wrapper fallback."""
    counts: dict[str, int] = defaultdict(int)
    first: dict[str, str] = {}
    for nid, node in export.nodes.items():
        if node.cls in {"RemoteEvent", "UnreliableRemoteEvent", "RemoteFunction"}:
            counts[node.name] += 1
            first.setdefault(node.name, nid)
    return {name: rid for name, rid in first.items() if counts[name] == 1}


def extract_module_oop_remote_wrappers(export, node, parse_cache) -> dict | None:
    """Detect OOP Remote Wrapper libraries (BridgeNet2, Red, Comm, Net, custom Remote.new('X'))."""
    if node.missing or node.cls != "ModuleScript":
        return None
    text = node.text
    if not any(m in text for m in _NET_API_MARKERS):
        return None
    cached = parse_cache.get(node.sha)
    if cached is None:
        return None
    parser, cached_error = cached
    if cached_error is not None or parser is None or not parser.returns or not parser.functions:
        return None

    resolver = Resolver(export, node, parser)
    returned = [resolver.resolve(values[0]) for values in parser.returns if len(values) == 1]
    if len(returned) != len(parser.returns) or not returned:
        return None
    if not all(v.kind == "table" and v.value is returned[0].value for v in returned):
        return None
    root_tbl = returned[0].value

    exported_fns = []
    for owner, fname, line, is_method in parser.functions:
        resolved = resolver.resolve(owner)
        if resolved.kind == "table" and resolved.value is root_tbl:
            exported_fns.append((line, fname, is_method))
    if not exported_fns:
        return None

    ctor_methods = {fname for _, fname, _ in exported_fns if fname.lower() in _OOP_CTOR_NAMES}
    if not ctor_methods:
        return None

    # Find optional remote folder referenced inside the wrapper module
    candidate_folders = [node.id]
    for call in parser.calls:
        callee, _, method = call.data
        if not method or callee.kind != "member":
            continue
        owner_expr, api = callee.data
        if api in {"GetChildren", "GetDescendants", "FindFirstChild", "WaitForChild"}:
            ow = resolver.resolve(owner_expr)
            if ow.kind == "node" and ow.value not in candidate_folders:
                candidate_folders.append(ow.value)

    best_folder = None
    best_lookup: dict[str, str] = {}
    for fid in candidate_folders:
        cur: dict[str, str] = {}
        for cid in export.children.get(fid, ()):
            cnode = export.nodes[cid]
            if cnode.cls in REMOTES:
                cur.setdefault(cnode.name, cid)
        if len(cur) > len(best_lookup):
            best_folder = fid
            best_lookup = cur

    # Detect send / listen methods declared in the same module (e.g. `function Wrapper:Fire(...)`)
    lines = text.split("\n")
    all_fn_lines = sorted({ln for _, _, ln, _ in parser.functions} | {
        idx for idx, l in enumerate(lines, 1) if l.lstrip().startswith(("local function ", "function "))
    })
    send_methods = set(_DEFAULT_OOP_SEND_METHODS)
    listen_methods = set(_DEFAULT_OOP_LISTEN_METHODS)
    for _, fname, start_ln, _ in parser.functions:
        if fname in ctor_methods:
            continue
        next_lines = [ln for ln in all_fn_lines if ln > start_ln]
        end_ln = (next_lines[0] - 1) if next_lines else len(lines)
        body = "\n".join(lines[start_ln - 1 : end_ln])
        if "FireServer" in body or "InvokeServer" in body:
            send_methods.add(fname)
        if "OnClientEvent" in body or "OnClientInvoke" in body:
            listen_methods.add(fname)

    return {
        "folder": best_folder,
        "remoteLookup": best_lookup,
        "ctorMethods": sorted(ctor_methods),
        "sendMethods": sorted(send_methods),
        "listenMethods": sorted(listen_methods),
    }


def detect_network_architecture(export, edges: list[dict], unresolved: list[dict], stats: dict) -> dict:
    """Classify the game's networking architecture across all 6 Roblox families & flag Family #6 multiplexers."""
    evidence_counts: dict[str, int] = defaultdict(int)
    net_remote_targets: dict[str, int] = defaultdict(int)
    net_apis = ("FireServer", "InvokeServer", "FireClient", "FireAllClients", "InvokeClient", "OnClientEvent", "OnServerEvent", "OnClientInvoke", "OnServerInvoke")
    for e in edges:
        if e.get("kind") != "remote":
            continue
        ev = e.get("evidence", "static-source")
        evidence_counts[ev] += 1
        if str(e.get("api", "")).startswith(net_apis):
            net_remote_targets[e["target"]] += 1

    # Detect named networking libraries & binary buffer packet usage across scripts.
    # Always require code-level networking/buffer evidence so gameplay scripts named
    # `Blink` (eye-blink/teleport), `Zap` (electric ability), or `Red` (team/bee) never false-positive.
    frameworks: set[str] = set()
    buffer_scripts = 0
    for node in export.scripts:
        low_path = node.logical.lower()
        low_name = node.name.lower()
        text = "" if node.missing else (node.text or "")
        has_buffer_api = bool(text) and (
            "buffer.create" in text
            or "buffer.write" in text
            or "buffer.read" in text
            or "buffer.fromstring" in text
        )
        has_net_api = bool(text) and (
            any(m in text for m in _NET_API_MARKERS)
            or "RemoteEvent" in text
            or "RemoteFunction" in text
            or "UnreliableRemoteEvent" in text
        )
        if has_buffer_api and ("buffer.writeu8" in text or "buffer.readu8" in text):
            buffer_scripts += 1
        if ("bytenet" in low_path or low_name == "bytenet") and (
            has_buffer_api or "ByteNetReliable" in text or "defineNamespace" in text or "definePacket" in text
        ):
            frameworks.add("ByteNet")
        if "bridgenet" in low_path and (
            has_net_api or "ReferenceBridge" in text or "ClientBridge" in text or "ServerBridge" in text
        ):
            frameworks.add("BridgeNet2" if "bridgenet2" in low_path else "BridgeNet")
        if ("/knit/" in low_path or low_name in {"knit", "knitclient", "knitserver"}) and (
            "GetService" in text or "CreateService" in text or "CreateController" in text or "KnitStart" in text or has_net_api
        ):
            frameworks.add("Knit")
        if ("/zap" in low_path or low_name in {"zap", "zapclient"}) and (
            has_buffer_api or "ZAP_RELIABLE" in text or "ZAP_UNRELIABLE" in text
        ):
            frameworks.add("Zap")
        if ("/blink" in low_path or low_name in {"blink", "blinkclient"}) and (
            has_buffer_api or "BLINK_RELIABLE" in text or "BLINK_UNRELIABLE" in text
        ):
            frameworks.add("Blink")
        if ("/comm/" in low_path or low_name in {"clientcomm", "servercomm"}) and (
            has_net_api or "ClientComm" in text or "ServerComm" in text
        ):
            frameworks.add("Comm")
        if ("/red/" in low_path or low_name == "red") and has_net_api:
            frameworks.add("Red")

    service_rpc_count = len(getattr(export, "service_rpc_map", {}))
    dispatcher_count = len(getattr(export, "module_remote_dispatchers", {}))
    proxy_count = len(getattr(export, "module_remote_folders", {}))
    oop_count = len(getattr(export, "module_oop_remote_wrappers", {}))

    if service_rpc_count > 0:
        frameworks.add("Knit/ServiceRPC")

    # Classify detected families in priority order
    detected: list[str] = []
    if evidence_counts["static-knit-rpc"] > 0 or service_rpc_count > 0:
        detected.append("Knit / Service-Proxy RPC")
    if evidence_counts["static-oop-wrapper"] > 0 or (oop_count > 0 and any(f in frameworks for f in ("BridgeNet", "BridgeNet2", "Comm", "Red"))):
        detected.append("OOP Remote Wrapper")
    if evidence_counts["static-dispatcher-wrapper"] > 0 or evidence_counts["static-dispatcher-inferred"] > 0 or dispatcher_count > 0:
        detected.append("Centralized Function Dispatcher")
    if evidence_counts["static-proxy-registry"] > 0 or evidence_counts["static-proxy-inferred"] > 0 or proxy_count > 0:
        detected.append("Metatable Proxy Registry")

    # Family #6 detection: Single-Channel Buffer / Packet Multiplexer
    total_net_remotes = sum(1 for n in export.nodes.values() if n.cls in {"RemoteEvent", "UnreliableRemoteEvent", "RemoteFunction"})
    total_net_edges = sum(net_remote_targets.values())
    has_mux_fw = any(f in frameworks for f in ("ByteNet", "Zap", "Blink"))
    is_buffer_multiplexer = (
        (has_mux_fw and (buffer_scripts >= 1 or total_net_remotes <= 12))
        or (buffer_scripts >= 2 and total_net_remotes <= 5 and total_net_edges >= 4)
    )
    if is_buffer_multiplexer:
        detected.append("Single-Channel Buffer / Packet Multiplexer")

    if evidence_counts["static-source"] + evidence_counts["static-shared-global"] > 0 or not detected:
        detected.append("Direct Instance Remotes")

    # Choose primary family by highest edge share (with buffer multiplexer highlighted if present)
    family_scores = [
        ("Knit / Service-Proxy RPC", evidence_counts["static-knit-rpc"]),
        ("OOP Remote Wrapper", evidence_counts["static-oop-wrapper"]),
        ("Centralized Function Dispatcher", evidence_counts["static-dispatcher-wrapper"] + evidence_counts["static-dispatcher-inferred"]),
        ("Metatable Proxy Registry", evidence_counts["static-proxy-registry"] + evidence_counts["static-proxy-inferred"]),
        ("Direct Instance Remotes", evidence_counts["static-source"] + evidence_counts["static-shared-global"] + evidence_counts["static-inferred-child"]),
    ]
    family_scores.sort(key=lambda kv: -kv[1])
    if is_buffer_multiplexer and family_scores[0][1] < 20:
        primary = "Single-Channel Buffer / Packet Multiplexer"
    elif family_scores[0][1] > 0:
        primary = family_scores[0][0]
    else:
        primary = detected[0]

    net_stats = (stats.get("remoteBreakdown") or {}).get("network") or {}
    net_pct = net_stats.get("percent")
    multiplexer_warning = None
    recommended = "Static resolution covers this game's networking architecture cleanly."
    if is_buffer_multiplexer:
        fw_label = ", ".join(sorted(f for f in frameworks if f in {"ByteNet", "Zap", "Blink"})) or "binary buffer multiplexer"
        channel_note = (
            "Multiple logical packets share 1-3 physical RemoteEvents via binary packet IDs."
            if total_net_remotes <= 12
            else "Game uses a binary buffer codec alongside standard physical remotes."
        )
        multiplexer_warning = (
            f"Detected Family #6 ({fw_label}, {buffer_scripts} buffer codec script(s), {total_net_remotes} physical remote(s)). "
            f"{channel_note}"
        )
        recommended = "Run `Roblox scripts/Potassium Remote Spy.luau` in-game and `--reindex --spy-log <log.jsonl>` to capture live decoded packet payloads alongside static schema tables."
    elif net_pct is not None and net_pct < 70.0 and len(unresolved) > 5:
        multiplexer_warning = (
            f"Static network resolution is {net_pct}% ({net_stats.get('resolved', 0)}/{net_stats.get('total', 0)}): "
            "this game likely computes remote names dynamically or routes calls through a custom/obfuscated transport."
        )
        recommended = "Run `Roblox scripts/Potassium Remote Spy.luau` and `--reindex --spy-log <log.jsonl>` + check `gameContext.runtimeRemoteBindings` for runtime-verified links."

    return {
        "primaryFamily": primary,
        "detectedFamilies": detected,
        "frameworks": sorted(frameworks),
        "serviceRpcCount": service_rpc_count,
        "dispatcherModuleCount": dispatcher_count,
        "proxyModuleCount": proxy_count,
        "oopWrapperCount": oop_count,
        "bufferCodecScripts": buffer_scripts,
        "multiplexerWarning": multiplexer_warning,
        "recommendedWorkflow": recommended,
        "familyResolution": (stats.get("remoteBreakdown") or {}).get("byFamily") or {},
    }
