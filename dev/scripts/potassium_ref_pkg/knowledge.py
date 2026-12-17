"""Roblox ecosystem knowledge: known libraries (with versions), roblox-ts imports, name-based module
loaders (Nevermore) and tag-bound components (RbxUtil Component, Nevermore Binder, Flamework).

Everything here is static and evidence-based: nothing is executed, and a guess that cannot be proven stays
"unknown". To teach the tool a new library, add one row to LIBRARIES; no other file needs to change.
"""
from __future__ import annotations

import re

# One row per library. Fields:
#   name     display name
#   category coarse role, for agents deciding what to skip
#   names    lower-case ModuleScript names the library usually has
#   wally    Wally package names ("scope_name" as it appears under Packages/_Index)
#   npm      roblox-ts / npm package names ("@scope/name" as it appears under node_modules)
#   markers  strings that survive decompilation (string constants, table fields, method names); the more
#            specific the better. A name match needs 2 markers; a renamed copy needs 3.
LIBRARIES = [
    {"name": "Promise", "category": "async", "names": ["promise"], "wally": ["evaera_promise"],
     "npm": ["@rbxts/promise"], "markers": ["unhandledRejection", "andThenCall", "Promise.Status", "_unhandledRejection", "Cancelled", "awaitStatus"]},
    {"name": "Signal", "category": "events", "names": ["signal", "goodsignal", "lemonsignal", "fastsignal"],
     "wally": ["sleitnick_signal", "stravant_goodsignal", "data-oriented-house_lemonsignal"], "npm": ["@rbxts/signal", "@rbxts/goodsignal"],
     "markers": ["_handlerListHead", "ConnectOnce", "DisconnectAll", "_connected", "_signal", "freeRunnerThread"]},
    {"name": "Janitor", "category": "cleanup", "names": ["janitor"], "wally": ["howmanysmall_janitor"],
     "npm": ["@rbxts/janitor"], "markers": ["LinkToInstance", "CurrentlyCleaning", "AddPromise", "SuppressInstanceReDestroy", "RemoveNoClean"]},
    {"name": "Maid", "category": "cleanup", "names": ["maid"], "wally": ["quenty_maid"], "npm": ["@quenty/maid"],
     "markers": ["GiveTask", "DoCleaning", "GivePromise", "_tasks"]},
    {"name": "Trove", "category": "cleanup", "names": ["trove"], "wally": ["sleitnick_trove"], "npm": [],
     "markers": ["AttachToInstance", "AddPromise", "_objects", "_cleaning", "BindToRenderStep"]},
    {"name": "Knit", "category": "framework", "names": ["knit", "knitclient", "knitserver"], "wally": ["sleitnick_knit"],
     "npm": ["@rbxts/knit"], "markers": ["CreateService", "CreateController", "AddServices", "AddControllers", "OnStart"]},
    {"name": "Component", "category": "framework", "names": ["component"], "wally": ["sleitnick_component"], "npm": [],
     "markers": ["HeartbeatUpdate", "RenderSteppedUpdate", "FromInstance", "GetAll", "ComponentStarted", "Ancestors"]},
    {"name": "TableUtil", "category": "utility", "names": ["tableutil"], "wally": ["sleitnick_table-util"], "npm": [],
     "markers": ["Reconcile", "SwapRemoveFirstValue", "DecodeJSON", "EncodeJSON", "Truncate", "Lock"]},
    {"name": "t", "category": "type-check", "names": ["t"], "wally": ["osyrisrblx_t"], "npm": ["@rbxts/t"],
     "markers": ["strictInterface", "instanceIsA", "optional", "union", "intersection", "keyOf"]},
    {"name": "Fusion", "category": "ui", "names": ["fusion"], "wally": ["elttob_fusion"], "npm": ["@rbxts/fusion"],
     "markers": ["Computed", "ForPairs", "ForValues", "ForKeys", "Hydrate", "OnChange"]},
    {"name": "React", "category": "ui", "names": ["react", "reactroblox", "react-roblox"], "wally": ["jsdotlua_react", "jsdotlua_react-roblox"],
     "npm": ["@rbxts/react", "@rbxts/react-roblox"], "markers": ["createElement", "useState", "useEffect", "createRoot", "forwardRef"]},
    {"name": "Roact", "category": "ui", "names": ["roact"], "wally": ["roblox_roact"], "npm": ["@rbxts/roact"],
     "markers": ["createElement", "createFragment", "mount", "unmount", "PureComponent", "createBinding"]},
    {"name": "Rodux", "category": "state", "names": ["rodux"], "wally": ["roblox_rodux"], "npm": ["@rbxts/rodux"],
     "markers": ["createReducer", "combineReducers", "thunkMiddleware", "loggerMiddleware", "Store"]},
    {"name": "Reflex", "category": "state", "names": ["reflex"], "wally": ["littensy_reflex"], "npm": ["@rbxts/reflex"],
     "markers": ["createProducer", "combineProducers", "createBroadcaster", "createBroadcastReceiver", "loggerMiddleware"]},
    {"name": "Charm", "category": "state", "names": ["charm"], "wally": ["littensy_charm"], "npm": ["@rbxts/charm"],
     "markers": ["atom", "computed", "subscribe", "observe", "effect", "peek"]},
    {"name": "Matter", "category": "ecs", "names": ["matter"], "wally": ["evaera_matter"], "npm": ["@rbxts/matter"],
     "markers": ["useHookState", "queryChanged", "useThrottle", "useEvent", "insertMany"]},
    {"name": "jecs", "category": "ecs", "names": ["jecs"], "wally": ["ukendio_jecs"], "npm": ["@rbxts/jecs"],
     "markers": ["ChildOf", "pair", "OnAdd", "OnRemove", "archetype", "component_index"]},
    {"name": "ProfileService", "category": "data", "names": ["profileservice"], "wally": ["etheroit_profileservice"], "npm": ["@rbxts/profileservice"],
     "markers": ["LoadProfileAsync", "ListenToRelease", "GetProfileStore", "ServiceLocked", "IssueQueue"]},
    {"name": "ProfileStore", "category": "data", "names": ["profilestore"], "wally": ["lm-loleris_profilestore"], "npm": [],
     "markers": ["StartSessionAsync", "OnSessionEnd", "EndSession", "MessageAsync", "IsActive"]},
    {"name": "ReplicaService", "category": "data", "names": ["replicaservice", "replicacontroller", "replica"], "wally": ["lm-loleris_replica"], "npm": [],
     "markers": ["NewReplica", "ListenToChange", "ListenToRaw", "RequestData", "ReplicaOfClassCreated"]},
    {"name": "TopbarPlus", "category": "ui", "names": ["topbarplus", "icon"], "wally": ["1foreverhd_topbarplus"], "npm": ["@rbxts/topbar-plus"],
     "markers": ["setLabel", "setImage", "bindToggleKey", "setDropdown", "setMenu", "IconController"]},
    {"name": "ZonePlus", "category": "gameplay", "names": ["zone", "zoneplus"], "wally": ["1foreverhd_zoneplus"], "npm": ["@rbxts/zone-plus"],
     "markers": ["playerEntered", "playerExited", "localPlayerEntered", "itemEntered", "ZoneController"]},
    {"name": "FastCast", "category": "gameplay", "names": ["fastcast", "fastcastredux"], "wally": [], "npm": [],
     "markers": ["RayHit", "LengthChanged", "CastTerminating", "RaycastParams", "CosmeticBulletTemplate", "ActiveCast"]},
    {"name": "Cmdr", "category": "admin", "names": ["cmdr", "cmdrclient"], "wally": ["evaera_cmdr"], "npm": ["@rbxts/cmdr"],
     "markers": ["RegisterDefaultCommands", "RegisterHooksIn", "Dispatcher", "Registry", "CmdrClient"]},
    {"name": "Iris", "category": "ui", "names": ["iris"], "wally": ["michael-48_iris"], "npm": ["@rbxts/iris"],
     "markers": ["WidgetConstructor", "_widgets", "ConnectFn", "Window", "_cycle"]},
    {"name": "BridgeNet2", "category": "network", "names": ["bridgenet2", "bridgenet"], "wally": ["ffrostflame_bridgenet2"], "npm": ["@rbxts/bridgenet2"],
     "markers": ["ReferenceBridge", "ClientBridge", "ServerBridge", "ReferenceIdentifier"]},
    {"name": "ByteNet", "category": "network", "names": ["bytenet"], "wally": ["ffrostflame_bytenet"], "npm": ["@rbxts/bytenet"],
     "markers": ["definePacket", "defineNamespace", "struct", "uint8", "float32"]},
    {"name": "Red", "category": "network", "names": ["red"], "wally": ["red-blox_red"], "npm": ["@rbxts/red"],
     "markers": ["SharedEvent", "SharedSignalEvent", "Function", "Event"]},
    {"name": "Comm", "category": "network", "names": ["comm"], "wally": ["sleitnick_comm"], "npm": [],
     "markers": ["ClientComm", "ServerComm", "WrapMethod", "CreateProperty", "BuildObject"]},
    {"name": "Spring", "category": "motion", "names": ["spring", "spr"], "wally": ["fraktality_spr"], "npm": ["@rbxts/spr"],
     "markers": ["Damper", "Speed", "Velocity", "Impulse", "TimeSkip", "completed"]},
    {"name": "Flipper", "category": "motion", "names": ["flipper"], "wally": ["reselim_flipper"], "npm": ["@rbxts/flipper"],
     "markers": ["SingleMotor", "GroupMotor", "Instant", "onStep", "onComplete"]},
    {"name": "Otter", "category": "motion", "names": ["otter"], "wally": ["jsdotlua_otter"], "npm": [],
     "markers": ["createSingleMotor", "createGroupMotor", "spring", "instant", "ease"]},
    {"name": "Binder", "category": "framework", "names": ["binder", "playerbinder"], "wally": ["quenty_binder"], "npm": ["@quenty/binder"],
     "markers": ["GetConstructor", "ObserveInstance", "GetClassAddedSignal", "GetClassRemovingSignal", "BindClient"]},
    {"name": "Flamework", "category": "framework", "names": ["flamework"], "wally": [], "npm": ["@flamework/core", "@flamework/components", "@flamework/networking"],
     "markers": ["$c:", "Flamework", "addPaths", "ignite", "implements"]},
    {"name": "Zap", "category": "network", "names": ["zap"], "wally": [], "npm": [],
     "markers": ["buffer.create", "buffer.writeu8", "outgoing_buff", "incoming_buff", "SendEvents"]},
    {"name": "Blink", "category": "network", "names": ["blink"], "wally": [], "npm": [],
     "markers": ["buffer.create", "buffer.writeu8", "SendBuffer", "RecieveBuffer", "Invocations"]},
    {"name": "Tween", "category": "motion", "names": ["tween"], "wally": [], "npm": [],
     "markers": ["EasingStyle", "EasingDirection", "Lerp", "Completed"]},
    {"name": "Jest", "category": "test", "names": ["jest", "jestglobals"], "wally": ["jsdotlua_jest", "jsdotlua_jest-globals"], "npm": [],
     "markers": ["describe", "expect", "beforeEach", "runCLI"]},
    {"name": "TestEZ", "category": "test", "names": ["testez"], "wally": ["roblox_testez"], "npm": ["@rbxts/testez"],
     "markers": ["TestBootstrap", "TestPlanner", "describe", "expect", "beforeEach"]},
]

