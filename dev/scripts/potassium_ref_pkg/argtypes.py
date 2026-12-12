"""Conservative, single-pass static type inference for remote-call argument expressions.

Provenance of every type produced here is `inferred-static`; it never overrides observed (live/spy) types.
Decompiled code names locals u1/p6/v12, so types come only from data flow: literals, constructors, well-known
API return types, and single-assignment locals (`Binding.mutated` is False and `Binding.value` is set).
Unknown stays unknown (None). No whole-file rescans: each argument expression is walked once, memoised per script.

One-level wrapper pass-through: an argument that is parameter k of a never-reassigned `local function F` is typed from the
union of argument k at F's direct call sites in the same script (`WRAPPER_VIA`). Only used when every reference to F is a
direct call (so no call site can be hidden behind a callback use), sites with an untyped/missing argument contribute
nothing, at least one non-nil site must be typed, and differing base kinds (e.g. number vs string) leave the slot unknown.
"""

PROVENANCE = "inferred-static"
WRAPPER_VIA = "wrapper"
PARAM_USAGE_VIA = "param-usage"

_MAX_DEPTH = 8

_VECTOR_LIKE = {"Vector3", "Vector2"}
_BASEPARTS = {
    "BasePart", "Part", "MeshPart", "WedgePart", "CornerWedgePart", "TrussPart", "UnionOperation",
    "NegateOperation", "SpawnLocation", "Seat", "VehicleSeat", "Terrain",
}
_SERVICES = {
    "Workspace", "Players", "ReplicatedStorage", "ReplicatedFirst", "ServerStorage", "ServerScriptService", "Lighting",
    "RunService", "UserInputService", "TweenService", "StarterGui", "StarterPack", "StarterPlayer", "Teams",
    "CollectionService", "ContextActionService", "HttpService", "SoundService", "Debris", "MarketplaceService",
    "TeleportService", "GuiService", "TextChatService", "ProximityPromptService", "PhysicsService", "BadgeService",
}
# Owner.fn calls whose return type is the owner's own value type.
_CTORS = {
    "Vector3": ({"new", "fromNormalId", "fromAxis"}, "Vector3"),
    "Vector2": ({"new"}, "Vector2"),
    "CFrame": ({"new", "Angles", "fromEulerAnglesXYZ", "fromEulerAnglesYXZ", "fromOrientation", "lookAt", "fromMatrix", "fromAxisAngle"}, "CFrame"),
    "Color3": ({"new", "fromRGB", "fromHSV", "fromHex"}, "Color3"),
    "UDim2": ({"new", "fromScale", "fromOffset"}, "UDim2"),
    "UDim": ({"new"}, "UDim"),
    "BrickColor": ({"new", "random", "Random", "White", "Black", "Red", "Blue", "Green", "Yellow", "palette"}, "BrickColor"),
    "Rect": ({"new"}, "Rect"),
    "Ray": ({"new"}, "Ray"),
    "Region3": ({"new"}, "Region3"),
    "NumberRange": ({"new"}, "NumberRange"),
    "NumberSequence": ({"new"}, "NumberSequence"),
    "ColorSequence": ({"new"}, "ColorSequence"),
    "TweenInfo": ({"new"}, "TweenInfo"),
    "Random": ({"new"}, "Random"),
    "RaycastParams": ({"new"}, "RaycastParams"),
    "OverlapParams": ({"new"}, "OverlapParams"),
    "Vector3int16": ({"new"}, "Vector3int16"),
    "Vector2int16": ({"new"}, "Vector2int16"),
}
_GLOBAL_MEMBERS = {
    ("Vector3", "zero"): "Vector3", ("Vector3", "one"): "Vector3", ("Vector3", "xAxis"): "Vector3",
    ("Vector3", "yAxis"): "Vector3", ("Vector3", "zAxis"): "Vector3",
    ("Vector2", "zero"): "Vector2", ("Vector2", "one"): "Vector2",
    ("CFrame", "identity"): "CFrame", ("math", "pi"): "number", ("math", "huge"): "number",
}
_STRING_FUNCS_STR = {"format", "sub", "lower", "upper", "rep", "reverse", "char", "gsub"}
_STRING_FUNCS_NUM = {"len", "byte"}
_OS_FUNCS = {"clock": "number", "time": "number", "date": "string"}
_GLOBAL_FUNCS = {"tick": "number", "time": "number", "tostring": "string", "tonumber": "nil|number",
                 "typeof": "string", "type": "string", "setmetatable": "table"}
