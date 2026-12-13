"""Static client send pacing: how fast the game's OWN client code sends a remote.

This is a known-safe pace (the game does it), not the server's limit: going faster is unverified and server limits are not
visible from client code. A send site is paced only when a construct that provably governs it is found in its enclosing
function (control flow comes from the Parser's block tree, never from text windows):

- ``time-guard``: an early-exit ``if`` that dominates the send (or an ``if`` wrapping it) whose condition compares a clock minus
  a variable against N, the variable being assigned a clock value in the same function.
- ``debounce-wait``: ``if <flag> then return end`` (or ``if not <flag> then ... end``) with the flag set truthy before the send and a
  yield of N between the set and the reset, in the function or in one directly called local function (``callee``), or a
  ``task.delay(N, ...)`` closure that resets the flag. A flag without a yield is not pacing.
- ``loop-wait``: the send is inside a loop whose body (or ``while task.wait(N)`` condition) yields N per iteration.
- ``config-cooldown``: the same shapes with a non-literal N read from ``GetAttribute``/a config field; ``minInterval`` is None and
  ``expr`` holds the bounded source text.

Everything is O(N) / O(N log N) in the script size: per-send work walks only the enclosing blocks of the send.
"""
import bisect
import re

VIA_ORDER = ("time-guard", "debounce-wait", "loop-wait", "config-cooldown")
MAX_INTERVAL = 3600.0
EXPR_CHARS = 60
COMMAND_CAP = 32
CHAIN_CAP = 64  # enclosing blocks examined per send site
CALL_SCAN_CAP = 400  # statement calls scanned per block between a flag set and its reset
_CMP = {"<", "<=", ">", ">="}
_CLOCK_GLOBALS = {"tick", "time"}
_CLOCK_MEMBERS = {("os", "clock"), ("os", "time")}
_CLOCK_METHODS = {"GetServerTimeNow"}
_CLOCK_FIELDS = {"UnixTimestamp", "UnixTimestampMillis", "DistributedGameTime"}
_YIELD_MEMBER_OWNER = "task"
_RANDOM_ROOTS = {"math", "Random"}


def _number(text):
    try:
        raw = str(text).replace("_", "")
        if raw[:2].lower() == "0x":
            return float(int(raw[2:].split(".")[0], 16))
        if raw[:2].lower() == "0b":
            return float(int(raw[2:], 2))
        value = float(raw)
    except (ValueError, TypeError):
        return None
    return value if value == value and abs(value) != float("inf") else None


