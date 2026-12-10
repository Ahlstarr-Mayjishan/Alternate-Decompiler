"""Static Instance/alias/module/table resolver and inferred-child endpoint registry."""
import dataclasses
from .model import EVENT_APIS, SERVICES, Node, digest

@dataclasses.dataclass(slots=True)
class Resolved:
    kind: str
    value: object = None
    reason: str = ""


class Resolver:
    def __init__(self, export, script, parser):
        self.export, self.script, self.parser = export, script, parser
        self.cache = {}
        self._table_fields = None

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
        if kind == "binding":
            if data.mutated:
                return Resolved("unknown", reason=f"Variable {data.name!r} is reassigned; runtime value is not proven")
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
            owner = follow(owner_expr)
            if name is None:
                return Resolved("unknown", reason="Computed child/member name")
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
            if owner.kind == "table":
                field_expr = self._get_table_field_expr(owner.value, name)
                if field_expr is not None:
                    resolved_field = follow(field_expr)
                    if resolved_field.kind in {"string", "literal", "node", "missing_child", "table", "module", "event", "inferred_event", "local_bindable"}:
                        return resolved_field
                return Resolved("unknown", reason="Member owner is not a known Instance/table")
            if owner.kind == "module":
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
            return Resolved("unknown", reason=owner.reason or "Member owner is not a known Instance/table")
        if kind == "call":
            callee, args, method = data
            target = follow(callee)
            if target.kind == "builtin" and target.value == "require":
                if len(args) == 1:
                    module = self.module_target(args[0], depth + 1)
                    if module.kind == "node" and self.export.nodes[module.value].cls == "ModuleScript":
                        return Resolved("module", module.value)
                return Resolved("unknown", reason="require target is not a uniquely resolved exported ModuleScript")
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
                if name == "GetService" and owner.kind == "game" and method and len(args) == 1:
                    service = follow(args[0])
                    if service.kind == "string":
                        candidates = [i for i in self.export.children[None] if self.export.nodes[i].cls == service.value]
                        if len(candidates) == 1:
                            return Resolved("node", candidates[0])
                        return Resolved("unknown", reason=f"Service {service.value!r} absent or ambiguous in export")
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


