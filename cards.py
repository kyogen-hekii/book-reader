#!/usr/bin/env python3
"""
要約カード（<書名>/cards/*.md）のための処理をまとめる。app.py から呼ぶ。

- 図の加工: 切り出し → 余白トリミング → 2値化 → 印刷解像度へ縮小。結果はキャッシュする
- PDF: カードエディタの印刷ページをヘッドレス Chromium で PDF にする
- Anki: エディタが描いた HTML を受け取り、図を同梱して .apkg にする

図版は PDF（ほぼ誌面の実寸）を 300dpi で切り出したものなので、
「画像の px ÷ 300」を誌面上の大きさとして縮小率の計算に使う。
"""

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image, ImageFilter, ImageOps

from storage import IMAGES, reference_path

SOURCE_DPI = 300


# ------------------------------------------------------------------ 図の加工
def resolve_figure(params: dict, store) -> Path | None:
    """Resolve from the document's real folder, using the configured collection."""
    src = params.get("src", "")
    if not src:
        return None
    if params.get("path"):
        item, _, document = store.resolve(params["path"], editable=True)
        parsed = urlparse(src)
        if parsed.scheme or parsed.netloc or src.startswith("/"):
            return None
        token = store.asset_token(item, reference_path(document.parent, parsed.path))
    else:
        token = src
    _, _, p = store.resolve(token)
    return p if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif") and p.is_file() else None


def parse_crop(s: str | None):
    """"x0,y0,x1,y1"（0〜1 の割合）。不正なら None。"""
    if not s:
        return None
    try:
        x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in s.split(","))
    except ValueError:
        return None
    if x1 - x0 < 0.01 or y1 - y0 < 0.01:
        return None
    return x0, y0, x1, y1


def trim_box(gray: Image.Image, pad: int = 8):
    """地の白を除いた範囲。細かいゴミで広がらないよう、軽くぼかしてから判定する。"""
    ink = gray.point(lambda v: 255 if v < 200 else 0).filter(ImageFilter.MedianFilter(3))
    box = ink.getbbox()
    if not box:
        return (0, 0, gray.width, gray.height)
    x0, y0, x1, y1 = box
    return (max(0, x0 - pad), max(0, y0 - pad), min(gray.width, x1 + pad), min(gray.height, y1 + pad))


def otsu(gray: Image.Image) -> int:
    hist = gray.histogram()[:256]
    total = sum(hist)
    sum_all = sum(i * h for i, h in enumerate(hist))
    w_b = sum_b = 0
    best, thr = -1.0, 128
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        m_b, m_f = sum_b / w_b, (sum_all - sum_b) / w_f
        var = w_b * w_f * (m_b - m_f) ** 2
        if var > best:
            best, thr = var, t
    return thr


def region(src: Path, crop, trim: bool) -> Image.Image:
    """切り出しとトリミングを済ませたグレースケール画像。"""
    im = Image.open(src)
    gray = ImageOps.grayscale(im.convert("RGB"))
    if crop:
        x0, y0, x1, y1 = crop
        gray = gray.crop((round(x0 * gray.width), round(y0 * gray.height),
                          round(x1 * gray.width), round(y1 * gray.height)))
    if trim:
        gray = gray.crop(trim_box(gray))
    return gray


def fig_params(q: dict) -> dict:
    g = lambda k, d="": (q.get(k) or [d])[0]
    bw = g("bw", "0")
    return {
        "src": g("src"),
        "path": g("path"),
        "crop": parse_crop(g("crop")),
        "trim": g("trim", "1") != "0",
        "bw": bw if bw == "auto" else max(0, min(254, int(bw or 0))),
        "w": max(0, min(4000, int(float(g("w", "0") or 0)))),
    }


def fig_info(p: dict, store) -> dict | None:
    src = resolve_figure(p, store)
    if not src:
        return None
    im = region(src, p["crop"], p["trim"])
    return {"w": im.width, "h": im.height, "dpi": SOURCE_DPI}


def fig_png(p: dict, store) -> Path | None:
    """加工済み PNG のパス。同じ指定ならキャッシュを返す。"""
    src = resolve_figure(p, store)
    if not src:
        return None
    key = json.dumps([str(src), src.stat().st_mtime_ns, p["crop"], p["trim"], p["bw"], p["w"]])
    cache = store.config.state / "cardfig"
    out = cache / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".png")
    if out.exists():
        return out

    im = region(src, p["crop"], p["trim"])
    # 縮小してから 2 値化すると、細い線や小さな文字がつぶれにくい
    if p["w"] and p["w"] < im.width:
        im = im.resize((p["w"], max(1, round(im.height * p["w"] / im.width))), Image.LANCZOS)
    if p["bw"]:
        thr = otsu(im) if p["bw"] == "auto" else p["bw"]
        im = im.point(lambda v: 255 if v > thr else 0).convert("1")
    else:
        # 紙の地色を白に寄せる（インク節約と見やすさ）
        im = ImageOps.autocontrast(im, cutoff=(1, 2))

    cache.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=cache, suffix=".png")
    os.close(fd)
    tmp = Path(filename)
    try:
        im.save(tmp, "PNG", optimize=True)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    return out