# Folder names where packages live (Wally, roblox-ts, Nevermore, hand-vendored).
LIBRARY_DIRS = {"packages", "_index", "devpackages", "wallypackages", "serverpackages", "node_modules", "roblox_packages",
                "lune_packages", "libs", "libraries", "vendor", "wally", "thirdparty", "third_party", "lib", "externals"}

_BY_NAME = {}
_BY_WALLY = {}
_BY_NPM = {}
for _lib in LIBRARIES:
    for _n in _lib["names"]:
        _BY_NAME.setdefault(_n, _lib)
    for _w in _lib["wally"]:
        _BY_WALLY[_w] = _lib
    for _p in _lib["npm"]:
        _BY_NPM[_p] = _lib

# Wally lays packages out as Packages/_Index/<scope>_<name>@<version>/<name>.
_WALLY_DIR_RE = re.compile(r"^([a-z0-9-]+)_([a-z0-9_.-]+)@(\d[0-9A-Za-z.+-]*)$", re.IGNORECASE)
# Packages/<Name> link modules: `return require(script.Parent._Index["scope_name@1.2.3"]["name"])`.
_WALLY_LINK_RE = re.compile(r"_Index\s*(?:\[\s*[\"']|\.)([a-z0-9-]+_[a-z0-9_.-]+@\d[0-9A-Za-z.+-]*)", re.IGNORECASE)
_LICENSE_HINTS = ("github.com", "mit license", "licensed under", "copyright (c)")
_MARKER_SCAN_BYTES = 60000


