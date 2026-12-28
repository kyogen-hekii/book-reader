"""Persistent terminal sessions, shared by browser terminal clients.

Windows uses ConPTY through pywinpty; Linux uses a pseudo terminal from the standard library.
"""
import codecs
from collections import deque
import importlib.util
import json
import os
from pathlib import Path
import secrets
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

import assistant

HISTORY_LIMIT = 4 * 1024 * 1024  # Characters; the browser also saves a screen snapshot.
WINDOW = 128 * 1024
CHUNK = 16 * 1024
PENDING_LIMIT = 1024 * 1024  # Bytes typed or pasted but not yet accepted by the program.
BACKEND = "ConPTY" if os.name == "nt" else "PTY"
BASHRC = Path(__file__).resolve().with_name("terminal.bashrc")


def available():
    if importlib.util.find_spec("simple_websocket") is None:
        return False
    if os.name == "nt":
        return importlib.util.find_spec("winpty") is not None
    return sys.platform == "linux"


def dimensions(cols, rows):
    if any(not isinstance(v, int) or isinstance(v, bool) for v in (cols, rows)):
        raise ValueError("端末サイズは整数で指定してください")
    return max(10, min(500, cols)), max(5, min(300, rows))


class WindowsPty:
    def __init__(self, command, cwd, env, cols, rows):
        from winpty import Backend, PtyProcess
        # Pass a truthy string: pywinpty's spawn treats integer zero as an unset backend.
        self.process = PtyProcess.spawn(command, cwd=cwd, env=env,
                                        dimensions=(rows, cols), backend=str(int(Backend.ConPTY)))

    def read(self, size):
        return self.process.read(size)

    def write(self, data):
        self.process.write(data)

    def resize(self, cols, rows):
        self.process.setwinsize(rows, cols)

    def isalive(self):
        return self.process.pty.isalive()

    def terminate(self):
        """End the process tree started for this terminal."""
        result = subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                                capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode and self.isalive():
            raise OSError("端末プロセスを終了できませんでした")

    def close(self):
        try:
            self.process.pty.cancel_io()
        except Exception:
            pass
        # PtyProcess.isalive() sets closed=True on exit, making close() a
        # no-op before its sockets are closed (pywinpty 3.0.5). Close both
        # channels explicitly, then release ConPTY's native host handle.
        try:
            self.process.fileobj.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.process.fileobj.close()
        self.process._server.close()
        self.process._thread.join(timeout=2)
        self.process.closed = True
        self.process.pty = None


# Runs in the new session before the command. It makes the terminal the controlling one, which Ctrl+C and
# job control need, and undoes ignored signals inherited from "nohup" or "&". A separate program does
# this because preexec_fn is unsafe in a threaded server.
LAUNCHER = """import fcntl, os, signal, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
for number in signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP}:
    signal.signal(number, signal.SIG_DFL)
os.execv(sys.argv[1], sys.argv[1:])
"""


