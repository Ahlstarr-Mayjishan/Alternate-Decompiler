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
    {"name": "Vide", "category": "ui", "names": ["vide"], "wally": ["centau_vide"], "npm": ["@rbxts/vide"],
     "markers": ["untrack", "derive", "indexes", "cleanup", "mount", "changed"]},
    {"name": "CharmSync", "category": "state", "names": ["charmsync", "charm-sync"], "wally": ["littensy_charm-sync"],
     "npm": ["@rbxts/charm-sync"], "markers": ["isNone", "flushInterval", "patch", "hydrate", "selectors"]},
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
    {"id": "state", "title": "Quản lý trạng thái: Rodux, Reflex, Charm", "categories": ["state"],
     "pages": ["STATE-BUS.md"], "mcp": 'lookup {"section": "state_bus"}'},
    {"id": "player-data", "title": "Dữ liệu người chơi: ProfileStore, Replica", "categories": ["data"],
     "pages": ["STATE-BUS.md"], "mcp": 'lookup {"section": "state_bus"}'},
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
    if area_id == "state":
        app = (graph.get("stateBus") or {}).get("appState") or {}
        stores, actions = app.get("storeTotal", 0), app.get("dispatchTotal", 0)
        return stores + actions, f"{stores} store, {actions} action"
    if area_id == "player-data":
        pdata = (graph.get("stateBus") or {}).get("playerData") or {}
        profiles, replicas = _size(pdata.get("profileStores")), _size(pdata.get("replicaClasses"))
        return profiles + replicas, f"{profiles} profile store, {replicas} replica"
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


# App patterns, one pass over a script's calls:
#   codeUi     UI built in code (React-lua / Roact, Fusion, Vide, Iris): elements, buttons and the remotes
#              their click handlers fire, mount points.
#   appState   app state (Rodux, Reflex, Charm / CharmSync): stores, the state keys they hold, the actions that
#              change them, and the remotes that sync them.
#   playerData player data (ProfileStore / ProfileService, Replica / ReplicaService): profile stores and their
#              template keys, replicas, which paths the server writes and which the client listens to.
# The library a call belongs to comes from the required module (library table above, else its name), so it
# works on decompiled code where every local is v1, v2...; graph-level joins are in build_app_state/build_player_data.

_FAMILY = {"react": "react", "roact": "react", "reactroblox": "react", "roactcompat": "react", "fusion": "fusion",
           "vide": "vide", "iris": "iris", "rodux": "rodux", "reflex": "reflex", "charm": "charm", "charmsync": "charmsync",
           "profilestore": "profile", "profileservice": "profile", "replicaservice": "replica",
           "replicacontroller": "replica", "replica": "replica"}
_UI_FRAMEWORK = {"react": "React", "fusion": "Fusion", "vide": "Vide", "iris": "Iris"}
_CLICK_EVENTS = {"Activated", "MouseButton1Click", "MouseButton1Down", "MouseButton1Up", "MouseButton2Click", "TouchTap"}
_UI_EVENTS = _CLICK_EVENTS | {"FocusLost", "InputBegan", "InputEnded", "MouseEnter", "MouseLeave"}
_BUTTON_CLASSES = {"TextButton", "ImageButton"}
_GUI_CLASSES = _BUTTON_CLASSES | {"Frame", "TextLabel", "ImageLabel", "TextBox", "ScrollingFrame", "ScreenGui", "BillboardGui",
                                  "SurfaceGui", "CanvasGroup", "ViewportFrame", "VideoFrame", "UIListLayout", "UIGridLayout",
                                  "UIPadding", "UICorner", "UIStroke", "UIGradient", "UIScale", "UIAspectRatioConstraint",
                                  "UISizeConstraint", "UIFlexItem", "UIPageLayout", "UITableLayout"}
_IRIS_WIDGETS = {"Window", "Button", "SmallButton", "Checkbox", "RadioButton", "Text", "TextWrapped", "Tree",
                 "CollapsingHeader", "InputNum", "InputText", "SliderNum", "DragNum", "Combo", "Selectable", "Tab", "Table", "Menu",
                 "MenuItem"}