_TABLE_FUNCS = {"concat": "string", "pack": "table", "clone": "table", "create": "table", "freeze": "table"}
_INSTANCE_BOOL_METHODS = {"IsA", "IsDescendantOf", "IsAncestorOf", "IsGrounded"}
_TABLE_METHODS = {"GetChildren", "GetDescendants", "GetPlayers", "GetAttributes", "GetTags", "GetTouchingParts", "GetConnectedParts"}
_FIND_METHODS = {"FindFirstChild", "WaitForChild", "FindFirstAncestor"}
_FIND_CLASS_METHODS = {"FindFirstChildOfClass", "FindFirstChildWhichIsA", "FindFirstAncestorOfClass", "FindFirstAncestorWhichIsA"}
_NAME_CLASS_HINTS = {"HumanoidRootPart": "Instance:BasePart", "Head": "Instance:BasePart", "Humanoid": "Instance:Humanoid"}
_ARITH = {"+", "-", "*", "/", "//"}
_ALWAYS_NUMBER = {"%", "^"}
_ALWAYS_BOOL = {"<", ">", "<=", ">=", "~=", "=="}


def _is_instance(t):
    return t is not None and (t == "Instance" or t.startswith("Instance:"))


def _arith_type(op, lt, rt):
    if lt is None or rt is None:
        return None
    if lt == "number" and rt == "number":
        return "number"
    if op in {"+", "-"} and lt == rt and lt in _VECTOR_LIKE:
        return lt
    if op in {"*", "/", "//"}:
        if lt in _VECTOR_LIKE and rt in {lt, "number"}:
            return lt
        if lt == "number" and rt in _VECTOR_LIKE:
            return rt
    if lt == "CFrame":
        if op == "*" and rt in {"CFrame", "Vector3"}:
            return rt
        if op in {"+", "-"} and rt == "Vector3":
            return "CFrame"
    return None


def _union_site_types(types):
    """Union of per-call-site types of one wrapper parameter, or None when kinds conflict / nothing non-nil is known."""
    parts = set()
    for t in types:
        parts.update(t.split("|"))
    nilable = "nil" in parts
    parts.discard("nil")
    if not parts:
        return None
    bases = {p.split(":", 1)[0] for p in parts}
    if len(bases) != 1:
        return None
    if len(parts) > 1:  # same base kind, different class refinements (only Instance:X can differ)
        parts = set(bases)
    out = sorted(parts | ({"nil"} if nilable else set()))
    return "|".join(out)


def _nilable(t):
    """Sorted union with nil, e.g. 'Instance:Model|nil' (same form as tonumber's 'nil|number')."""
    return "|".join(sorted({t, "nil"}))


def _class_literal(args, idx=0):
    if len(args) > idx and args[idx].kind == "string" and isinstance(args[idx].data, str) and args[idx].data.isidentifier():
        return args[idx].data
    return None