def _lib_info(lib, package=None, version=None, evidence="", confidence="high"):
    out = {"name": lib["name"] if lib else package, "category": lib["category"] if lib else "unknown",
           "evidence": evidence, "confidence": confidence}
    if package:
        out["package"] = package
    if version:
        out["version"] = version
    return out


def _wally_from_dir(seg):
    m = _WALLY_DIR_RE.match(seg)
    if not m:
        return None
    package = f"{m.group(1).lower()}_{m.group(2).lower()}"
    return _lib_info(_BY_WALLY.get(package), package=package, version=m.group(3), evidence="wally-path")


def _npm_from_segments(segments):
    low = [s.lower() for s in segments]
    for i, seg in enumerate(low[:-1]):
        if seg != "node_modules":
            continue
        rest = segments[i + 1:]
        if not rest:
            continue
        if rest[0].startswith("@") and len(rest) >= 2:
            package = f"{rest[0].lower()}/{rest[1].lower()}"
        else:
            package = rest[0].lower()
        return _lib_info(_BY_NPM.get(package), package=package, evidence="npm-path")
    return None


# Markers are matched against the set of identifiers in the script head (one regex pass, ~1 ms per 60 KB);
# the few markers that are not plain identifiers ("Promise.Status", "$c:") use a substring test.
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ALL_MARKERS = {m for lib in LIBRARIES for m in lib["markers"]}
_WORD_MARKERS = {m for m in _ALL_MARKERS if _IDENT_RE.fullmatch(m)}
_OTHER_MARKERS = sorted(_ALL_MARKERS - _WORD_MARKERS)