_ROOT_APIS = {"createRoot", "createBlockingRoot", "createLegacyRoot", "mount"}
_REPLICA_WRITES = {"SetValue", "SetValues", "ArrayInsert", "ArraySet", "ArrayRemove", "Set", "TableInsert", "TableRemove", "Write"}
_REPLICA_LISTENS = {"ListenToChange", "ListenToNewKey", "ListenToArrayInsert", "ListenToArraySet", "ListenToArrayRemove",
                    "ListenToWrite", "ListenToRaw", "OnSet", "OnChange", "OnWrite"}
_REPLICA_TARGETS = {"Replicate", "Subscribe", "Unsubscribe", "SetReplication", "DestroyFor"}
_OLD_REPLICA_APIS = {"NewReplica", "NewClassToken", "ReplicaOfClassCreated", "SetValue", "SetValues", "ListenToChange",
                     "ListenToNewKey", "ListenToRaw", "SetReplication"}


def _family_of(resolver, expr):
    res = resolver.resolve(expr)
    name = ""
    if res.kind == "module":
        mod = resolver.export.nodes[res.value]
        lib = detect_library(mod)
        name = lib["name"] if lib and lib["category"] != "unknown" else str(mod.name)
        if name.lower() in {"src", "init", "index"} and len(mod.segments) >= 2:  # package entry module
            name = str(mod.segments[-2])
    elif res.kind == "module_member" and isinstance(res.value[1], str):  # `require(Packages).Fusion`
        name = res.value[1]
    if not _FAMILY.get(name.lower().replace("-", "").replace("_", "")):
        name = binding_label(expr)
    return _FAMILY.get(name.lower().replace("-", "").replace("_", ""), "")


def _api(resolver, expr):
    """(family, member path) of a callee: `React.Event.Activated` -> ("react", ("Event", "Activated"))."""
    path = []
    for _ in range(8):
        if expr.kind == "member" and isinstance(expr.data[1], str):
            path.append(expr.data[1])
            expr = expr.data[0]
        elif expr.kind == "binding" and not expr.data.mutated and expr.data.value is not None and expr.data.value.kind == "member":
            expr = expr.data.value  # `local e = React.createElement`
        else:
            break
    return _family_of(resolver, expr), tuple(reversed(path))


def _deref(expr):
    if expr is not None and expr.kind == "binding" and not expr.data.mutated and expr.data.value is not None:
        return expr.data.value
    return expr


def _fields(expr):
    expr = _deref(expr)
    return expr.data[0] if expr is not None and expr.kind == "table" else []


def _str(resolver, expr):
    if expr is None:
        return None
    res = resolver.resolve(expr)
    return res.value if res.kind == "string" and 0 < len(res.value) <= 80 else None


def _path(resolver, expr):
    """Replica path: "Coins.Gold" from `"Coins.Gold"` or `{"Coins", "Gold"}`; None when dynamic."""
    text = _str(resolver, expr)
    if text is not None:
        return text
    parts = [_str(resolver, v) for k, v in _fields(expr) if k is None]
    return ".".join(parts) if parts and all(parts) else None