def make_arg_type_inferer(parser, resolver, enum_chain):
    """Return `infer(expr) -> type string | None` bound to one parsed script.

    `enum_chain(expr)` is the analyzer's Enum.X.Y matcher (kept injected to avoid a circular import).
    """
    ops = getattr(parser, "expr_ops", None) or {}
    global_writes = getattr(parser, "global_writes", set())
    memo = {}
    visiting = set()
    acc = [0]  # bitmask of interprocedural rules the running computation used: 1 wrapper, 2 param-usage
    via_keys = {}
    pmemo = {}
    state = {}

    def infer(expr, depth=0):
        key = id(expr)
        if key in memo:
            acc[0] |= via_keys.get(key, 0)
            return memo[key]
        if depth > _MAX_DEPTH or key in visiting:
            return None
        visiting.add(key)
        outer = acc[0]
        acc[0] = 0
        try:
            out = _infer(expr, depth)
        finally:
            visiting.discard(key)
        if acc[0] and out is not None:
            via_keys[key] = acc[0]
        acc[0] |= outer
        memo[key] = out
        return out

    def _call_sites():
        """Pre-indexed (once) direct call sites of never-reassigned local functions: id(fn expr) -> [args lists]."""
        if "sites" in state:
            return state["sites"]
        state["sites"] = {}  # sentinel before building
        owner = {id(b): (b, fn) for b, fn in getattr(parser, "local_fn_bindings", ()) if not b.mutated}
        sites = {}
        for call in parser.calls:
            callee, args, method = call.data
            if method or callee.kind != "binding":
                continue
            hit = owner.get(id(callee.data))
            if hit is not None:
                sites.setdefault(id(callee.data), []).append(args)
        # every reference must be a direct call, otherwise the function can also run through an unseen callback
        state["sites"] = {id(owner[k][1]): v for k, v in sites.items() if owner[k][0].read_count == len(v)}
        return state["sites"]

    def _wrapper_param(b):
        if b.name == "self" or b.owner_fn is None or b.param_index < 0:
            return None
        key = id(b)
        if key in pmemo:
            acc[0] |= pmemo[key][1] if pmemo[key][0] is not None else 0
            return pmemo[key][0]
        pmemo[key] = (None, 0)  # sentinel: recursion through the same parameter contributes nothing
        sites = _call_sites().get(id(b.owner_fn))
        out = None
        mask = 1
        outer = acc[0]
        if sites:
            seen = []
            for args in sites:
                if b.param_index < len(args):
                    t = infer.top(args[b.param_index])
                    if t is not None:
                        seen.append(t)
            if seen:
                out = _union_site_types(seen)
        if out is None:
            # The parameter's own body usage (same rules as S->C listeners): `function(p) ... p:IsA(..) ... R:FireServer(p)`.
            if "usage" not in state:
                state["usage"] = make_listener_usage_inferer(parser)
            fn_types = state["usage"](b.owner_fn)
            if b.param_index < len(fn_types):
                out = fn_types[b.param_index]
                mask = 2
        pmemo[key] = (out, mask)
        acc[0] = outer | (mask if out is not None else 0)
        return out

    def _infer(expr, depth):
        kind = expr.kind
        if kind == "string":
            return "string"
        if kind == "literal":
            val = expr.data
            if val in {"true", "false"}:
                return "boolean"
            if val == "nil":
                return "nil"
            return "number"
        if kind == "table":
            return "table"
        if kind == "function":
            return "function"
        if kind == "binding":
            b = expr.data
            if b.mutated:
                return None
            if b.value is None:
                return _wrapper_param(b) if b.param_index >= 0 else None
            return infer(b.value, depth + 1)
        if kind == "global":
            name = expr.data
            if name in global_writes:
                return None
            if name == "workspace":
                return "Instance:Workspace"
            if name == "game":
                return "Instance:DataModel"
            if name == "script":
                return "Instance"
            return None
        if kind == "binop":
            op, left, right = expr.data
            if op == "==":
                return "boolean"
            lt = infer(left, depth + 1)
            rt = infer(right, depth + 1)
            if lt is not None and lt == rt:
                return lt
            if op == "or" and lt is not None and rt is not None:
                return "|".join(sorted({lt, rt}))
            return None
        if kind == "computed":
            rec = ops.get(expr)
            if rec is None:
                return None
            op, left, right = rec
            if op == "interp" or op == "..":
                return "string"
            if op == "unarynot" or op in _ALWAYS_BOOL:
                return "boolean"
            if op == "unary#" or op in _ALWAYS_NUMBER:
                return "number"
            if op == "unary-":
                t = infer(left, depth + 1)
                return t if t in {"number", "Vector3", "Vector2"} else None
            if op in _ARITH:
                return _arith_type(op, infer(left, depth + 1), infer(right, depth + 1))
            return None
        if kind == "member":
            return _member(expr, depth)
        if kind == "call":
            return _call(expr, depth)
        return None

    def _member(expr, depth):
        owner, name = expr.data
        if not isinstance(name, str):
            return None
        if enum_chain(expr):
            return "EnumItem"
        if owner.kind == "global" and owner.data not in global_writes:
            hit = _GLOBAL_MEMBERS.get((owner.data, name))
            if hit:
                return hit
        ot = infer(owner, depth + 1)
        if ot == "Instance:Players" and name == "LocalPlayer":
            return "Instance:Player"
        if ot == "Instance:DataModel" and name in _SERVICES:
            return f"Instance:{name}"
        if ot == "Instance:Workspace":
            if name == "CurrentCamera":
                return "Instance:Camera"
            if name == "Terrain":
                return "Instance:Terrain"
        if ot == "Instance:Player":
            if name == "Character":
                return "Instance:Model"
            if name == "UserId":
                return "number"
            if name == "DisplayName":
                return "string"
        if ot == "Instance:Mouse":
            if name == "Hit":
                return "CFrame"
            if name == "Target":
                return "Instance"
            if name in {"X", "Y"}:
                return "number"
        if name in {"Name", "ClassName"}:
            if ot is None or _is_instance(ot):
                return "string"
            return None
        if name == "CFrame":
            if ot is None or _is_instance(ot):
                return "CFrame"
            return None
        if ot == "CFrame":
            if name in {"Position", "p", "LookVector", "RightVector", "UpVector"}:
                return "Vector3"
            if name in {"X", "Y", "Z"}:
                return "number"
        if ot in _VECTOR_LIKE:
            if name in {"Magnitude", "X", "Y"} or (name == "Z" and ot == "Vector3"):
                return "number"
            if name == "Unit":
                return ot
        if ot is not None and ot.startswith("Instance:") and ot[9:] in _BASEPARTS:
            if name in {"Position", "Size", "Velocity", "AssemblyLinearVelocity", "Orientation"}:
                return "Vector3"
            if name == "Color":
                return "Color3"
            if name == "Transparency":
                return "number"
            if name in {"Anchored", "CanCollide"}:
                return "boolean"
            if name == "Parent":
                return "Instance"
        if ot == "Instance:Humanoid":
            if name in {"Health", "MaxHealth", "WalkSpeed", "JumpPower", "JumpHeight"}:
                return "number"
            if name == "MoveDirection":
                return "Vector3"
        if _is_instance(ot) and name == "Parent":
            return "Instance"
        if ot == "Instance:Model" and name in {"PrimaryPart"}:
            return "Instance:BasePart"
        if ot is not None and _is_instance(ot) and name in _NAME_CLASS_HINTS and name != "Head":
            return _NAME_CLASS_HINTS[name]
        return None

    def _call(expr, depth):
        callee, args, method = expr.data
        if callee.kind == "global":
            name = callee.data
            if name in global_writes:
                return None
            return _GLOBAL_FUNCS.get(name)
        if callee.kind != "member":
            return None
        owner, name = callee.data
        if not isinstance(name, str):
            return None
        if not method:
            if owner.kind != "global" or owner.data in global_writes:
                return None
            og = owner.data
            if og == "Instance" and name == "new":
                cls = _class_literal(args)
                return f"Instance:{cls}" if cls else "Instance"
            ctor = _CTORS.get(og)
            if ctor and name in ctor[0]:
                return ctor[1]
            if og == "math":
                return "number"
            if og == "string":
                if name in _STRING_FUNCS_STR:
                    return "string"
                if name in _STRING_FUNCS_NUM:
                    return "number"
                return None
            if og == "os":
                return _OS_FUNCS.get(name)
            if og == "table":
                return _TABLE_FUNCS.get(name)
            return None
        # Method call `owner:name(args)`
        if name == "GetServerTimeNow":
            return "number"
        if name == "GetFullName":
            return "string"
        ot = infer(owner, depth + 1)
        if name == "GetService":
            cls = _class_literal(args)
            if cls and ot == "Instance:DataModel":
                return f"Instance:{cls}"
            return None
        if ot is not None and not _is_instance(ot):
            if ot == "string":
                if name in _STRING_FUNCS_STR:
                    return "string"
                if name in _STRING_FUNCS_NUM:
                    return "number"
            if ot in {"CFrame", "Vector3"} and name == "Lerp":
                return ot
            return None
        if name in _INSTANCE_BOOL_METHODS:
            return "boolean"
        if name in _TABLE_METHODS:
            return "table"
        if name in _FIND_METHODS:
            lit = args[0].data if args and args[0].kind == "string" and isinstance(args[0].data, str) else None
            base = _NAME_CLASS_HINTS.get(lit, "Instance")
            # WaitForChild yields the child (it waits); the other finders may return nil.
            return base if name == "WaitForChild" else _nilable(base)
        if name in _FIND_CLASS_METHODS:
            cls = _class_literal(args)
            return _nilable(f"Instance:{cls}" if cls else "Instance")
        if name == "Clone":
            return ot if _is_instance(ot) else None
        if name == "GetMouse" and ot == "Instance:Player":
            return "Instance:Mouse"
        if name in {"GetPlayerFromCharacter", "GetPlayerByUserId"} and ot == "Instance:Players":
            return "Instance:Player"
        return None

    def infer_top(expr):
        """Type for one argument slot; falls back to the resolver (already used by argShapes) for tree nodes/constants."""
        acc[0] = 0
        t = infer(expr)
        infer.last_via = acc[0] if t is not None else 0
        if t is not None:
            return t
        if expr.kind in {"member", "call", "binding"}:
            try:
                res = resolver.resolve(expr)
            except Exception:
                return None
            if res.kind == "string":
                return "string"
            if res.kind == "literal":
                v = str(res.value)
                if v in {"true", "false"}:
                    return "boolean"
                if v == "nil":
                    return "nil"
                return "number"
            if res.kind == "node":
                cls = resolver.export.nodes[res.value].cls
                return f"Instance:{cls}"
        return None

    infer.top = infer_top
    infer.last_via = 0
    return infer