def fig_from_url(url: str, store) -> Path | None:
    """Resolve rendered Markdown figures and HTML image assets for Anki."""
    u = urlparse(html.unescape(url))
    if u.scheme or u.netloc:
        return None
    if u.path == "/api/fig":
        return fig_png(fig_params(parse_qs(u.query)), store)
    if u.path == "/api/asset":
        query = parse_qs(u.query)
        item, _, document = store.resolve(query.get("path", [""])[0], editable=True)
        src = urlparse(query.get("src", [""])[0])
        if src.scheme or src.netloc:
            return None
        token = store.asset_token(item, reference_path(document.parent, src.path))
    elif u.path.startswith("/files/"):
        token = unquote(u.path[len("/files/"):])
    else:
        return None
    _, _, asset = store.resolve(token)
    return asset if asset.is_file() and asset.suffix.lower() in IMAGES else None


# ------------------------------------------------------------------ PDF
def find_chrome(configured: str = "") -> str | None:
    if configured or os.environ.get("CARD_CHROME"):
        value = configured or os.environ["CARD_CHROME"]
        found = shutil.which(value) or (value if Path(value).is_file() else None)
        if not found:
            raise ValueError("設定した Chromium が見つかりません")
        return found
    for name in ("chrome", "msedge", "chromium", "chromium-browser", "google-chrome",
                 "google-chrome-stable", "microsoft-edge", "microsoft-edge-stable"):
        found = shutil.which(name)
        if found:
            return found
    candidates = _windows_browsers() if os.name == "nt" else _linux_browsers()
    return next((str(p) for p in candidates if p.is_file()), None)


def _windows_browsers() -> list[Path]:
    candidates = []
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = Path(os.environ.get(var, "/nonexistent"))
        candidates += [base / "Google/Chrome/Application/chrome.exe",
                       base / "Microsoft/Edge/Application/msedge.exe",
                       base / "Google/Chrome SxS/Application/chrome.exe"]
    for scoop in (Path(os.environ.get("SCOOP", str(Path.home() / "scoop"))),
                  Path(os.environ.get("SCOOP_GLOBAL", "C:/ProgramData/scoop"))):
        for app in ("googlechrome", "chromium", "googlechrome-canary", "microsoft-edge"):
            candidates += [scoop / "apps" / app / "current" / "chrome.exe",
                           scoop / "apps" / app / "current" / "Application" / "chrome.exe",
                           scoop / "apps" / app / "current" / "msedge.exe"]
    for base in (Path(os.environ.get("LOCALAPPDATA", "/nonexistent")) / "ms-playwright",
                 Path.home() / ".cache/ms-playwright"):
        candidates += sorted(base.glob("chromium-*/chrome-win*/chrome.exe"), reverse=True)
    return candidates


def _linux_browsers() -> list[Path]:
    """Usual install locations; a service's PATH may leave them out."""
    return [Path("/usr/bin/chromium"), Path("/usr/bin/google-chrome-stable"), Path("/opt/google/chrome/chrome"),
            Path("/usr/bin/microsoft-edge-stable"), Path("/snap/bin/chromium"),
            *sorted((Path.home() / ".cache/ms-playwright").glob("chromium-*/chrome-linux*/chrome"), reverse=True)]