class _Ctx:
    def __init__(self, resolver, parser, node, remote_edges, parse_module):
        self.r, self.p, self.node, self.parse_module = resolver, parser, node, parse_module
        self.sends = sorted((e["line"], e["target"]) for e in remote_edges if e.get("mode") == "send")
        self._nl = None
        self._exported = None

    def line_of(self, offset):
        if self._nl is None:
            import bisect
            self._bisect = bisect.bisect_left
            self._nl = [i for i, ch in enumerate(self.node.text or "") if ch == "\n"]
        return self._bisect(self._nl, offset) + 1

    def sends_in(self, fn):
        """Remotes fired inside a handler function (by line range)."""
        fn = _deref(fn)
        if fn is None or fn.kind != "function" or not self.sends:
            return []
        lo, hi = fn.token.line, self.line_of(fn.end)
        return sorted({target for line, target in self.sends if lo <= line <= hi})

    def keys(self, expr):
        """Field names of a table literal (through a local, its later `t.x = ...` writes, or a module's returned table)."""
        res = self.r.resolve(expr) if expr is not None else None
        if res is not None and res.kind == "module" and self.parse_module is not None:
            parser = self.parse_module(res.value)
            if parser is not None and parser.returns and parser.returns[0]:
                ret = parser.returns[0][0]
                return _table_keys(parser, ret)
            return []
        return _table_keys(self.p, expr) if expr is not None else []

    def label(self, expr):
        res = self.r.resolve(expr)
        if res.kind == "module":
            return str(self.r.export.nodes[res.value].name)
        return binding_label(expr) or None

    def module_id(self, expr):
        res = self.r.resolve(expr)
        if res.kind == "module_member":  # `require(Slice).inventorySlice`
            return res.value[0]
        return res.value if res.kind == "module" else None

    def exported(self):
        """call expr -> field name under which the module returns it (`return {coins = atom(0)}`, `exports.x = ...`)."""
        if self._exported is None:
            out = {}
            ret = self.p.returns[0][0] if self.p.returns and len(self.p.returns[0]) == 1 else None
            for name, value in _fields(ret):
                if name is not None:
                    out[id(_deref(value))] = name
            ret_binding = ret.data if ret is not None and ret.kind == "binding" else None
            for left, right, _start, _fn in getattr(self.p, "writes", ()):
                if (ret_binding is not None and left.kind == "member" and isinstance(left.data[1], str)
                        and left.data[0].kind == "binding" and left.data[0].data is ret_binding):
                    out[id(_deref(right))] = left.data[1]
            self._exported = out
        return self._exported


def _table_keys(parser, expr):
    expr0 = expr
    expr = _deref(expr)
    if expr is None or expr.kind != "table":
        return []
    names = [k for k, _v in expr.data[0] if isinstance(k, str)]
    if expr0.kind == "binding":
        for left, _right, _start, _fn in getattr(parser, "writes", ()):
            if (left.kind == "member" and isinstance(left.data[1], str) and left.data[0].kind == "binding"
                    and left.data[0].data is expr0.data and left.data[1] not in names):
                names.append(left.data[1])
    return names[:40]


def _ui_element(ctx, call):
    """(framework, class-or-component, props, children) when the call builds a UI element, else None."""
    callee, args, method = call.data
    if callee.kind == "call":  # `New "TextButton" {...}`, `scope:New "TextButton" {...}`, `create "TextButton" {...}`
        inner_callee, inner_args, inner_method = callee.data
        fam, path = _api(ctx.r, inner_callee)
        if not path or not inner_args or not args:
            return None
        cls = _str(ctx.r, inner_args[0])
        if path[-1] == "New" and cls and (fam == "fusion" or inner_method and cls in _GUI_CLASSES):
            return "Fusion", cls, args[0], None
        if path[-1] == "Hydrate" and fam == "fusion":
            return "Fusion", "Hydrate", args[0], None
        if path[-1] == "create" and fam == "vide" and cls:
            return "Vide", cls, args[0], None
        return None
    fam, path = _api(ctx.r, callee)
    if not path or not args:
        return None
    if fam == "react" and path[-1] == "createElement":
        cls = _str(ctx.r, args[0]) or ctx.label(args[0]) or "?"
        return "React", cls, args[1] if len(args) > 1 else None, args[2] if len(args) > 2 else None
    if fam == "vide" and path[-1] == "create" and len(args) > 1:  # bare `create "X"` is the curried call's inner half
        cls = _str(ctx.r, args[0])
        return ("Vide", cls, args[1], None) if cls else None
    return None


