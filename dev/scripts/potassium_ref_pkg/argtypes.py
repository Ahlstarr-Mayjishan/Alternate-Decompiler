"""Conservative, single-pass static type inference for remote-call argument expressions.

Provenance of every type produced here is `inferred-static`; it never overrides observed (live/spy) types.
Decompiled code names locals u1/p6/v12, so types come only from data flow: literals, constructors, well-known
API return types, and single-assignment locals (`Binding.mutated` is False and `Binding.value` is set).
Unknown stays unknown (None). No whole-file rescans: each argument expression is walked once, memoised per script.
"""

PROVENANCE = "inferred-static"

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

    def infer(expr, depth=0):
        key = id(expr)
        if key in memo:
            return memo[key]
        if depth > _MAX_DEPTH or key in visiting:
            return None
        visiting.add(key)
        try:
            out = _infer(expr, depth)
        finally:
            visiting.discard(key)
        memo[key] = out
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
            if b.mutated or b.value is None:
                return None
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
        t = infer(expr)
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
    return infer


def static_arg_types(args, infer):
    """Per-slot inferred types for the first 8 arguments (None = unknown)."""
    return [infer.top(a) for a in args[:8]]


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
