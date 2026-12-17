"""Per-script static analyzer: requires, remotes, protocol payloads, exports, and mechanics."""
import json
import re
from .knowledge import detect_library, extract_app_patterns, module_call_target, tag_component_from_call
from .argtypes import make_arg_type_inferer, make_listener_usage_inferer, static_arg_slots
from .pacing import make_pacer
from .luau_parser import Expr, Parser, SyntaxIssue
from .model import CALLBACK_APIS, EVENT_APIS, REMOTES, SEND_APIS, is_roblox_core_segments, shorten
from .resolver import FAMILY_BINDABLE, FAMILY_DIRECT, FAMILY_DISPATCHER, FAMILY_UNATTRIBUTED, SHARED_EVIDENCE, SHARED_GLOBALS, Resolved, Resolver, _ensure_inferred_remote

_TAG_APIS = {"GetTagged", "HasTag", "AddTag", "RemoveTag", "GetInstanceAddedSignal", "GetInstanceRemovedSignal"}
_ATTR_APIS = {"GetAttribute", "SetAttribute", "GetAttributeChangedSignal"}
_LOOP_EVENTS = {"Heartbeat", "RenderStepped", "Stepped", "PreRender", "PostSimulation"}
_TRIGGER_EVENTS = {"MouseButton1Click", "MouseButton1Down", "MouseButton2Click", "Activated", "FocusLost", "Triggered", "Touched", "TouchEnded", "CharacterAdded", "PlayerAdded", "PromptButtonHoldBegan"}
_GAMEPLAY_SIGNALS = {"WalkSpeed", "JumpPower", "JumpHeight", "Health", "MaxHealth", "TakeDamage", "Raycast", "Spherecast", "Blockcast", "ApplyImpulse", "AssemblyLinearVelocity", "MoveTo", "LoadAnimation", "ChangeState", "EquipTool", "UnequipTools"}
_MARKETPLACE_APIS = {"UserOwnsGamePassAsync", "PromptGamePassPurchase", "PromptProductPurchase", "GetProductInfo", "PlayerOwnsAsset"}
_NOTABLE_SERVICES = {
    "CollectionService", "UserInputService", "ContextActionService", "RunService",
    "MarketplaceService", "DataStoreService", "TeleportService", "ProximityPromptService",
    "BadgeService", "SoundService", "TweenService", "PhysicsService", "PathfindingService",
    "HttpService", "TextChatService", "GuiService", "MemoryStoreService", "MessagingService",
}
_CMD_FIELD_KEYS = {"action", "type", "command", "cmd", "event", "kind", "op", "method", "name", "id", "request"}
_CTOR_OWNERS = {"Vector3", "Vector2", "CFrame", "Color3", "UDim2", "UDim", "BrickColor", "Rect", "NumberRange", "NumberSequence", "ColorSequence", "TweenInfo", "RaycastParams", "OverlapParams", "Instance", "buffer", "vector"}


_DIRECT_REMOTE_APIS = frozenset({"FireServer", "InvokeServer", "FireClient", "FireAllClients", "InvokeClient", "OnClientEvent", "OnServerEvent", "OnClientInvoke", "OnServerInvoke"})

def _clean_inline(text, limit=64):
    """Sanitize arbitrary code/identifier text for inline markdown/mermaid without breaking links."""
    s = str(text).replace("\r", " ").replace("\n", " ").replace("`", "'").replace("](", "] (")
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= limit else s[:limit - 3] + "..."


def _enum_chain(expr):
    """Return ('KeyCode', 'E') if expr is Enum.KeyCode.E, else None."""
    if expr.kind != "member":
        return None
    owner, leaf = expr.data
    if not isinstance(leaf, str) or owner.kind != "member":
        return None
    root, enum_type = owner.data
    if isinstance(enum_type, str) and root.kind == "global" and root.data == "Enum":
        return (enum_type, leaf)
    return None


def _summarize_expr(expr, resolver, depth=0):
    if depth > 2:
        return "expr"
    if expr.kind == "string":
        return json.dumps(shorten(expr.data, 24), ensure_ascii=False)
    if expr.kind == "literal":
        val = expr.data
        if val in {"true", "false"}:
            return val
        if val == "nil":
            return "nil"
        return str(val)[:16]
    if expr.kind == "function":
        params = expr.data if isinstance(expr.data, list) else []
        return "fn(" + ", ".join(params[:4]) + (", ..." if len(params) > 4 else "") + ")"
    if expr.kind == "table":
        fields, total = expr.data if isinstance(expr.data, tuple) else ([], 0)
        named = [k for k, _ in fields if isinstance(k, str)]
        if named:
            shown = ", ".join(named[:4]) + (", ..." if len(named) > 4 or total > len(named) else "")
            return "{" + shown + "}"
        return f"table[{total}]" if total else "{}"
    enum_hit = _enum_chain(expr)
    if enum_hit:
        return f"Enum.{enum_hit[0]}.{enum_hit[1]}"
    if expr.kind == "call":
        callee, _, _ = expr.data
        if callee.kind == "member":
            owner, name = callee.data
            if owner.kind == "global" and owner.data in _CTOR_OWNERS:
                return owner.data
            if isinstance(name, str) and name == "GetPlayers":
                return "Players[]"
        return "call"
    res = resolver.resolve(expr)
    if res.kind == "string":
        return json.dumps(shorten(res.value, 24), ensure_ascii=False)
    if res.kind == "literal":
        return str(res.value)[:16]
    if res.kind == "node":
        return f"Instance({resolver.export.nodes[res.value].cls})"
    if res.kind == "table" and isinstance(res.value, Expr) and res.value is not expr:
        return _summarize_expr(res.value, resolver, depth + 1)
    if res.kind == "function" and isinstance(res.value, Expr) and res.value is not expr:
        return _summarize_expr(res.value, resolver, depth + 1)
    if expr.kind == "binding":
        return expr.data.name[:20]
    if expr.kind == "global":
        return expr.data[:20]
    if expr.kind == "member":
        _, name = expr.data
        if isinstance(name, str):
            return f".{name[:20]}"
    return "expr"


_NOISE_CMD_PREFIXES = ("rbxassetid://", "rbxasset://", "http://", "https://", "rbxthumb://")


def _is_valid_command_literal(val):
    """Filter out asset URLs, long UI sentences, and pipe-delimited text from remote command tokens."""
    if not isinstance(val, str):
        return False
    s = val.strip()
    if not (1 <= len(s) <= 40) or any(ord(c) < 32 for c in s):
        return False
    low = s.lower()
    if low.startswith(_NOISE_CMD_PREFIXES):
        return False
    if "|" in s or s.count(" ") >= 4:
        return False
    return True


def _extract_command_literal(args, api, resolver):
    start_idx = 1 if api in {"FireClient", "InvokeClient"} else 0
    if len(args) <= start_idx:
        return None
    first = args[start_idx]
    res = resolver.resolve(first)
    if res.kind == "string" and _is_valid_command_literal(res.value):
        return res.value
    if res.kind == "table" and isinstance(res.value, Expr) and isinstance(res.value.data, tuple):
        fields, _ = res.value.data
        for k, v_expr in fields:
            if isinstance(k, str) and k.lower() in _CMD_FIELD_KEYS:
                vr = resolver.resolve(v_expr)
                if vr.kind == "string" and _is_valid_command_literal(vr.value):
                    return f"{k}={vr.value}"
    return None