def _extract_ui(ctx, call, out, child_keys):
    callee, args, method = call.data
    fam, path = _api(ctx.r, callee) if callee.kind != "call" else ("", ())
    if fam == "iris" and path and path[-1] in _IRIS_WIDGETS:
        label = next((_str(ctx.r, v) for k, v in _fields(args[0]) if k is None), None) if args else None
        out["frameworks"].add("Iris")
        out["elements"][path[-1]] = out["elements"].get(path[-1], 0) + 1
        if path[-1] == "Window" and label:
            out["roots"].append({"api": "Iris.Window", "name": label, "line": call.token.line})
        elif path[-1] in {"Button", "SmallButton", "Checkbox", "Selectable", "MenuItem"}:
            out["buttons"].append({"label": label or path[-1], "class": f"Iris.{path[-1]}", "events": ["clicked"], "line": call.token.line})
        return
    if fam in {"react", "vide"} and path and path[-1] in _ROOT_APIS:
        name = _str(ctx.r, args[2]) if path[-1] == "mount" and fam == "react" and len(args) > 2 else None
        out["frameworks"].add(_UI_FRAMEWORK[fam])
        out["roots"].append({"api": f"{_UI_FRAMEWORK[fam]}.{path[-1]}", "name": name, "line": call.token.line})
        return
    element = _ui_element(ctx, call)
    if element is None:
        return
    framework, cls, props, children = element
    out["frameworks"].add(framework)
    out["elements"][cls] = out["elements"].get(cls, 0) + 1
    if cls not in _GUI_CLASSES and cls not in {"Hydrate", "?"} and framework == "React":
        out["components"].add(cls)
    text = name = None
    events, handlers = [], []
    for key, value in _fields(props):
        if key == "Text":
            text = _str(ctx.r, value)
        elif key == "Name":
            name = _str(ctx.r, value)
        elif key in _UI_EVENTS and _deref(value) is not None and _deref(value).kind == "function":  # Vide: `Activated = fn`
            events.append(key)
            handlers.append(value)
        elif key is None and value in ctx.p.computed_keys:
            kexpr = ctx.p.computed_keys[value]
            if kexpr.kind == "call":  # Fusion: `[OnEvent "Activated"] = fn`
                kf, kp = _api(ctx.r, kexpr.data[0])
                ev = _str(ctx.r, kexpr.data[1][0]) if kexpr.data[1] else None
                if kp and kp[-1] == "OnEvent" and ev:
                    events.append(ev)
                    handlers.append(value)
            else:
                kf, kp = _api(ctx.r, kexpr)
                if len(kp) >= 2 and kp[-2] == "Event":  # React/Roact: `[React.Event.Activated] = fn`
                    events.append(kp[-1])
                    handlers.append(value)
                elif kp and kp[-1] == "Children":
                    children = value
    for key, value in _fields(children):
        if key is not None and value.kind == "call":
            child_keys[value] = key
    if cls == "ScreenGui" and name:
        out["roots"].append({"api": f"{framework} ScreenGui", "name": name, "line": call.token.line})
    if cls in _BUTTON_CLASSES or any(ev in _CLICK_EVENTS for ev in events):
        remotes = sorted({t for h in handlers for t in ctx.sends_in(h)})
        btn = {"label": text or name or child_keys.get(call) or cls, "class": cls, "events": events, "line": call.token.line}
        if remotes:
            btn["remotes"] = remotes
        out["buttons"].append(btn)


