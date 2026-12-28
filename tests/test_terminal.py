"""Exercise real terminal processes (Windows ConPTY, Linux PTY) through the HTTP/WebSocket server."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import signal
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


@unittest.skipUnless(terminal.available(), "Requires Windows or Linux and the terminal dependencies")
class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="reader-terminal-")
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


@unittest.skipUnless(sys.platform == "linux", "Requires a Linux PTY")
class LinuxShellTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="reader-shell-")
        self.root = Path(self.temporary.name)
        (self.root / ".bashrc").write_text("export FROM_BASHRC=loaded\nPS1='$ '\n", encoding="utf-8")
        self.sessions = []

    def tearDown(self):
        for session in self.sessions:
            session.stop()
        self.temporary.cleanup()

    def open(self, command, env=None):
        command = [shutil.which(command[0]), *command[1:]]
        item = SimpleNamespace(id="test/shell", title="shell", root=self.root)
        session = terminal.Session(item, command, 90, 30, {"HOME": str(self.root), **(env or {})})
        self.sessions.append(session)
        return session

    def until(self, session, target, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if target in session.output(session.base, terminal.HISTORY_LIMIT):
                return
            time.sleep(0.02)
        self.fail(f"Timed out waiting for {target!r}: {session.output(session.base, terminal.HISTORY_LIMIT)[-400:]!r}")

    def test_claude_runs_as_a_job_of_a_shell_that_stays_open(self):
        script = 'echo "GOT $# [$2] $FROM_BASHRC [$READER_COMMAND]"; read -r line; echo "READ $line"'
        argument = "複数行の\n'文脈' \"$HOME\" `x`"
        session = self.open(*terminal.inside_shell(["bash", "-c", script, "claude", "--append-system-prompt", argument]))
        self.until(session, "GOT 2 [複数行の\r\n'文脈' \"$HOME\" `x`] loaded []")
        session.write("\x1a")
        self.until(session, "Stopped")
        session.write("fg\r")
        # Input typed before the job is in the foreground would go to the shell.
        end = time.monotonic() + 10
        while os.tcgetpgrp(session.pty.master) == session.pty.process.pid and time.monotonic() < end:
            time.sleep(0.02)
        session.write("続き\r")
        self.until(session, "READ 続き")
        session.write("echo shell-$((40 + 2))\r")
        self.until(session, "shell-42")
        self.assertTrue(session.alive)

    def test_stop_ends_programs_that_ignore_hangup(self):
        session = self.open(["bash", "--norc", "-i"])
        session.write("(trap '' HUP TERM; echo pid-$BASHPID-; while :; do sleep 0.2; done) &\r")
        self.until(session, "-\r\n")
        output = session.output(0, terminal.HISTORY_LIMIT)
        pid = int(output.rsplit("pid-", 1)[1].split("-")[0])
        os.kill(pid, 0)
        session.stop()
        self.assertFalse(session.alive)
        self.assertFalse(session.reader.is_alive())
        self.assertEqual(session.pty._members(), [])
        self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_ctrl_c_works_when_the_server_ignores_interrupts(self):
        # "nohup python app.py &" in a script starts the server this way.
        previous = {number: signal.signal(number, signal.SIG_IGN) for number in (signal.SIGINT, signal.SIGHUP)}
        try:
            session = self.open(["bash", "-c", "trap 'echo HANGUP; exit' HUP; echo ready; sleep 30"])
            self.until(session, "ready")
            session.write("\x03")
            session.reader.join(timeout=5)
            self.assertFalse(session.alive)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)

    def test_exit_is_noticed_while_a_detached_program_holds_the_terminal(self):
        session = self.open(["bash", "-c", "setsid sleep 8 & echo bye"])
        self.until(session, "bye")
        session.reader.join(timeout=5)
        self.assertFalse(session.alive)

    def test_unread_input_does_not_block_output(self):
        program = ("import sys, time, tty; tty.setraw(0); print('RAW', flush=True); time.sleep(1.5)\n"
                   "for i in range(3000): print('x' * 70, flush=True)\n"
                   "print('OUTPUT_END', flush=True); total = 0\n"
                   "while total < 200000: total += len(sys.stdin.buffer.read1(65536))\n"
                   "print('INPUT_END', total, flush=True)")
        session = self.open([sys.executable, "-c", program])
        self.until(session, "RAW")
        for _ in range(2):
            session.write("y" * 100000)
        self.until(session, "OUTPUT_END")
        self.until(session, "INPUT_END 200000")


if __name__ == "__main__":
    unittest.main()