def _infer_attr_owner(owner_expr, resolver):
    """Infer a concise semantic Owner label for `:GetAttribute` / `:SetAttribute` (e.g. LocalPlayer, Character, ReplicatedStorage)."""
    res = resolver.resolve(owner_expr)
    if res.kind == "node":
        n = resolver.export.nodes[res.value]
        if n.cls == "Player":
            return "LocalPlayer"
        if n.cls in {"ReplicatedStorage", "Workspace", "Players", "Lighting", "StarterGui", "SoundService"}:
            return n.cls
        if n.cls in {"Model", "Part", "MeshPart", "BasePart", "Humanoid", "Tool", "Folder", "Configuration", "ProximityPrompt"}:
            return f"{n.cls}({n.name})"
        return n.cls
    # Heuristic fallback from AST owner expression name
    if owner_expr.kind == "member" and isinstance(owner_expr.data[1], str):
        leaf = owner_expr.data[1]
        low = leaf.lower()
        if leaf in {"LocalPlayer", "Character", "Humanoid", "ReplicatedStorage", "Workspace"}:
            return leaf
        if "char" in low:
            return "Character"
        if "player" in low or low == "plr":
            return "Player"
        if "humanoid" in low or low == "hum":
            return "Humanoid"
        if "tool" in low or "gun" in low or "weapon" in low:
            return "Tool"
        return f"Instance(.{leaf[:20]})"
    if owner_expr.kind == "binding":
        nm = owner_expr.data.name
        low = nm.lower()
        if low in {"localplayer", "lp", "player", "plr"}:
            return "LocalPlayer" if low in {"localplayer", "lp"} else "Player"
        if "char" in low:
            return "Character"
        if "hum" in low:
            return "Humanoid"
        if low in {"rs", "replicatedstorage"}:
            return "ReplicatedStorage"
        if low in {"ws", "workspace"}:
            return "Workspace"
        if "part" in low or "hit" in low or "basepart" in low:
            return "Instance(Part)"
        if "model" in low or "rig" in low or "mob" in low or "enemy" in low:
            return "Instance(Model)"
        if "tool" in low or "gun" in low or "weapon" in low:
            return "Instance(Tool)"
        if "prompt" in low:
            return "ProximityPrompt"
        if "gui" in low or "frame" in low or "btn" in low or "button" in low:
            return "GuiObject"
    if owner_expr.kind == "global":
        if owner_expr.data == "workspace":
            return "Workspace"
        if owner_expr.data == "script":
            return "Script"
    return "Instance"


def _infer_attr_value_type(val_expr, resolver):
    """Infer Luau scalar/Roblox type of the 2nd argument to `:SetAttribute(key, value)`."""
    if val_expr is None:
        return None
    if val_expr.kind == "string":
        return "string"
    if val_expr.kind == "literal":
        v = str(val_expr.data)
        if v in {"true", "false"}:
            return "boolean"
        if v == "nil":
            return "nil"
        return "number"
    if val_expr.kind == "call":
        callee, _, _ = val_expr.data
        if callee.kind == "member" and callee.data[0].kind == "global" and callee.data[0].data in _CTOR_OWNERS:
            return callee.data[0].data
    res = resolver.resolve(val_expr)
    if res.kind == "string":
        return "string"
    if res.kind == "literal":
        v = str(res.value)
        return "boolean" if v in {"true", "false"} else ("nil" if v == "nil" else "number")
    return None


def _looks_third_party(node, text):
    """Informational label only: the library table in knowledge.py decides (path, vendor folder, license or markers)."""
    return detect_library(node) is not None


def _classify_execution_context(node):
    """Classify a script's execution context for the 10-line readable header badge."""
    if is_roblox_core_segments(node.segments):
        return "roblox-core"
    if node.cls == "Script":
        return "server-only-fe" if node.missing else "server"
    if node.segments and node.segments[0] == "Workspace":
        return "workspace-script"
    if node.cls == "LocalScript":
        return "client-only"
    text = node.text or ""
    if node.cls == "ModuleScript" and _looks_third_party(node, text):
        return "third-party-library"
    has_srv = "IsServer(" in text or "ServerScriptService" in text or "FireClient" in text or "FireAllClients" in text
    has_cli = "IsClient(" in text or "LocalPlayer" in text or "FireServer" in text or "OnClientEvent" in text
    if has_srv and has_cli:
        return "shared (IsServer+IsClient)"
    if has_srv and node.segments and node.segments[0] == "ReplicatedStorage":
        return "shared (IsServer)"
    if node.segments and node.segments[0] in {"StarterPlayer", "StarterGui", "Players", "ReplicatedFirst"}:
        return "client-only"
    return "shared-module"


def _detect_static_pitfalls(node, parser):
    """Fast static detector for external-caller pitfalls (in-place param mutation, table.freeze, anti-tamper/rate-limit)."""
    pitfalls = {"inPlaceMutations": [], "frozenTables": [], "antiTamper": []}
    if node.missing or parser is None:
        return pitfalls
    # 1. In-place parameter table mutations (`param.Field = ...` where param != self)
    seen_mut = set()
    for left, _ in parser.assignments:
        lhs_owner, fname = left.data
        if isinstance(fname, str) and lhs_owner.kind == "binding":
            b = lhs_owner.data
            if b.owner_fn is not None and b.name != "self" and b.param_index >= 0:
                key = (b.name, fname)
                if key not in seen_mut and len(pitfalls["inPlaceMutations"]) < 8:
                    seen_mut.add(key)
                    pitfalls["inPlaceMutations"].append({"param": b.name, "field": fname, "line": left.token.line})
    # 2. `table.freeze(...)` and `:Kick(...)` calls
    for call in parser.calls:
        callee, _, method = call.data
        if callee.kind == "member":
            owner_e, mname = callee.data
            if not method and mname == "freeze" and owner_e.kind == "global" and owner_e.data == "table":
                if len(pitfalls["frozenTables"]) < 6:
                    pitfalls["frozenTables"].append(call.token.line)
            elif method and mname == "Kick":
                if len(pitfalls["antiTamper"]) < 8:
                    pitfalls["antiTamper"].append({"kind": "Kick", "line": call.token.line})
    # 3. Fast line-level rate-limit / distance sanity checks
    for idx, line in enumerate((node.text or "").split("\n"), 1):
        if len(pitfalls["antiTamper"]) >= 8:
            break
        if (".Magnitude >" in line or ".Magnitude >=" in line) and ("if " in line or "return" in line):
            pitfalls["antiTamper"].append({"kind": "distance-check", "line": idx})
        elif ("os.clock()" in line or "tick()" in line) and (" - " in line) and ("<" in line or "<=" in line) and "if " in line:
            pitfalls["antiTamper"].append({"kind": "rate-limit", "line": idx})
    return pitfalls


class _Params(list):
    """Handler parameter names that remember their function Expr until the per-script usage pass runs."""
    fn = None