def _extract_state(ctx, call, out):
    callee, args, method = call.data
    if callee.kind != "member" and callee.kind != "binding":
        return
    fam, path = _api(ctx.r, callee)
    line = call.token.line
    last = path[-1] if path else ""
    rec = None
    if method and last == "dispatch" and len(args) == 1:  # Rodux `store:dispatch({ type = "X" })` / `store:dispatch(Actions.x())`
        arg = _deref(args[0])
        action = next((_str(ctx.r, v) for k, v in _fields(arg) if k == "type"), None)
        if action:
            out["dispatches"].append({"framework": "Rodux", "action": action, "line": line})
        elif arg is not None and arg.kind == "call":
            af, ap = _api(ctx.r, arg.data[0])
            owner = arg.data[0].data[0] if arg.data[0].kind == "member" else None
            mid = ctx.module_id(owner) if owner is not None else None
            if ap and mid:
                out["dispatches"].append({"framework": "Rodux", "action": ap[-1], "module": mid, "line": line})
        return
    if not fam or not args and last not in {"atom", "computed"}:
        return
    if fam == "rodux":
        if path[-2:] == ("Store", "new"):
            rec = {"framework": "Rodux", "kind": "store", "reducer": ctx.label(args[0])}
        elif last == "combineReducers":
            rec = {"framework": "Rodux", "kind": "reducer", "stateKeys": [k for k, _ in _fields(args[0]) if k][:40],
                   "slices": {k: ctx.module_id(v) for k, v in _fields(args[0]) if k and ctx.module_id(v)}}
        elif last == "createReducer":
            rec = {"framework": "Rodux", "kind": "reducer", "stateKeys": ctx.keys(args[0]),
                   "actions": [k for k, _ in _fields(args[1] if len(args) > 1 else None) if k][:40]}
        elif last == "makeActionCreator" and _str(ctx.r, args[0]):
            rec = {"framework": "Rodux", "kind": "actions", "actions": [_str(ctx.r, args[0])]}
    elif fam == "reflex":
        if last == "createProducer":
            rec = {"framework": "Reflex", "kind": "producer", "stateKeys": ctx.keys(args[0]),
                   "actions": [k for k, _ in _fields(args[1] if len(args) > 1 else None) if k][:40]}
        elif last == "combineProducers":
            rec = {"framework": "Reflex", "kind": "root", "stateKeys": [k for k, _ in _fields(args[0]) if k][:40],
                   "slices": {k: ctx.module_id(v) for k, v in _fields(args[0]) if k and ctx.module_id(v)}}
        elif last in {"createBroadcaster", "createBroadcastReceiver"}:
            remotes = sorted({t for _k, v in _fields(args[0]) for t in ctx.sends_in(v)})
            rec = {"framework": "Reflex", "kind": "sync", "direction": "server->client" if last == "createBroadcaster" else "client",
                   "api": last, "remotes": remotes}
    elif fam == "charm" and last in {"atom", "computed"}:
        rec = {"framework": "Charm", "kind": last}
        if last == "atom" and args:
            keys = ctx.keys(args[0])
            if keys:
                rec["stateKeys"] = keys
    elif fam == "charmsync" and last in {"server", "client"}:
        atoms = next((v for k, v in _fields(args[0]) if k == "atoms"), None)
        rec = {"framework": "CharmSync", "kind": "sync", "direction": "server->client" if last == "server" else "client",
               "api": last, "stateKeys": [k for k, _ in _fields(atoms) if k][:40]}
    if rec is not None:
        name = ctx.exported().get(id(call))
        if name:
            rec["name"] = name
        rec["line"] = line
        out["stores"].append(rec)


def _extract_data(ctx, call, out, has_replica):
    callee, args, method = call.data
    if callee.kind not in {"member", "binding"}:
        return
    fam, path = _api(ctx.r, callee)
    last = path[-1] if path else ""
    line = call.token.line
    if fam == "profile" and last in {"New", "GetProfileStore"} and args:
        name = _str(ctx.r, args[0]) or next((_str(ctx.r, v) for k, v in _fields(args[0]) if k == "Name"), None)
        rec = {"framework": "ProfileStore" if last == "New" else "ProfileService", "name": name or "?", "line": line,
               "templateKeys": ctx.keys(args[1]) if len(args) > 1 else []}
        out["profileStores"].append(rec)
        return
    if method and last in {"StartSessionAsync", "LoadProfileAsync"}:
        out["sessions"].append(line)
        return
    if fam == "replica":
        old = last in _OLD_REPLICA_APIS
        if last in {"NewClassToken", "Token"} and args and _str(ctx.r, args[0]):
            out["tokens"][id(call)] = _str(ctx.r, args[0])
            out["classes"].add(_str(ctx.r, args[0]))
        elif last in {"NewReplica", "New"} and args and _fields(args[0]):
            f = {k: v for k, v in _fields(args[0]) if k}
            token = _deref(f.get("ClassToken") or f.get("Token"))
            cls = out["tokens"].get(id(token)) if token is not None else None
            data = f.get("Data")
            src = None
            d = _deref(data)
            if d is not None and d.kind == "member" and d.data[1] == "Data":
                src = "profile.Data"
            rec = {"framework": "ReplicaService" if old else "Replica", "class": cls or "?", "line": line,
                   "dataKeys": ctx.keys(data) if data is not None else []}
            if src:
                rec["dataFrom"] = src
            repl = f.get("Replication")
            if repl is not None:
                rec["replication"] = _str(ctx.r, repl) or ctx.label(repl) or "player"
            out["replicas"].append(rec)
            if cls:
                out["classes"].add(cls)
        elif last in {"ReplicaOfClassCreated", "OnNew"} and args and _str(ctx.r, args[0]):
            out["clientClasses"].append({"framework": "ReplicaService" if old else "Replica", "class": _str(ctx.r, args[0]), "line": line})
            out["classes"].add(_str(ctx.r, args[0]))
        elif last == "RequestData":
            out["requests"].append(line)
        return
    if not method or not has_replica:
        return
    if last in _REPLICA_WRITES and args:
        p = _path(ctx.r, args[0])
        if p:
            out["writes"].append({"op": last, "path": p, "line": line})
    elif last in _REPLICA_LISTENS:
        p = _path(ctx.r, args[0]) if args and last != "ListenToRaw" else None
        out["listens"].append({"op": last, "path": p or "*", "line": line})
    elif last in _REPLICA_TARGETS:
        out["replication"].append({"op": last, "line": line})