def static_arg_types(args, infer):
    """Per-slot inferred types for the first 8 arguments (None = unknown)."""
    return [infer.top(a) for a in args[:8]]


def static_arg_slots(args, infer):
    """`{"staticArgTypes": [...]}` plus `"staticArgVia": [None|"wrapper", ...]` only when some slot used the wrapper rule."""
    types, via = [], []
    for a in args[:8]:
        types.append(infer.top(a))
        m = infer.last_via
        via.append(None if not m else PARAM_USAGE_VIA if m & 2 else WRAPPER_VIA)
    out = {"staticArgTypes": types}
    if any(via):
        out["staticArgVia"] = via
    return out


def merge_slot_types(per_site_types, arity_cap=8):
    """Union per-position static types across call sites: sorted '|' join; unknown sites contribute nothing."""
    width = min(arity_cap, max((len(t) for t in per_site_types), default=0))
    out = []
    for pos in range(width):
        seen = set()
        for site in per_site_types:
            if pos < len(site) and site[pos]:
                seen.update(site[pos].split("|"))
        out.append("|".join(sorted(seen)) if seen else None)
    return out


# --- S->C listener parameter types from handler-body usage (provenance `inferred-usage`) -------------------------
USAGE_PROVENANCE = "inferred-usage"
FORWARD_VIA = "forward"