def _extract_func_params(expr, resolver):
    if expr is None:
        return None
    if expr.kind == "function" and isinstance(expr.data, list):
        out = _Params(expr.data)
        out.fn = expr
        return out
    res = resolver.resolve(expr)
    if res.kind == "function" and isinstance(res.value, Expr) and isinstance(res.value.data, list):
        out = _Params(res.value.data)
        out.fn = res.value
        return out
    return None


def _cached_parse(node, parse_cache):
    """Parse a script once per content hash; returns (parser, error)."""
    if parse_cache is not None and node.sha in parse_cache:
        return parse_cache[node.sha]
    parser = None
    cached_error = None
    try:
        parser = Parser(node.text)
        parser.block()
        # Drop heavy token & scope buffers once AST collections are built.
        parser.tokens = []
        parser.scopes = []
    except (SyntaxIssue, RecursionError) as error:
        cached_error = error
    if parse_cache is not None:
        parse_cache[node.sha] = (parser, cached_error)
    return parser, cached_error


def _reads_shared_global(expr):
    """True if the member chain is rooted at `shared.K` / `_G.K` (the global tables, not a shadowing local)."""
    while expr.kind == "member":
        owner, name = expr.data
        if owner.kind == "global" and owner.data in SHARED_GLOBALS and isinstance(name, str):
            return True
        expr = owner
    return False


def build_shared_global_map(export, parse_cache):
    """Whole-game map of constant-key `shared.K = v` / `_G.K = v` writes -> a single proven target or an ambiguity.

    The map is published empty first (re-entrancy sentinel): resolving an assignment's RHS may read other
    shared globals and sees "no assignment" instead of recursing. Output is deterministic and O(total assignments).
    """
    export.shared_globals = {}
    raw = {}  # (table, key) -> {"targets": {path: (kind, value)}, "unknown": int}
    for node in export.scripts:
        if node.missing or ("shared" not in node.text and "_G" not in node.text):
            continue
        parser, err = _cached_parse(node, parse_cache)
        if err is not None or parser is None or parser.uses_setfenv:
            continue
        resolver = None
        for left, right in parser.assignments:
            owner, key = left.data
            if (owner.kind != "global" or owner.data not in SHARED_GLOBALS or not isinstance(key, str)
                    or owner.data in parser.global_writes):
                continue
            if right.kind in {"string", "literal"}:
                continue
            if resolver is None:
                resolver = Resolver(export, node, parser)
            res = resolver.resolve(right)
            slot = raw.setdefault((owner.data, key), {"targets": {}, "unknown": 0})
            if res.kind in {"string", "literal"}:
                if not slot["targets"] and not slot["unknown"]:
                    raw.pop((owner.data, key))
                continue
            if res.kind == "node" and res.value in export.nodes:
                slot["targets"][export.nodes[res.value].logical] = ("node", res.value)
            elif res.kind == "missing_child":
                parent_id, parts = res.value
                base = tuple(export.nodes[parent_id].segments) if parent_id in export.nodes else ()
                slot["targets"]["/".join(base + tuple(parts))] = ("missing_child", res.value)
            elif res.kind == "local_bindable":
                slot["targets"][f"{node.logical}:{right.token.line} (Instance.new)"] = ("local_bindable", res.value)
            elif res.kind == "module" and res.value in export.nodes:  # `shared.Maid = require(...)` registries
                slot["targets"][export.nodes[res.value].logical] = ("module", res.value)
            else:
                slot["unknown"] += 1
    out = {}
    for (table, key), slot in sorted(raw.items()):
        targets, unknown = slot["targets"], slot["unknown"]
        if not targets and not unknown:
            continue
        paths = sorted(targets)
        if len(paths) == 1 and not unknown:
            kind, value = targets[paths[0]]
            out[(table, key)] = {"kind": kind, "value": value, "reason": SHARED_EVIDENCE, "candidates": ()}
            continue
        if paths:
            reason = f"Shared global {key!r} has {len(paths)} candidate targets"
            if unknown:
                reason += " and an assignment that is not statically known"
        else:
            reason = f"Shared global {key!r} is assigned a value that is not statically known"
        out[(table, key)] = {"kind": "unknown", "value": None, "reason": reason, "candidates": tuple(paths[:8])}
    export.shared_globals = out
    return out