def extract_app_patterns(resolver, parser, node, remote_edges, parse_module=None):
    """Per-script codeUi / appState / playerData dicts (only the ones that found something)."""
    calls = sorted(parser.calls, key=lambda expr: expr.token.start)
    if not calls:
        return {}
    families = {_api(resolver, call.data[0])[0] for call in calls if call.data[0].kind in {"member", "binding"}}
    families.discard("")
    if not families and not any(c.data[2] and c.data[0].kind == "member" and c.data[0].data[1] == "dispatch" for c in calls):
        return {}  # cheap gate: most scripts touch none of these libraries (`store:dispatch` may hide Rodux behind a wrapper)
    ctx = _Ctx(resolver, parser, node, remote_edges, parse_module)
    ui = {"frameworks": set(), "elements": {}, "components": set(), "buttons": [], "roots": []}
    state = {"stores": [], "dispatches": []}
    data = {"profileStores": [], "sessions": [], "tokens": {}, "classes": set(), "replicas": [], "clientClasses": [],
            "requests": [], "writes": [], "listens": [], "replication": []}
    child_keys = {}
    has_replica = "replica" in families
    for call in calls:
        _extract_ui(ctx, call, ui, child_keys)
        _extract_state(ctx, call, state)
        _extract_data(ctx, call, data, has_replica)
    out = {}
    if ui["elements"] or ui["roots"]:
        out["codeUi"] = {"frameworks": sorted(ui["frameworks"]),
                         "elements": dict(sorted(ui["elements"].items(), key=lambda kv: (-kv[1], kv[0]))[:16]),
                         "components": sorted(ui["components"])[:16], "buttons": ui["buttons"][:24], "roots": ui["roots"][:8]}
    if state["stores"] or state["dispatches"]:
        out["appState"] = {k: v[:40] for k, v in state.items() if v}
    if data["profileStores"] or data["replicas"] or data["clientClasses"] or data["writes"] or data["listens"]:
        single = next(iter(data["classes"])) if len(data["classes"]) == 1 else None
        for item in data["writes"] + data["listens"]:
            if single:
                item["class"] = single
        rec = {k: data[k][:40] for k in ("profileStores", "replicas", "clientClasses", "writes", "listens", "replication") if data[k]}
        if data["sessions"]:
            rec["sessionLines"] = data["sessions"][:8]
        if data["requests"]:
            rec["requestDataLines"] = data["requests"][:4]
        out["playerData"] = rec
    return out


