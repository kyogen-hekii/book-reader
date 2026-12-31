#!/usr/bin/env python3
"""One entry point for the local reading application."""
import argparse
from datetime import datetime
import json
import html
import mimetypes
import os
import re
import shutil
import signal
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, quote, unquote, urlparse, urlencode

import assistant
import books
import cards
import config
import manage
import terminal
from storage import Conflict, EDITABLE, Store, reference_path


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, store):
        self.store = store
        self.terminals = terminal.Sessions(store)
        super().__init__(address, Handler)

    def server_bind(self):
        # HTTPServer would also look up this machine's name, which stalls startup while DNS is unreachable.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def server_close(self):
        self.terminals.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    @property
    def store(self):
        return self.server.store

    def respond(self, body, status=200, content_type="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def file(self, path):
        if not path.is_file():
            raise FileNotFoundError("ファイルが見つかりません")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if mime.startswith("text/") or mime == "application/javascript":
            mime += "; charset=utf-8"
        return self.respond(path.read_bytes(), content_type=mime)

    def guarded(self, method):
        try:
            if not self.store.config.local_only and self.trusted_host() is None:
                return self.respond("この宛先名では接続できません。設定ファイルの server.allowed_hosts に、URL のホスト名を追加してください",
                                    403, "text/plain; charset=utf-8")
            return method()
        except Conflict as exc:
            return self.respond({"error": "conflict", "mtime": exc.mtime}, 409)
        except FileNotFoundError as exc:
            return self.respond(str(exc), 404, "text/plain; charset=utf-8")
        except (ValueError, KeyError, TypeError) as exc:
            return self.respond(str(exc), 400, "text/plain; charset=utf-8")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            return self.respond(str(exc), 500, "text/plain; charset=utf-8")

    def do_GET(self):
        self.guarded(self.get)

    def do_HEAD(self):
        self.guarded(self.get)

    def do_PUT(self):
        self.guarded(self.put)

    def do_POST(self):
        self.guarded(self.post)

    def query(self):
        return {key: value[0] for key, value in parse_qs(urlparse(self.path).query).items()}

    def selected(self):
        item_id = self.query().get("item")
        return [self.store.item(item_id)] if item_id else self.store.items()

    def get(self):
        route = unquote(urlparse(self.path).path).rstrip("/") or "/"
        pages = {"/": "library.html", "/viewer": "viewer.html", "/notes": "notes.html", "/cards": "cards.html",
                 "/manage": "manage.html"}
        if route == "/favicon.ico":
            return self.respond(b"", 204, "image/x-icon")
        if route in pages:
            return self.file(config.APP_DIR / "web" / pages[route])
        if route.startswith("/assets/"):
            name = self.store.safe_name(route[len("/assets/"):])
            base = (config.APP_DIR / "web").resolve()
            path = (base / name).resolve()
            if not path.is_relative_to(base):
                raise ValueError("不正なパスです")
            return self.file(path)
        if route.startswith("/files/"):
            _, _, path = self.store.resolve(route[len("/files/"):])
            return self.file(path)
        q = self.query()
        if route == "/api/terminal/ws":
            return terminal.serve_websocket(self)
        if route == "/api/terminal":
            if not self.same_origin():
                return self.respond("このオリジンからは受け付けません", 403)
            return self.respond(self.server.terminals.status(q.get("item", "")))
        if route == "/api/terminal/context":
            if not self.same_origin():
                return self.respond("このオリジンからは受け付けません", 403)
            item, _, document = self.store.resolve(q.get("path", ""), editable=True)
            return self.respond({"item": item.id, "file": document.relative_to(item.root).as_posix()})
        if route == "/api/items":
            return self.respond({"items": self.store.catalog()})
        if route == "/api/manage":
            return self.respond(manage.table(self.store))
        if route == "/api/health":
            return self.respond({"ok": True, "claude": bool(shutil.which(self.store.config.claude)),
                                 "chromium": bool(cards.find_chrome(self.store.config.chromium))})
        if route == "/api/book":
            item = self.store.item(q.get("item", ""))
            data = books.load_book(item.directory("body"), item.title,
                                   lambda path, src: self.store.asset_url(item, path, src))
            data["item"] = item.id
            return self.respond(data)
        if route == "/api/notes":
            return self.respond({"books": [{"book": item.title, "item": item.id,
                                           "dir": item.token("notes"), "files": self.store.files(item, "notes")}
                                          for item in self.selected()]})
        if route == "/api/cardfiles":
            result = []
            for item in self.selected():
                chapters = sorted({name.removesuffix(".md") for role in ("notes", "body")
                                   for name in self.store.files(item, role)})
                result.append({"book": item.title, "item": item.id, "dir": item.token("cards"),
                               "files": self.store.files(item, "cards"), "notes": chapters})
            return self.respond({"books": result})
        if route == "/api/file":
            token = q.get("path", "")
            doc = self.store.document(token, cards.card_file_template)
            if "stat" in q:
                doc = {"mtime": doc["mtime"]}
            return self.respond(doc)
        if route == "/api/figures":
            item, _, document = self.store.resolve(q.get("path", ""), editable=True)
            directory = item.directory("figures")
            files = self.store.files(item, "figures", images=True)
            relative = {name: Path(os.path.relpath(directory / name, document.parent)).as_posix() for name in files}
            return self.respond({"dir": item.token("figures"), "files": files, "relative": relative})
        if route == "/api/asset":
            item, _, document = self.store.resolve(q.get("path", ""), editable=True)
            src = urlparse(q.get("src", ""))
            if src.scheme or src.netloc:
                raise ValueError("ローカルの参照を指定してください")
            token = self.store.asset_token(item, reference_path(document.parent, src.path))
            _, _, asset = self.store.resolve(token)
            return self.file(asset)
        if route in ("/api/fig", "/api/figinfo"):
            params = cards.fig_params(parse_qs(urlparse(self.path).query))
            result = cards.fig_png(params, self.store) if route == "/api/fig" else cards.fig_info(params, self.store)
            if not result:
                raise FileNotFoundError("図が見つかりません")
            return self.file(result) if isinstance(result, Path) else self.respond(result)
        raise FileNotFoundError("未対応のパスです")

    def trusted_host(self):
        """The Host this request was sent to, or None when it does not name this server."""
        host = urlparse("http://" + self.headers.get("Host", ""))
        if (host.port or 80) != self.server.server_port or not self.store.config.accepts_host(host.hostname):
            return None
        return host.hostname

    def same_origin(self):
        host = self.trusted_host()
        if host is None:
            return False
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlparse(origin)
            same_host = parsed.hostname == host or (host in config.LOOPBACK and parsed.hostname in config.LOOPBACK)
            return parsed.scheme == "http" and same_host and (parsed.port or 80) == self.server.server_port
        return self.headers.get("Sec-Fetch-Site") not in ("cross-site",)

    def body(self):
        if not self.same_origin():
            self.respond("このオリジンからは受け付けません", 403, "text/plain; charset=utf-8")
            return None
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= 16 * 1024 * 1024:
            raise ValueError("リクエストの大きさが不正です")
        value = json.loads(self.rfile.read(size).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSON オブジェクトを指定してください")
        return value

    def put(self):
        route = unquote(urlparse(self.path).path)
        request = self.body()
        if request is None:
            return
        if route == "/api/file":
            token = self.query().get("path", "")
            _, _, path = self.store.resolve(token, editable=True)
            mtime = self.store.save(token, request["text"], request.get("mtime"),
                                    create=bool(request.get("create")), force=request.get("mtime", "missing") is None)
            return self.respond({"ok": True, "mtime": mtime})
        if route.startswith("/api/chapter/"):
            item = self.store.item(self.query().get("item", ""))
            name = self.store.safe_name(route[len("/api/chapter/"):]) + ".md"
            token = item.token("body", name)
            # Display URLs never enter the saved Markdown.
            text = books.blocks_to_md(request["meta"], request["blocks"])
            mtime = self.store.save(token, text, request.get("mtime"))
            return self.respond({"ok": True, "mtime": mtime})
        if route == "/api/manage":
            mtime = manage.save(self.store, request.get("title"), request.get("fields"), request.get("mtime"))
            return self.respond({"ok": True, "mtime": mtime})
        raise FileNotFoundError("未対応のパスです")

    def post(self):
        request = self.body()
        if request is None:
            return
        route = unquote(urlparse(self.path).path)
        if route == "/api/terminal/start":
            return self.respond(self.server.terminals.start(request))
        if route == "/api/terminal/stop":
            self.server.terminals.find(request.get("id", "")).stop()
            return self.respond({"ok": True})
        if route == "/api/file":
            item = self.store.item(request.get("item", ""))
            role = request.get("kind", "notes")
            if role not in EDITABLE:
                raise ValueError("この種類は編集できません")
            name = self.store.safe_name(str(request.get("name", "")).strip())
            if not name.endswith(".md"):
                name += ".md"
            token = item.token(role, name)
            template = cards.card_file_template(Path(name).stem) if role == "cards" else "# " + Path(name).stem + "\n\n"
            mtime = self.store.save(token, request.get("text", template), create=True)
            return self.respond({"path": token, "mtime": mtime})
        if route == "/api/card-append":
            source_token = request.get("note", "")
            item, role, source_path = self.store.resolve(source_token, editable=True)
            if role not in ("body", "notes") or not source_path.is_file():
                raise ValueError("本文かノートを指定してください")
            rel = source_path.relative_to(item.directory(role)).as_posix()
            token = item.token("cards", rel)
            _, _, destination = self.store.resolve(token, editable=True)
            body = self.rebase_images(request.get("body", ""), source_path, destination)
            start, end = int(request.get("start", 1)), int(request.get("end", 1))
            source = source_path.relative_to(item.root).as_posix() + f"#L{start}-{end}"
            cid = cards.append_card(self.store, token, request.get("title", ""), body, source)
            return self.respond({"path": token, "id": cid})
        if route in ("/api/pdf", "/api/apkg"):
            item, role, document = self.store.resolve(request.get("path", ""), editable=True)
            if role != "cards" or not document.is_file():
                raise ValueError("保存済みのカードを指定してください")
            relative = document.relative_to(item.directory("cards")).with_suffix("").as_posix()
            if route == "/api/pdf":
                layout = request.get("layout", "a4")
                if layout not in ("a4", "single"):
                    raise ValueError("レイアウトが不正です")
                filename = f"pdf/{relative}-{layout}.pdf"
                url = f"http://{self.store.config.self_host}:{self.server.server_port}/cards?" + urlencode({
                    "print": request["path"], "layout": layout, "frame": int(bool(request.get("frame")))})
                cards.print_pdf(url, item.directory("exports") / filename, self.store.config.chromium)
                stats = {}
            else:
                if not isinstance(request.get("cards"), list) or not request["cards"]:
                    raise ValueError("書き出すカードがありません")
                filename = f"anki/{relative}.apkg"
                stats = cards.build_apkg(request.get("deck") or item.title, request["cards"],
                                         item.directory("exports") / filename, self.store)
            return self.respond({"file": item.token("exports", filename), **stats})
        if route == "/api/ask":
            return self.ask(request)
        if route == "/api/focus":
            return self.focus(request)
        raise FileNotFoundError("未対応のパスです")

    def focus(self, request):
        """Write what the browser shows, so Claude in any terminal can read it from a file."""
        view = request.get("view")
        if view not in ("viewer", "notes", "cards"):
            raise ValueError("画面の種類が不正です")
        item, _, path = self.store.resolve(request.get("path", ""), editable=True)
        state = {"updated": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "view": view, "book": item.title, "file": str(path),
                 "relative": path.relative_to(item.root).as_posix()}
        def plain(value):
            return value[:20000] if isinstance(value, str) else value
        for key in ("chapter", "reading"):
            if isinstance(request.get(key), str):
                state[key] = plain(request[key])
        for key, fields in (("card", ("id", "title", "start", "end")), ("selection", ("start", "end", "text"))):
            value = request.get(key)
            if isinstance(value, dict):
                state[key] = {k: plain(v) for k, v in value.items()
                              if k in fields and (isinstance(v, str) or type(v) is int)}
        self.store.write_state("focus.json", json.dumps(state, ensure_ascii=False, indent=1) + "\n")
        return self.respond({"ok": True})

    @staticmethod
    def rebase_images(text: str, source: Path, destination: Path) -> str:
        def rebase(src):
            parsed = urlparse(src)
            if parsed.scheme or parsed.netloc or src.startswith(("/", "#")):
                return src
            resolved = reference_path(source.parent, parsed.path)
            relative = Path(os.path.relpath(resolved, destination.parent)).as_posix()
            relative = quote(relative, safe="/._-")
            return relative + ("?" + parsed.query if parsed.query else "") + ("#" + parsed.fragment if parsed.fragment else "")
        text = re.sub(r"(!\[[^\]]*\]\()([^\s)]+)(\))",
                      lambda match: match.group(1) + rebase(match.group(2)) + match.group(3), text)
        return re.sub(r'''(<(?:img|source)\b[^>]*?\bsrc\s*=\s*)(["'])(.*?)\2''',
                      lambda match: match.group(1) + match.group(2) + html.escape(rebase(html.unescape(match.group(3))), quote=True) + match.group(2),
                      text, flags=re.I | re.S)

    def ask(self, request):
        process, errors = assistant.start(self.store, request)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        def send(value):
            self.wfile.write((json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()
        try:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for value in assistant.simplify(event):
                    send(value)
            process.wait()
            if process.returncode:
                errors.seek(0)
                send({"t": "error", "text": errors.read()[-800:] or f"Claude が終了コード {process.returncode} で終了しました"})
        except (BrokenPipeError, ConnectionResetError):
            process.kill()
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
            errors.close()

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/terminal/ws") and args:
            args = ("GET /api/terminal/ws HTTP/1.1",) + args[1:]
        if self.command != "GET" or (len(args) > 1 and str(args[1]) != "200"):
            super().log_message(fmt, *args)


def main():
    parser = argparse.ArgumentParser(description="本文・ノート・カードを扱うローカル読書アプリ")
    parser.add_argument("--config", type=Path, help="設定ファイル（既定: アプリの config.toml）")
    parser.add_argument("--port", type=int, help="設定のポートを今回だけ上書き")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("check", help="設定・対象・外部コマンドの確認")
    convert = sub.add_parser("convert", help="設定された原文を本文 Markdown に変換")
    convert.add_argument("--item", required=True)
    convert.add_argument("--only", default="")
    convert.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        cfg = config.load(args.config)
        store = Store(cfg)
        if args.command == "check":
            print(f"設定: {cfg.path}")
            for library in cfg.libraries:
                print(f"{library.id}: {library.path} ({'存在' if library.path.is_dir() else '未作成'})")
            for place in cfg.staging:
                print(f"{place.id}（管理表のみ）: {place.path} ({'存在' if place.path.is_dir() else '未作成'})")
            print(f"管理表: {cfg.manage_file}")
            for item in store.catalog():
                print(item["id"], item["counts"])
            print("Claude:", shutil.which(cfg.claude) or "未検出")
            print(f"端末 ({terminal.BACKEND}):", "利用可能" if terminal.available() else "未対応 / 依存パッケージなし")
            print("Chromium:", cards.find_chrome(cfg.chromium) or "未検出")
            return
        if args.command == "convert":
            books.convert(store, args.item, args.only, args.force)
            return
        # systemd and kill send SIGTERM; stop as Ctrl+C does, closing the terminals.
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        server = Server((cfg.host, args.port if args.port is not None else cfg.port), store)
        local = "localhost" if cfg.self_host == "127.0.0.1" else cfg.self_host
        print(f"読書アプリ: http://{local}:{server.server_port}/", flush=True)
        if cfg.host == "0.0.0.0":
            print(f"他の端末から: http://{socket.gethostname().lower()}:{server.server_port}/"
                  "（認証はありません。このポートに届く人は端末も操作できます）", flush=True)
        print("Ctrl-C で停止", flush=True)
        try:
            server.serve_forever()
        finally:
            server.server_close()
    except KeyboardInterrupt:
        print("\n停止しました")
    except Exception as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