def analyze_script(export, node, parse_cache=None):
    result = {"requires": [], "requiredBy": [], "remotes": [], "exports": [],
              "parseStatus": "missing-source" if node.missing else "ok", "exportsStatus": "not-module",
              "executionContext": _classify_execution_context(node),
              "requireSites": 0, "remoteSites": 0, "proxyWrapperSites": 0, "deadInlinedHelperSites": 0, "unresolved": []}
    library = detect_library(node)
    if library is not None:
        result["library"] = library
    mech = {"tags": [], "attributes": [], "keybinds": [], "loops": [], "marketplaceIds": [],
            "services": set(), "dataTable": None, "triggers": [], "gameplaySignals": [], "moduleCalls": [],
            "pitfalls": {"inPlaceMutations": [], "frozenTables": [], "antiTamper": []}}
    proto_events = []
    lines = node.text.split("\n")

    def issue(kind, line, reason, family=None, candidates=()):
        rec = {"script": node.id, "kind": kind, "line": line,
               "code": lines[line - 1] if 0 < line <= len(lines) else "", "reason": reason}
        if kind == "remote":
            rec["family"] = family or FAMILY_UNATTRIBUTED
            if candidates:
                rec["candidates"] = list(candidates)
        result["unresolved"].append(rec)

    def remote_family(api, hint=""):
        # Conservative attribution: a family-wrapper hint from the resolver wins; else the API shape decides.
        if hint:
            return hint
        api_name = api.split(":", 1)[0]
        return FAMILY_DIRECT if api_name in _DIRECT_REMOTE_APIS else FAMILY_BINDABLE

    if node.missing:
        issue("source", 1, node.error or "Source is missing; this file is an export placeholder")
        if node.cls == "ModuleScript":
            result["exportsStatus"] = "unknown"
        return result, proto_events, mech

    parser, cached_error = _cached_parse(node, parse_cache)

    if cached_error is not None:
        result["parseStatus"] = "unsupported-syntax"
        result["exportsStatus"] = "unknown" if node.cls == "ModuleScript" else "not-module"
        line = cached_error.token.line if isinstance(cached_error, SyntaxIssue) else 1
        issue("syntax", line, str(cached_error) or "Syntax recursion limit reached")
        # Count lexically visible candidates even when semantic analysis failed.
        # Comments and strings are not scanned as executable code.
        if parser is not None:
            for index, token in enumerate(parser.tokens[:-1]):
                nxt = parser.tokens[index + 1]
                if token.kind == "name" and token.value == "require" and (nxt.syntax == "(" or nxt.kind == "string"):
                    result["requireSites"] += 1
                    issue("require", token.line, "File syntax was not fully analyzed; target is not asserted")
                if token.kind == "name" and token.value in SEND_APIS | EVENT_APIS | CALLBACK_APIS and index and parser.tokens[index - 1].syntax in {".", ":"}:
                    result["remoteSites"] += 1
                    issue("remote", token.line, "File syntax was not fully analyzed; remote is not asserted")
        return result, proto_events, mech
    resolver = Resolver(export, node, parser)
    infer_arg_type = make_arg_type_inferer(parser, resolver, _enum_chain)
    for token in parser.opaque:
        issue("syntax", token.line, "Interpolated string expressions are not analyzed")
    if parser.opaque:
        result["parseStatus"] = "partial-interpolation"

    def edge(kind, target, line, **extra):
        return {"kind": kind, "source": node.id, "target": target, "line": line,
                "code": lines[line - 1] if line <= len(lines) else "", "evidence": "static-source", **extra}

    is_proxy_wrapper_mod = (
        node.id in getattr(export, "module_remote_folders", {})
        or node.id in getattr(export, "module_remote_dispatchers", {})
        or node.id in getattr(export, "module_oop_remote_wrappers", {})
    )

    def remote(owner_expr, api, line, mode, accepted, direction, proto_extra=None):
        owner = resolver.resolve(owner_expr)
        if owner.kind in {"table", "module", "module_member", "module_subtable", "literal", "string", "function", "builtin", "game", "local_bindable"}:
            return
        is_proxy = owner.reason == "proxy-remote-registry"
        # Proven ordinary Instance methods called Fire/Invoke/Event are not remotes (unless wrapped by a dual-mode remote proxy).
        if api in {"Fire", "Invoke", "Event", "OnInvoke"} and owner.kind == "node" and export.nodes[owner.value].cls not in accepted:
            if not (is_proxy and export.nodes[owner.value].cls in REMOTES):
                return
        # Bare `.Event` field reads on unknown tables (e.g. `x = tbl.Event` without :Connect) are not proven BindableEvents.
        if mode == "reference" and api == "Event" and owner.kind not in {"node", "missing_child"}:
            return
        # Generic forwarding plumbing inside a proven Remote-Registry Proxy wrapper module
        # (e.g. `self.RemoteEvent:FireServer(...)` inside `Events`) is already resolved at its callers.
        if is_proxy_wrapper_mod and owner.kind == "unknown":
            result["proxyWrapperSites"] += 1
            return
        # Dead unreferenced local helper functions left behind by Luau -O2 function inlining
        # (e.g. `local function connect(p58) ... end` with 0 references whose body was inlined at call sites).
        if owner.kind == "unknown" and resolver.is_in_dead_local_fn(owner_expr.token.start):
            result["deadInlinedHelperSites"] += 1
            return
        result["remoteSites"] += 1
        via_shared = owner.reason == SHARED_EVIDENCE or _reads_shared_global(owner_expr)
        ev_kind = "static-proxy-registry" if is_proxy else (SHARED_EVIDENCE if via_shared else "static-source")
        if owner.kind == "node" and (export.nodes[owner.value].cls in accepted or (is_proxy and export.nodes[owner.value].cls in REMOTES)):
            result["remotes"].append(edge("remote", owner.value, line, api=api, mode=mode, direction=direction, evidence=ev_kind))
            if proto_extra is not None:
                proto_events.append({"remote": owner.value, "script": node.id, "line": line,
                                     "api": api, "mode": mode, "direction": direction, **proto_extra})
        elif owner.kind == "missing_child":
            parent_id, parts = owner.value
            ident = _ensure_inferred_remote(export, parent_id, parts, accepted)
            inf_ev = "static-proxy-inferred" if is_proxy else (SHARED_EVIDENCE if via_shared else "static-inferred-child")
            result["remotes"].append(edge("remote", ident, line, api=api, mode=mode, direction=direction, evidence=inf_ev))
            if proto_extra is not None:
                proto_events.append({"remote": ident, "script": node.id, "line": line,
                                     "api": api, "mode": mode, "direction": direction, **proto_extra})
        else:
            reason = owner.reason if owner.kind != "node" else f"Target class is {export.nodes[owner.value].cls}, incompatible with {api}"
            issue("remote", line, f"{api}: {reason or 'remote target is unknown'}", remote_family(api, owner.family), owner.candidates)

    consumed_events = set()
    called_members = {call.data[0] for call in parser.calls if call.data[0].kind == "member"}
    pacer = None
    pace_call, pace_mark = None, 0

    def tag_pacing():
        # Client send sites get the pace that provably governs them (pacing.py); other events are untouched.
        nonlocal pacer
        for ev in proto_events[pace_mark:]:
            if ev.get("mode") == "send" and ev.get("direction") == "client->server" and "pacing" not in ev:
                if pacer is None:
                    pacer = make_pacer(parser)
                found = pacer.pace(pace_call)
                if found is not None:
                    ev["pacing"] = found

    for call in sorted(parser.calls, key=lambda expr: expr.token.start):
        if pace_call is not None and len(proto_events) > pace_mark:
            tag_pacing()
        pace_call, pace_mark = call, len(proto_events)
        callee, args, method = call.data
        value = resolver.resolve(callee)
        # Family #5A: Knit / Service-Proxy RPC call (`ShopService:BuyItem(a, b)` -> Services/ShopService/RF/BuyItem)
        if value.kind == "service_rpc_method":
            rid, _, _ = value.value
            rem_cls = export.nodes[rid].cls
            concrete_api = "InvokeServer" if rem_cls == "RemoteFunction" else "FireServer"
            shapes = [_summarize_expr(a, resolver) for a in args[:8]]
            cmd_lit = _extract_command_literal(args, concrete_api, resolver)
            result["remoteSites"] += 1
            result["remotes"].append(edge("remote", rid, call.token.line, api=concrete_api, mode="send", direction="client->server", evidence="static-knit-rpc"))
            proto_events.append({
                "remote": rid, "script": node.id, "line": call.token.line,
                "api": concrete_api, "mode": "send", "direction": "client->server",
                "argCount": len(args), "argShapes": shapes, **static_arg_slots(args, infer_arg_type), "command": cmd_lit,
            })
            continue
        if callee.kind == "member":
            _owner_expr, _api_name = callee.data
            _owner_res = resolver.resolve(_owner_expr)
            # Family #5A: Knit / Service-Proxy RPC Signal (`ShopService.ItemBought:Connect(fn)` / `:Fire(...)`)
            if _owner_res.kind == "service_rpc_signal" and method:
                rid, _, _ = _owner_res.value
                if _api_name in {"Connect", "Once", "Wait"}:
                    fn_params = _extract_func_params(args[0], resolver) if args and _api_name != "Wait" else None
                    result["remoteSites"] += 1
                    result["remotes"].append(edge("remote", rid, call.token.line, api=f"OnClientEvent:{_api_name}", mode="listen", direction="server->client", evidence="static-knit-rpc"))
                    proto_events.append({
                        "remote": rid, "script": node.id, "line": call.token.line,
                        "api": f"OnClientEvent:{_api_name}", "mode": "listen", "direction": "server->client",
                        "params": fn_params,
                    })
                    continue
                if _api_name in {"Fire", "FireServer"}:
                    shapes = [_summarize_expr(a, resolver) for a in args[:8]]
                    cmd_lit = _extract_command_literal(args, "FireServer", resolver)
                    result["remoteSites"] += 1
                    result["remotes"].append(edge("remote", rid, call.token.line, api="FireServer", mode="send", direction="client->server", evidence="static-knit-rpc"))
                    proto_events.append({
                        "remote": rid, "script": node.id, "line": call.token.line,
                        "api": "FireServer", "mode": "send", "direction": "client->server",
                        "argCount": len(args), "argShapes": shapes, **static_arg_slots(args, infer_arg_type), "command": cmd_lit,
                    })
                    continue
            # Family #5B: OOP Remote Wrapper Handle (`ShootBridge:Fire(a, b)` / `ShootBridge:Connect(fn)`)
            if _owner_res.kind == "oop_remote_handle":
                handle_target, mod_id, is_missing = _owner_res.value
                oop_w = getattr(export, "module_oop_remote_wrappers", {}).get(mod_id)
                if oop_w:
                    is_send = _api_name in oop_w["sendMethods"]
                    is_listen = _api_name in oop_w["listenMethods"]
                    if is_send or is_listen:
                        if is_missing:
                            folder_id, parts = handle_target
                            rid = _ensure_inferred_remote(export, folder_id, parts, {"RemoteEvent", "RemoteFunction"})
                            ev_tag = "static-oop-inferred"
                        else:
                            rid = handle_target
                            ev_tag = "static-oop-wrapper"
                        rem_cls = export.nodes[rid].cls
                        result["remoteSites"] += 1
                        if is_send:
                            concrete_api = "InvokeServer" if (rem_cls == "RemoteFunction" or "Invoke" in _api_name) else "FireServer"
                            shapes = [_summarize_expr(a, resolver) for a in args[:8]]
                            cmd_lit = _extract_command_literal(args, concrete_api, resolver)
                            result["remotes"].append(edge("remote", rid, call.token.line, api=concrete_api, mode="send", direction="client->server", evidence=ev_tag))
                            proto_events.append({
                                "remote": rid, "script": node.id, "line": call.token.line,
                                "api": concrete_api, "mode": "send", "direction": "client->server",
                                "argCount": len(args), "argShapes": shapes, **static_arg_slots(args, infer_arg_type), "command": cmd_lit,
                            })
                        else:
                            concrete_api = "OnClientInvoke" if rem_cls == "RemoteFunction" else f"OnClientEvent:{_api_name}" if _api_name in {"Connect", "Once", "Wait"} else "OnClientEvent:Connect"
                            fn_params = _extract_func_params(args[0], resolver) if args and _api_name != "Wait" else None
                            result["remotes"].append(edge("remote", rid, call.token.line, api=concrete_api, mode="listen", direction="server->client", evidence=ev_tag))
                            proto_events.append({
                                "remote": rid, "script": node.id, "line": call.token.line,
                                "api": concrete_api, "mode": "listen", "direction": "server->client",
                                "params": fn_params,
                            })
                        continue
        if value.kind == "module_member":
            target_mod, sym = value.value
            if isinstance(sym, str):
                mech["moduleCalls"].append((target_mod, sym, call.token.line))
                disp = getattr(export, "module_remote_dispatchers", {}).get(target_mod)
                if disp and sym in disp["methods"] and args:
                    mspec = disp["methods"][sym]
                    rname_res = resolver.resolve(args[0])
                    result["remoteSites"] += 1
                    if rname_res.kind == "string" and rname_res.value:
                        rname = rname_res.value
                        folder_id = disp["folder"]
                        matched_id = disp["remoteLookup"].get(rname)
                        accepted = {"RemoteEvent", "UnreliableRemoteEvent", "RemoteFunction"}
                        if matched_id is not None:
                            rem_cls = export.nodes[matched_id].cls
                            ev_tag = "static-dispatcher-wrapper"
                        else:
                            matched_id = _ensure_inferred_remote(export, folder_id, (rname,), accepted)
                            rem_cls = export.nodes[matched_id].cls
                            ev_tag = "static-dispatcher-inferred"
                        mode = mspec["mode"]
                        direction = mspec["direction"]
                        if mode == "send":
                            if direction == "client->server":
                                concrete_api = "InvokeServer" if rem_cls == "RemoteFunction" else "FireServer"
                            else:
                                concrete_api = "InvokeClient" if rem_cls == "RemoteFunction" else ("FireAllClients" if mspec.get("allClients") else "FireClient")
                            payload_args = args[1:]
                            shapes = [_summarize_expr(a, resolver) for a in payload_args[:8]]
                            cmd_lit = _extract_command_literal(payload_args, concrete_api, resolver)
                            result["remotes"].append(edge("remote", matched_id, call.token.line, api=concrete_api, mode="send", direction=direction, evidence=ev_tag))
                            proto_events.append({
                                "remote": matched_id, "script": node.id, "line": call.token.line,
                                "api": concrete_api, "mode": "send", "direction": direction,
                                "argCount": len(payload_args), "argShapes": shapes, **static_arg_slots(payload_args, infer_arg_type), "command": cmd_lit,
                            })
                        else:
                            if direction == "server->client":
                                concrete_api = "OnClientInvoke" if rem_cls == "RemoteFunction" else "OnClientEvent:Connect"
                            else:
                                concrete_api = "OnServerInvoke" if rem_cls == "RemoteFunction" else "OnServerEvent:Connect"
                            cb_arg = args[1] if len(args) > 1 else None
                            fn_params = _extract_func_params(cb_arg, resolver)
                            if fn_params is None and len(args) > 2:
                                fn_params = _extract_func_params(args[2], resolver)
                            result["remotes"].append(edge("remote", matched_id, call.token.line, api=concrete_api, mode="listen", direction=direction, evidence=ev_tag))
                            proto_events.append({
                                "remote": matched_id, "script": node.id, "line": call.token.line,
                                "api": concrete_api, "mode": "listen", "direction": direction,
                                "params": fn_params,
                            })
                    else:
                        fallback_api = "FireServer" if mspec["mode"] == "send" and mspec["direction"] == "client->server" else (
                            "FireClient" if mspec["mode"] == "send" else (
                                "OnClientEvent" if mspec["direction"] == "server->client" else "OnServerEvent"
                            )
                        )
                        issue("remote", call.token.line, f"{fallback_api}: dynamic remote name in dispatcher call {sym}(...)", FAMILY_DISPATCHER)
        loader_call = module_call_target(resolver, call)  # roblox-ts TS.import / Nevermore require("Name")
        if loader_call is not None:
            via, target = loader_call
            result["requireSites"] += 1
            if target.kind == "module":
                result["requires"].append(edge("require", target.value, call.token.line, via=via))
            else:
                issue("require", call.token.line, f"{via}: {target.reason}")
            continue
        looks_require = callee.kind == "global" and callee.data == "require" or callee.kind == "binding" and callee.data.name == "require"
        if value.kind == "builtin" and value.value == "require" or looks_require:
            result["requireSites"] += 1
            if value.kind != "builtin" or value.value != "require":
                issue("require", call.token.line, value.reason or "require is shadowed")
            elif len(args) != 1:
                issue("require", call.token.line, "require expects one statically resolvable module argument")
            else:
                target = resolver.module_target(args[0])
                if target.kind == "node" and export.nodes[target.value].cls == "ModuleScript":
                    result["requires"].append(edge("require", target.value, call.token.line))
                else:
                    reason = target.reason or (f"Target has class {export.nodes[target.value].cls}, not ModuleScript" if target.kind == "node" else f"Target is {target.kind}, not an exported ModuleScript")
                    issue("require", call.token.line, reason)
        if callee.kind != "member":
            continue
        owner, api = callee.data
        if api in {"new", "decorate"}:
            bound = tag_component_from_call(resolver, call, node.name)
            if bound is not None:
                result.setdefault("tagComponents", []).append({**bound, "line": call.token.line})
        if api == "GetService" and method and len(args) == 1:
            svc = resolver.resolve(args[0])
            if svc.kind == "string" and svc.value in _NOTABLE_SERVICES:
                mech["services"].add(svc.value)
        elif api in _TAG_APIS and method and args:
            tag_idx = 1 if api in {"HasTag", "AddTag", "RemoveTag"} else 0
            if len(args) > tag_idx:
                tr = resolver.resolve(args[tag_idx])
                if tr.kind == "string" and 1 <= len(tr.value) <= 80:
                    mech["tags"].append((tr.value, call.token.line, api))
        elif api in _ATTR_APIS and method and args:
            ar = resolver.resolve(args[0])
            if ar.kind == "string" and 1 <= len(ar.value) <= 80:
                owner_lbl = _infer_attr_owner(owner, resolver)
                val_ty = _infer_attr_value_type(args[1], resolver) if api == "SetAttribute" and len(args) > 1 else None
                mech["attributes"].append((ar.value, call.token.line, api, owner_lbl, val_ty))
        elif api in {"BindAction", "BindActionAtPriority"} and method and args:
            act = resolver.resolve(args[0])
            if act.kind == "string" and 1 <= len(act.value) <= 80:
                mech["keybinds"].append((f"Action:{act.value}", call.token.line, api))
                mech["triggers"].append((f"Action:{act.value}", call.token.line))
        elif api == "BindToRenderStep" and method and args:
            lbl = resolver.resolve(args[0])
            label = lbl.value if lbl.kind == "string" and 1 <= len(lbl.value) <= 80 else "<dynamic>"
            mech["loops"].append(("BindToRenderStep", call.token.line, label))
        elif api in _MARKETPLACE_APIS and method and args:
            id_idx = 0 if api == "GetProductInfo" else 1
            if len(args) > id_idx:
                ir = resolver.resolve(args[id_idx])
                if ir.kind == "literal" and re.fullmatch(r"\d{4,15}", str(ir.value)):
                    mech["marketplaceIds"].append((str(ir.value), call.token.line, api))
        elif api in _GAMEPLAY_SIGNALS:
            mech["gameplaySignals"].append((api, call.token.line))
        if api in SEND_APIS:
            accepted, direction = SEND_APIS[api]
            if method:
                send_args = args
                shapes = [_summarize_expr(a, resolver) for a in send_args[:8]]
                cmd_lit = _extract_command_literal(send_args, api, resolver)
                remote(owner, api, call.token.line, "send", accepted, direction,
                       {"argCount": len(send_args), "argShapes": shapes, **static_arg_slots(send_args, infer_arg_type), "command": cmd_lit})
            else:
                # Dot-call form is accepted only with an explicit matching receiver.
                lhs = resolver.resolve(owner)
                rhs = resolver.resolve(args[0]) if args else Resolved("unknown")
                if lhs.kind == rhs.kind == "node" and lhs.value == rhs.value:
                    send_args = args[1:]
                    shapes = [_summarize_expr(a, resolver) for a in send_args[:8]]
                    cmd_lit = _extract_command_literal(send_args, api, resolver)
                    remote(owner, api, call.token.line, "send", accepted, direction,
                           {"argCount": len(send_args), "argShapes": shapes, **static_arg_slots(send_args, infer_arg_type), "command": cmd_lit})
                elif api in {"Fire", "Invoke"} and not (lhs.kind == "node" and export.nodes[lhs.value].cls in accepted):
                    # Generic dot-calls like `Weapon.Fire(true)` on non-Bindable owners are ordinary Lua functions.
                    pass
                else:
                    result["remoteSites"] += 1
                    issue("remote", call.token.line, f"{api}: dot call has no proven matching receiver", remote_family(api, lhs.family))
        elif api in {"Connect", "Once", "Wait"}:
            event = resolver.resolve(owner)
            fn_params = _extract_func_params(args[0], resolver) if args and api != "Wait" else None
            if event.kind == "local_bindable":
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif event.kind == "event" and method:
                ident, event_api = event.value
                _, direction = EVENT_APIS[event_api]
                result["remoteSites"] += 1
                result["remotes"].append(edge("remote", ident, call.token.line, api=f"{event_api}:{api}", mode="listen", direction=direction,
                                                evidence=SHARED_EVIDENCE if _reads_shared_global(owner) else "static-source"))
                proto_events.append({"remote": ident, "script": node.id, "line": call.token.line,
                                     "api": f"{event_api}:{api}", "mode": "listen", "direction": direction,
                                     "params": fn_params})
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif event.kind == "inferred_event" and method:
                (parent_id, parts), event_api = event.value
                accepted, direction = EVENT_APIS[event_api]
                ident = _ensure_inferred_remote(export, parent_id, parts, accepted)
                result["remoteSites"] += 1
                result["remotes"].append(edge("remote", ident, call.token.line, api=f"{event_api}:{api}", mode="listen", direction=direction,
                                                evidence=SHARED_EVIDENCE if _reads_shared_global(owner) else "static-inferred-child"))
                proto_events.append({"remote": ident, "script": node.id, "line": call.token.line,
                                     "api": f"{event_api}:{api}", "mode": "listen", "direction": direction,
                                     "params": fn_params})
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif event.kind == "node" and event.reason == "proxy-remote-registry" and export.nodes[event.value].cls in REMOTES and method:
                ident = event.value
                direction = "local" if export.nodes[ident].cls.startswith("Bindable") else "server->client"
                result["remoteSites"] += 1
                result["remotes"].append(edge("remote", ident, call.token.line, api=f"Proxy:{api}", mode="listen", direction=direction, evidence="static-proxy-registry"))
                proto_events.append({"remote": ident, "script": node.id, "line": call.token.line,
                                     "api": f"Proxy:{api}", "mode": "listen", "direction": direction,
                                     "params": fn_params})
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif event.kind == "missing_child" and event.reason == "proxy-remote-registry" and method:
                parent_id, parts = event.value
                ident = _ensure_inferred_remote(export, parent_id, parts, {"BindableEvent"})
                result["remoteSites"] += 1
                result["remotes"].append(edge("remote", ident, call.token.line, api=f"Proxy:{api}", mode="listen", direction="local", evidence="static-proxy-inferred"))
                proto_events.append({"remote": ident, "script": node.id, "line": call.token.line,
                                     "api": f"Proxy:{api}", "mode": "listen", "direction": "local",
                                     "params": fn_params})
                if owner.kind == "member":
                    consumed_events.add(owner)
            elif owner.kind == "member" and owner.data[1] in EVENT_APIS:
                base, event_api = owner.data
                accepted, direction = EVENT_APIS[event_api]
                remote(base, event_api, call.token.line, "listen", accepted, direction, {"params": fn_params})
                consumed_events.add(owner)
            elif owner.kind == "member" and method:
                ev_name = owner.data[1]
                if ev_name in _LOOP_EVENTS:
                    mech["loops"].append((f"{ev_name}:{api}", call.token.line, ""))
                elif ev_name in {"InputBegan", "InputEnded", "InputChanged"}:
                    mech["keybinds"].append((f"UIS.{ev_name}", call.token.line, api))
                    mech["triggers"].append((f"UIS.{ev_name}", call.token.line))
                elif ev_name in _TRIGGER_EVENTS:
                    mech["triggers"].append((ev_name, call.token.line))
    if pace_call is not None and len(proto_events) > pace_mark:
        tag_pacing()
    for left, right in parser.assignments:
        owner, api = left.data
        if api in _GAMEPLAY_SIGNALS:
            mech["gameplaySignals"].append((api, left.token.line))
        if api in CALLBACK_APIS:
            accepted, direction = CALLBACK_APIS[api]
            clear = right.kind in {"nil", "literal"} and right.data in {None, "nil"}
            fn_params = None if clear else _extract_func_params(right, resolver)
            remote(owner, api, left.token.line, "clear-handler" if clear else "handler", accepted, direction,
                   None if clear else {"params": fn_params})
    for member in parser.members:
        owner, api = member.data
        enum_hit = _enum_chain(member)
        if enum_hit and enum_hit[0] in {"KeyCode", "UserInputType"}:
            mech["keybinds"].append((f"{enum_hit[0]}.{enum_hit[1]}", member.token.line, "Enum"))
        if api in EVENT_APIS and member not in consumed_events and member not in called_members:
            accepted, direction = EVENT_APIS[api]
            remote(owner, api, member.token.line, "reference", accepted, direction)
    if node.cls == "ModuleScript":
        returned = [resolver.resolve(values[0]) for values in parser.returns if len(values) == 1]
        if len(returned) != len(parser.returns) or not returned:
            result["exportsStatus"] = "unknown"
            issue("exports", 1, "No single returned table could be established")
        elif all(value.kind == "table" and value.value is returned[0].value for value in returned):
            table = returned[0].value
            functions = []
            uncertain = set()
            removed = set()
            for left, right in parser.assignments:
                owner, name = left.data
                resolved = resolver.resolve(owner)
                if resolved.kind == "table" and resolved.value is table and right.kind != "function":
                    if right.kind == "literal" and right.data == "nil":
                        removed.add(name)
                    else:
                        uncertain.add(name)
            for owner, name, line, method in parser.functions:
                resolved = resolver.resolve(owner)
                if resolved.kind == "table" and resolved.value is table:
                    if name in removed or name in uncertain:
                        issue("exports", line, f"Export {name!r} is overwritten/deleted; it is not asserted")
                    else:
                        functions.append({"name": name, "line": line, "method": method})
            result["exports"] = sorted(functions, key=lambda value: (value["name"], value["line"]))
            result["exportsStatus"] = "partial-table" if any(item["kind"] == "exports" for item in result["unresolved"]) else "static-table"
            if isinstance(table.data, tuple):
                t_fields, t_total = table.data
                fn_names = {f["name"] for f in functions}
                data_keys = [k for k, v in t_fields if isinstance(k, str) and k not in fn_names and v.kind != "function"]
                if (t_total >= 2 and not functions) or (t_total >= 5 and len(data_keys) >= 4):
                    mech["dataTable"] = {"entries": t_total, "sampleKeys": data_keys[:12]}
        elif all(value.kind in {"literal", "string", "function"} for value in returned):
            result["exportsStatus"] = "non-table"
        elif all(value.kind == "module" and value.value == returned[0].value for value in returned):
            result["exportsStatus"] = "re-export"
            result["reexportOf"] = returned[0].value
        else:
            result["exportsStatus"] = "unknown"
            issue("exports", parser.returns[0][0].token.line if parser.returns[0] else 1, "Returned value/table is dynamic or re-exported; exports are not guessed")
    mech["pitfalls"] = _detect_static_pitfalls(node, parser)

    def parse_module(mid):
        mod = export.nodes.get(mid)
        return None if mod is None or mod.missing else _cached_parse(mod, parse_cache)[0]

    result.update(extract_app_patterns(resolver, parser, node, result["remotes"], parse_module))  # codeUi / appState / playerData
    listener_types = None
    for ev in proto_events:
        params = ev.get("params")
        if not isinstance(params, _Params):
            continue
        ev["params"] = list(params)
        if ev.get("direction") in {"server->client", "client->server"} and ev.get("mode") in {"listen", "handler"} and params.fn is not None:
            if listener_types is None:
                listener_types = make_listener_usage_inferer(parser)
            ptypes = listener_types(params.fn)
            if ev["direction"] == "server->client" and any(ptypes):
                ev["paramTypes"] = ptypes
                pvia = listener_types.via(params.fn)
                if any(pvia):
                    ev["paramTypeVia"] = pvia
            pkeys = listener_types.keys(params.fn)
            if any(pkeys):
                ev["paramKeys"] = pkeys
    return result, proto_events, mech