class PacingAnalyzer:
    """Per-parser pacing lookup: ``pace(call_expr)`` -> dict or None. Built once per script that has send sites."""

    def __init__(self, parser):
        self.p = parser
        self.ops = getattr(parser, "expr_ops", None) or {}
        self._fn_starts = [e.token.start for e in parser.fn_list]
        self._blk_starts = parser.blk_start
        self._wkeys = None
        self._guard_cache = {}
        self._fact_cache = {}
        self._yield_cache = {}
        self._exit_pos = {}

    # ---------- structure ----------
    def fn_at(self, pos):
        fns = self.p.fn_list
        index = bisect.bisect_right(self._fn_starts, pos) - 1
        fn = fns[index] if index >= 0 else None
        while fn is not None and fn.end < pos:
            fn = self.p.fn_parent.get(fn)
        return fn

    def blk_at(self, pos):
        index = bisect.bisect_right(self._blk_starts, pos) - 1
        ends, parents = self.p.blk_end, self.p.blk_parent
        while index >= 0 and ends[index] < pos:
            index = parents[index]
        return index

    def chain(self, pos, fn):
        """Block ids from the innermost block at `pos` outward, stopping at the function boundary."""
        out = []
        block = self.blk_at(pos)
        fns, parents = self.p.blk_fn, self.p.blk_parent
        while block >= 0 and fns[block] is fn and len(out) < CHAIN_CAP:
            out.append(block)
            block = parents[block]
        return out

    def exit_between(self, lo, hi, fn):
        """True when a return/break/continue statement of `fn` sits between source positions lo and hi (such a path skips what follows)."""
        if not self._exit_pos:
            for pos, efn in self.p.exits:
                self._exit_pos.setdefault(id(efn), []).append(pos)
            self._exit_pos.setdefault("done", [])
        rows = self._exit_pos.get(id(fn), ())
        index = bisect.bisect_right(rows, lo)
        return index < len(rows) and rows[index] < hi

    # ---------- expressions ----------
    def unalias(self, expr):
        for _ in range(3):
            if expr is not None and expr.kind == "binding":
                b = expr.data
                if b.value is not None and not b.mutated and not b.bare:
                    expr = b.value
                    continue
            break
        return expr

    def is_clock(self, expr):
        expr = self.unalias(expr)
        if expr is None:
            return False
        if expr.kind == "call":
            callee, _args, _method = expr.data
            if callee.kind == "global":
                return callee.data in _CLOCK_GLOBALS
            if callee.kind == "member":
                owner, name = callee.data
                if name in _CLOCK_METHODS:
                    return True
                return owner.kind == "global" and (owner.data, name) in _CLOCK_MEMBERS
            return False
        if expr.kind == "member":
            owner, name = expr.data
            if name == "DistributedGameTime":
                return True
            if name in _CLOCK_FIELDS and owner.kind == "call":
                callee = owner.data[0]
                return callee.kind == "member" and callee.data[1] == "now"
        return False

    def var_key(self, expr, depth=0):
        if expr is None or depth > 4:
            return None
        if expr.kind == "binding":
            return ("b", id(expr.data))
        if expr.kind == "global":
            return ("g", expr.data)
        if expr.kind == "member" and isinstance(expr.data[1], str):
            owner = self.var_key(expr.data[0], depth + 1)
            return ("m", owner, expr.data[1]) if owner is not None else None
        return None

    def number(self, expr, depth=0):
        """Constant-folded numeric value of `expr`, or None."""
        if expr is None or depth > 4:
            return None
        expr = self.unalias(expr)
        if expr.kind == "literal":
            return _number(expr.data)
        ent = self.ops.get(expr)
        if ent and ent[0] in {"+", "-", "*", "/"} and ent[2] is not None:
            left, right = self.number(ent[1], depth + 1), self.number(ent[2], depth + 1)
            if left is None or right is None:
                return None
            if ent[0] == "+":
                return left + right
            if ent[0] == "-":
                return left - right
            if ent[0] == "*":
                return left * right
            return left / right if right else None
        return None

    def config_like(self, expr):
        """True when a non-literal N plausibly comes from a config field or an attribute (not a parameter, not random)."""
        stack, seen = [expr], 0
        found = False
        while stack and seen < 40:
            node = self.unalias(stack.pop())
            seen += 1
            if node is None:
                continue
            if node.kind == "call":
                callee, args, _m = node.data
                if callee.kind == "member" and callee.data[1] == "GetAttribute":
                    found = True
                root = callee
                while root.kind == "member":
                    root = root.data[0]
                if root.kind == "global" and root.data in _RANDOM_ROOTS:
                    return False
                stack.extend(args[:3])
            elif node.kind == "member":
                root = node
                while root.kind == "member":
                    root = root.data[0]
                if root.kind == "global" and root.data in _RANDOM_ROOTS:
                    return False
                if isinstance(node.data[1], str):
                    found = True
            else:
                ent = self.ops.get(node)
                if ent:
                    stack.extend(x for x in ent[1:] if x is not None)
        return found

    def left_start(self, expr, depth=0):
        """Source offset of the leftmost token of `expr` (member/call tokens point at the right-hand name)."""
        start = expr.token.start
        if depth > 8:
            return start
        if expr.kind == "member":
            return min(start, self.left_start(expr.data[0], depth + 1))
        if expr.kind == "call":
            return min(start, self.left_start(expr.data[0], depth + 1))
        ent = self.ops.get(expr)
        if ent and ent[1] is not None:
            return min(start, self.left_start(ent[1], depth + 1))
        return start

    def snippet(self, expr):
        text = self.p.text[self.left_start(expr):expr.end] if getattr(self.p, "text", None) else ""
        text = re.sub(r"\s+", " ", text).strip()
        return text if len(text) <= EXPR_CHARS else text[:EXPR_CHARS - 3] + "..."

    def interval(self, expr):
        """(minInterval, literal, exprText) for an N expression, or None when it does not count."""
        value = self.number(expr)
        if value is not None:
            return (round(value, 4), True, None) if 0 < value <= MAX_INTERVAL else None
        if self.config_like(expr):
            return (None, False, self.snippet(expr))
        return None

    # ---------- writes ----------
    def writes_of(self, key):
        if self._wkeys is None:
            index = {}
            for left, right, pos, fn in self.p.writes:
                k = self.var_key(left)
                if k is not None:
                    index.setdefault(k, []).append((pos, right, fn))
            for items in index.values():
                items.sort(key=lambda w: w[0])
            self._wkeys = index
        return self._wkeys.get(key, ())

    @staticmethod
    def truthy(expr):
        return expr.kind == "string" or (expr.kind == "literal" and expr.data not in ("false", "nil"))

    @staticmethod
    def falsy(expr):
        return expr.kind == "literal" and expr.data in ("false", "nil")

    # ---------- yields ----------
    def yield_arg(self, call):
        """The N argument of a `wait(N)` / `task.wait(N)` statement call, else None."""
        callee, args, _method = call.data
        if not args:
            return None
        if callee.kind == "global" and callee.data == "wait":
            return args[0]
        if callee.kind == "member" and callee.data[1] == "wait" and callee.data[0].kind == "global" and callee.data[0].data == _YIELD_MEMBER_OWNER:
            return args[0]
        return None

    def delay_parts(self, call):
        callee, args, _method = call.data
        if len(args) >= 2 and (
            (callee.kind == "global" and callee.data == "delay")
            or (callee.kind == "member" and callee.data[1] == "delay" and callee.data[0].kind == "global" and callee.data[0].data == _YIELD_MEMBER_OWNER)
        ):
            return args[0], args[1]
        return None

    def body_yield(self, fn):
        """Largest top-level yield interval of a function body (cached): (interval tuple, line) or None."""
        if fn in self._yield_cache:
            return self._yield_cache[fn]
        best = None
        for call in self.p.blk_calls.get(self.p.fn_body_blk.get(fn, -1), ())[:CALL_SCAN_CAP]:
            arg = self.yield_arg(call)
            info = self.interval(arg) if arg is not None else None
            if info is not None and self.exit_between(fn.token.start, call.token.start, fn):
                continue  # an early return can skip this wait
            if info is not None and (best is None or (info[0] or 0) > (best[0][0] or 0)):
                best = (info, call.token.line)
        self._yield_cache[fn] = best
        return best

    # ---------- facts ----------
    def atoms(self, cond, pol, out, depth=0):
        if cond is None or depth > 8:
            return
        ent = self.ops.get(cond)
        if ent and ent[0] == "unarynot":
            self.atoms(ent[1], not pol, out, depth + 1)
            return
        if cond.kind == "binop" and cond.data[0] in ("and", "or"):
            op, left, right = cond.data
            if (op == "and") == pol:  # `a and b` true / `a or b` false: both sides settled
                self.atoms(left, pol, out, depth + 1)
                self.atoms(right, pol, out, depth + 1)
            return
        out.append((cond, pol))

    def time_fact(self, expr, pol):
        """(var key, N expr, line) when `expr == pol` establishes clock - var >= N."""
        ent = self.ops.get(expr)
        if not ent or ent[0] not in _CMP:
            return None
        op, left, right = ent
        if (op in (">", ">=")) == pol:
            big, small = left, right
        else:
            big, small = right, left
        big_u = self.unalias(big)
        sub = self.ops.get(big_u)
        if sub and sub[0] == "-" and self.is_clock(sub[1]):
            key = self.var_key(sub[2])
            if key is not None:
                return key, small, expr.token.line
        if self.is_clock(big):
            plus = self.ops.get(self.unalias(small))
            if plus and plus[0] == "+":
                for var, amount in ((plus[1], plus[2]), (plus[2], plus[1])):
                    key = self.var_key(var)
                    if key is not None and not self.is_clock(var) and self.interval(amount) is not None:
                        return key, amount, expr.token.line
        return None

    def facts(self, cond, pol):
        """Cached [(kind, key, N expr | None, line)] of the atoms of `cond == pol`: kind "time" or "flag"."""
        ck = (id(cond), pol)
        got = self._fact_cache.get(ck)
        if got is not None:
            return got
        atoms = []
        self.atoms(cond, pol, atoms)
        out = []
        for expr, apol in atoms:
            tf = self.time_fact(expr, apol)
            if tf is not None:
                out.append(("time", tf[0], tf[1], tf[2]))
            elif not apol and not self.ops.get(expr):
                key = self.var_key(expr)
                if key is not None:
                    out.append(("flag", key, None, expr.token.line))
        self._fact_cache[ck] = out
        return out

    def relevant_guards(self, block):
        got = self._guard_cache.get(block)
        if got is None:
            rows = [(end, self.facts(cond, False)) for cond, end in self.p.blk_guards.get(block, ())]
            rows = [r for r in rows if r[1]]
            got = ([r[0] for r in rows], rows)
            self._guard_cache[block] = got
        return got

    # ---------- pacing ----------
    def pace(self, call):
        p = self.p
        pos = call.token.start
        fn = self.fn_at(pos)
        chain = []
        for block in self.chain(pos, fn):
            chain.append(block)
            if block in p.blk_loop:
                break  # guards outside the innermost loop limit loop entries, not the sends inside it
        if not chain:
            return None
        cands = []
        facts = []
        for block in chain:
            cond = p.blk_cond.get(block)
            if cond is not None:
                facts.extend(self.facts(cond, True))
            ends, rows = self.relevant_guards(block)
            if ends:
                upto = bisect.bisect_right(ends, pos)
                for _end, fs in rows[:upto]:
                    facts.extend(fs)
        for kind, key, nexpr, line in facts:
            if kind == "time":
                info = self.interval(nexpr)
                if info is not None and self.clock_assigned(key, fn):
                    cands.append(self.cand("time-guard" if info[1] else "config-cooldown", info, line))
            else:
                found = self.flag_pace(key, pos, fn, chain)
                if found is not None:
                    cands.append(found)
        loop = p.blk_loop.get(chain[-1])
        if loop is not None:
            found = self.loop_pace(chain[-1], loop, pos, fn)
            if found is not None:
                cands.append(found)
        if not cands:
            return None
        cands.sort(key=lambda c: (0 if c["literal"] else 1, -(c["minInterval"] or 0), VIA_ORDER.index(c["via"]), c["line"]))
        return cands[0]

    @staticmethod
    def cand(via, info, line, callee=None):
        out = {"via": via, "minInterval": info[0], "line": line, "literal": info[1]}
        if callee:
            out["callee"] = callee
        if info[2] is not None:
            out["expr"] = info[2]
        return out

    def clock_assigned(self, key, fn):
        for _pos, right, wfn in self.writes_of(key):
            if wfn is fn and self.is_clock(right):
                return True
        return False

    def loop_pace(self, block, loop, pos, fn):
        kind, cond = loop
        best = None
        stmt = [(self.yield_arg(c), c) for c in self.p.blk_calls.get(block, ())[:CALL_SCAN_CAP]]
        if cond is not None and cond.kind == "call" and kind in ("while", "repeat"):
            stmt.append((self.yield_arg(cond), cond))
        for arg, call in stmt:
            info = self.interval(arg) if arg is not None else None
            if info is not None and call.token.start > pos and self.exit_between(pos, call.token.start, fn):
                continue  # a continue/break/return between the send and the wait can skip the wait
            if info is not None and (best is None or (info[0] or 0) > (best[0][0] or 0)):
                best = (info, call.token.line)
        if best is None:
            return None
        info, line = best
        return self.cand("loop-wait" if info[1] else "config-cooldown", info, line)

    def flag_pace(self, key, pos, fn, chain):
        writes = self.writes_of(key)
        in_chain = set(chain)
        # the flag must be set unconditionally on the path to the send: its block is the send's block or an enclosing one
        sets = [w for w in writes if w[2] is fn and w[0] < pos and self.truthy(w[1]) and self.blk_at(w[0]) in in_chain]
        if not sets:
            return None
        start = sets[-1][0]
        release = next((w[0] for w in writes if w[2] is fn and w[0] > start and self.falsy(w[1])), None)
        best = None
        for block in chain:
            for call in self.p.blk_calls.get(block, ())[:CALL_SCAN_CAP]:
                cpos = call.token.start
                if cpos <= start:
                    continue
                delay = self.delay_parts(call)
                if delay is not None:
                    n_expr, closure = delay
                    target = self.unalias(closure)
                    if target is not None and target.kind == "function" and any(
                        w[2] is target and self.falsy(w[1]) for w in writes
                    ):
                        info = self.interval(n_expr)
                        if info is not None and (best is None or (info[0] or 0) > (best[0][0] or 0)):
                            best = (info, call.token.line, None)
                    continue
                if release is None or cpos >= release:
                    continue
                arg = self.yield_arg(call)
                if arg is not None:
                    info = self.interval(arg)
                    if info is not None and (best is None or (info[0] or 0) > (best[0][0] or 0)):
                        best = (info, call.token.line, None)
                    continue
                callee = call.data[0]
                if callee.kind == "binding":
                    target = callee.data.value
                    if target is not None and target.kind == "function" and not callee.data.mutated:
                        found = self.body_yield(target)
                        if found is not None and (best is None or (found[0][0] or 0) > (best[0][0] or 0)):
                            best = (found[0], found[1], callee.data.name)
        if best is None:
            return None
        info, line, callee_name = best
        return self.cand("debounce-wait" if info[1] else "config-cooldown", info, line, callee_name)