def print_pdf(url: str, out: Path, configured: str = "") -> Path:
    chrome = find_chrome(configured)
    if not chrome:
        raise RuntimeError("Chromium が見つかりません。config.toml の integrations.chromium に指定してください")
    out.parent.mkdir(parents=True, exist_ok=True)
    # Isolate from an open user's browser; never reuse an authenticated profile.
    with tempfile.TemporaryDirectory(prefix="reader-print-") as profile:
        result = subprocess.run([
            chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            f"--user-data-dir={profile}", "--no-pdf-header-footer", "--virtual-time-budget=30000",
            "--run-all-compositor-stages-before-draw", f"--print-to-pdf={out}", url,
        ], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError(f"PDF を作れませんでした: {result.stderr[-600:]}")
    return out


# ------------------------------------------------------------------ Anki
ANKI_CSS = """
.card { font-family: "BIZ UDPGothic", "Hiragino Sans", "Noto Sans JP", sans-serif;
        font-size: 17px; line-height: 1.6; text-align: left; color: #111; background: #fff;
        max-width: 42em; margin: 0 auto; padding: 8px; }
.nightMode.card, .night_mode .card { color: #eee; background: #1e1e1e; }
.nightMode img, .night_mode img, .nightMode svg, .night_mode svg { filter: invert(.9); }
.t { font-weight: 700; font-size: 1.25em; margin-bottom: .4em; }
img { max-width: 100%; height: auto; display: block; margin: .4em auto; }
svg { max-width: 100%; height: auto; display: block; margin: .4em auto; }
p { margin: .4em 0; }
ul, ol { margin: .3em 0; padding-left: 1.3em; }
blockquote { margin: .3em 0; padding-left: .8em; border-left: 3px solid #ccc; color: #666; }
table { border-collapse: collapse; } td, th { border: 1px solid #aaa; padding: 2px 6px; }
.src { margin-top: 1em; font-size: .7em; color: #888; }
.cloze { font-weight: 700; color: #1a5fb4; }
"""


def _model_id(name: str) -> int:
    return int(hashlib.sha1(name.encode()).hexdigest()[:8], 16) | (1 << 30)


def build_apkg(deck_name: str, cards: list[dict], out: Path, store) -> dict:
    import genanki  # 使うときだけ読む（無くてもエディタ自体は動く）

    basic = genanki.Model(
        _model_id("books-card-basic"), "本の要約カード",
        fields=[{"name": "Title"}, {"name": "Body"}, {"name": "Source"}],
        templates=[{
            "name": "要約",
            "qfmt": '<div class="t">{{Title}}</div>',
            "afmt": '<div class="t">{{Title}}</div><hr id="answer">{{Body}}<div class="src">{{Source}}</div>',
        }],
        css=ANKI_CSS)
    cloze = genanki.Model(
        _model_id("books-card-cloze"), "本の要約カード（穴埋め）",
        fields=[{"name": "Text"}, {"name": "Source"}],
        templates=[{
            "name": "穴埋め",
            "qfmt": "{{cloze:Text}}",
            "afmt": '{{cloze:Text}}<div class="src">{{Source}}</div>',
        }],
        css=ANKI_CSS, model_type=genanki.Model.CLOZE)

    deck = genanki.Deck(_model_id("deck:" + deck_name), deck_name)
    media: dict[str, Path] = {}

    def attach(m: re.Match) -> str:
        png = fig_from_url(m.group(2), store)
        if not png:
            return m.group(0)
        name = "bookcard_" + hashlib.sha256(png.read_bytes()).hexdigest()[:20] + png.suffix.lower()
        media[name] = png
        return f'{m.group(1)}"{name}"'

    n_basic = n_cloze = 0
    for c in cards:
        body = re.sub(r'(<img[^>]*?\ssrc=)"([^"]+)"', attach, c["html"])
        title = re.sub(r'(<img[^>]*?\ssrc=)"([^"]+)"', attach, c.get("title_html") or html.escape(c["title"]))
        source = html.escape(c.get("source") or "")
        tags = [re.sub(r"\s+", "_", t) for t in c.get("tags", []) if t]
        guid = genanki.guid_for("bookcard", c["id"])
        if re.search(r"\{\{c\d+::", body):
            note = genanki.Note(model=cloze, fields=[f'<div class="t">{title}</div>{body}', source],
                                guid=guid, tags=tags)
            n_cloze += 1
        else:
            note = genanki.Note(model=basic, fields=[title, body, source], guid=guid, tags=tags)
            n_basic += 1
        deck.add_note(note)

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for name, png in media.items():
            dst = Path(tmp) / name
            shutil.copy(png, dst)
            files.append(str(dst))
        pkg = genanki.Package(deck)
        pkg.media_files = files
        pkg.write_to_file(str(out))
    return {"basic": n_basic, "cloze": n_cloze, "media": len(media)}


# ------------------------------------------------------------------ カードファイル
def new_card_id() -> str:
    return "c" + os.urandom(4).hex()


def card_file_template(title: str) -> str:
    return f"---\ntitle: {title}\nsize: A6\norient: portrait\n---\n"


def append_card(store, token: str, title: str, body: str, source: str = "") -> str:
    cid = new_card_id()
    with store.lock:
        doc = store.document(token, card_file_template)
        title = re.sub(r"\s+", " ", title).strip() or "（無題）"
        block = f"## {title} {{#{cid}}}\n"
        if source:
            block += f"source: {source}\n"
        block += "\n" + body.strip() + "\n"
        store.save(token, doc["text"].rstrip("\n") + "\n\n" + block,
                   doc["mtime"], create=doc["mtime"] is None)
    return cid