def _extract_module_static_exports(export, node, parse_cache):
    """Pre-pass: collect statically resolved string/Instance/nested fields exported by a ModuleScript."""
    if node.missing or node.cls != "ModuleScript":
        return {}
    if node.sha in parse_cache:
        parser, cached_error = parse_cache[node.sha]
    else:
        parser, cached_error = None, None
        try:
            parser = Parser(node.text)
            parser.block()
            parser.tokens = []
            parser.scopes = []
        except (SyntaxIssue, RecursionError) as error:
            cached_error = error
        parse_cache[node.sha] = (parser, cached_error)
    if cached_error is not None or parser is None or not parser.returns:
        return {}
    resolver = Resolver(export, node, parser)
    returned = [resolver.resolve(values[0]) for values in parser.returns if len(values) == 1]
    if len(returned) != len(parser.returns) or not returned:
        return {}
    if not all(v.kind == "table" and v.value is returned[0].value for v in returned):
        return {}
    root_tbl = returned[0].value

    def extract_table(tbl_expr, depth=0):
        out = {}
        if not isinstance(tbl_expr.data, tuple):
            return out
        ctor_fields, _ = tbl_expr.data
        candidate_names = []
        seen_names = set()
        for k, _ in ctor_fields:
            if isinstance(k, str) and k not in seen_names:
                seen_names.add(k)
                candidate_names.append(k)
        # Include single-assigned top-level fields (`M.KEY = ...`)
        if depth == 0:
            for left, _ in parser.assignments:
                lhs_owner, fname = left.data
                if isinstance(fname, str) and fname not in seen_names:
                    if lhs_owner.kind == "binding" and not lhs_owner.data.mutated and lhs_owner.data.value is tbl_expr:
                        seen_names.add(fname)
                        candidate_names.append(fname)
        for fname in candidate_names[:120]:
            f_expr = resolver._get_table_field_expr(tbl_expr, fname)
            if f_expr is None:
                continue
            r = resolver.resolve(f_expr)
            if r.kind in {"string", "node", "missing_child", "event", "inferred_event"}:
                out[fname] = r
            elif r.kind == "table" and depth == 0:
                sub = extract_table(r.value, depth + 1)
                if sub:
                    out[fname] = Resolved("module_subtable", sub)
        return out

    return extract_table(root_tbl, 0)


