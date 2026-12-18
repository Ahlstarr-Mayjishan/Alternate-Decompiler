"""Live probe bridge: structured, whitelisted, read-only queries against the running game.

Channel (no network, no tokens): a file mailbox in `<agentRoot>/probe/` owned by `Potassium Live.luau`.
    req-<id>.json   written here (tmp + os.replace), deleted by the agent after reading
    res-<id>.json   written once by the agent, read and deleted here
    agent.json      agent heartbeat, rewritten every ~2 s (connected = mtime within FRESH_SECONDS)
`agentRoot` comes from the live-status.json the receiver writes. Standard library only. Never executes game code.
"""
from __future__ import annotations

import difflib
import json
import os
from pathlib import Path
import re
import time
import uuid

FRESH_SECONDS = 6.0
POLL_SECONDS = 0.05
MAX_TIMEOUT = 60.0
DEFAULT_TIMEOUT = 8.0
STALE_FILE_SECONDS = 120.0
MAX_DIFF_LINES = 120
LIVE_MAX_BYTES = 12000
MAX_CHILDREN = 60  # agent clamp maximum (Potassium Live.luau inspect: clamp 1..60)

NOT_AVAILABLE = "live agent not available: run Potassium Live.luau and point --mcp at the live output folder"
NOT_CONNECTED = "live agent not connected: probe heartbeat (probe/agent.json) is missing or older than 6 s; is Potassium Live.luau still running in the game?"

LIVE_TOOL_NAMES = ("live_inspect", "live_watch", "live_verify", "live_refresh_script", "live_observe")
REMOTE_CLASSES = frozenset({"RemoteEvent", "UnreliableRemoteEvent", "RemoteFunction", "BindableEvent", "BindableFunction"})
EVENT_CLASSES = frozenset({"RemoteEvent", "UnreliableRemoteEvent", "BindableEvent"})
SERVER_ONLY_ROOTS = ("serverstorage/", "serverscriptservice/")

_ALLOWED_PLAYER_SEGMENTS = ("<Account>", "<LocalPlayer>")
_PLAYER_RE = re.compile(r"(?<![A-Za-z0-9_])Players/(?!<Account>|<LocalPlayer>)([^/\s\"'<>\\]+)")
_STRING_RE = re.compile(r"\"([^\"\\\r\n]{1,80})\"|'([^'\\\r\n]{1,80})'")


HEARTBEAT_READ_TRIES = 6
HEARTBEAT_RETRY_SECONDS = 0.02
_LAST_HEARTBEAT: dict[str, dict] = {}  # last parsed agent.json per path; module-level because ProbeChannel is built per call


class ProbeError(Exception):
    """Transport-level problem; the message is safe to show to the agent."""


# ---------- privacy ----------
def mask_players(value):
    """Defense in depth: rewrite every `Players/<name>` segment that is not already a placeholder."""
    if isinstance(value, str):
        return _PLAYER_RE.sub("Players/<Account>", value) if "Players/" in value else value
    if isinstance(value, list):
        return [mask_players(item) for item in value]
    if isinstance(value, dict):
        return {(mask_players(k) if isinstance(k, str) else k): mask_players(v) for k, v in value.items()}
    return value


# ---------- mailbox ----------
def _read_json(path: Path):
    return json.loads(path.read_bytes().decode("utf-8-sig", errors="replace"))


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