def _markers_in(text):
    head = text[:_MARKER_SCAN_BYTES]
    found = _WORD_MARKERS.intersection(_IDENT_RE.findall(head))
    found.update(m for m in _OTHER_MARKERS if m in head)
    return found


def _marker_hits(lib, found):
    return sum(1 for marker in lib["markers"] if marker in found)


_CACHE = {}


def detect_library(node):
    """Return {name, category, package?, version?, evidence, confidence} when the script is library code, else None.

    high: Wally/npm path, a Wally link module, or a known name plus a vendor folder / license header / 2 markers.
    medium: a renamed copy whose text matches 3+ markers of one library (reported, never used to hide code).
    """
    key = (node.id, node.sha, node.logical)
    if key in _CACHE:
        return _CACHE[key]
    result = _detect(node)
    if len(_CACHE) > 200000:
        _CACHE.clear()
    _CACHE[key] = result
    return result


def _detect(node):
    if node.cls != "ModuleScript":
        return None
    segments = tuple(str(s) for s in node.segments)
    for seg in reversed(segments[:-1]):
        info = _wally_from_dir(seg)
        if info:
            return info
    info = _npm_from_segments(segments)
    if info:
        return info
    text = node.text or ""
    if not node.missing and len(text) < 600:
        m = _WALLY_LINK_RE.search(text)
        if m and "require" in text:
            info = _wally_from_dir(m.group(1))
            if info:
                info["evidence"] = "wally-link"
                return info
    lib = _BY_NAME.get(str(node.name).lower())
    in_lib_dir = any(seg.lower() in LIBRARY_DIRS for seg in segments[:-1])
    if lib is not None:
        if in_lib_dir:
            return _lib_info(lib, evidence="name+vendor-folder")
        head = text[:600].lower()
        if any(h in head for h in _LICENSE_HINTS):
            return _lib_info(lib, evidence="name+license-header")
        if not node.missing and _marker_hits(lib, _markers_in(text)) >= 2:
            return _lib_info(lib, evidence="name+markers")
        return None
    if node.missing or not text:
        return None
    found = _markers_in(text)
    if len(found) < 3:
        return None
    best, best_hits = None, 0
    for cand in LIBRARIES:
        hits = _marker_hits(cand, found)
        if hits > best_hits:
            best, best_hits = cand, hits
    if best is not None and best_hits >= 3 and best_hits * 2 > len(best["markers"]):
        return _lib_info(best, evidence="markers-only", confidence="medium")
    return None