def _extract_module_proxy_behaviors(export, node, parse_cache):
    """Detect universal metatable-proxy ModuleScript patterns statically (zero hardcoding):

    1. Module auto-loader: `setmetatable(M, { __index = ... })` scanning descendant ModuleScripts
       (e.g. Knit / Aero / Client framework loaders where `Client.Events` -> descendant `Events` ModuleScript).
    2. Remote-folder registry proxy: `setmetatable(E, { __index = ... })` wrapping
       `<RemoteFolder>:FindFirstChild(name)` / `:WaitForChild(name)` where `<RemoteFolder>` contains
       actual Remote/Bindable instances (e.g. `Client.Events.BuyItem:FireServer(...)`).
    """
    if node.missing or node.cls != "ModuleScript":
        return {}, None
    text = node.text
    if "__index" not in text or "setmetatable" not in text:
        return {}, None
    cached = parse_cache.get(node.sha)
    if cached is None:
        return {}, None
    parser, cached_error = cached
    if cached_error is not None or parser is None:
        return {}, None

    autoload = {}
    if "GetChildren" in text or "GetDescendants" in text or "require" in text:
        # Walk all descendant ModuleScripts of `node.id` and collect uniquely named children.
        counts = {}
        first_id = {}
        stack = list(export.children.get(node.id, ()))
        seen = set()
        while stack:
            cid = stack.pop()
            if cid in seen:
                continue
            seen.add(cid)
            cnode = export.nodes.get(cid)
            if cnode is None:
                continue
            if cnode.cls == "ModuleScript":
                counts[cnode.name] = counts.get(cnode.name, 0) + 1
                first_id.setdefault(cnode.name, cid)
            stack.extend(export.children.get(cid, ()))
        for name, cnt in counts.items():
            if cnt == 1:
                autoload[name] = first_id[name]

    remote_folder = None
    resolver = Resolver(export, node, parser)
    best = None  # (remote_child_count, folder_id)
    for call in parser.calls:
        callee, _, method = call.data
        if not method or callee.kind != "member":
            continue
        owner_expr, api = callee.data
        if api not in {"FindFirstChild", "WaitForChild"}:
            continue
        owner = resolver.resolve(owner_expr)
        if owner.kind != "node":
            continue
        fid = owner.value
        rem_count = sum(
            1 for cid in export.children.get(fid, ())
            if export.nodes[cid].cls in REMOTES
        )
        if rem_count > 0:
            cand = (rem_count, fid)
            if best is None or cand[0] > best[0] or (cand[0] == best[0] and cand[1] < best[1]):
                best = cand
    if best is not None:
        remote_folder = best[1]

    return autoload, remote_folder