def build_app_state(export, scripts, module_calls, skip):
    """Graph-level app state: stores with their keys/actions, and who dispatches which action (Rodux `type`,
    Reflex `Producer.action()`, Charm `Atoms.name()` through the moduleCalls join)."""
    stores, dispatches = [], []
    actions_by_module, framework_by_module, roots = {}, {}, []
    reducer_actions = {}
    for sid in sorted(scripts):
        st = scripts[sid].get("appState")
        if not st or sid in skip or sid not in export.nodes:
            continue
        node = export.nodes[sid]
        for rec in st.get("stores", ()):
            item = {**rec, "script": node.logical}
            if rec.get("slices"):
                item["slices"] = {k: export.nodes[m].logical for k, m in rec["slices"].items() if m in export.nodes}
                roots.append((sid, rec["slices"]))
            stores.append(item)
            names = set(rec.get("actions") or ())
            if rec["kind"] == "atom" and rec.get("name"):
                names.add(rec["name"])  # calling an atom reads or writes it
            if names and rec["kind"] in {"producer", "atom", "actions"}:
                actions_by_module.setdefault(sid, set()).update(names)
                framework_by_module[sid] = rec["framework"]
            if rec["framework"] == "Rodux" and rec["kind"] == "reducer":
                for action in rec.get("actions") or ():
                    reducer_actions.setdefault(action, []).append(node.logical)
    for sid, slices in roots:  # a Reflex root producer exposes every slice's actions
        for mid in slices.values():
            if mid in actions_by_module:
                actions_by_module.setdefault(sid, set()).update(actions_by_module[mid])
                framework_by_module.setdefault(sid, framework_by_module[mid])
    for sid in sorted(scripts):
        st = scripts[sid].get("appState")
        if not st or sid in skip or sid not in export.nodes:
            continue
        for d in st.get("dispatches", ()):
            item = {"framework": d["framework"], "op": "dispatch", "action": d["action"], "from": export.nodes[sid].logical,
                    "line": d["line"], "handledBy": reducer_actions.get(d["action"], [])}
            if d.get("module") in export.nodes:
                item["via"] = export.nodes[d["module"]].logical
            dispatches.append(item)
    for mc in module_calls:
        acts = actions_by_module.get(mc["target"])
        if not acts or mc["symbol"] not in acts or mc["source"] in skip or mc["source"] == mc["target"]:
            continue
        fw = framework_by_module[mc["target"]]
        dispatches.append({"framework": fw, "op": "call" if fw == "Charm" else "dispatch", "action": mc["symbol"],
                           "from": export.nodes[mc["source"]].logical, "line": mc["line"], "target": export.nodes[mc["target"]].logical})
    if not stores and not dispatches:
        return None
    dispatches.sort(key=lambda d: (d["action"], d["from"], d["line"]))
    return {"stores": stores[:120], "dispatches": dispatches[:200], "storeTotal": len(stores), "dispatchTotal": len(dispatches)}


def build_player_data(export, scripts, skip):
    """Graph-level player data: profile stores, and per replica class what the server writes and the client hears."""
    stores, replicas, client_classes, writes, listens = [], [], [], [], []
    for sid in sorted(scripts):
        pd = scripts[sid].get("playerData")
        if not pd or sid in skip or sid not in export.nodes:
            continue
        logical = export.nodes[sid].logical
        for bucket, out in (("profileStores", stores), ("replicas", replicas), ("clientClasses", client_classes),
                            ("writes", writes), ("listens", listens)):
            out.extend({**item, "script": logical} for item in pd.get(bucket, ()))
    if not (stores or replicas or client_classes or writes or listens):
        return None
    classes = {}

    def cls_entry(name):
        return classes.setdefault(name, {"class": name, "createdIn": [], "dataKeys": [], "serverWrites": set(),
                                         "clientListens": set(), "clientScripts": set()})

    for r in replicas:
        if r.get("dataFrom") == "profile.Data" and not r["dataKeys"] and len({tuple(s["templateKeys"]) for s in stores}) == 1:
            r["dataKeys"] = list(stores[0]["templateKeys"])
            r["dataKeysFrom"] = f"profile template {stores[0]['name']}"
        e = cls_entry(r["class"])
        e["createdIn"].append(f"{r['script']}:{r['line']}")
        e["dataKeys"] = e["dataKeys"] or r["dataKeys"]
        if r.get("replication"):
            e["replication"] = r["replication"]
    for c in client_classes:
        cls_entry(c["class"])["clientScripts"].add(c["script"])
    for w in writes:
        cls_entry(w.get("class", "?"))["serverWrites"].add(w["path"])
    for l in listens:
        e = cls_entry(l.get("class", "?"))
        e["clientListens"].add(l["path"])
        e["clientScripts"].add(l["script"])
    summary = []
    for name in sorted(classes):
        e = classes[name]
        summary.append({**e, "serverWrites": sorted(e["serverWrites"])[:40], "clientListens": sorted(e["clientListens"])[:40],
                        "clientScripts": sorted(e["clientScripts"])[:20], "createdIn": e["createdIn"][:8]})
    return {"profileStores": stores[:40], "replicaClasses": summary[:60], "writes": writes[:160], "listens": listens[:160]}