def make_pacer(parser):
    return PacingAnalyzer(parser)


def summarize_remote(sends):
    """Per-remote `clientPacing` from client->server send dicts ({script, line, command, direction, pacing?}).

    Returns (by_command, truncated, paced_sites, total_sites). Keys are the recognised command literal or "*"; only commands
    with at least one paced site are listed (cap COMMAND_CAP by site count, then name). Deterministic.
    """
    groups = {}
    total = paced_total = 0
    for s in sends:
        if s.get("direction") != "client->server":
            continue
        total += 1
        key = s.get("command") or "*"
        g = groups.setdefault(key, {"total": 0, "paced": 0, "vias": set(), "mins": [], "example": None})
        g["total"] += 1
        pc = s.get("pacing")
        if not pc:
            continue
        g["paced"] += 1
        paced_total += 1
        g["vias"].add(pc["via"])
        minv = pc.get("minInterval")
        if minv is not None:
            g["mins"].append(minv)
        rank = (minv if minv is not None else float("inf"), str(s.get("script")), int(s.get("line") or 0))
        if g["example"] is None or rank < g["example"][0]:
            g["example"] = (rank, {"script": s.get("script"), "line": s.get("line")})
    rows = sorted(((k, g) for k, g in groups.items() if g["paced"]), key=lambda kv: (-kv[1]["total"], kv[0]))
    truncated = len(rows) > COMMAND_CAP
    out = {}
    for key, g in sorted(rows[:COMMAND_CAP], key=lambda kv: kv[0]):
        out[key] = {"minInterval": min(g["mins"]) if g["mins"] else None, "via": sorted(g["vias"]),
                    "pacedSites": g["paced"], "totalSites": g["total"], "example": g["example"][1]}
    return out, truncated, paced_total, total


def pacing_label(client_pacing):
    """Compact one-liner of a `clientPacing` dict, e.g. ">=0.51s debounce-wait" (smallest literal pace across commands)."""
    if not client_pacing:
        return None
    mins = [v["minInterval"] for v in client_pacing.values() if v.get("minInterval") is not None]
    vias = sorted({x for v in client_pacing.values() for x in v.get("via", [])}, key=lambda x: VIA_ORDER.index(x) if x in VIA_ORDER else 9)
    head = f">={min(mins):g}s " + "+".join(vias) if mins else "+".join(vias) + " (interval from config)"
    paced = sum(v["pacedSites"] for v in client_pacing.values())
    total = sum(v["totalSites"] for v in client_pacing.values())
    return head + (f" ({paced}/{total} sites)" if paced < total else "")
