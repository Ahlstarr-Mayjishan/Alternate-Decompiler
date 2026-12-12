#!/usr/bin/env python3
"""Live-mode receiver: tails the native-export folder written by `Potassium Live.luau`
and rebuilds a generation workspace (converted sources + `_ref` + `query.sqlite`) on change.

Channels (executor -> TUI): append-only file batches are authoritative; an optional
WebSocket server only wakes the rebuild early ("flush" messages), so a missed socket
message never loses data. Python 3.11+, standard library only. Never executes game code.

Layout of --out:
    gen-000001/ ...        converted workspace of generation 1 (never edited after publish)
    live-status.json       {"generation": N, "workspace": "gen-00000N", ...}  (no timestamps)
    _stage/                compacted native input (rewritten each generation)
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# ---------- compaction (pure, deterministic) ----------
def read_jsonl(path):
    """Read JSON lines, ignoring a torn final line (the writer may be mid-append)."""
    records = []
    if not path.is_file():
        return records
    data = path.read_bytes().decode("utf-8-sig", errors="replace")
    lines = data.split("\n")
    for number, line in enumerate(lines):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            if number == len(lines) - 1 or number == len(lines) - 2:
                continue  # incomplete tail; the next pass will see it whole
            raise
        if isinstance(value, dict):
            records.append(value)
    return records


def compact_scripts(records):
    """Latest `rev` per `liveId` wins; order by liveId; reassign contiguous `index`."""
    latest = {}
    for position, record in enumerate(records):
        key = record.get("liveId", ("anon", position))
        old = latest.get(key)
        if old is None or record.get("rev", 0) >= old.get("rev", 0):
            latest[key] = record
    ordered = sorted(latest.values(), key=lambda r: (r.get("liveId", 1 << 60), r.get("index", 0)))
    out = []
    for index, record in enumerate(ordered, 1):
        item = dict(record)
        item["index"] = index
        out.append(item)
    return out


def compact_remotes(records):
    seen = {}
    for record in records:
        key = (record.get("className"), tuple(record.get("pathSegments") or []), record.get("robloxPath"))
        seen.setdefault(key, record)
    ordered = sorted(seen.values(), key=lambda r: (r.get("robloxPath", ""), r.get("className", "")))
    return [dict(item, index=i) for i, item in enumerate(ordered, 1)]


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_atomic(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def stage_input(live, stage):
    """Build a compacted, immutable-sources native input under `stage`. Returns (scripts, remotes)."""
    scripts = compact_scripts(read_jsonl(live / "manifest.partial.jsonl"))
    remotes = compact_remotes(read_jsonl(live / "remotes.partial.jsonl"))
    stage.mkdir(parents=True, exist_ok=True)
    for sub in ("sources", "bytecode"):
        (stage / sub).mkdir(exist_ok=True)
    meta = {}
    meta_path = live / "manifest.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except ValueError:
            meta = {}
    meta.update({"schemaVersion": 2, "format": "potassium-native-export", "formatVersion": 1})
    write_atomic(stage / "manifest.json", dumps(meta) + "\n")
    kept = []
    for record in scripts:
        for field in ("sourceFile", "bytecodeFile"):
            rel = record.get(field)
            if not rel:
                continue
            parts = rel.replace("\\", "/").split("/")
            if len(parts) != 2 or parts[0] not in ("sources", "bytecode") or parts[1] in ("", ".", ".."):
                record.pop(field, None)
                continue
            src, dst = live / rel, stage / rel
            if not src.is_file():
                record.pop(field, None)  # file not flushed yet; treat as not available this generation
                continue
            if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                shutil.copyfile(src, dst)
        if record.get("status") == "decompiled" and not record.get("sourceFile"):
            continue  # source still being written; picked up next generation
        kept.append(record)
    write_atomic(stage / "manifest.partial.jsonl", "".join(dumps(r) + "\n" for r in kept))
    write_atomic(stage / "remotes.partial.jsonl", "".join(dumps(r) + "\n" for r in remotes))
    return kept, remotes


# ---------- generations ----------
def next_generation(out):
    numbers = [int(p.name[4:]) for p in out.glob("gen-[0-9][0-9][0-9][0-9][0-9][0-9]") if p.is_dir()]
    return max(numbers, default=0) + 1


def run_exe(exe, args, log, capture=None):
    result = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        log(f"exe failed ({result.returncode}): {(result.stderr or result.stdout).strip()[:400]}")
    elif capture is not None:
        write_atomic(capture, result.stdout)
    return result.returncode == 0


def build_generation(live, out, exe, keep, log):
    stage = out / "_stage"
    scripts, remotes = stage_input(live, stage)
    if not scripts and not remotes:
        return None
    number = next_generation(out)
    name = f"gen-{number:06d}"
    target = out / name
    ok = run_exe(exe, ["--convert-native", "--no-tovek-update", stage, target], log)
    if not ok:
        shutil.rmtree(target, ignore_errors=True)
        return None
    previous = out / f"gen-{number - 1:06d}"
    if previous.is_dir():
        # convert-native already analysed this generation; a second full analysis (--reindex --previous)
        # roughly doubled build time, so only the cheap graph diff is computed here.
        run_exe(exe, ["--diff", previous, target, "--md"], log, capture=out / "live-diff.md")
    # agentRoot lets the MCP server find the agent's probe/ mailbox (see dev/LIVE-MODE.md "Live probes").
    status = {"generation": number, "workspace": name, "scripts": len(scripts), "remotes": len(remotes), "agentRoot": str(Path(live).resolve())}
    write_atomic(out / "live-status.json", dumps(status) + "\n")
    for old in sorted(out.glob("gen-[0-9][0-9][0-9][0-9][0-9][0-9]"))[:-keep]:
        shutil.rmtree(old, ignore_errors=True)  # best effort: a reader may still hold a file open
    return status


def signature(live):
    parts = []
    for name in ("manifest.partial.jsonl", "remotes.partial.jsonl"):
        path = live / name
        parts.append(path.stat().st_size if path.is_file() else -1)
    return tuple(parts)


# ---------- minimal RFC 6455 server (wake-up channel only) ----------
def _recv_exact(conn, count):
    data = b""
    while len(data) < count:
        chunk = conn.recv(count - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


def ws_handshake(conn):
    request = b""
    while b"\r\n\r\n" not in request:
        chunk = conn.recv(4096)
        if not chunk or len(request) > 16384:
            raise ConnectionError("bad handshake")
        request += chunk
    key = None
    for line in request.decode("latin-1").split("\r\n")[1:]:
        if line.lower().startswith("sec-websocket-key:"):
            key = line.split(":", 1)[1].strip()
    if not key:
        raise ConnectionError("no key")
    accept = base64.b64encode(hashlib.sha1(key.encode() + WS_GUID).digest()).decode()
    conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())


def ws_read_frame(conn):
    head = _recv_exact(conn, 2)
    opcode, masked, length = head[0] & 0x0F, head[1] & 0x80, head[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", _recv_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _recv_exact(conn, 8))[0]
    if length > 1 << 20:
        raise ConnectionError("frame too large")
    mask = _recv_exact(conn, 4) if masked else b""
    payload = bytearray(_recv_exact(conn, length))
    if masked:
        for i in range(length):
            payload[i] ^= mask[i % 4]
    return opcode, bytes(payload)


def ws_send(conn, text, opcode=1):
    data = text.encode() if isinstance(text, str) else text
    header = bytes([0x80 | opcode])
    if len(data) < 126:
        header += bytes([len(data)])
    elif len(data) < 65536:
        header += bytes([126]) + struct.pack(">H", len(data))
    else:
        header += bytes([127]) + struct.pack(">Q", len(data))
    conn.sendall(header + data)


def serve_ws(port, wake, stop, log, clients):
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))  # loopback only
    server.listen(4)
    server.settimeout(0.5)

    def client(conn):
        conn.settimeout(None)
        try:
            ws_handshake(conn)
            clients.append(conn)
            while not stop.is_set():
                opcode, payload = ws_read_frame(conn)
                if opcode == 8:
                    break
                if opcode == 9:
                    ws_send(conn, payload, 10)
                elif opcode == 1:
                    try:
                        message = json.loads(payload.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if isinstance(message, dict) and message.get("t") == "flush":
                        wake.set()
        except (OSError, ConnectionError):
            pass
        finally:
            if conn in clients:
                clients.remove(conn)
            conn.close()

    def accept():
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=client, args=(conn,), daemon=True).start()
        server.close()

    threading.Thread(target=accept, daemon=True).start()
    log(f"WebSocket wake-up channel on ws://127.0.0.1:{port}")


# ---------- main ----------
def main(argv=None):
    parser = argparse.ArgumentParser(description="Live mode receiver for Potassium Live.luau")
    parser.add_argument("live", type=Path, help="Native export folder written by the agent (workspace/AHL Live/<id>)")
    parser.add_argument("--out", type=Path, required=True, help="Output folder for generations")
    parser.add_argument("--exe", type=Path, required=True, help="potassium-rojo-tui.exe")
    parser.add_argument("--ws-port", type=int, default=0, help="Optional loopback WebSocket port (0 = off)")
    parser.add_argument("--quiet", type=float, default=1.0, help="Seconds without new data before rebuilding")
    parser.add_argument("--max-wait", type=float, default=15.0, help="Rebuild at least this often while data keeps streaming")
    parser.add_argument("--interval", type=float, default=0.5, help="Polling interval for file changes")
    parser.add_argument("--keep", type=int, default=3, help="Generations to retain")
    parser.add_argument("--once", action="store_true", help="Build one generation and exit")
    args = parser.parse_args(argv)
    log = lambda text: print(text, flush=True)
    args.out.mkdir(parents=True, exist_ok=True)
    wake, stop, clients = threading.Event(), threading.Event(), []
    if args.ws_port:
        serve_ws(args.ws_port, wake, stop, log, clients)
    built = None
    last_change = time.monotonic()
    dirty_since = None
    seen = None
    try:
        while True:
            current = signature(args.live)
            if current != seen:
                seen, last_change = current, time.monotonic()
            dirty = current != built and current != (-1, -1)
            now = time.monotonic()
            dirty_since = (dirty_since or now) if dirty else None
            if dirty and (args.once or now - last_change >= args.quiet or now - dirty_since >= args.max_wait):
                dirty_since = None
                status = build_generation(args.live, args.out, args.exe, args.keep, log)
                built = current
                if status:
                    log(f"generation {status['generation']}: {status['scripts']} scripts, {status['remotes']} remotes")
                    for conn in list(clients):
                        try:
                            ws_send(conn, dumps({"t": "built", **status}))
                        except OSError:
                            pass
                if args.once:
                    return 0 if status else 1
            wake.wait(args.interval)
            if wake.is_set():
                wake.clear()
                last_change = min(last_change, time.monotonic() - args.quiet)
    except KeyboardInterrupt:
        stop.set()
        return 130


if __name__ == "__main__":
    sys.exit(main())
