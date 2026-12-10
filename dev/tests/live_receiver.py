"""Unit tests for scripts/potassium_live.py (no executor, no game, no network beyond loopback)."""
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import potassium_live as live  # noqa: E402


def script(live_id, rev, name="A", status="decompiled", **extra):
    record = {"liveId": live_id, "rev": rev, "index": live_id * 10 + rev, "name": name, "className": "ModuleScript",
              "robloxPath": f"ReplicatedStorage.{name}", "pathSegments": ["ReplicatedStorage", name], "status": status}
    record.update(extra)
    return record


class CompactTests(unittest.TestCase):
    def test_latest_rev_wins_and_order_is_deterministic(self):
        records = [script(2, 1, "B"), script(1, 1, "A", bytecodeHash="old"), script(1, 2, "A", bytecodeHash="new")]
        first = live.compact_scripts(records)
        self.assertEqual([r["name"] for r in first], ["A", "B"])
        self.assertEqual(first[0]["bytecodeHash"], "new")
        self.assertEqual([r["index"] for r in first], [1, 2])
        self.assertEqual(first, live.compact_scripts(list(reversed(records))))

    def test_remotes_deduplicated(self):
        remote = {"name": "R", "className": "RemoteEvent", "robloxPath": "ReplicatedStorage.R", "pathSegments": ["ReplicatedStorage", "R"]}
        self.assertEqual(len(live.compact_remotes([remote, dict(remote)])), 1)

    def test_torn_tail_line_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.jsonl"
            path.write_text(json.dumps(script(1, 1)) + "\n" + '{"liveId": 2, "rev"', encoding="utf-8")
            self.assertEqual(len(live.read_jsonl(path)), 1)

    def test_stage_skips_unflushed_source_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "live" / "sources").mkdir(parents=True)
            (root / "live" / "sources" / "h1.luau").write_text("return 1\n", encoding="utf-8")
            records = [script(1, 1, "A", sourceFile="sources/h1.luau"), script(2, 1, "B", sourceFile="sources/missing.luau"),
                       script(3, 1, "C", status="failed", error="x", bytecodeFile="../escape.bin")]
            (root / "live" / "manifest.partial.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
            kept, _ = live.stage_input(root / "live", root / "stage")
            self.assertEqual([r["name"] for r in kept], ["A", "C"])  # B has no source yet; retried next generation
            self.assertNotIn("bytecodeFile", kept[1])
            self.assertTrue((root / "stage" / "sources" / "h1.luau").is_file())


class WebSocketTests(unittest.TestCase):
    def test_flush_message_wakes_receiver(self):
        wake, stop, clients = threading.Event(), threading.Event(), []
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        live.serve_ws(port, wake, stop, lambda text: None, clients)
        try:
            conn = socket.create_connection(("127.0.0.1", port), timeout=3)
            conn.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n")
            response = conn.recv(4096)
            self.assertIn(b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", response)  # RFC 6455 sample accept value
            payload = json.dumps({"t": "flush"}).encode()
            mask = b"\x01\x02\x03\x04"
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            conn.sendall(bytes([0x81, 0x80 | len(payload)]) + mask + masked)
            self.assertTrue(wake.wait(3))
            conn.close()
        finally:
            stop.set()


if __name__ == "__main__":
    unittest.main()
