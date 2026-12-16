"""Static Instance/alias/module/table resolver and inferred-child endpoint registry."""
import bisect
import collections
import dataclasses
from .model import EVENT_APIS, SERVICES, Node, digest
from .knowledge import resolve_rbxts_call, is_name_loader, resolve_loader_name

FAMILY_KNIT = "Knit / Service-Proxy RPC"
FAMILY_OOP = "OOP Remote Wrapper"
FAMILY_DISPATCHER = "Centralized Function Dispatcher"
FAMILY_PROXY = "Metatable Proxy Registry"
FAMILY_DIRECT = "Direct Instance Remotes"
FAMILY_BINDABLE = "Local Bindable"
FAMILY_UNATTRIBUTED = "unattributed"
SHARED_GLOBALS = frozenset({"shared", "_G"})
SHARED_EVIDENCE = "static-shared-global"


@dataclasses.dataclass(slots=True)
class Resolved:
    kind: str
    value: object = None
    reason: str = ""
    family: str = ""
    candidates: tuple = ()


class Resolver:
    def __init__(self, export, script, parser):
        self.export, self.script, self.parser = export, script, parser
        self.cache = {}
        self._table_fields = None
        self._field_bindable_kinds = None
        self._resolving_bindings = set()
        self._self_return_table = False  # Sentinel: False = uncomputed, None = none, Expr = table
        self._dead_fn_ranges = None
        self._dead_fn_starts = None
        self._calls_by_fn = None
        self._assignments_by_binding = None
        self._helper_param_cache = {}

    def get_dead_fn_ranges(self):
        """Return merged sorted [(start, end)] byte spans of unreferenced local functions."""
        if self._dead_fn_ranges is None:
            raw = []
            for binding, fn_expr in getattr(self.parser, "local_fn_bindings", ()):
                if binding.read_count == 0 and not binding.mutated:
                    raw.append((fn_expr.token.start, fn_expr.end))
            raw.sort()
            merged = []
            for s, e in raw:
                if merged and s <= merged[-1][1]:
                    if e > merged[-1][1]:
                        merged[-1] = (merged[-1][0], e)
                else:
                    merged.append((s, e))
            self._dead_fn_ranges = merged
            self._dead_fn_starts = [s for s, _ in merged]
        return self._dead_fn_ranges

    def is_in_dead_local_fn(self, byte_pos):
        ranges = self.get_dead_fn_ranges()
        if not ranges:
            return False
        idx = bisect.bisect_right(self._dead_fn_starts, byte_pos) - 1
        return idx >= 0 and ranges[idx][0] <= byte_pos <= ranges[idx][1]

    def _get_calls_by_fn(self):
        if self._calls_by_fn is None:
            by_fn = collections.defaultdict(list)
            for call in self.parser.calls:
                callee, _, method = call.data
                if not method and callee.kind == "binding":
                    fn_bind = callee.data
                    if not fn_bind.mutated and fn_bind.value is not None:
                        by_fn[fn_bind.value].append(call)
            self._calls_by_fn = by_fn
        return self._calls_by_fn

    def _get_assignments_by_binding(self):
        if self._assignments_by_binding is None:
            by_b = collections.defaultdict(list)
            for left, right in self.parser.assignments:
                lhs_owner, fname = left.data
                if lhs_owner.kind == "binding":
                    by_b[lhs_owner.data].append((fname, right))
            self._assignments_by_binding = by_b
        return self._assignments_by_binding

    def _get_self_return_table(self):
        if self._self_return_table is False:
            self._self_return_table = None
            if self.script.cls == "ModuleScript" and self.parser.returns:
                first_vals = self.parser.returns[0]
                if len(first_vals) == 1:
                    ret_expr = first_vals[0]
                    if ret_expr.kind == "binding" and not ret_expr.data.mutated and ret_expr.data.value is not None and ret_expr.data.value.kind == "table":
                        self._self_return_table = ret_expr.data.value
                    elif ret_expr.kind == "table":
                        self._self_return_table = ret_expr
        return self._self_return_table

    def _resolve_created_remote(self, binding, call_expr, depth):
        """Resolve `X = Instance.new("RemoteEvent"); X.Name = "Foo"; X.Parent = Folder` to Folder["Foo"]."""
        if call_expr.kind != "call":
            return None
        callee, args, method = call_expr.data
        if method or not args or callee.kind != "member":
            return None
        owner_expr, cname = callee.data
        if cname != "new" or owner_expr.kind != "global" or owner_expr.data != "Instance":
            return None
        cls_res = self.resolve(args[0], depth + 1)
        if cls_res.kind != "string" or cls_res.value not in {"RemoteEvent", "RemoteFunction", "UnreliableRemoteEvent", "BindableEvent", "BindableFunction"}:
            return None
        name_val = None
        parent_expr = None
        for fname, right in self._get_assignments_by_binding().get(binding, ()):
            if fname == "Name":
                nr = self.resolve(right, depth + 1)
                if nr.kind == "string":
                    name_val = nr.value
            elif fname == "Parent":
                parent_expr = right
        if name_val and parent_expr is not None:
            pr = self.resolve(parent_expr, depth + 1)
            if pr.kind in {"node", "game", "missing_child"}:
                return self.child(pr, name_val)
        return None

    def _resolve_converged_binding(self, binding, depth):
        """If every non-nil assignment to `binding` converges to the exact same Instance/table target, return it."""
        if binding in self._resolving_bindings or not binding.assigned_values:
            return None
        self._resolving_bindings.add(binding)
        try:
            raw_candidates = []
            for item in [binding.value, *binding.assigned_values]:
                if item is None or item.kind == "nil" or (item.kind == "literal" and item.data == "nil"):
                    continue
                raw_candidates.append(item)
            if not raw_candidates:
                return None
            converged = None
            for cand in raw_candidates:
                res = self._resolve_created_remote(binding, cand, depth + 1)
                if res is None:
                    res = self.resolve(cand, depth + 1)
                if res.kind not in {"node", "missing_child", "table", "module", "service_rpc", "oop_remote_handle"}:
                    return None
                if converged is None:
                    converged = res
                elif converged.kind == res.kind and converged.value == res.value:
                    continue
                else:
                    return None
            return converged
        finally:
            self._resolving_bindings.discard(binding)

    def _resolve_helper_param(self, binding, depth):
        """If every intra-file call site to `binding.owner_fn` passes the same Instance target for `binding`, return it."""
        if (binding in self._resolving_bindings or binding.owner_fn is None
                or binding.param_index < 0):
            return None
        if binding in self._helper_param_cache:
            return self._helper_param_cache[binding]
        calls = self._get_calls_by_fn().get(binding.owner_fn)
        if not calls:
            self._helper_param_cache[binding] = None
            return None
        self._resolving_bindings.add(binding)
        try:
            converged = None
            found_any = False
            for call in calls:
                if self.is_in_dead_local_fn(call.token.start):
                    continue
                _, args, _ = call.data
                if binding.param_index >= len(args):
                    self._helper_param_cache[binding] = None
                    return None
                arg = args[binding.param_index]
                if arg.kind == "nil" or (arg.kind == "literal" and arg.data == "nil"):
                    continue
                res = self.resolve(arg, depth + 1)
                if res.kind not in {"node", "missing_child", "service_rpc", "oop_remote_handle"}:
                    self._helper_param_cache[binding] = None
                    return None
                found_any = True
                if converged is None:
                    converged = res
                elif converged.kind == res.kind and converged.value == res.value:
                    continue
                else:
                    self._helper_param_cache[binding] = None
                    return None
            out = converged if found_any else None
            self._helper_param_cache[binding] = out
            return out
        finally:
            self._resolving_bindings.discard(binding)

    def _remote_like_names(self):
        """Names of every Remote/Bindable node in the export (built once per export)."""
        names = getattr(self.export, "_remote_like_names", None)
        if names is None:
            names = frozenset(
                n.name for n in self.export.nodes.values()
                if n.cls in {"RemoteEvent", "RemoteFunction", "UnreliableRemoteEvent", "BindableEvent", "BindableFunction"}
            )
            self.export._remote_like_names = names
        return names

    def _bindable_class_of(self, expr):
        """Return "BindableEvent"/"BindableFunction" if expr is `Instance.new(<that literal>)`, else None."""
        if expr.kind != "call":
            return None
        callee, args, method = expr.data
        if method or not args or callee.kind != "member":
            return None
        owner_expr, cname = callee.data
        if cname != "new" or owner_expr.kind != "global" or owner_expr.data != "Instance":
            return None
        cls_arg = self.resolve(args[0], 1)
        if cls_arg.kind == "string" and cls_arg.value in {"BindableEvent", "BindableFunction"}:
            return cls_arg.value
        return None

    def _script_local_bindable_field(self, name):
        """Class of `<x>.name` if every assignment to any `.name` in this script is Instance.new(Bindable*), else None."""
        if self._field_bindable_kinds is None:
            # Sentinel: a re-entrant call from _bindable_class_of -> resolve sees an empty map instead of rebuilding forever.
            self._field_bindable_kinds = {}
            kinds = {}
            poisoned = set()
            for left, right in self.parser.assignments:
                fname = left.data[1]
                if not isinstance(fname, str):
                    continue
                cls = self._bindable_class_of(right)
                if cls is None:
                    poisoned.add(fname)
                else:
                    kinds.setdefault(fname, set()).add(cls)
            self._field_bindable_kinds = {
                f: next(iter(c)) for f, c in kinds.items() if f not in poisoned and len(c) == 1
            }
        cls = self._field_bindable_kinds.get(name)
        if cls is None or name in self._remote_like_names():
            return None
        return cls

    def _get_table_field_expr(self, table_expr, name):
        """Return the unique static RHS Expr for `table_expr[name]` if never overwritten, else None."""
        if self._table_fields is None:
            fields_map = {}
            mutated = set()
            # Scan single-assigned member writes on known tables (e.g. `M.KEY = "Foo"`).
            # Resolve owner conservatively without triggering recursive table field lookups.
            for left, right in self.parser.assignments:
                lhs_owner, fname = left.data
                if not isinstance(fname, str):
                    continue
                target_tbl = None
                if lhs_owner.kind == "binding" and not lhs_owner.data.mutated and lhs_owner.data.value is not None:
                    val = lhs_owner.data.value
                    if val.kind == "table":
                        target_tbl = val
                if target_tbl is None:
                    continue
                key = (target_tbl, fname)
                if key in fields_map or (right.kind == "literal" and right.data == "nil"):
                    mutated.add(key)
                    fields_map.pop(key, None)
                elif key not in mutated:
                    fields_map[key] = right
            self._table_fields = (fields_map, mutated)
        fields_map, mutated = self._table_fields
        key = (table_expr, name)
        if key in mutated:
            return None
        if key in fields_map:
            return fields_map[key]
        if isinstance(table_expr.data, tuple):
            ctor_fields, _ = table_expr.data
            found = None
            for k, v_expr in ctor_fields:
                if k == name:
                    if found is not None:
                        return None
                    found = v_expr
            return found
        return None

    def child(self, owner, name):
        if owner.kind == "missing_child":
            parent_id, parts = owner.value
            if len(parts) < 8:
                return Resolved("missing_child", (parent_id, parts + (name,)), reason=f"Child {name!r}: not present in export")
            return Resolved("unknown", reason=owner.reason)
        if owner.kind not in {"node", "game"}:
            return Resolved("unknown", reason=owner.reason or "Owner is not a known Instance")
        parent = owner.value if owner.kind == "node" else None
        candidates = self.export.by_name[parent, name]
        if len(candidates) == 1:
            return Resolved("node", candidates[0])
        if candidates:
            return Resolved("unknown", reason=f"Child {name!r}: ambiguous duplicate names")
        return Resolved("missing_child", (parent, (name,)), reason=f"Child {name!r}: not present in export")

    def parent(self, owner):
        if owner.kind != "node":
            return Resolved("unknown", reason="Parent is outside the captured Instance tree")
        node = self.export.nodes[owner.value]
        if node.parent is not None:
            return Resolved("node", node.parent)
        return Resolved("game") if node.cls in SERVICES else Resolved("unknown", reason="Parent of detached root is not available")

    def module_target(self, expr, depth=0):
        target = self.resolve(expr, depth + 1)
        if target.kind != "string":
            return target
        path = target.value
        owner = Resolved("node", self.script.id)
        # Roblox require-by-string, not filesystem/Luau CLI module resolution.
        # No implicit Init/init ModuleScript, extension stripping or custom alias.
        if path.startswith("@self/"):
            rest = path[6:]
        elif path.startswith("@game/"):
            owner, rest = Resolved("game"), path[6:]
        elif path.startswith("./"):
            owner, rest = self.parent(owner), path[2:]
        elif path.startswith("../"):
            owner, rest = self.parent(self.parent(owner)), path[3:]
        else:
            return Resolved("unknown", reason="Unsupported require string prefix/custom alias")
        if rest:
            for component in rest.split("/"):
                if not component:
                    return Resolved("unknown", reason="Empty component in require string path")
                owner = self.parent(owner) if component == ".." else self.child(owner, component)
                if owner.kind not in {"node", "game"}:
                    break
        return owner

    def resolve(self, expr, depth=0):
        if depth > 64:
            return Resolved("unknown", reason="Reference/alias nesting exceeds 64 levels")
        if expr in self.cache:
            return self.cache[expr]
        result = self._resolve(expr, depth)
        self.cache[expr] = result
        return result

    def _resolve(self, expr, depth):
        kind, data = expr.kind, expr.data
        follow = lambda item: self.resolve(item, depth + 1)
        if kind in {"string", "literal"}:
            return Resolved(kind, data)
        if kind == "binop":
            op, left_expr, right_expr = data
            if op == "and":
                left = follow(left_expr)
                if left.kind == "literal" and left.value in {"false", "nil"}:
                    return Resolved("unknown", reason="Short-circuit falsy 'and' operand")
                right = follow(right_expr)
                if right.kind in {"node", "missing_child", "module", "table", "event", "inferred_event", "string", "service_rpc", "oop_remote_handle"}:
                    return right
                return Resolved("unknown", reason=right.reason or "Computed/dynamic expression")
            if op == "or":
                left = follow(left_expr)
                if left.kind in {"node", "module", "event", "string", "service_rpc", "oop_remote_handle"}:
                    return left
                right = follow(right_expr)
                if right.kind in {"node", "missing_child", "module", "event", "string", "service_rpc", "oop_remote_handle"}:
                    return right
                if left.kind == "missing_child":
                    return left
                return Resolved("unknown", reason=right.reason or left.reason or "Computed/dynamic expression")
            return Resolved("unknown", reason="Computed/dynamic expression")
        if kind == "binding":
            if data.mutated:
                conv = self._resolve_converged_binding(data, depth + 1)
                if conv is not None:
                    return conv
                return Resolved("unknown", reason=f"Variable {data.name!r} is reassigned; runtime value is not proven")
            if data.child_of is not None and data.name_guards:
                tok_pos = expr.token.start
                for g_start, g_end, child_name in data.name_guards:
                    if g_start <= tok_pos <= g_end:
                        parent_res = follow(data.child_of)
                        if parent_res.kind in {"node", "game", "missing_child"}:
                            return self.child(parent_res, child_name)
            if data.refinements:
                chosen = None
                for ref_end, ref_expr in data.refinements:
                    if ref_end < expr.token.start:
                        chosen = ref_expr
                    else:
                        break
                if chosen is not None:
                    return follow(chosen)
            if data.value is None:
                hp = self._resolve_helper_param(data, depth + 1)
                if hp is not None:
                    return hp
                return Resolved("unknown", reason=f"Variable/parameter {data.name!r} has no statically known value")
            return follow(data.value)
        if kind == "global":
            if data in self.parser.global_writes:
                top_expr = None if self.parser.uses_setfenv else self.parser.top_globals.get(data)
                if top_expr is not None and expr.token.start > top_expr.end:
                    return follow(top_expr)
                return Resolved("unknown", reason=f"Global {data!r} is overwritten")
            if data == "game":
                return Resolved("game")
            if data == "script":
                return Resolved("node", self.script.id)
            if data == "workspace":
                candidates = [ident for ident in self.export.children[None] if self.export.nodes[ident].cls == "Workspace"]
                return Resolved("node", candidates[0]) if len(candidates) == 1 else Resolved("unknown", reason="Workspace is absent or ambiguous")
            if data in {"require", "setmetatable", "table"}:
                return Resolved("builtin", data)
            return Resolved("unknown", reason=f"Unknown global {data!r}")
        if kind == "table":
            return Resolved("table", expr)
        if kind == "function":
            return Resolved("function", expr)
        if kind == "member":
            owner_expr, name = data
            if (isinstance(name, str) and owner_expr.kind == "global" and owner_expr.data in SHARED_GLOBALS
                    and owner_expr.data not in self.parser.global_writes):
                entry = getattr(self.export, "shared_globals", {}).get((owner_expr.data, name))
                if entry is not None:
                    return Resolved(entry["kind"], entry["value"], reason=entry["reason"], candidates=entry["candidates"])
            owner = follow(owner_expr)
            if name is None:
                fam = ""
                if owner.family:
                    fam = owner.family
                elif owner.kind == "module" and owner.value in getattr(self.export, "module_remote_folders", {}):
                    fam = FAMILY_PROXY
                return Resolved("unknown", reason="Computed child/member name", family=fam)
            if owner.kind == "node":
                node = self.export.nodes[owner.value]
                if name == "Parent":
                    return self.parent(owner)
                if name in {"Name", "ClassName"}:
                    return Resolved("string", node.name if name == "Name" else node.cls)
                if name == "LocalPlayer" and node.cls == "Players":
                    player_nodes = [cid for cid in self.export.children[node.id] if self.export.nodes[cid].cls == "Player"]
                    if len(player_nodes) == 1:
                        return Resolved("node", player_nodes[0])
                if name == "Character" and node.cls == "Player":
                    ws_ids = [i for i in self.export.children[None] if self.export.nodes[i].cls == "Workspace"]
                    if len(ws_ids) == 1:
                        char_cands = self.export.by_name[ws_ids[0], node.name]
                        if len(char_cands) == 1:
                            return Resolved("node", char_cands[0])
                    return Resolved("missing_child", (node.id, ("Character",)), reason="Character model not captured under Workspace")
                if name in EVENT_APIS and node.cls in EVENT_APIS[name][0]:
                    return Resolved("event", (node.id, name))
                return self.child(owner, name)
            if owner.kind == "missing_child":
                if name in {"Parent", "Name", "ClassName"}:
                    return Resolved("unknown", reason=owner.reason)
                if name in EVENT_APIS:
                    return Resolved("inferred_event", (owner.value, name))
                return self.child(owner, name)
            if owner.kind == "local_bindable":
                if name == "Event":
                    return Resolved("local_bindable", owner.value)
                return Resolved("unknown", reason="Local BindableEvent member")
            if owner.kind == "service_rpc":
                svc_info = getattr(self.export, "service_rpc_map", {}).get(owner.value)
                if svc_info:
                    if name in svc_info["rf"]:
                        return Resolved("service_rpc_method", (svc_info["rf"][name], owner.value, name))
                    if name in svc_info["re"]:
                        return Resolved("service_rpc_signal", (svc_info["re"][name], owner.value, name))
                return Resolved("unknown", reason=f"Service RPC member {name!r} not found", family=FAMILY_KNIT)
            if owner.kind == "table":
                field_expr = self._get_table_field_expr(owner.value, name)
                if field_expr is not None:
                    resolved_field = follow(field_expr)
                    if resolved_field.kind in {"string", "literal", "node", "missing_child", "table", "module", "event", "inferred_event", "local_bindable"}:
                        return resolved_field
                if owner.value is self._get_self_return_table():
                    remote_folder = getattr(self.export, "module_remote_folders", {}).get(self.script.id)
                    if remote_folder is not None:
                        res = self.child(Resolved("node", remote_folder), name)
                        if res.kind in {"node", "missing_child"}:
                            return Resolved(res.kind, res.value, reason="proxy-remote-registry")
                    autoload = getattr(self.export, "module_autoload_children", {}).get(self.script.id)
                    if autoload and name in autoload:
                        return Resolved("module", autoload[name])
                local_cls = self._script_local_bindable_field(name)
                if local_cls is not None:
                    return Resolved("local_bindable", local_cls, reason="script-local-field-bindable")
                return Resolved("unknown", reason="Member owner is not a known Instance/table")
            if owner.kind == "module":
                oop_w = getattr(self.export, "module_oop_remote_wrappers", {}).get(owner.value)
                if oop_w and name in oop_w["ctorMethods"]:
                    return Resolved("module_member", (owner.value, name))
                mod_exports = self.export.module_exports.get(owner.value)
                if mod_exports and name in mod_exports:
                    return mod_exports[name]
                remote_folder = getattr(self.export, "module_remote_folders", {}).get(owner.value)
                if remote_folder is not None:
                    res = self.child(Resolved("node", remote_folder), name)
                    if res.kind in {"node", "missing_child"}:
                        return Resolved(res.kind, res.value, reason="proxy-remote-registry")
                autoload = getattr(self.export, "module_autoload_children", {}).get(owner.value)
                if autoload and name in autoload:
                    return Resolved("module", autoload[name])
                return Resolved("module_member", (owner.value, name))
            if owner.kind == "module_subtable":
                if isinstance(owner.value, dict) and name in owner.value:
                    return owner.value[name]
                return Resolved("unknown", reason="Member not found in exported module subtable")
            if owner.kind == "game":
                return self.child(owner, name)
            if owner.kind == "builtin" and owner.value == "table" and name == "freeze":
                return Resolved("builtin", "table.freeze")
            if owner.kind == "unknown":
                local_cls = self._script_local_bindable_field(name)
                if local_cls is not None:
                    return Resolved("local_bindable", local_cls, reason="script-local-field-bindable")
            return Resolved("unknown", reason=owner.reason or "Member owner is not a known Instance/table", family=owner.family, candidates=owner.candidates)
        if kind == "call":
            callee, args, method = data
            target = follow(callee)
            if target.kind == "builtin" and target.value == "require":
                if len(args) == 1:
                    module = self.module_target(args[0], depth + 1)
                    if module.kind == "node" and self.export.nodes[module.value].cls == "ModuleScript":
                        return Resolved("module", module.value)
                return Resolved("unknown", reason="require target is not a uniquely resolved exported ModuleScript")
            if callee.kind == "binding" and not method and is_name_loader(self, callee):  # Nevermore `require("Maid")`
                return resolve_loader_name(self, args)
            if target.kind == "builtin" and target.value in {"setmetatable", "table.freeze"} and args:
                table = follow(args[0])
                return table if table.kind == "table" else Resolved("unknown", reason="Returned table shape is unknown")
            if callee.kind == "member":
                owner_expr, name = callee.data
                if (not method and name == "new" and owner_expr.kind == "global"
                        and owner_expr.data == "Instance" and args):
                    cls_arg = follow(args[0])
                    if cls_arg.kind == "string" and cls_arg.value in {"BindableEvent", "BindableFunction"}:
                        return Resolved("local_bindable", cls_arg.value)
                owner = follow(owner_expr)
                if not method:  # roblox-ts runtime: TS.import(...) / TS.getModule(...) (knowledge.py)
                    ts_target = resolve_rbxts_call(self, owner_expr, owner, name, args, follow)
                    if ts_target is not None:
                        return ts_target
                if name == "GetService" and owner.kind == "game" and method and len(args) == 1:
                    service = follow(args[0])
                    if service.kind == "string":
                        candidates = [i for i in self.export.children[None] if self.export.nodes[i].cls == service.value]
                        if len(candidates) == 1:
                            return Resolved("node", candidates[0])
                        return Resolved("unknown", reason=f"Service {service.value!r} absent or ambiguous in export")
                # Family #5A: Knit / Aero Service-Proxy RPC (`Knit.GetService("ShopService")`, `ctrl:GetToolService("DomainService")`)
                if isinstance(name, str) and name.endswith("Service") and name.startswith(("Get", "Fetch", "Load")) and owner.kind != "game" and len(args) == 1:
                    svc_arg = follow(args[0])
                    if svc_arg.kind == "string" and svc_arg.value in getattr(self.export, "service_rpc_map", {}):
                        return Resolved("service_rpc", svc_arg.value)
                    if getattr(self.export, "service_rpc_map", None):
                        # Wrapper-shaped call with a dynamic/unknown service name in a game with proven Knit RPC services.
                        return Resolved("unknown", reason="Call result is not statically known (no code is executed)", family=FAMILY_KNIT)
                # Family #5B: OOP Remote Wrapper constructors (`BridgeNet2.ReferenceBridge("Shoot")`, `Net:RemoteEvent("Shoot")`)
                if target.kind == "module_member" and args:
                    mod_id, sym = target.value
                    oop_w = getattr(self.export, "module_oop_remote_wrappers", {}).get(mod_id)
                    if oop_w and sym in oop_w["ctorMethods"]:
                        rname_res = follow(args[0])
                        if rname_res.kind == "string" and rname_res.value:
                            rname = rname_res.value
                            matched_rid = (
                                oop_w["remoteLookup"].get(rname)
                                or getattr(self.export, "remote_by_unique_name", {}).get(rname)
                            )
                            if matched_rid is not None:
                                return Resolved("oop_remote_handle", (matched_rid, mod_id, False))
                            if oop_w["folder"] is not None:
                                return Resolved("oop_remote_handle", ((oop_w["folder"], (rname,)), mod_id, True))
                        return Resolved("unknown", reason="Call result is not statically known (no code is executed)", family=FAMILY_OOP)
                if name in {"WaitForChild", "FindFirstChild"} and method and args:
                    child = follow(args[0])
                    if child.kind != "string":
                        return Resolved("unknown", reason="Computed child name")
                    if name == "FindFirstChild" and len(args) > 1:
                        recursive = follow(args[1])
                        if recursive.kind != "literal" or recursive.value not in {"false", "nil"}:
                            return Resolved("unknown", reason="Recursive/dynamic FindFirstChild is outside the supported subset")
                    return self.child(owner, child.value)
            return Resolved("unknown", reason="Call result is not statically known (no code is executed)")
        return Resolved("unknown", reason="Computed/dynamic expression")