# ---------------------------------------------------------------------------------------------------------
# roblox-ts runtime: `local TS = require(ReplicatedStorage.rbxts_include.RuntimeLib)` (or `_G[script]`), then
# `TS.import(script, base, "a", "b")` and `TS.getModule(script, "@rbxts", "name")`.

RBXTS_RUNTIME_NAMES = {"RuntimeLib"}


def _is_ts_runtime(resolver, owner_expr, owner):
    if owner.kind == "module" and resolver.export.nodes[owner.value].name in RBXTS_RUNTIME_NAMES:
        return True
    if owner_expr.kind == "global" and owner_expr.data == "TS":
        return True
    if owner_expr.kind == "binding":
        binding = owner_expr.data
        if binding.name == "TS" and not binding.mutated:
            return True
        value = binding.value
        # `local TS = _G[script]` (the runtime is injected per script by roblox-ts).
        if (value is not None and not binding.mutated and value.kind == "member" and value.data[0].kind == "global"
                and value.data[0].data == "_G" and not isinstance(value.data[1], str)
                and getattr(value.data[1], "kind", "") == "global" and value.data[1].data == "script"):
            return True
    return False


def _node_modules_roots(resolver, owner):
    from .resolver import Resolved
    roots = []
    if owner.kind == "module":
        parent = resolver.parent(Resolved("node", owner.value))
        nm = resolver.child(parent, "node_modules") if parent.kind == "node" else None
        if nm is not None and nm.kind == "node":
            roots.append(nm)
    current = Resolved("node", resolver.script.id)
    for _ in range(64):
        current = resolver.parent(current)
        if current.kind != "node":
            break
        nm = resolver.child(current, "node_modules")
        if nm.kind == "node":
            roots.append(nm)
            break
    return roots


def resolve_rbxts_call(resolver, owner_expr, owner, name, args, follow):
    """Resolved for `TS.import(...)` / `TS.getModule(...)`, or None when the call is not a roblox-ts runtime call."""
    if name not in {"import", "getModule"} or not _is_ts_runtime(resolver, owner_expr, owner):
        return None
    from .resolver import Resolved
    if name == "getModule":
        strings = []
        for arg in args[1:3]:
            value = follow(arg)
            if value.kind != "string":
                return Resolved("unknown", reason="roblox-ts getModule with a dynamic package name")
            strings.append(value.value)
        if not strings:
            return Resolved("unknown", reason="roblox-ts getModule without a package name")
        scope, package = ("@rbxts", strings[0]) if len(strings) == 1 else (strings[0], strings[1])
        for root in _node_modules_roots(resolver, owner):
            found = resolver.child(resolver.child(root, scope), package)
            if found.kind == "node":
                return found
        return Resolved("unknown", reason=f"roblox-ts package {scope}/{package} not found under node_modules")
    if len(args) < 2:
        return Resolved("unknown", reason="roblox-ts import without a module argument")
    target = follow(args[1])
    for arg in args[2:]:
        part = follow(arg)
        if part.kind != "string":
            return Resolved("unknown", reason="roblox-ts import with a dynamic path component")
        target = resolver.child(target, part.value)
        if target.kind not in {"node", "game"}:
            return Resolved("unknown", reason=target.reason or "roblox-ts import path not found")
    if target.kind == "node" and resolver.export.nodes[target.value].cls == "ModuleScript":
        return Resolved("module", target.value)
    return Resolved("unknown", reason="roblox-ts import target is not a uniquely resolved exported ModuleScript")


# ---------------------------------------------------------------------------------------------------------
# Name-based loaders (Nevermore): `local require = require(script.Parent.loader).load(script)` or
# `local require = require(ReplicatedStorage:WaitForChild("Nevermore"))`, then `require("Maid")`.

LOADER_MODULE_NAMES = {"loader", "nevermore"}


def _loader_module(resolver, expr):
    res = resolver.resolve(expr)
    return res.kind == "module" and str(resolver.export.nodes[res.value].name).lower() in LOADER_MODULE_NAMES