class PosixPty:
    """A Linux pseudo terminal with the same interface as WindowsPty.

    The thread calling read() does all I/O on the non-blocking master and is the only one
    to close it, so a program that stops reading its input cannot block the server.
    """
    def __init__(self, command, cwd, env, cols, rows):
        import termios
        self.lock = threading.Lock()
        self.closed = False
        self.pending = bytearray()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.master, slave = os.openpty()
        try:
            termios.tcsetwinsize(slave, (rows, cols))
            attributes = termios.tcgetattr(slave)
            attributes[0] |= getattr(termios, "IUTF8", 0o40000)  # Backspace erases whole characters.
            termios.tcsetattr(slave, termios.TCSANOW, attributes)
            self.process = subprocess.Popen([sys.executable, "-IS", "-c", LAUNCHER, *command], cwd=cwd, env=env,
                                            stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        os.set_blocking(self.master, False)
        self.wake = os.eventfd(0, os.EFD_NONBLOCK | os.EFD_CLOEXEC)

    def read(self, size):
        poller = select.poll()
        poller.register(self.wake, select.POLLIN)
        while True:
            poller.register(self.master, select.POLLIN | (select.POLLOUT if self.pending else 0))
            events = dict(poller.poll(500))
            with self.lock:
                if self.wake in events:
                    os.eventfd_read(self.wake)
                if self.closed:
                    break
                ready = events.get(self.master, 0)
                try:
                    if ready & select.POLLOUT and self.pending:
                        del self.pending[:os.write(self.master, self.pending[:CHUNK])]
                    if ready & ~select.POLLOUT:
                        data = os.read(self.master, size)
                        if not data:
                            break
                        text = self.decoder.decode(data)
                        if text:
                            return text
                except BlockingIOError:
                    pass
                except OSError:  # EIO: the shell and its programs have closed the terminal.
                    break
            # A background job can keep the terminal open after the shell exits.
            if not events and not self.isalive():
                break
        with self.lock:
            self.closed = True
            os.close(self.master)
            os.close(self.wake)
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        raise EOFError

    def write(self, data):
        with self.lock:
            if self.closed:
                raise OSError("端末は終了しています")
            data = data.encode("utf-8", "replace")
            if len(self.pending) + len(data) > PENDING_LIMIT:
                raise OSError("端末のプログラムが入力を受け付けていません")
            self.pending += data
            os.eventfd_write(self.wake, 1)

    def resize(self, cols, rows):
        import termios
        with self.lock:
            if not self.closed:
                termios.tcsetwinsize(self.master, (rows, cols))

    def isalive(self):
        return self.process.poll() is None

    def _members(self):
        """Running processes of this terminal's session, including the shell's jobs."""
        members = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                try:
                    state, _, _, session = (entry / "stat").read_text(errors="replace").rpartition(")")[2].split()[:4]
                except OSError:
                    continue
                if int(session) == self.process.pid and state not in "ZX":
                    members.append(int(entry.name))
        return members

    def _signal(self, *numbers):
        for pid in self._members():
            for number in numbers:
                try:
                    os.kill(pid, number)
                except (ProcessLookupError, PermissionError):  # Already gone, or run through sudo.
                    break

    def terminate(self):
        """End the session as closing a terminal window does, then force what is left."""
        self._signal(signal.SIGHUP, signal.SIGCONT)
        deadline = time.monotonic() + 3
        while self._members() and time.monotonic() < deadline:
            time.sleep(0.05)
        self._signal(signal.SIGKILL)
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            raise OSError("端末プロセスを終了できませんでした") from None

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                os.eventfd_write(self.wake, 1)


class Session:
    def __init__(self, item, command, cols, rows, extra_env=None):
        self.id = uuid.uuid4().hex
        self.item = item
        self.command = command
        self.cols, self.rows = dimensions(cols, rows)
        self.lock = threading.RLock()
        self.history = deque()
        self.seq = 0
        self.base = 0
        self.alive = True
        self.error = ""
        self.stopping = False
        self.cleanup_lock = threading.RLock()
        self.disposed = False
        env = assistant.child_env()
        # These come from the shell that started the server (VS Code, tmux, or an agent's tool shell
        # that sets NO_COLOR). This terminal declares its own type and colors below.
        for key in ("NO_COLOR", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "TMUX", "TMUX_PANE", "STY"):
            env.pop(key, None)
        env.update(TERM="xterm-256color", COLORTERM="truecolor", PYTHONUTF8="1", **(extra_env or {}))
        backend = WindowsPty if os.name == "nt" else PosixPty
        self.pty = backend(command, str(item.root), env, self.cols, self.rows)
        self.reader = threading.Thread(target=self._read, name="reader-pty-" + self.id, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while True:
                data = self.pty.read(CHUNK)
                if not data:
                    continue
                with self.lock:
                    self.history.append((self.seq, data))
                    self.seq += len(data)
                    while self.history and self.seq - self.history[0][0] > HISTORY_LIMIT:
                        start, removed = self.history.popleft()
                        self.base = start + len(removed)
        except (EOFError, OSError):
            pass
        except Exception as exc:
            if not self.stopping:
                self.error = str(exc)
        finally:
            self.alive = False
            if not self.stopping:
                self.dispose()

    def dispose(self):
        with self.cleanup_lock:
            if self.disposed:
                return
            self.disposed = True
            self.pty.close()

    def status(self):
        with self.lock:
            return dict(id=self.id, item=self.item.id, title=self.item.title, cwd=str(self.item.root),
                        command=self.command[0], alive=self.alive, seq=self.seq, base=self.base,
                        cols=self.cols, rows=self.rows, error=self.error)

    def output(self, after, limit=CHUNK):
        with self.lock:
            if after < self.base:
                raise ValueError("出力履歴の上限を超えました。端末に接続し直してください")
            pieces = []
            left = limit
            for start, data in self.history:
                if start + len(data) <= after:
                    continue
                part = data[max(0, after - start):][:left]
                pieces.append(part)
                left -= len(part)
                if not left:
                    break
            return "".join(pieces)

    def write(self, data):
        if not isinstance(data, str) or len(data) > 128 * 1024:
            raise ValueError("端末入力が不正です")
        with self.lock:
            if not self.alive or self.stopping:
                raise ValueError("端末は終了しています")
            self.pty.write(data)

    def resize(self, cols, rows):
        cols, rows = dimensions(cols, rows)
        with self.lock:
            if self.alive and (cols, rows) != (self.cols, self.rows):
                self.pty.resize(cols, rows)
                self.cols, self.rows = cols, rows

    def stop(self):
        with self.cleanup_lock:
            if self.stopping or self.disposed:
                return
            self.stopping = True
            # Only terminate the process tree created for this session; detached browser
            # clients never call stop, so refresh/navigation keeps the terminal alive.
            if self.pty.isalive():
                try:
                    self.pty.terminate()
                except OSError:
                    self.stopping = False
                    raise
            self.dispose()
        self.reader.join(timeout=2)
        self.alive = False


def inside_shell(command):
    """Start Claude inside the platform's shell, which stays open after Claude exits."""
    if os.name == "nt":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if shell:
            # The arguments travel in environment variables, so the multi-line context needs no shell quoting.
            script = "& " + " ".join(f"$env:READER_ARG{i}" for i in range(len(command)))
            return [shell, "-NoLogo", "-NoExit", "-Command", script], {f"READER_ARG{i}": arg for i, arg in enumerate(command)}
    else:
        shell = shutil.which("bash")
        if shell:
            # Bash runs the command from its startup file, so Claude is an ordinary job of that shell.
            return [shell, "--rcfile", str(BASHRC), "-i"], {"READER_COMMAND": shlex.join(command)}
    return command, {}


class Sessions:
    def __init__(self, store):
        self.store = store
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.by_item = {}
        self.closed = False

    def status(self, item_id):
        item = self.store.item(item_id)
        with self.lock:
            session = self.by_item.get(item.id)
            return dict(available=available(), token=self.token, session=session.status() if session else None)

    def start(self, request):
        if not available():
            raise ValueError("アプリの Python に requirements.txt の依存パッケージをインストールしてください（端末は Windows と Linux に対応）")
        item = self.store.item(request.get("item", ""))
        document = None
        if request.get("path"):
            owner, _, document = self.store.resolve(request["path"], editable=True)
            if owner.id != item.id:
                raise ValueError("開いている本のファイルを指定してください")
        with self.lock:
            if self.closed:
                raise ValueError("サーバーは終了しています")
            existing = self.by_item.get(item.id)
            if existing and existing.alive:
                return self.status(item.id)
            if existing:
                existing.stop()
            cfg = self.store.config
            command = list(cfg.terminal_command) or [cfg.claude]
            executable = shutil.which(command[0])
            if not executable:
                raise FileNotFoundError(f"端末のコマンドが見つかりません: {command[0]}")
            command[0] = executable
            extra_env = {}
            if not cfg.terminal_command:
                context = f"読書アプリの対象: {item.title}\n作業フォルダ: {item.root}\n"
                context += "\n".join(f"{role}: {item.directory(role)}" for role in item.folders)
                if document:
                    context += f"\n起動時に開いていたファイル: {document}\n開いているファイルは後から変わるため、ユーザーの指定を優先してください。"
                context += (f"\nブラウザで今開いているファイル・選択範囲・カードは {cfg.state / 'focus.json'} に随時書き出されます。"
                            "「ここ」「今開いているノート」のように言われたら、このファイルを読んでください。")
                command.extend(["--append-system-prompt", context])
                model = request.get("model", "")
                if model:
                    if model not in ("opus", "sonnet", "haiku"):
                        raise ValueError("モデル指定が不正です")
                    command.extend(["--model", model])
                command, extra_env = inside_shell(command)
            self.by_item[item.id] = Session(item, command, request.get("cols", 80), request.get("rows", 24), extra_env)
            return self.status(item.id)

    def find(self, session_id):
        with self.lock:
            for session in self.by_item.values():
                if secrets.compare_digest(session.id, str(session_id)):
                    return session
        raise FileNotFoundError("端末セッションが見つかりません")

    def close(self):
        with self.lock:
            self.closed = True
            for session in self.by_item.values():
                session.stop()


def serve_websocket(handler):
    """Adapt the existing HTTP server's accepted socket to simple-websocket."""
    from simple_websocket import Server, ConnectionClosed
    query = handler.query()
    manager = handler.server.terminals
    if not handler.same_origin() or not handler.headers.get("Origin") or not secrets.compare_digest(query.get("token", ""), manager.token):
        return handler.respond("この端末には接続できません", 403, "text/plain; charset=utf-8")
    if handler.command != "GET" or handler.headers.get("Upgrade", "").lower() != "websocket":
        raise ValueError("WebSocket で接続してください")
    session = manager.find(query.get("id", ""))
    after = int(query.get("after", "0"))
    status = session.status()
    reset = after < status["base"] or after > status["seq"] or after < 0
    cursor = status["base"] if reset else after
    # simple-websocket uses this conventional WSGI key to obtain a raw socket.
    environ = {"werkzeug.socket": handler.connection,
               **{"HTTP_" + key.upper().replace("-", "_"): value for key, value in handler.headers.items()}}
    handler.close_connection = True
    socket = Server.accept(environ, ping_interval=25, max_message_size=256 * 1024)
    acknowledged = cursor
    ack_time = time.monotonic()
    client_size = status["cols"], status["rows"]
    def send(value):
        socket.send(json.dumps(value, ensure_ascii=False))
    try:
        send(dict(t="ready", session=status, reset=reset, after=cursor))
        while socket.connected:
            size = session.cols, session.rows
            if size != client_size:
                send(dict(t="size", cols=size[0], rows=size[1]))
                client_size = size
            data = ""
            if cursor - acknowledged < WINDOW:
                data = session.output(cursor, min(CHUNK, WINDOW - cursor + acknowledged))
                if data:
                    if cursor == acknowledged:
                        ack_time = time.monotonic()
                    cursor += len(data)
                    send(dict(t="output", data=data, seq=cursor))
            if not session.alive and cursor >= session.status()["seq"] and acknowledged >= cursor:
                send(dict(t="exit", error=session.error))
                break
            message = socket.receive(timeout=0 if data else 0.03)
            if message is not None:
                value = json.loads(message)
                if not isinstance(value, dict):
                    raise ValueError("端末メッセージが不正です")
                kind = value.get("t")
                if kind == "input":
                    session.write(value.get("data"))
                elif kind == "resize":
                    session.resize(value.get("cols"), value.get("rows"))
                elif kind == "ack":
                    seq = value.get("seq")
                    if not isinstance(seq, int) or isinstance(seq, bool) or not acknowledged <= seq <= cursor:
                        raise ValueError("端末出力の受信位置が不正です")
                    acknowledged = seq
                    ack_time = time.monotonic()
                else:
                    raise ValueError("未対応の端末メッセージです")
            if cursor > acknowledged and time.monotonic() - ack_time > 30:
                raise ValueError("端末の描画を待機しています。接続し直してください")
    except ConnectionClosed:
        pass
    except (ValueError, OSError, EOFError) as exc:
        try:
            send(dict(t="error", text=str(exc)))
        except (ConnectionClosed, OSError):
            pass
    finally:
        if socket.connected:
            socket.close()