def _extract_module_dispatcher_behaviors(export, node, parse_cache):
    """Detect universal Remote Dispatcher / Wrapper ModuleScripts (zero hardcoding).

    Matches centralized networking modules (Bee Swarm's `Events.ClientCall(name, ...)`,
    Knit/Net/BridgeNet/custom wrappers) that:
    1. Index a container of RemoteEvent/RemoteFunction instances (`script`, `script:GetChildren()`,
       `ReplicatedStorage.Remotes`, etc.), and
    2. Export methods whose bodies invoke network Remote APIs (`FireServer`, `InvokeServer`,
       `FireClient`, `FireAllClients`, `InvokeClient`, `OnClientEvent`, `OnClientInvoke`,
       `OnServerEvent`, `OnServerInvoke`) on a looked-up remote.
    """
    if node.missing or node.cls != "ModuleScript":
        return None
    text = node.text
    _NET_MARKERS = ("FireServer", "InvokeServer", "FireClient", "FireAllClients", "InvokeClient", "OnClientEvent", "OnClientInvoke", "OnServerEvent", "OnServerInvoke")
    if not any(m in text for m in _NET_MARKERS):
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

    # 1. Identify the container holding Remote instances (either `script` itself or a referenced folder).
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
    best_lookup = {}
    for fid in candidate_folders:
        direct_lookup = {}
        for cid in export.children.get(fid, ()):
            cnode = export.nodes[cid]
            if cnode.cls in REMOTES:
                direct_lookup.setdefault(cnode.name, cid)
        if len(direct_lookup) > len(best_lookup):
            best_folder = fid
            best_lookup = direct_lookup
    if best_folder is None or not best_lookup:
        return None

    # 2. Classify exported methods on `root_tbl` by scanning each function's line span.
    lines = text.split("\n")
    exported_fns = []
    for owner, fname, line, is_method in parser.functions:
        resolved = resolver.resolve(owner)
        if resolved.kind == "table" and resolved.value is root_tbl:
            exported_fns.append((line, fname, is_method))
    exported_fns.sort(key=lambda x: x[0])
    if not exported_fns:
        return None

    # Also track all top-level function declaration lines so spans don't bleed into helper functions.
    all_fn_lines = sorted({ln for _, _, ln, _ in parser.functions} | {
        idx for idx, l in enumerate(lines, 1) if l.lstrip().startswith(("local function ", "function "))
    })

    methods = {}
    for idx, (start_ln, fname, is_method) in enumerate(exported_fns):
        next_lines = [ln for ln in all_fn_lines if ln > start_ln]
        end_ln = (next_lines[0] - 1) if next_lines else len(lines)
        body = "\n".join(lines[start_ln - 1 : end_ln])
        # A genuine remote dispatcher method must look up its parameter dynamically
        # (e.g. `cache[p1]`, `folder:FindFirstChild(p1)`, `folder:WaitForChild(p1)`),
        # not be an ordinary utility helper like `Info.hideGUI(frame)` that calls a fixed remote.
        head_line = lines[start_ln - 1]
        m_param = re.search(r"\(\s*([A-Za-z_][A-Za-z0-9_]*)", head_line)
        first_param = m_param.group(1) if m_param else None
        if not first_param:
            continue
        has_dynamic_lookup = (
            f"[{first_param}]" in body
            or f"FindFirstChild({first_param}" in body
            or f"WaitForChild({first_param}" in body
        )
        if not has_dynamic_lookup:
            continue
        has_cs_send = "FireServer" in body or "InvokeServer" in body
        has_sc_send = "FireClient" in body or "FireAllClients" in body or "InvokeClient" in body
        has_sc_listen = "OnClientEvent" in body or "OnClientInvoke" in body
        has_cs_listen = "OnServerEvent" in body or "OnServerInvoke" in body
        if has_cs_send and not has_sc_send:
            methods[fname] = {"mode": "send", "direction": "client->server", "isMethod": is_method}
        elif has_sc_send and not has_cs_send:
            methods[fname] = {
                "mode": "send",
                "direction": "server->client",
                "allClients": "FireAllClients" in body and "FireClient" not in body,
                "isMethod": is_method,
            }
        elif has_sc_listen and not has_cs_listen:
            methods[fname] = {"mode": "listen", "direction": "server->client", "isMethod": is_method}
        elif has_cs_listen and not has_sc_listen:
            methods[fname] = {"mode": "listen", "direction": "client->server", "isMethod": is_method}

    if not methods:
        return None
    return {"folder": best_folder, "remoteLookup": best_lookup, "methods": methods}