_INSTANCE_ONLY_METHODS = {
    "IsA", "FindFirstChild", "WaitForChild", "FindFirstChildOfClass", "FindFirstChildWhichIsA", "FindFirstAncestor",
    "FindFirstAncestorOfClass", "FindFirstAncestorWhichIsA", "FindFirstDescendant", "GetChildren", "GetDescendants",
    "GetAttribute", "SetAttribute", "GetAttributes", "Destroy", "Clone", "IsDescendantOf", "IsAncestorOf", "GetFullName",
    "ClearAllChildren", "GetTags", "HasTag", "AddTag", "RemoveTag", "GetPropertyChangedSignal",
}
_INSTANCE_ONLY_MEMBERS = {"Parent", "ClassName"}  # `.Name` is deliberately excluded: plain tables carry it too
_STRING_ONLY_METHODS = {"sub", "lower", "upper", "split", "match", "format", "gmatch", "gsub", "find", "rep", "byte"}
_NUMBER_STRICT_OPS = {"+", "-", "%", "^"}  # `*` and `/` are excluded: Vector3 * 2 is common
_NUMBER_CMP_OPS = {"<", ">", "<=", ">="}
_ITER_GLOBALS = {"pairs", "ipairs", "next"}
_POLY_GLOBALS = {"type", "typeof", "tonumber", "tostring"}


def _is_num_literal(expr):
    return expr.kind == "literal" and expr.data not in {"true", "false", "nil"}


