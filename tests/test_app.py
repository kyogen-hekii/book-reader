"""Integration checks for configured folders and shared file operations."""
import contextlib
import io
import json
import os
import signal
import socket
import sqlite3
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
import app
import assistant
import books
import cards
import config
from storage import Store, reference_path


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="reader-test-")
        self.root = Path(self.temporary.name)
        self.library = self.root / "outside-library"
        self.item_root = self.library / "日本語の本"
        for folder in ("chapters", "study/memos", "study/cards", "assets/images", "source", "output"):
            (self.item_root / folder).mkdir(parents=True)
        (self.library / "empty").mkdir()
        Image.new("RGB", (40, 30), "white").save(self.item_root / "assets/images/図 1.png")
        self.source = self.item_root / "study/memos/01.md"
        self.source.write_text("# ノート\n\n![図](../../assets/images/図%201.png)\n\n本文です。\n", encoding="utf-8")
        (self.item_root / "chapters/01.md").write_text("---\ntitle: 章\n---\n\n![図](../assets/images/図%201.png)\n\n本文です。\n", encoding="utf-8")
        self.cfg_path = self.root / "config/settings.toml"
        self.cfg_path.parent.mkdir()
        self.cfg_path.write_text('''[server]
port = 0
[[libraries]]
id = "external"
path = "../outside-library"
[folders]
body = "chapters"
notes = "study/memos"
cards = "study/cards"
figures = "assets/images"
originals = "source"
exports = "output"
[overrides."external/empty"]
notes = "different-notes"
[manage]
file = "../manage/管理表.json"
materials = ["pdf", "capture"]
[[manage.staging]]
id = "raw"
path = "../raw"
[runtime]
path = "state"
''', encoding="utf-8")
        for name in ("日本語の本/capture/0001.png", "未処理の本/pdf/01.pdf", "未処理の本/pdf/.hidden/x.pdf"):
            (self.root / "raw" / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / "raw" / name).write_bytes(b"x")
        self.manage_file = self.root / "manage/管理表.json"
        self.store = Store(config.load(self.cfg_path))
        self.server = app.Server(("127.0.0.1", 0), self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.item_id = "external/日本語の本"
        self.token = self.item_id + "/notes/01.md"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temporary.cleanup()

    def request(self, route, method="GET", payload=None, headers=None):
        headers = {"Content-Type": "application/json", **(headers or {})}
        req = Request(self.base + quote(route, safe="/%?=&"),
                      data=None if payload is None else json.dumps(payload).encode(), method=method, headers=headers)
        try:
            response = urlopen(req, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            body = response.read()
            if response.headers.get_content_type() == "application/json":
                body = json.loads(body)
            return response.status, body

    def test_all_pages_and_empty_collection(self):
        for route in ("/", "/viewer", "/notes/", "/cards", "/assets/common.js"):
            self.assertEqual(self.request(route)[0], 200)
        status, data = self.request("/api/items")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(next(x for x in data["items"] if x["id"] == self.item_id)["counts"]["notes"], 1)
        self.assertEqual(self.request("/api/book?" + urlencode({"item": "external/empty"}))[1]["chapters"], [])

    def test_manage_table_merges_places_and_saves_hand_entered_fields(self):
        self.assertEqual(self.request("/manage")[0], 200)
        status, data = self.request("/api/manage")
        self.assertEqual(status, 200)
        self.assertEqual(len(self.request("/api/items")[1]["items"]), 2)
        rows = {row["title"]: row for row in data["rows"]}
        both, raw = rows["日本語の本"], rows["未処理の本"]
        self.assertEqual((both["places"], both["item"], both["auto"]), (["external", "raw"], self.item_id, "OCR済み"))
        self.assertEqual((both["counts"]["notes"], both["counts"]["capture"], both["detail"]["raw"]["capture"]), (1, 1, 1))
        self.assertEqual((raw["places"], raw["item"], raw["auto"], raw["counts"]["pdf"]), (["raw"], None, "OCR待ち", 1))
        self.assertIsNone(data["mtime"])
        fields = {"status": "OCR中", "priority": "高", "memo": " 先に読む "}
        status, saved = self.request("/api/manage", "PUT", {"title": "未処理の本", "fields": fields, "mtime": None})
        self.assertEqual(status, 200)
        self.assertEqual(self.request("/api/manage", "PUT", {"title": "未処理の本", "fields": fields, "mtime": None})[0], 409)
        stored = json.loads(self.manage_file.read_text(encoding="utf-8"))["books"]["未処理の本"]
        self.assertEqual((stored["status"], stored["priority"], stored["memo"]), ("OCR中", "高", "先に読む"))
        for bad in ({"title": "ない本", "fields": fields}, {"title": "未処理の本", "fields": {**fields, "status": "不明"}},
                    {"title": "未処理の本", "fields": {**fields, "extra": "x"}}):
            self.assertEqual(self.request("/api/manage", "PUT", {**bad, "mtime": saved["mtime"]})[0], 400)
        self.assertEqual(self.request("/api/manage", "PUT", {"title": "未処理の本", "fields": fields, "mtime": saved["mtime"]},
                                      {"Origin": "https://example.com"})[0], 403)
        # A renamed folder keeps its row until the entry is cleared.
        (self.root / "raw/未処理の本").rename(self.root / "raw/改名した本")
        rows = {row["title"]: row for row in self.request("/api/manage")[1]["rows"]}
        self.assertEqual((rows["未処理の本"]["places"], rows["未処理の本"]["status"]), ([], "OCR中"))
        cleared = {"status": "", "priority": "", "memo": ""}
        self.assertEqual(self.request("/api/manage", "PUT", {"title": "未処理の本", "fields": cleared, "mtime": saved["mtime"]})[0], 200)
        self.assertNotIn("未処理の本", {row["title"] for row in self.request("/api/manage")[1]["rows"]})
        self.assertEqual(len(list((self.store.config.state / "backups").rglob("管理表.json"))), 1)

    def test_staging_ids_must_not_reuse_library_ids(self):
        text = self.cfg_path.read_text(encoding="utf-8").replace('id = "raw"', 'id = "external"')
        self.cfg_path.write_text(text, encoding="utf-8")
        with self.assertRaises(ValueError):
            config.load(self.cfg_path)

    def test_configuration_is_independent_of_cwd(self):
        previous = Path.cwd()
        try:
            os.chdir(self.root / "config")
            store = Store(config.load(self.cfg_path))
            self.assertEqual(store.item(self.item_id).directory("notes"), self.source.parent)
        finally:
            os.chdir(previous)

    def test_saved_notes_conflicts_and_initial_backup(self):
        url = "/api/file?" + urlencode({"path": self.token})
        _, before = self.request(url)
        status, saved = self.request(url, "PUT", {"text": "edited", "mtime": before["mtime"]})
        self.assertEqual(status, 200)
        self.assertEqual(self.source.read_text(encoding="utf-8"), "edited")
        self.assertEqual(self.request(url, "PUT", {"text": "stale", "mtime": before["mtime"]})[0], 409)
        self.assertEqual(self.request(url, "PUT", {"text": "missing mtime"})[0], 409)
        self.assertEqual(self.request(url, "PUT", {"text": "second", "mtime": saved["mtime"]})[0], 200)
        backups = list((self.store.config.state / "backups").rglob("01.md"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), before["text"])

    def test_create_files_when_directories_do_not_exist(self):
        status, data = self.request("/api/file", "POST", {"item": "external/empty", "name": "思考", "kind": "notes"})
        self.assertEqual(status, 200)
        self.assertTrue((self.library / "empty/different-notes/思考.md").exists())
        self.assertEqual(self.request("/api/file", "POST", {"item": "external/empty", "name": "思考", "kind": "notes"})[0], 409)
        status, data = self.request("/api/file", "POST", {"item": "external/empty", "name": "まとめ", "kind": "cards"})
        self.assertEqual(status, 200)
        self.assertIn("size: A6", self.request("/api/file?" + urlencode({"path": data["path"]}))[1]["text"])

    def test_card_append_rebases_images_and_preserves_source(self):
        status, data = self.request("/api/card-append", "POST", {
            "note": self.token, "title": "要点", "start": 3, "end": 5,
            "body": "![図](../../assets/images/図%201.png)\n\n要点。"})
        self.assertEqual(status, 200)
        _, doc = self.request("/api/file?" + urlencode({"path": data["path"]}))
        self.assertIn("source: study/memos/01.md#L3-5", doc["text"])
        self.assertIn("../../assets/images/", doc["text"])
        self.assertIn(data["id"], doc["text"])
        url = "/api/fig?" + urlencode({"path": data["path"], "src": "../../assets/images/図%201.png", "trim": "0"})
        self.assertEqual(self.request(url)[0], 200)

    def test_viewer_saves_relative_image_source_and_checks_conflicts(self):
        _, book = self.request("/api/book?" + urlencode({"item": self.item_id}))
        chapter = book["chapters"][0]
        figure = next(block for block in chapter["blocks"] if block["type"] == "figure")
        self.assertEqual(figure["src"], "../assets/images/図%201.png")
        self.assertTrue(figure["url"].startswith("/files/external/"))
        self.assertEqual(self.request(figure["url"])[0], 200)
        chapter["blocks"][-1]["text"] = "変更後の本文。"
        url = "/api/chapter/01?" + urlencode({"item": self.item_id})
        self.assertEqual(self.request(url, "PUT", chapter)[0], 200)
        saved = (self.item_root / "chapters/01.md").read_text(encoding="utf-8")
        self.assertIn("../assets/images/図%201.png", saved)
        self.assertNotIn("/files/", saved)
        self.assertEqual(self.request(url, "PUT", chapter)[0], 409)

    def test_viewer_resolves_bracketed_and_linked_images_without_front_matter(self):
        image = "<../assets/images/図 1.png>"
        text = (f"![]({image})\n\n[![]({image})]({image})\n\n"
                f"![]({image})\n[![アイコン]({image})]({image})\n\n"
                "![空白を含む名前](../assets/images/図 1.png)\n\n本文です。\n")
        (self.item_root / "chapters/02.md").write_text(text, encoding="utf-8")
        _, book = self.request("/api/book?" + urlencode({"item": self.item_id}))
        chapter = next(c for c in book["chapters"] if c["id"] == "02")
        self.assertEqual([b["type"] for b in chapter["blocks"]], ["figure", "link", "figure", "link", "figure", "para"])
        for block in chapter["blocks"][:5]:
            self.assertEqual(self.request(block["url"])[0], 200)
        self.assertEqual(chapter["blocks"][0]["src"], image)
        self.assertEqual(self.request(chapter["blocks"][1]["link"])[0], 200)
        url = "/api/chapter/02?" + urlencode({"item": self.item_id})
        self.assertEqual(self.request(url, "PUT", chapter)[0], 200)
        saved = (self.item_root / "chapters/02.md").read_text(encoding="utf-8")
        self.assertFalse(saved.startswith("---"))
        self.assertIn(f"[![アイコン]({image})]({image})", saved)
        self.assertEqual(books.blocks_to_md(*books.parse_md(saved)), saved)

    def test_html_blocks_and_code_survive_viewer_save(self):
        markup = ('<div style="color:#c2613c">\n<p>HTMLの<span>重要</span>な本文です。</p>\n\n'
                  '<details open><summary>詳細</summary>\n\n<p>空行を含む内容。</p>\n</details>\n'
                  '<img src="../assets/images/図%201.png">\n</div>')
        code = '```html\n<div>HTMLの例</div>\n\n<span>これはコード。</span>\n```'
        original = '# HTMLの章\n\n' + markup + '\n\n' + code + '\n\n通常の本文。\n'
        (self.item_root / 'chapters/html.md').write_text(original, encoding='utf-8')
        _, book = self.request('/api/book?' + urlencode({'item': self.item_id}))
        chapter = next(c for c in book['chapters'] if c['id'] == 'html')
        self.assertEqual([b['type'] for b in chapter['blocks']], ['heading', 'html', 'markdown', 'para'])
        self.assertEqual(chapter['blocks'][1]['text'], markup)
        self.assertEqual(chapter['blocks'][2]['text'], code)
        self.assertEqual(self.request('/api/chapter/html?' + urlencode({'item': self.item_id}), 'PUT', chapter)[0], 200)
        self.assertEqual((self.item_root / 'chapters/html.md').read_text(encoding='utf-8'), original)
        rebased = app.Handler.rebase_images('<img src="../assets/images/図%201.png" width="40">',
                                         self.item_root / 'chapters/html.md', self.item_root / 'study/cards/html.md')
        self.assertIn('src="' + quote('../../assets/images/図 1.png', safe='/._-') + '"', rebased)

    def test_anki_html_images_and_title_are_portable(self):
        self.request('/api/file', 'POST', {'item': self.item_id, 'kind': 'cards', 'name': 'html'})
        token = self.item_id + '/cards/html.md'
        asset_url = '/api/asset?' + urlencode({'path': token, 'src': '../../assets/images/図%201.png'})
        status, data = self.request('/api/apkg', 'POST', {'path': token, 'cards': [{
            'id': 'html-card', 'title': '<em>重要</em>', 'title_html': '<em>重要</em>',
            'html': f'<div style="color:red"><img src="{asset_url}">本文</div>', 'tags': [], 'source': '',
        }]})
        self.assertEqual(status, 200)
        self.assertEqual(data['media'], 1)
        _, package = self.request('/files/' + data['file'])
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            database = self.root / 'html-anki.sqlite'
            database.write_bytes(archive.read('collection.anki2'))
            with contextlib.closing(sqlite3.connect(database)) as connection:
                fields = connection.execute('SELECT flds FROM notes').fetchone()[0]
            self.assertIn('<em>重要</em>', fields)
            self.assertIn('style="color:red"', fields)
            self.assertNotIn('/api/asset', fields)
            self.assertIn(next(iter(json.loads(archive.read('media')).values())), fields)

    def test_focus_is_written_for_terminal_readers(self):
        payload = {"view": "notes", "path": self.token,
                   "selection": {"start": 5, "end": 5, "text": "本文です。", "extra": "x"}}
        self.assertEqual(self.request("/api/focus", "POST", payload)[0], 200)
        focus = json.loads((self.store.config.state / "focus.json").read_text(encoding="utf-8"))
        self.assertEqual((focus["view"], focus["book"]), ("notes", "日本語の本"))
        self.assertEqual(focus["file"], str(self.source.resolve()))
        self.assertEqual(focus["relative"], "study/memos/01.md")
        self.assertEqual(focus["selection"], {"start": 5, "end": 5, "text": "本文です。"})
        self.assertEqual(self.request("/api/focus", "POST", {**payload, "view": "other"})[0], 400)
        self.assertEqual(self.request("/api/focus", "POST", {**payload, "path": self.item_id + "/notes/../x.md"})[0], 400)
        self.assertEqual(self.request("/api/focus", "POST", payload, {"Origin": "https://example.com"})[0], 403)

    def test_figures_and_raw_asset_use_configured_folder(self):
        _, figures = self.request("/api/figures?" + urlencode({"path": self.token}))
        self.assertEqual(figures["dir"], self.item_id + "/figures")
        self.assertEqual(figures["relative"]["図 1.png"], "../../assets/images/図 1.png")
        query = urlencode({"path": self.token, "src": "../../assets/images/図%201.png", "trim": "0"})
        self.assertEqual(self.request("/api/figinfo?" + query)[1]["w"], 40)
        self.assertEqual(self.request("/api/asset?" + query)[0], 200)

    def test_traversal_and_cross_origin_are_rejected(self):
        for name in ("../outside", "a/../../bad", "a\\bad", "/absolute", ".hidden"):
            self.assertEqual(self.request("/api/file", "POST", {"item": self.item_id, "kind": "notes", "name": name})[0], 400)
        url = "/api/file?" + urlencode({"path": self.token})
        self.assertEqual(self.request(url, "PUT", {"text": "bad", "mtime": None}, {"Origin": "https://example.com"})[0], 403)
        self.assertEqual(self.request(url, "PUT", {"text": "bad", "mtime": None}, {"Origin": "http://localhost:999"})[0], 403)
        self.assertEqual(self.request("/files/" + self.item_id + "/notes/../../config.toml")[0], 400)
        self.assertEqual(self.request("/files/external/missing/notes/01.md")[0], 404)

    def test_anki_exports_include_images_and_cloze(self):
        self.request("/api/file", "POST", {"item": self.item_id, "kind": "cards", "name": "anki"})
        token = self.item_id + "/cards/anki.md"
        figure_url = "/api/fig?" + urlencode({"path": token, "src": "../../assets/images/図%201.png", "trim": "0"})
        payload = {"path": token, "deck": "test", "cards": [
            {"id": "basic-id", "title": "要点", "html": f'<img src="{figure_url}">説明', "tags": [], "source": "notes/01.md"},
            {"id": "cloze-id", "title": "穴埋め", "html": "{{c1::重要}}", "tags": [], "source": ""}]}
        status, data = self.request("/api/apkg", "POST", payload)
        self.assertEqual(status, 200)
        self.assertEqual((data["basic"], data["cloze"], data["media"]), (1, 1, 1))
        status, package = self.request("/files/" + data["file"])
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            self.assertIn("collection.anki2", archive.namelist())
            self.assertTrue(json.loads(archive.read("media")))

    def test_original_conversion_uses_configured_folders(self):
        src = self.item_root / "source/02.txt"
        src.write_text("第2章 新しい章\n\n本文です。\n", encoding="utf-8")
        books.convert(self.store, self.item_id)
        self.assertTrue((self.item_root / "chapters/02.md").is_file())
        with self.assertRaises(ValueError):
            books.convert(self.store, self.item_id)
        self.assertEqual(self.source.read_text(encoding="utf-8").splitlines()[0], "# ノート")

    def test_conversion_reports_missing_figures(self):
        (self.item_root / "source/03.txt").write_text("第3章 図の章\n\n〔図3.1 未抽出の図〕説明文です。\n", encoding="utf-8")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            books.convert(self.store, self.item_id, only="03")
        self.assertIn("図3.1", errors.getvalue())
        converted = (self.item_root / "chapters/03.md").read_text(encoding="utf-8")
        self.assertIn("![図3.1 未抽出の図](#)\n\n> 説明文です。", converted)

    def test_references_written_on_windows_resolve(self):
        for reference in ("..\\..\\assets\\images\\図%201.png", "../../Assets/images/図%201.PNG"):
            query = urlencode({"path": self.token, "src": reference, "trim": "0"})
            for route in ("/api/asset?", "/api/figinfo?"):
                self.assertEqual(self.request(route + query)[0], 200, reference)
            url = self.store.asset_url(self.store.item(self.item_id), self.source, reference)
            self.assertEqual(self.request(url)[0], 200, reference)
        outside = urlencode({"path": self.token, "src": "..\\..\\..\\..\\config\\settings.toml"})
        self.assertEqual(self.request("/api/asset?" + outside)[0], 400)

    def test_exact_name_is_preferred_over_other_letter_case(self):
        (self.root / "A.txt").write_text("upper", encoding="utf-8")
        (self.root / "a.txt").write_text("lower", encoding="utf-8")
        if len(list(self.root.glob("*.txt"))) < 2:
            self.skipTest("Case-insensitive file system")
        self.assertEqual(reference_path(self.root, "a.txt").read_text(encoding="utf-8"), "lower")
        self.assertEqual(reference_path(self.root, "A.txt").read_text(encoding="utf-8"), "upper")

    def test_child_claude_does_not_inherit_parent_session(self):
        markers = {"CLAUDECODE": "1", "CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_SSE_PORT": "1234"}
        with patch.dict(os.environ, {**markers, "CLAUDE_CODE_GIT_BASH_PATH": "bash.exe"}):
            env = assistant.child_env()
        self.assertFalse(markers.keys() & env.keys())
        self.assertEqual(env["CLAUDE_CODE_GIT_BASH_PATH"], "bash.exe")

    def test_assistant_context_and_stream_without_requesting_inference(self):
        mock_process = MagicMock()
        with patch("assistant.shutil.which", return_value="claude.exe"), patch("assistant.subprocess.Popen", return_value=mock_process) as run:
            process, errors = assistant.start(self.store, {"path": self.token, "prompt": "要約", "mode": "card"})
            command = run.call_args.args[0]
            self.assertIn(str(self.source.parent), command[-1])
            self.assertEqual(run.call_args.kwargs["cwd"], self.item_root)
            self.assertIn("Read,Grep,Glob", command)
            errors.close()
        event = {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "回答"}}}
        self.assertEqual(assistant.simplify(event), [{"t": "text", "text": "回答"}])