def _ensure_inferred_remote(export, parent_id, parts, accepted):
    """Register or look up a deterministic virtual endpoint for a statically proven child path absent from snapshot."""
    if parent_id is not None and parent_id in export.nodes:
        parent_node = export.nodes[parent_id]
        segments = tuple(parent_node.segments) + tuple(parts)
        base_ancestry = tuple(parent_node.ancestry)
    else:
        segments = tuple(parts)
        base_ancestry = ()
    logical = "/".join(segments)
    ident = "inf-" + digest(logical.encode("utf-8"))[:12]
    cls = (
        "RemoteEvent" if "RemoteEvent" in accepted else
        "RemoteFunction" if "RemoteFunction" in accepted else
        "BindableEvent" if "BindableEvent" in accepted else
        "BindableFunction"
    )
    existing = export.nodes.get(ident)
    if existing is None:
        ancestry = base_ancestry + ("Folder",) * max(0, len(parts) - 1) + (cls,)
        export.nodes[ident] = Node(
            id=ident,
            parent=parent_id if len(parts) == 1 else None,
            name=parts[-1],
            cls=cls,
            rojo=None,
            status="inferred-child",
            error=None,
            segments=segments,
            ancestry=ancestry,
        )
    elif existing.status == "inferred-child" and existing.cls.startswith("Bindable") and cls.startswith("Remote"):
        existing.cls = cls
        existing.ancestry = existing.ancestry[:-1] + (cls,)
    return ident