def make_listener_usage_inferer(parser):
    """Return `types_for(fn_expr) -> [type|None, ...]` for the parameters of one handler function.

    One lazily built O(N) index per script (members, calls, operators) is shared by every handler. A parameter is typed
    only if it is never reassigned and all of its decisive usages agree; contradictory usages leave it unknown.
    """
    param_bindings = getattr(parser, "fn_param_bindings", None) or {}
    ops = getattr(parser, "expr_ops", None) or {}
    global_writes = getattr(parser, "global_writes", set())
    state = {}

    def build():
        targets = {}
        for fn, pbs in param_bindings.items():
            for b in pbs:
                if b.name != "self" and b.name != "...":
                    targets[id(b)] = b
        strong = {k: set() for k in targets}
        weak = {k: set() for k in targets}
        names = {k: set() for k in targets}
        poly = set()  # parameters inspected with type()/typeof()/tonumber()/tostring(): several shapes, never forward-typed
        fwd = {}  # id(param) -> [(callee fn expr, arg position)] for `G(p)` with G a same-script never-reassigned local fn
        local_fns = {id(b): fn for b, fn in getattr(parser, "local_fn_bindings", ()) if not b.mutated}

        def tgt(expr):
            if expr.kind == "binding" and id(expr.data) in targets:
                return id(expr.data)
            return None

        skip_members = set()
        for call in parser.calls:
            callee, args, method = call.data
            if callee.kind == "binding" and not method and id(callee.data) in local_fns:
                for pos, a in enumerate(args):
                    k = tgt(a)
                    if k is not None:
                        fwd.setdefault(k, []).append((local_fns[id(callee.data)], pos))
            if callee.kind == "member":
                owner, name = callee.data
                if method:
                    skip_members.add(id(callee))
                    k = tgt(owner)
                    if k is not None and isinstance(name, str):
                        if name in _INSTANCE_ONLY_METHODS:
                            strong[k].add("Instance")
                        elif name in _STRING_ONLY_METHODS:
                            strong[k].add("string")
                elif owner.kind == "global" and owner.data not in global_writes and isinstance(name, str) and args:
                    if owner.data == "math":
                        for a in args:
                            k = tgt(a)
                            if k is not None:
                                strong[k].add("number")
                    elif owner.data in {"string", "table"}:
                        k = tgt(args[0])
                        if k is not None:
                            strong[k].add("string" if owner.data == "string" else "table")
            elif callee.kind == "global" and callee.data in _POLY_GLOBALS and args:
                k = tgt(args[0])
                if k is not None:
                    poly.add(k)
            elif callee.kind == "global" and callee.data in _ITER_GLOBALS and callee.data not in global_writes and args:
                k = tgt(args[0])
                if k is not None:
                    strong[k].add("table")
        for m in parser.members:
            if id(m) in skip_members:
                continue
            owner, name = m.data
            k = tgt(owner)
            if k is None:
                continue
            if name is None:
                weak[k].add("table")  # p[k] with a dynamic key
            elif name in _INSTANCE_ONLY_MEMBERS:
                strong[k].add("Instance")
            else:
                names[k].add(name)
        for op, left, right in ops.values():
            if op == "unary#":
                k = tgt(left)
                if k is not None:
                    weak[k].add("table")  # `#s` also works on strings, so only a fallback
                continue
            if right is None or left is None:
                continue
            kl, kr = tgt(left), tgt(right)
            if kl is None and kr is None:
                continue
            k, other = (kl, right) if kl is not None else (kr, left)
            if op in _NUMBER_STRICT_OPS or op in _NUMBER_CMP_OPS:
                if _is_num_literal(other):
                    strong[k].add("number")
            elif op in {"==", "~="}:
                if other.kind == "string":
                    strong[k].add("string")
                elif other.kind == "literal" and other.data in {"true", "false"}:
                    strong[k].add("boolean")
        def decide(k, extra_strong=(), extra_weak=()):
            votes = set(strong[k]) | set(extra_strong)
            if "Z" in names[k] and ("Magnitude" in names[k] or "Unit" in names[k]):
                votes.add("Vector3")
            if not votes:
                votes = set(weak[k]) | set(extra_weak)
            return next(iter(votes)) if len(votes) == 1 else None

        base, base_strong = {}, set()
        for k, b in targets.items():
            if b.mutated:
                continue
            t = decide(k)
            if t is not None:
                base[k] = t
                if strong[k] or ("Z" in names[k] and ("Magnitude" in names[k] or "Unit" in names[k])):
                    base_strong.add(k)
        out = dict(base)
        via = set()
        # One level deep: a parameter forwarded as argument k of a local function G also gets G's own parameter-k usage.
        for k, sites in fwd.items():
            if k in base or k in poly or targets[k].mutated:
                continue  # own usage already decided (or the parameter is reassigned)
            f_strong, f_weak = set(), set()
            for fn, pos in sites:
                pbs = param_bindings.get(fn) or []
                if pos < len(pbs) and id(pbs[pos]) in base and pbs[pos].name != "self":
                    (f_strong if id(pbs[pos]) in base_strong else f_weak).add(base[id(pbs[pos])])
            if not f_strong and not f_weak:
                continue
            t = decide(k, f_strong, f_weak)
            if t is not None:
                out[k] = t
                via.add(k)
        state["types"] = out
        state["via"] = via

    def types_for(fn_expr):
        if "types" not in state:
            build()
        pbs = param_bindings.get(fn_expr)
        if not pbs:
            return []
        return [state["types"].get(id(b)) for b in pbs[:8]]

    def via_for(fn_expr):
        types_for(fn_expr)
        pbs = param_bindings.get(fn_expr) or []
        return [FORWARD_VIA if id(b) in state["via"] else None for b in pbs[:8]]

    types_for.via = via_for
    return types_for