class DeploymentTests(unittest.TestCase):
    """Serving other devices, and running as a service."""
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="reader-deploy-")
        self.root = Path(self.temporary.name)
        (self.root / "library/本/notes").mkdir(parents=True)
        (self.root / "library/本/notes/01.md").write_text("# ノート\n", encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def config(self, server=""):
        path = self.root / "config.toml"
        path.write_text(f'[server]\nport = 0\n{server}\n[[libraries]]\nid = "books"\npath = "library"\n'
                        '[runtime]\npath = "state"\n', encoding="utf-8")
        return path

    def test_only_loopback_is_served_unless_configured(self):
        cfg = config.load(self.config())
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertTrue(cfg.accepts_host("localhost"))
        for name in ("192.168.1.5", socket.gethostname(), "example.com", "", None):
            self.assertFalse(cfg.accepts_host(name), name)
        for server in ('host = "example.com"', 'host = "::"', 'host = ""', 'allowed_hosts = "name"',
                       'allowed_hosts = ["http://name:8010/"]'):
            with self.assertRaises(ValueError, msg=server):
                config.load(self.config(server))

    def test_other_devices_reach_known_names_only(self):
        cfg = config.load(self.config('host = "0.0.0.0"\nallowed_hosts = ["Reader.example.ts.net"]'))
        server = app.Server(("127.0.0.1", 0), Store(cfg))  # The checks follow cfg.host; do not expose the test.
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_port

        def request(host, route="/api/items", payload=None, **headers):
            req = Request(f"http://127.0.0.1:{port}{route}", data=None if payload is None else json.dumps(payload).encode(),
                          headers={"Host": host, "Content-Type": "application/json", **headers})
            try:
                response = urlopen(req, timeout=10)
            except HTTPError as exc:
                response = exc
            with response:
                return response.status

        try:
            machine = socket.gethostname().lower()
            hosts = ["localhost", "100.64.0.7", "192.168.1.5", machine, machine.upper(), "reader.example.ts.net"]
            payload = {"view": "notes", "path": "books/本/notes/01.md"}
            for host in hosts:
                address = f"{host}:{port}"
                self.assertEqual(request(address, "/"), 200, host)
                self.assertEqual(request(address, "/api/focus", payload, Origin=f"http://{host.lower()}:{port}"), 200, host)
                for origin in ("http://evil.example", f"http://evil.example:{port}", f"http://{host}:{port + 1}", "null"):
                    self.assertEqual(request(address, "/api/focus", payload, Origin=origin), 403, (host, origin))
            for address in (f"evil.example:{port}", f"100.64.0.7:{port + 1}", f"x{machine}:{port}"):
                self.assertEqual(request(address), 403, address)
                self.assertEqual(request(address, "/api/focus", payload, Origin="http://" + address), 403, address)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_pdf_page_is_opened_at_an_address_the_server_listens_on(self):
        for host, expected in (("localhost", "127.0.0.1"), ("0.0.0.0", "127.0.0.1"), ("192.168.1.5", "192.168.1.5")):
            self.assertEqual(config.load(self.config(f'host = "{host}"')).self_host, expected)

    def test_debian_configuration(self):
        cfg = config.load(config.APP_DIR / "config.debian.toml")
        self.assertEqual((cfg.host, cfg.port), ("0.0.0.0", 8010))
        if os.name != "nt":
            self.assertEqual([(lib.id, str(lib.path)) for lib in cfg.libraries], [("books", "/srv/data/books")])
            self.assertEqual([(place.id, str(place.path)) for place in cfg.staging], [("raw_books", "/srv/data/raw_books")])
            self.assertEqual(str(cfg.manage_file), "/srv/data/管理表.json")
        original = config.load(config.APP_DIR / "config.toml")
        self.assertEqual((cfg.folders, cfg.overrides), (original.folders, original.overrides))
        self.assertEqual(([place.id for place in cfg.staging], cfg.materials),
                         ([place.id for place in original.staging], original.materials))

    @unittest.skipIf(os.name == "nt", "Linux install locations")
    def test_chromium_is_found_outside_path(self):
        browser = self.root / "home/.cache/ms-playwright/chromium-1200/chrome-linux/chrome"
        browser.parent.mkdir(parents=True)
        browser.touch()
        with patch.dict(os.environ, {"PATH": "", "HOME": str(self.root / "home"), "CARD_CHROME": ""}):
            self.assertIn(browser, cards._linux_browsers())
            with patch("cards._linux_browsers", return_value=[self.root / "missing", browser]):
                self.assertEqual(cards.find_chrome(), str(browser))

    @unittest.skipIf(os.name == "nt", "Windows does not deliver SIGTERM")
    def test_sigterm_stops_the_server_cleanly(self):
        process = subprocess.Popen([sys.executable, str(config.APP_DIR / "app.py"), "--config", str(self.config())],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        try:
            self.assertIn("http://localhost:", process.stdout.readline())
            process.stdout.readline()
            process.send_signal(signal.SIGTERM)
            output, _ = process.communicate(timeout=10)
        finally:
            process.kill()
            process.wait()
        self.assertEqual((process.returncode, output.strip()), (0, "停止しました"))


if __name__ == "__main__":
    unittest.main()
