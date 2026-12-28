"""Exercise real Windows ConPTY processes through the HTTP/WebSocket server."""
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import config
from storage import Store
import terminal


@unittest.skipUnless(terminal.available(), "Requires Windows ConPTY and terminal dependencies")
class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="reader-conpty-")
        root = Path(self.temporary.name)
        self.item_root = root / "library/日本語の本"
        (self.item_root / "notes").mkdir(parents=True)
        self.note = self.item_root / "notes/01.md"
        self.note.write_text("# テスト\n", encoding="utf-8")
        cfg_path = root / "config.toml"
        cfg_path.write_text('[[libraries]]\nid="test"\npath="library"\n', encoding="utf-8")
        cfg = replace(config.load(cfg_path), terminal_command=(sys.executable, "-u", str(Path(__file__).with_name("terminal_fixture.py"))))
        self.server = app.Server(("127.0.0.1", 0), Store(cfg))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.item_id = "test/日本語の本"
        self.clients = []

    def tearDown(self):
        for client in self.clients:
            try:
                client.close()
            except Exception:
                pass
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.temporary.cleanup()

    def request(self, route, payload=None, **headers):
        request = Request(self.base + route, data=json.dumps(payload).encode() if payload is not None else None,
                          headers={"Content-Type": "application/json", **headers})
        try:
            response = urlopen(request, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            body = response.read().decode("utf-8")
            return response.status, json.loads(body) if response.headers.get_content_type() == "application/json" else body

    def start(self):
        status, data = self.request("/api/terminal/start", {"item": self.item_id, "path": self.item_id + "/notes/01.md", "cols": 90, "rows": 30})
        self.assertEqual(status, 200, data)
        return data

    def connect(self, data, after=0, origin=None, token=None):
        from simple_websocket import Client
        class LocalClient(Client):
            def handshake(self):
                # simple-websocket 1.1 omits a non-default port from its Host.
                self.host += f":{self.port}"
                try:
                    super().handshake()
                except Exception:
                    self.sock.close()
                    raise
        url = self.base.replace("http:", "ws:") + "/api/terminal/ws?" + urlencode({
            "id": data["session"]["id"], "token": data["token"] if token is None else token, "after": after})
        client = LocalClient.connect(url, headers={"Origin": self.base if origin is None else origin})
        self.clients.append(client)
        ready = json.loads(client.receive(timeout=5))
        self.assertEqual(ready["t"], "ready")
        return client

    def send(self, client, kind, **value):
        client.send(json.dumps({"t": kind, **value}))

    def until(self, client, target, timeout=10):
        output = ""
        seq = 0
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            message = client.receive(timeout=0.3)
            if message is None:
                continue
            value = json.loads(message)
            if value["t"] == "output":
                output += value["data"]
                seq = value["seq"]
                self.send(client, "ack", seq=seq)
                if "\x1b[6n" in value["data"]:
                    self.send(client, "input", data="\x1b[1;1R")
            elif value["t"] == "error":
                self.fail(value["text"])
            if target in output:
                return output, seq
        self.fail(f"Timed out waiting for {target!r}: {output[-400:]!r}")

    def test_real_console_unicode_resize_interrupt_and_reconnect(self):
        data = self.start()
        first = self.connect(data)
        output, _ = self.until(first, "TTY True True")
        self.assertIn("READY 日本語 日本語の本", output)
        self.send(first, "input", data="こんにちは\r")
        output, seq = self.until(first, "ECHO: こんにちは")
        first.close()
        self.assertEqual(self.start()["session"]["id"], data["session"]["id"])
        resumed = self.connect(data, seq)
        self.send(resumed, "resize", cols=101, rows=37)
        self.send(resumed, "input", data="size\r")
        self.until(resumed, "SIZE 101 37")
        self.send(resumed, "input", data="\x03")
        self.until(resumed, "INTERRUPTED")
        self.send(resumed, "input", data="edit\r")
        self.until(resumed, "EDITED")
        self.assertIn("ConPTYで変更", self.note.read_text(encoding="utf-8"))
        peer = self.connect(data)
        self.until(peer, "EDITED")
        self.send(resumed, "input", data="共有\r")
        self.until(resumed, "ECHO: 共有")
        self.until(peer, "ECHO: 共有")
        self.send(resumed, "input", data="exit\r")
        self.until(resumed, "FINISHED")

    def test_origin_token_and_post_guards(self):
        from simple_websocket import ConnectionError
        data = self.start()
        for origin, token in (("https://example.com", None), (None, "wrong")):
            with self.assertRaises(ConnectionError):
                self.connect(data, origin=origin, token=token)
        status, _ = self.request("/api/terminal/stop", {"id": data["session"]["id"]}, Origin="https://example.com")
        self.assertEqual(status, 403)
        self.assertTrue(self.server.terminals.find(data["session"]["id"]).alive)
        status, _ = self.request("/api/terminal/start", {"item": self.item_id, "path": "test/other/notes/01.md"})
        self.assertNotEqual(status, 200)

    def test_output_waits_for_renderer_ack(self):
        data = self.start()
        client = self.connect(data)
        _, initial = self.until(client, "TTY True True")
        self.send(client, "input", data="burst 250000\r")
        seq = initial
        end = time.monotonic() + 15
        while time.monotonic() < end:
            message = client.receive(timeout=0.4)
            if message is None:
                if seq - initial >= terminal.WINDOW:
                    break
                continue
            event = json.loads(message)
            if event["t"] == "output":
                seq = event["seq"]
        self.assertGreater(seq - initial, 100000)
        self.assertLessEqual(seq - initial, terminal.WINDOW)
        self.send(client, "ack", seq=seq)
        output, final = self.until(client, "BURST_END")
        self.assertGreater(final - seq, 10000)
        self.assertIn("BURST_END", output)

    def test_input_after_long_idle_keeps_connection(self):
        data = self.start()
        offset = 0
        clock = SimpleNamespace(monotonic=lambda:time.monotonic()+offset)
        with patch("terminal.time", clock):
            client = self.connect(data)
            self.until(client, "TTY True True")
            while True:
                message = client.receive(timeout=0.3)
                if message is None:
                    break
                event = json.loads(message)
                if event["t"] == "output":
                    self.send(client, "ack", seq=event["seq"])
            offset = 3600
            self.send(client, "input", data="idle\r")
            self.until(client, "ECHO: idle")


if __name__ == "__main__":
    unittest.main()