def is_name_loader(resolver, callee):
    """True when `callee` is a function produced by a known name-based module loader."""
    if callee.kind != "binding":
        return False
    binding = callee.data
    value = binding.value
    if binding.mutated or value is None:
        return False
    if _loader_module(resolver, value):  # old Nevermore: the module itself is the require function
        return True
    if value.kind == "call":
        inner, _, _ = value.data
        if inner.kind == "member" and inner.data[1] == "load":
            return _loader_module(resolver, inner.data[0])
    return False


def _modules_by_name(export):
    cache = getattr(export, "_knowledge_modules_by_name", None)
    if cache is None:
        cache = {}
        for node in export.scripts:
            if node.cls == "ModuleScript":
                cache.setdefault(node.name, []).append(node.id)
        for ids in cache.values():
            ids.sort()
        export._knowledge_modules_by_name = cache
    return cache


def _shared_prefix(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def resolve_loader_name(resolver, args):
    """Resolve `require("Name")` through a name loader to one ModuleScript, or explain why not."""
    from .resolver import Resolved
    if len(args) != 1:
        return Resolved("unknown", reason="Name loader call expects one module name")
    value = resolver.resolve(args[0])
    if value.kind == "module":  # loaders also accept a ModuleScript instance
        return value
    if value.kind == "node" and resolver.export.nodes[value.value].cls == "ModuleScript":
        return Resolved("module", value.value)
    if value.kind != "string":
        return Resolved("unknown", reason="Name loader called with a dynamic module name")
    ids = _modules_by_name(resolver.export).get(value.value, [])
    if not ids:
        return Resolved("unknown", reason=f"Name loader: no ModuleScript named {value.value!r} in export")
    if len(ids) == 1:
        return Resolved("module", ids[0])
    # Several copies (e.g. Shared/Client variants): keep the one closest to the caller only if it is unique.
    mine = tuple(resolver.script.segments)
    scored = sorted(((-_shared_prefix(mine, resolver.export.nodes[i].segments), i) for i in ids))
    if scored[0][0] < scored[1][0]:
        return Resolved("module", scored[0][1])
    paths = tuple(resolver.export.nodes[i].logical for i in ids[:8])
    return Resolved("unknown", reason=f"Name loader: {len(ids)} ModuleScripts named {value.value!r}", candidates=paths)


def module_call_target(resolver, call):
    """For a call that loads a module without the builtin `require`, return (via, Resolved); else None."""
    callee, args, method = call.data
    if callee.kind == "member" and not method:
        owner_expr, name = callee.data
        if name in {"import"}:
            owner = resolver.resolve(owner_expr)
            res = resolve_rbxts_call(resolver, owner_expr, owner, name, args, resolver.resolve)
            if res is not None:
                return "roblox-ts", res
        return None
    if callee.kind == "binding" and is_name_loader(resolver, callee):
        return "name-loader", resolve_loader_name(resolver, args)
    return None


# ---------------------------------------------------------------------------------------------------------
# Tag-bound components: which class handles a CollectionService tag.

COMPONENT_MODULE_NAMES = {"component"}
BINDER_MODULE_NAMES = {"binder", "playerbinder"}


def _table_string_field(expr, field_names):
    if expr.kind != "table":
        return None
    for name, value in expr.data[0]:
        if name in field_names and value.kind == "string" and 1 <= len(value.data) <= 80:
            return value.data
    return None


def _module_name(resolver, expr):
    res = resolver.resolve(expr)
    if res.kind == "module":
        return str(resolver.export.nodes[res.value].name).lower()
    if expr.kind in {"global"}:
        return str(expr.data).lower()
    if expr.kind == "binding":
        return binding_label(expr).lower()
    return ""


def binding_label(expr):
    if expr.kind == "binding":
        return expr.data.name
    if expr.kind == "global":
        return str(expr.data)
    return ""


def _class_label(resolver, expr, fallback):
    res = resolver.resolve(expr)
    if res.kind == "module":
        node = resolver.export.nodes[res.value]
        return node.name, node.id
    label = binding_label(expr)
    return (label or fallback), None


def tag_component_from_call(resolver, call, script_name):
    """Return {tag, framework, component, componentScript?} when the call binds a tag to a class, else None."""
    callee, args, method = call.data
    if callee.kind != "member" or method:
        return None
    owner_expr, name = callee.data
    if name == "new" and args:
        owner_name = _module_name(resolver, owner_expr)
        # RbxUtil Component: `local Lava = Component.new({ Tag = "Lava" })`
        tag = _table_string_field(args[0], {"Tag"})
        if tag and (owner_name in COMPONENT_MODULE_NAMES or "component" in owner_name):
            return {"tag": tag, "framework": "RbxUtil Component", "component": script_name}
        # Nevermore Binder: `Binder.new("Lava", require("Lava"))`
        if owner_name in BINDER_MODULE_NAMES and len(args) >= 2:
            tag_res = resolver.resolve(args[0])
            if tag_res.kind == "string" and 1 <= len(tag_res.value) <= 80:
                label, sid = _class_label(resolver, args[1], script_name)
                out = {"tag": tag_res.value, "framework": "Nevermore Binder", "component": label}
                if sid:
                    out["componentScript"] = sid
                return out
    # Flamework (compiled by roblox-ts): `Reflect.decorate(Lava, "$c:...", Component, { { tag = "Lava" } })`
    if name == "decorate" and len(args) >= 4 and args[3].kind == "table":
        for _, inner in args[3].data[0]:
            tag = _table_string_field(inner, {"tag"})
            if tag:
                label, _ = _class_label(resolver, args[0], script_name)
                return {"tag": tag, "framework": "Flamework", "component": label}
    return None


# ---------------------------------------------------------------------------------------------------------
# Areas: the subjects a dev or an AI agent looks for, and where the output keeps each one. `found` counts what a
# dedicated analyzer pass built (None = no such pass: the area is covered by library detection only, i.e. which
# library, version and folder, not how the game uses it). `_ref/README.md`, `libraries/` and MCP
# `lookup {"section": "areas"}` all read graph["areas"] and graph["libraries"]. To add an area, add one row here.

LIBRARIES_PAGE = "libraries/list.md"
AREAS = [
    {"id": "network", "title": "Mạng (network)", "categories": ["network"],
     "pages": ["REMOTES.md", "PROTOCOL.md", "PACKETS.md"], "mcp": 'get_protocol {"kind": "remote"} or {"kind": "packet"}'},
    {"id": "modules", "title": "Module và require", "categories": [],
     "pages": ["INDEX.md", "GRAPHS.md", "UNRESOLVED.md"], "mcp": 'trace {"mode": "dependencies", "query": "<script>"}'},
    {"id": "framework", "title": "Framework: Knit, Flamework, Component", "categories": ["framework"],
     "pages": ["CLASSES.md", "GAME-BRAIN.md"], "mcp": 'lookup {"section": "classes"}'},
    {"id": "tags", "title": "Tag và attribute", "categories": [],
     "pages": ["STATE-BUS.md"], "mcp": 'lookup {"section": "state_bus"}'},
    {"id": "ui", "title": "Giao diện (UI)", "categories": ["ui"],
     "pages": ["UI-MAP.md", "UI-TREE.md"], "mcp": 'lookup {"section": "ui"}'},
    {"id": "mechanics", "title": "Bán hàng, phím bấm, dịch vụ, vòng lặp", "categories": [],
     "pages": ["MECHANICS.md", "INTERACTION-SURFACE.md"], "mcp": 'lookup {"section": "mechanics"}'},
    {"id": "flows", "title": "Luồng chạy từ script vào", "categories": [],
     "pages": ["FLOWS.md"], "mcp": 'lookup {"section": "flows"}'},
    {"id": "config", "title": "Bảng dữ liệu cấu hình", "categories": [],
     "pages": ["DATA-SCHEMAS.md"], "mcp": 'lookup {"section": "mechanics", "filter": "tables"}'},
    {"id": "state", "title": "Quản lý trạng thái: Rodux, Reflex, Charm", "categories": ["state"]},
    {"id": "player-data", "title": "Dữ liệu người chơi: ProfileStore, Replica", "categories": ["data"]},
    {"id": "ecs", "title": "ECS: Matter, jecs", "categories": ["ecs"]},
    {"id": "gameplay", "title": "Hitbox, đạn, vùng: FastCast, ZonePlus", "categories": ["gameplay"]},
    {"id": "motion", "title": "Chuyển động: Spring, Flipper, Otter", "categories": ["motion"]},
    {"id": "admin", "title": "Admin và lệnh: Cmdr", "categories": ["admin"]},
    {"id": "type-check", "title": "Kiểm kiểu lúc chạy: t", "categories": ["type-check"]},
    {"id": "shared", "title": "Thư viện dùng chung: Promise, Signal, dọn dẹp, test", "categories": ["async", "events", "cleanup", "utility", "test", "unknown"]},
]


def _size(value):
    return len(value) if isinstance(value, (list, dict)) else 0


def _area_found(area_id, graph):
    """Count of items a dedicated pass found for the area, with a short label; None when the area has no pass."""
    if area_id == "network":
        remotes, packets = _size(graph.get("remotes")), _size(graph.get("packets"))
        return remotes + packets, f"{remotes} remote, {packets} packet"
    if area_id == "modules":
        n = sum(1 for e in graph.get("edges") or () if e.get("kind") == "require")
        return n, f"{n} require"
    if area_id == "framework":
        n = _size(graph.get("classes"))
        return n, f"{n} class"
    if area_id == "tags":
        bus = graph.get("stateBus") or {}
        attrs, tags = _size(bus.get("attributes")), _size(bus.get("tags"))
        return attrs + tags, f"{attrs} attribute, {tags} tag"
    if area_id == "ui":
        n = _size(graph.get("uiMap"))
        return n, f"{n} ScreenGui"
    if area_id == "mechanics":
        mech = graph.get("mechanics") or {}
        parts = {k: _size(mech.get(k)) for k in ("marketplaceIds", "keybinds", "services", "loops")}
        return sum(parts.values()), f"{parts['marketplaceIds']} product ID, {parts['keybinds']} phím, {parts['services']} dịch vụ, {parts['loops']} vòng lặp"
    if area_id == "flows":
        n = _size(graph.get("flows"))
        return n, f"{n} luồng"
    if area_id == "config":
        n = _size(graph.get("dataSchemas"))
        return n, f"{n} bảng"
    return None


def summarize_libraries(export, scripts):
    """One row per library copy (name + package + version): its top module, script count and best evidence."""
    groups = {}
    for sid, item in scripts.items():
        lib = item.get("library")
        if not lib or sid not in export.nodes:
            continue
        key = (lib.get("category") or "unknown", lib["name"], lib.get("package") or "", lib.get("version") or "")
        logical = export.nodes[sid].logical
        row = groups.get(key)
        if row is None:
            row = groups[key] = {"name": lib["name"], "category": key[0], "package": key[2] or None, "version": key[3] or None,
                                 "confidence": lib.get("confidence", "high"), "evidence": lib.get("evidence", ""),
                                 "root": logical, "scripts": 0}
        row["scripts"] += 1
        if (len(logical), logical) < (len(row["root"]), row["root"]):
            row["root"], row["evidence"] = logical, lib.get("evidence", "")
        if lib.get("confidence") == "high":
            row["confidence"] = "high"
    return [groups[key] for key in sorted(groups)]


def build_areas(graph, libraries):
    """graph["areas"]: every area in AREAS with its depth, what this game has there, and where to read it."""
    rows = []
    for area in AREAS:
        found = _area_found(area["id"], graph)
        libs = [lib for lib in libraries if lib["category"] in area["categories"]]
        lib_names = sorted({lib["name"] + (f" {lib['version']}" if lib["version"] else "") for lib in libs})
        pages = list(area.get("pages") or [])
        if libs or found is None:
            pages.append(LIBRARIES_PAGE)
        rows.append({
            "id": area["id"],
            "title": area["title"],
            "depth": "analyzer" if found is not None else "library-only",
            "found": found[0] if found is not None else len(libs),
            "foundLabel": found[1] if found is not None else f"{len(libs)} thư viện",
            "categories": list(area["categories"]),
            "libraries": lib_names,
            "pages": pages,
            "mcp": area.get("mcp") or f'lookup {{"section": "areas", "query": "{area["id"]}"}}',
        })
    return rows