class ProbeChannel:
    def __init__(self, agent_root: Path, fresh_seconds: float | None = None):
        self.root = Path(agent_root)
        self.dir = self.root / "probe"
        self._fresh = fresh_seconds

    @property
    def fresh_seconds(self) -> float:
        return FRESH_SECONDS if self._fresh is None else self._fresh

    def agent_info(self) -> dict | None:
        """Heartbeat document when agent.json is fresh, else None.

        The agent rewrites agent.json in place, so a read can catch it empty or half written. Retry briefly, then fall back
        to the last good heartbeat for this path while its mtime is still fresh."""
        path = self.dir / "agent.json"
        key = str(path)
        for attempt in range(HEARTBEAT_READ_TRIES):
            try:
                if time.time() - path.stat().st_mtime > self.fresh_seconds:
                    return None
            except OSError:
                return None
            try:
                data = _read_json(path)
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                _LAST_HEARTBEAT[key] = data
                return data
            if attempt + 1 < HEARTBEAT_READ_TRIES:
                time.sleep(HEARTBEAT_RETRY_SECONDS)
        try:
            if time.time() - path.stat().st_mtime > self.fresh_seconds:
                return None
        except OSError:
            return None
        return _LAST_HEARTBEAT.get(key)

    def _sweep_stale(self) -> None:
        now = time.time()
        try:
            names = [p for p in self.dir.iterdir() if p.name.startswith(("req-", "res-", ".req-"))]
        except OSError:
            return
        for path in names:
            try:
                if now - path.stat().st_mtime > STALE_FILE_SECONDS:
                    _unlink(path)
            except OSError:
                pass

    def send(self, kind: str, args: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
        """Run one probe. Returns the agent response dict, or {"ok": False, "error": ...} on transport problems."""
        timeout = max(0.2, min(float(timeout), MAX_TIMEOUT))
        if not self.dir.is_dir():
            return {"ok": False, "error": NOT_AVAILABLE}
        self._sweep_stale()
        rid = uuid.uuid4().hex
        req, res, tmp = self.dir / f"req-{rid}.json", self.dir / f"res-{rid}.json", self.dir / f".req-{rid}.tmp"
        started = time.monotonic()
        try:
            try:
                tmp.write_text(json.dumps({"id": rid, "kind": kind, "args": args or {}}, separators=(",", ":")), encoding="utf-8", newline="\n")
                os.replace(tmp, req)
            except OSError as err:
                return {"ok": False, "error": f"cannot write probe request: {err.__class__.__name__}"}
            deadline = started + timeout
            while True:
                if res.is_file():
                    try:
                        response = _read_json(res)
                    except (OSError, ValueError):
                        response = None  # agent still writing; retry on the next tick
                    if isinstance(response, dict):
                        return response
                if time.monotonic() >= deadline:
                    return {"ok": False, "error": f"probe timed out after {timeout:g}s (agent heartbeat is {'fresh' if self.agent_info() else 'stale'})"}
                time.sleep(POLL_SECONDS)
        finally:
            for leftover in (tmp, req, res):
                _unlink(leftover)


def agent_root_of(holder) -> Path | None:
    """Absolute agent folder from the followed live-status.json, or None (static workspace / old receiver)."""
    try:
        data = json.loads((Path(holder.path) / "live-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    root = data.get("agentRoot") if isinstance(data, dict) else None
    if not isinstance(root, str) or not root:
        return None
    path = Path(root)
    return path if path.is_absolute() else None


def _channel(holder) -> ProbeChannel | None:
    root = agent_root_of(holder)
    return ProbeChannel(root) if root is not None else None


def agent_status(holder) -> dict:
    """`agent` block for get_live_status. No paths."""
    channel = _channel(holder)
    if channel is None:
        return {"connected": False, "reason": NOT_AVAILABLE}
    info = channel.agent_info()
    if info is None:
        return {"connected": False, "reason": NOT_CONNECTED}
    caps = info.get("capabilities")
    observe = info.get("observe")
    return {
        "connected": True,
        **({"observe": observe} if isinstance(observe, dict) else {}),
        "enabled": info.get("enabled") is not False,
        "placeId": info.get("placeId"),
        "seq": info.get("seq"),
        "probeVersion": info.get("probeVersion"),
        "capabilities": caps if isinstance(caps, dict) else {},
        **({"reason": info["reason"]} if info.get("enabled") is False and isinstance(info.get("reason"), str) else {}),
    }


def probe(holder, kind: str, args: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Availability checks + round trip + privacy masking. Never raises."""
    try:
        channel = _channel(holder)
        if channel is None:
            return {"ok": False, "error": NOT_AVAILABLE}
        info = channel.agent_info()
        if info is None:
            return {"ok": False, "error": NOT_CONNECTED}
        if info.get("enabled") is False:
            return {"ok": False, "error": f"live agent has probes disabled: {str(info.get('reason', 'unknown'))[:80]}"}
        return mask_players(channel.send(kind, args, timeout))
    except Exception as err:  # the MCP loop must never see an exception from the bridge
        return {"ok": False, "error": f"probe bridge error: {err.__class__.__name__}"}


# ---------- static cross-reference ----------
_PLAYER_MAP = {
    "playergui": ("StarterGui",),
    "playerscripts": ("StarterPlayer", "StarterPlayerScripts"),
    "backpack": ("StarterPack",),
}
_REVERSE_MAP = {
    "startergui": ("PlayerGui",),
    "starterplayer/starterplayerscripts": ("PlayerScripts",),
    "starterpack": ("Backpack",),
}


def _segments(path: str) -> list[str]:
    return [s for s in re.split(r"[/\\]", path.replace(".", "/") if "/" not in path and "\\" not in path else path) if s]


def static_candidates(path: str) -> list[str]:
    """Static logicalPath candidates for a (masked) runtime path; Players/<Account>/PlayerGui/X also maps to StarterGui/X."""
    segs = _segments(path)
    if segs and segs[0] == "game":
        segs = segs[1:]
    out = ["/".join(segs)]
    if len(segs) >= 3 and segs[0] == "Players":
        mapped = _PLAYER_MAP.get(segs[2].lower())
        if mapped:
            out.append("/".join([*mapped, *segs[3:]]))
    return out


def runtime_candidates(logical: str) -> list[str]:
    """Runtime path candidates for a static logicalPath (Starter* clones live under the local player)."""
    segs = _segments(logical)
    out = ["/".join(segs)]
    for prefix, repl in _REVERSE_MAP.items():
        n = len(prefix.split("/"))
        if [s.lower() for s in segs[:n]] == prefix.split("/"):
            out.append("/".join(["Players", "<LocalPlayer>", *repl, *segs[n:]]))
    return out


_stage_cache: dict = {}


def exported_hashes(holder) -> dict[str, str]:
    """{static logicalPath lower -> exported getscripthash} from the receiver's _stage manifest (empty when unavailable)."""
    stage = Path(holder.path) / "_stage" / "manifest.partial.jsonl"
    try:
        st = stage.stat()
    except OSError:
        return {}
    sig = (str(stage), st.st_mtime_ns, st.st_size)
    cached = _stage_cache.get("sig")
    if cached == sig:
        return _stage_cache["map"]
    out: dict[str, str] = {}
    try:
        for line in stage.read_bytes().decode("utf-8-sig", errors="replace").split("\n"):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            segs, digest = rec.get("pathSegments"), rec.get("bytecodeHash")
            if isinstance(segs, list) and isinstance(digest, str) and digest:
                for cand in static_candidates("/".join(str(s) for s in segs)):
                    out[cand.lower()] = digest
    except OSError:
        return {}
    _stage_cache["sig"], _stage_cache["map"] = sig, out
    return out


def find_script_node(index, path: str):
    for cand in static_candidates(path):
        for node in index._match_scripts(cand, limit=5):
            if node.get("logicalPath", "").lower() == cand.lower():
                return node
    return None


def find_remote_protocol(index, path: str):
    wanted = {c.lower() for c in static_candidates(path)}
    for cand in static_candidates(path):
        try:
            found = index.get_remote_protocol(cand, 5).get("remotes") or []
        except Exception:
            continue
        for item in found:
            if str(item.get("logicalPath", "")).lower() in wanted:
                return item
    return None


def _dictify(value):
    # Roblox JSONEncode turns an empty Lua table into [].
    return {} if value == [] else value


def _clamp(value, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _static_block(holder, index, path: str, node: dict) -> dict | None:
    cls = node.get("className")
    if cls in REMOTE_CLASSES:
        item = find_remote_protocol(index, path)
        if item is None:
            return None
        return {
            "kind": "remote",
            "logicalPath": item.get("logicalPath"),
            "senders": len(item.get("sends") or []),
            "listeners": len(item.get("listeners") or []),
            "commands": list(item.get("commands") or [])[:8],
        }
    try:
        snode = find_script_node(index, path)
    except Exception:
        snode = None
    if snode is None:
        return None
    block = {"kind": "script", "logicalPath": snode.get("logicalPath"), "className": snode.get("className")}
    try:
        block["role"] = (index.scripts.get(snode["id"]) or {}).get("executionContext")
    except Exception:
        block["role"] = None
    live_hash = (node.get("props") or {}).get("hash")
    exported = None
    for cand in static_candidates(path):
        exported = exported_hashes(holder).get(cand.lower())
        if exported:
            break
    if exported and isinstance(live_hash, str):
        block["hashMatch"] = "unchanged since export" if exported == live_hash else "changed since export"
    else:
        block["hashMatch"] = "unknown (no exported hash or no live hash)"
    return block


# ---------- tools ----------
FIND_KEYS = ("name", "className", "attribute", "attributeValue", "tag")


def _live_find(holder, path: str, find: dict) -> dict:
    """Read-only search under `path` (default game) by name substring, class, attribute (optional exact value) and tag."""
    query = {k: find[k] for k in FIND_KEYS if k in find and isinstance(find[k], (str, int, float, bool)) and find[k] != ""}
    if not any(k in query for k in ("name", "className", "attribute", "tag")):
        return {"ok": False, "error": "find needs at least one of name, className, attribute, tag"}
    query["path"] = path or "game"
    query["max"] = _clamp(find.get("max", 50), 1, 200, 50)
    query["maxScan"] = _clamp(find.get("maxScan", 20000), 1, 50000, 20000)
    response = probe(holder, "find", query, timeout=DEFAULT_TIMEOUT + 4)
    if not response.get("ok"):
        return {"ok": False, "error": response.get("error", "probe failed")}
    result = response.get("result") if isinstance(response.get("result"), dict) else {}
    matches = [m for m in (result.get("matches") or []) if isinstance(m, dict)]
    out = {
        "ok": True,
        "mode": "find",
        "root": result.get("root", query["path"]),
        "query": {k: v for k, v in query.items() if k not in ("path", "max", "maxScan")},
        "count": len(matches),
        "scanned": result.get("scanned"),
        "truncated": bool(response.get("truncated")),
        "matches": matches,
        "elapsedMs": response.get("elapsedMs"),
    }
    if result.get("stoppedBy"):
        out["stoppedBy"] = result["stoppedBy"]
        out["note"] = {
            "max": "more matches exist: raise find.max (<=200) or narrow the root",
            "maxScan": "scan cap reached before the tree ended: narrow the root path or raise find.maxScan (<=50000)",
            "budget": "probe time budget ran out: narrow the root path",
        }.get(str(result["stoppedBy"]), "search stopped early")
    return mask_players(out)


def live_inspect(holder, index, args: dict) -> dict:
    path = str(args.get("path", "")).strip()
    find = args.get("find")
    if isinstance(find, dict):
        return _live_find(holder, path, find)
    if not path:
        return {"ok": False, "error": "path is required, e.g. ReplicatedStorage/Remotes/Action"}
    response = probe(holder, "inspect", {"path": path, "depth": _clamp(args.get("depth", 1), 0, 3, 1), "maxChildren": MAX_CHILDREN})
    if not response.get("ok"):
        return {"ok": False, "error": response.get("error", "probe failed")}
    node = response.get("result") if isinstance(response.get("result"), dict) else {}
    node["attributes"] = _dictify(node.get("attributes", {}))
    node["props"] = _dictify(node.get("props", {}))
    kids = node.get("children") if isinstance(node.get("children"), list) else []
    node["childrenShown"] = len(kids)
    total = node.get("childCount")
    if isinstance(total, (int, float)) and total > len(kids):
        node["childrenTruncated"] = True
    out = {"ok": True, "node": node, "truncated": bool(response.get("truncated")), "elapsedMs": response.get("elapsedMs")}
    if bool(args.get("module", False)):
        mod = probe(holder, "module", {"path": path, "maxDepth": 2, "maxKeys": 100})
        out["module"] = mod.get("result") if mod.get("ok") else {"error": mod.get("error", "probe failed")}
    try:
        static = _static_block(holder, index, str(node.get("path") or path), node)
    except Exception:
        static = None
    out["static"] = static
    return mask_players(out)


def _watch_targets_from_remote(holder, index, name: str) -> tuple[list[dict], str | None]:
    """Resolve a remote NAME to event targets via the static index, then (fallback) the runtime remotes probe."""
    q = name.strip().lower()
    paths: list[tuple[str, str]] = []
    try:
        for item in index.get_remote_protocol(name, 25).get("remotes") or []:
            lp = str(item.get("logicalPath", ""))
            if item.get("className") in EVENT_CLASSES and not item.get("inferred"):
                paths.append((lp, item["className"]))
    except Exception:
        pass
    exact = [p for p in paths if p[0].rsplit("/", 1)[-1].lower() == q]
    chosen = exact or paths
    if not chosen:
        response = probe(holder, "remotes", {"pattern": name, "max": 25})
        if not response.get("ok"):
            return [], response.get("error", "probe failed")
        found = ((response.get("result") or {}).get("remotes")) or []
        rt = [(r["path"], r["className"]) for r in found if r.get("className") in EVENT_CLASSES]
        exact = [p for p in rt if p[0].rsplit("/", 1)[-1].lower() == q]
        chosen = exact or rt
    chosen = sorted(set(chosen))[:5]
    return [{"path": p, "kind": "event"} for p, _ in chosen], None


def _agreement(item: dict, proto: dict | None, outgoing: bool) -> list[str]:
    notes: list[str] = []
    rec = item.get("outgoing") if outgoing else item
    if not isinstance(rec, dict) or not rec.get("count"):
        return [f"no {'outgoing' if outgoing else 'incoming'} calls observed in the window"]
    arities = [a for a in (rec.get("arities") or []) if isinstance(a, int)]
    if proto is None:
        return ["no static protocol entry for this remote"]
    if outgoing:
        expected = sorted({int(s.get("argCount") or 0) for s in proto.get("sends") or [] if isinstance(s.get("argCount"), int)})
        label = "static senders"
    else:
        expected = sorted({len(l["params"]) for l in proto.get("listeners") or [] if isinstance(l.get("params"), list) and "..." not in l["params"]})
        label = "static handlers"
    if not expected:
        return [f"{label} declare no argument list to compare"]
    # Roblox drops trailing nil arguments, so observed < expected is compatible; each observed arity is judged on its own.
    noun = "sender" if outgoing else "handler"
    top = max(expected)
    for a in sorted(set(arities)):
        if a in expected:
            notes.append(f"arity matches {label} (observed [{a}], expected {expected})")
        elif a < top:
            extra = min(e for e in expected if e > a) - a
            notes.append(f"compatible: {noun} has {extra} trailing optional param(s) (observed [{a}], expected {expected})")
        else:
            notes.append(f"extra args beyond {noun} params (observed [{a}], expected {expected}) — {noun} ignores them or static params are incomplete")
    return notes


SWEEP_TOP = 40


def _outgoing_summary(out: dict, result: dict, requested: bool) -> None:
    """Bounded client->server summary: support flag, hook disposition and C->S totals (types only, never values)."""
    if not requested:
        return
    note = str(result.get("outgoingNote") or "")
    hook = str(result.get("outgoingHook") or "none")
    out["outgoingSupported"] = not note.startswith(("outgoing unavailable", "outgoing: unsupported", "outgoing unsupported"))
    out["outgoingHook"] = hook[:20]
    if note:
        out["outgoingNote"] = note[:200]
    rows = [t.get("outgoing") for t in result.get("targets") or [] if isinstance(t, dict)]
    rows = [o for o in rows if isinstance(o, dict) and isinstance(o.get("count"), int)]
    out["outgoingRemotes"] = sum(1 for o in rows if o["count"] > 0)
    out["totalOutgoingCalls"] = sum(o["count"] for o in rows)


def _guard_fields(out: dict, result: dict, always: bool = True) -> None:
    """Queue-guard report from the agent: remotes skipped because the game had no OnClientEvent listener yet (connecting
    would have consumed the engine's queued events), plus the agent's note (also set when the guard was unavailable)."""
    skipped = result.get("skippedNoListener")
    if isinstance(skipped, int) and (always or skipped):
        out["skippedNoListener"] = skipped
    guard = result.get("note")
    if isinstance(guard, str) and guard:
        out["note"] = f"{out['note']} {guard[:200]}" if isinstance(out.get("note"), str) else guard[:200]


def live_observe(holder, index, args: dict) -> dict:
    """Switch the agent's passive server->client observer on/off, or just read its status (`status_only`)."""
    status_only = args.get("status_only") is True or not isinstance(args.get("on"), bool)
    response = probe(holder, "observe", {} if status_only else {"on": args["on"]}, timeout=DEFAULT_TIMEOUT + 4)
    if not response.get("ok"):
        return {"ok": False, "error": response.get("error", "probe failed")}
    result = response.get("result") if isinstance(response.get("result"), dict) else {}
    keep = ("active", "supported", "observed", "skippedNoListener", "events", "linesWritten", "droppedByCap", "lastFlush", "atCap", "reason",
            "listenerState", "listenerLines")
    out = {"ok": True, **{k: result[k] for k in keep if k in result}}
    if result.get("supported") is False:
        out["note"] = "getconnections is unavailable, so nothing is connected (queue guard); use live_watch for bounded windows"
    elif result.get("active") is True:
        out["note"] = "types-only; connects only to remotes the game already listens to; evidence is flushed to evidence.partial.jsonl every >=30 s"
    return mask_players(out)


def _live_watch_all(holder, args: dict) -> dict:
    """Sweep every non-engine RemoteEvent for up to 30 s. The agent also persists type-only evidence for the next generation."""
    seconds = _clamp(args.get("seconds", 10), 1, 30, 10)
    outgoing = bool(args.get("outgoing", False))
    samples = args.get("sampleValues") is True
    cap = _clamp(args.get("max", 400), 1, 400, 400)
    request = {"targets": "all", "seconds": seconds, "max": cap, "outgoing": outgoing}
    if samples:
        request["sampleValues"] = True
    response = probe(holder, "watch", request, timeout=seconds + 12)
    if not response.get("ok"):
        return {"ok": False, "error": response.get("error", "probe failed")}
    result = response.get("result") if isinstance(response.get("result"), dict) else {}
    rows = [t for t in (result.get("targets") or []) if isinstance(t, dict)]

    def calls(t):
        return t.get("count") if isinstance(t.get("count"), int) else 0

    def out_calls(t):
        o = t.get("outgoing")
        return o.get("count", 0) if isinstance(o, dict) and isinstance(o.get("count"), int) else 0

    rows.sort(key=lambda t: (-(calls(t) + out_calls(t)), str(t.get("path", ""))))
    top = [{k: t[k] for k in ("path", "className", "count", "arities", "types", "values", "outgoing") if k in t} for t in rows[:SWEEP_TOP]]
    out = {
        "ok": True,
        "mode": "all",
        "seconds": result.get("seconds", seconds),
        "discovered": result.get("discovered", len(rows)),
        "connected": result.get("connected", len(rows)),
        "active": sum(1 for t in rows if calls(t) + out_calls(t) > 0),
        "totalCalls": sum(calls(t) for t in rows),
        "totalOutgoingCalls": sum(out_calls(t) for t in rows),
        "truncated": bool(result.get("truncated")),
        "evidenceLines": result.get("evidenceLines", 0),
        "skippedNoListener": result.get("skippedNoListener", 0),
        "top": top,
        "note": "type-only argShape evidence is persisted to evidence.partial.jsonl and fused into the next live generation (liveSpy.observedListenerArgTypes / observedArgTypes).",
        "elapsedMs": response.get("elapsedMs"),
    }
    _guard_fields(out, result)
    _outgoing_summary(out, result, outgoing)
    _samples_note(out, result, samples)
    return mask_players(out)


SAMPLES_NOTE = ("sampleValues: up to 5 masked values per remote and direction (`values`; C->S under `outgoing.values`), kept in this "
                "reply only; persisted evidence stays types-only")


def _samples_note(out: dict, result: dict, requested: bool) -> None:
    """Opt-in value samples: say they are reply-only, and whether the agent dropped them to keep the reply small."""
    if not requested:
        return
    out["sampleValues"] = result.get("sampleValues") is True
    if not out["sampleValues"]:
        out["samplesNote"] = "the agent does not support sampleValues (older Potassium Live.luau); only types were recorded"
        return
    out["samplesNote"] = SAMPLES_NOTE
    if result.get("valuesDropped") is True:
        out["samplesNote"] += "; values were dropped because the reply would be too large (watch fewer remotes)"


def live_watch(holder, index, args: dict) -> dict:
    targets = args.get("targets")
    remote = str(args.get("remote") or "").strip()
    if targets == "all" or remote == "*":
        return _live_watch_all(holder, args)
    resolved_from = None
    if not targets:
        if not remote:
            return {"ok": False, "error": "pass `remote` (name) or `targets` [{path, kind: event|attribute|value, name?}]"}
        targets, err = _watch_targets_from_remote(holder, index, remote)
        if err:
            return {"ok": False, "error": err}
        if not targets:
            return {"ok": False, "error": f"no event remote matching {remote!r} in the static index or at runtime"}
        resolved_from = [t["path"] for t in targets]
    if not isinstance(targets, list) or len(targets) > 10:
        return {"ok": False, "error": "targets must be a list of at most 10 items"}
    clean = []
    for t in targets:
        if not isinstance(t, dict) or t.get("kind") not in ("event", "attribute", "value") or not isinstance(t.get("path"), str):
            return {"ok": False, "error": "each target needs {path, kind: event|attribute|value}"}
        clean.append({k: t[k] for k in ("path", "kind", "name") if k in t})
    seconds = _clamp(args.get("seconds", 5), 1, 15, 5)
    outgoing = bool(args.get("outgoing", False))
    samples = args.get("sampleValues") is True
    request = {"targets": clean, "seconds": seconds, "outgoing": outgoing}
    if samples:
        request["sampleValues"] = True
    response = probe(holder, "watch", request, timeout=seconds + 6)
    if not response.get("ok"):
        return {"ok": False, "error": response.get("error", "probe failed")}
    result = response.get("result") if isinstance(response.get("result"), dict) else {}
    out_targets = []
    for item in result.get("targets") or []:
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        if item.get("kind") == "event" and not item.get("error"):
            proto = find_remote_protocol(index, str(item.get("path", "")))
            if proto is not None:
                entry["staticProtocol"] = {
                    "logicalPath": proto.get("logicalPath"),
                    "commands": list(proto.get("commands") or [])[:8],
                    "listenerParams": [l.get("params") for l in (proto.get("listeners") or [])[:5] if isinstance(l.get("params"), list)],
                    "senderArgShapes": [s.get("argShapes") for s in (proto.get("sends") or [])[:5] if isinstance(s.get("argShapes"), list)],
                }
            agreement = _agreement(item, proto, False)
            if isinstance(item.get("outgoing"), dict):
                agreement += ["outgoing: " + n for n in _agreement(item, proto, True)]
            entry["agreement"] = agreement
        out_targets.append(entry)
    out = {"ok": True, "seconds": result.get("seconds", seconds), "targets": out_targets, "elapsedMs": response.get("elapsedMs")}
    if resolved_from:
        out["resolvedFrom"] = resolved_from
    _guard_fields(out, result, always=False)
    _outgoing_summary(out, result, outgoing)
    _samples_note(out, result, samples)
    return mask_players(out)


_RUNTIME_ORPHANS = "replicatedstorage/_runtimeorphans/"
_ENGINE_ROOTS = ("robloxreplicatedstorage/", "coregui/", "corepackages/")
_ANY_PLAYER_RE = re.compile(r"(?<![A-Za-z0-9_])Players/(?:<Account>|<LocalPlayer>|[^/\s\"'<>\\]+)")


def norm_path(path: str) -> str:
    """Comparison form for static and runtime paths alike: any `Players/<name>` or `Players/<LocalPlayer>` becomes
    `Players/<Account>`, and the converter's `ReplicatedStorage/_RuntimeOrphans/` prefix is dropped."""
    p = str(path).strip().strip("/")
    if p.lower().startswith(_RUNTIME_ORPHANS):
        p = p[len(_RUNTIME_ORPHANS):]
    return _ANY_PLAYER_RE.sub("Players/<Account>", p)


def _is_engine(normalized: str) -> bool:
    return normalized.lower().startswith(_ENGINE_ROOTS)


def _static_remote_inventory(index) -> tuple[dict[str, str], dict[str, str], set[str]]:
    """(exported remotes, inferred remotes, engine keys) as {normalized lower path: normalized path}.

    Inferred = graph nodes with `inferred: true` plus protocol entries flagged inferred that have no exported node."""
    real: dict[str, str] = {}
    inferred: dict[str, str] = {}
    engine: set[str] = set()
    for node in index.nodes.values():
        if node.get("className") not in REMOTE_CLASSES:
            continue
        lp = norm_path(node["logicalPath"])
        if _is_engine(lp):
            engine.add(lp.lower())
        elif node.get("inferred") is True:
            inferred[lp.lower()] = lp
        else:
            real[lp.lower()] = lp
    for p in index.graph.get("protocol") or []:
        raw = str(p.get("logicalPath", ""))
        if not raw or not p.get("inferred"):
            continue
        lp = norm_path(raw)
        if _is_engine(lp):
            engine.add(lp.lower())
        else:
            inferred.setdefault(lp.lower(), lp)
    for key in list(inferred):
        if key in real:
            del inferred[key]
    return real, inferred, engine


def live_verify(holder, index, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    q = query.lower()
    response = probe(holder, "remotes", {"pattern": query, "max": 300}, timeout=DEFAULT_TIMEOUT)
    if not response.get("ok"):
        return {"ok": False, "error": response.get("error", "probe failed")}
    result = response.get("result") if isinstance(response.get("result"), dict) else {}
    runtime_keys: dict[str, set[str]] = {}
    by_name: dict[str, list[str]] = {}
    engine: set[str] = set()
    for r in result.get("remotes") or []:
        if not isinstance(r, dict) or not isinstance(r.get("path"), str):
            continue
        rp = norm_path(r["path"])
        if _is_engine(rp):
            engine.add(rp.lower())
            continue
        keys = {norm_path(c).lower() for c in static_candidates(rp)}
        runtime_keys.setdefault(rp, set()).update(keys)
        by_name.setdefault(rp.rsplit("/", 1)[-1].lower(), []).append(rp)
    runtime = {k for keys in runtime_keys.values() for k in keys}
    real, inferred, static_engine = _static_remote_inventory(index)
    engine |= static_engine
    if q:
        real = {k: v for k, v in real.items() if q in k}
        inferred = {k: v for k, v in inferred.items() if q in k}
        engine = {e for e in engine if q in e}
    server_only = sorted(v for k, v in real.items() if k.startswith(SERVER_ONLY_ROOTS))
    checkable = {k: v for k, v in real.items() if not k.startswith(SERVER_ONLY_ROOTS)}
    inferred_checkable = {k: v for k, v in inferred.items() if not k.startswith(SERVER_ONLY_ROOTS)}
    truncated = bool(response.get("truncated"))
    missing = sorted(v for k, v in checkable.items() if k not in runtime)
    known = set(real) | set(inferred)
    new_at_runtime = sorted(p for p, keys in runtime_keys.items() if not (keys & known))
    inferred_missing = sorted(v for k, v in inferred_checkable.items() if k not in runtime)
    confirmed = sorted(v for k, v in inferred.items() if k in runtime)

    sites: list[dict] = []
    seen_sites: set[tuple] = set()
    for item in index.graph.get("unresolved") or []:
        if not isinstance(item, dict) or item.get("kind") != "remote":
            continue
        code = str(item.get("code", ""))
        script = index.nodes.get(item.get("script"), {}).get("logicalPath", item.get("script"))
        for m in _STRING_RE.finditer(code):
            literal = m.group(1) or m.group(2)
            paths = by_name.get(literal.lower())
            if paths and (not q or q in literal.lower() or q in code.lower()):
                key = (str(script), item.get("line") or 0, literal)
                if key not in seen_sites:
                    seen_sites.add(key)
                    sites.append({
                        "script": script,
                        "line": item.get("line"),
                        "name": literal,
                        "runtimePaths": sorted(set(paths))[:5],
                    })
                break
    sites.sort(key=lambda s: (str(s["script"]), s["line"] or 0, s["name"]))

    def cap(items, n=80):
        return items[:n]

    out = {
        "ok": True,
        "query": query,
        "runtimeRemotes": len(runtime_keys),
        "staticRemotes": len(real),
        "excludedEngine": len(engine),
        "missingAtRuntimeCount": len(missing),
        "missingAtRuntime": cap(missing),
        "newAtRuntimeCount": len(new_at_runtime),
        "newAtRuntime": cap(new_at_runtime),
        "inferredNotFoundCount": len(inferred_missing),
        "inferredNotFound": cap(inferred_missing, 40),
        "confirmedInferredCount": len(confirmed),
        "confirmedInferred": cap(confirmed, 40),
        "unresolvedSitesNowResolvableCount": len(sites),
        "unresolvedSitesNowResolvable": cap(sites, 60),
        "serverOnlyNotChecked": len(server_only),
    }
    if truncated:
        out["incomplete"] = "runtime scan was truncated; missingAtRuntime may be over-reported"
    return mask_players(out)


def _norm_lines(text: str) -> list[str]:
    return [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def live_refresh_script(holder, index, args: dict) -> dict:
    path = str(args.get("path") or "").strip()
    name = str(args.get("name") or "").strip()
    if not path and not name:
        return {"ok": False, "error": "pass `path` (runtime path) or `name` (static script name/logical path)"}
    node = None
    runtime_paths: list[str] = []
    if path:
        runtime_paths = [path]
        node = find_script_node(index, path)
    else:
        matched = index._match_scripts(name, limit=5)
        node = matched[0] if matched else None
        if node is None:
            return {"ok": False, "error": f"no static script matches {name!r}; pass a runtime `path`"}
        runtime_paths = runtime_candidates(node["logicalPath"])
    response = None
    for candidate in runtime_paths:
        response = probe(holder, "refresh", {"path": candidate}, timeout=DEFAULT_TIMEOUT + 8)
        if response.get("ok") or "not found" not in str(response.get("error", "")):
            break
    if not response or not response.get("ok"):
        return {"ok": False, "error": (response or {}).get("error", "probe failed")}
    result = response.get("result") if isinstance(response.get("result"), dict) else {}
    live_source = str(result.get("source", ""))
    live_hash = result.get("hash") if isinstance(result.get("hash"), str) else None
    out: dict = {"ok": True, "path": result.get("path"), "hashLive": live_hash, "bytes": result.get("bytes"), "liveTruncated": bool(result.get("truncated"))}
    if node is None:
        out.update({"changed": None, "hashExported": None, "diff": None, "note": "no exported counterpart in the static workspace"})
        return mask_players(out)
    exported_path = index._safe_readable_path(node.get("readableFile"))
    out["script"] = node.get("logicalPath")
    exported_hash = None
    for cand in static_candidates(node["logicalPath"]):
        exported_hash = exported_hashes(holder).get(cand.lower())
        if exported_hash:
            break
    out["hashExported"] = exported_hash
    out["hashMatch"] = (exported_hash == live_hash) if exported_hash and live_hash else None
    force = args.get("forceDiff") is True
    both = bool(exported_hash and live_hash)
    hash_changed = bool(both and exported_hash != live_hash)
    if both:
        out["verdict"] = "bytecode changed since export" if hash_changed else "bytecode unchanged since export; text differences are decompiler naming/polish noise"
    else:
        out["verdict"] = "hash unavailable (no exported hash or no live hash); changed is from text comparison"
    if both and not hash_changed and not force:
        out.update({"changed": False, "diff": None, "note": "pass forceDiff=true for the text diff"})
        return mask_players(out)
    if exported_path is None:
        out.update({"changed": True if hash_changed else None, "diff": None, "note": "exported source unavailable"})
        return mask_players(out)
    exported_lines = _norm_lines(exported_path.read_text(encoding="utf-8", errors="replace"))[index.header_lines:]
    live_lines = _norm_lines(live_source)
    while exported_lines and exported_lines[-1] == "":
        exported_lines.pop()
    while live_lines and live_lines[-1] == "":
        live_lines.pop()
    diff = list(difflib.unified_diff(exported_lines, live_lines, "exported", "live", n=2, lineterm=""))
    out["changed"] = hash_changed if both else bool(diff)
    out["diffLines"] = len(diff)
    out["diff"] = "\n".join(diff[:MAX_DIFF_LINES])
    out["diffTruncated"] = len(diff) > MAX_DIFF_LINES
    if out["liveTruncated"]:
        out["note"] = "live source was capped at 256 KB; diff is partial"
    elif diff:
        out["note"] = "exported source may be post-processed (polish/annotations); some differences can be cosmetic"
    return mask_players(out)


_HANDLERS = {
    "live_inspect": live_inspect,
    "live_watch": live_watch,
    "live_verify": live_verify,
    "live_refresh_script": live_refresh_script,
    "live_observe": live_observe,
}


def dispatch(name: str, holder, index, args: dict) -> dict:
    """Entry for the MCP loop. Never raises (a probe problem is data, not a protocol error)."""
    try:
        return _HANDLERS[name](holder, index, args if isinstance(args, dict) else {})
    except Exception as err:
        return {"ok": False, "error": f"{name} failed: {err.__class__.__name__}: {str(err)[:160]}"}
