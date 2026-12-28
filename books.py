#!/usr/bin/env python3
"""
起こしたテキストと図版・コード画像から「本」のデータを組み立てる共通ライブラリ。

    txt  ──txt_to_md()──▶  Markdown  ──parse_md()──▶  ブロック列（ビューワ用）
                              ▲                          │
                              └────── blocks_to_md() ─────┘

Markdown を正本（人が読んで編集できる形）とし、ビューワはブロック列を受け取る。
ビューワ側の編集はブロック列で返ってくるので、blocks_to_md() で Markdown に戻す。

図版とコード画像は次の形で表す。画像の alt がキャプション、直後の引用が
読み上げ用の説明文。コード画像も figure ブロックにするため、TTS はコードを
逐語読みせず説明文だけを読む。

    ![図0.1 オンラインショッピングシステム](../figures/…/00_図0.1_….png)

    > 対象システムの中に「商品を発注する」というユースケースがあり、…

単体でも使える:
    python tools/reader/app.py convert --item books/ユースケース実践ガイド
"""

import os
import re
import sys
import unicodedata
from html.parser import HTMLParser
from pathlib import Path


# ---------------------------------------------------------------- 見出し判定

CHAPTER = re.compile(r"^第\s*([0-9０-９]+)\s*章\s+(.+)$")   # 第0章 ユースケースの概要
SECTION = re.compile(r"^([0-9A-Z]+\.\d+)\s+(.+)$")          # 0.1 ユースケースとは / A.1 楕円と人型
# 〔図0.1 キャプション〕説明文… のほか、誌面のコード例も画像として扱う。
# 「リスト」はこの本の番号なしコード例、「コード2.1」は番号付きコード例、
# 「添付コード」はラベルのないコード例に使う。同じ識別子が複数あれば出現順で割り当てる。
VISUAL_ID = r"(?:図[0-9A-Za-z][\d.-]*|添付図|(?:コード|リスト)(?:[0-9A-Za-z][\d.]*)?|添付コード)"
FIGURE = re.compile(rf"^〔\s*({VISUAL_ID})\s*(.*?)〕(.*)$", re.S)
# 〔表3.2 キャプション〕リード文と ／ 区切りの行データ。画像ではなく本文として扱う
TABLE = re.compile(r"^〔\s*(表[\d.]*)\s*(.*?)〕(.*)$", re.S)
# 〔注記：…〕訳者・編者による断り書き
NOTE = re.compile(r"^〔\s*注記[：:]\s*(.*?)〕\s*$", re.S)

# 小見出しとみなす上限。これより長い独立行は本文として扱う
HEADING_MAX = 40
# 丸括弧は入れない。「集合（set）」「練習問題（その1）」のように
# 「用語（補足）」の形の小見出しが日本語の技術書では普通にあるため。
SENTENCE_END = "。．！？!?」』"


def is_heading(block: str) -> bool:
    """番号なしの小見出し（「アクター」「関連」など）らしいか。"""
    if len(block) > HEADING_MAX or "\n" in block:
        return False
    # 『書名』（出版社）の形は書誌なので本文として残す
    if block.startswith(("『", "「")) and block.endswith(("）", ")")):
        return False
    return not block.endswith(tuple(SENTENCE_END))


def find_figure_image(fig_no: str, figure_dir: Path, nth: int = 0,
                      chapter_prefix: str = "", caption: str = "",
                      caption_nth: int | None = None) -> Path | None:
    """'図0.1' や 'リスト' に対応する画像を探す。番号の切れ目まで見る。

    番号のうしろは「_」か拡張子のどちらかでなければならない。ここを「.」も
    区切りとして許すと、番号なしの「図1」が「図1.1」の画像に当たってしまう。

    番号を持たない図やコード例は 1 つの章に何枚も出てくる。その場合は
    ファイル名の自然順で nth 枚目（0 起点）を返す。並びを決めるため、
    ファイル名には 03_添付図_1_… や 03_リスト_1_… のように通し番号を入れる。
    """
    if not figure_dir.is_dir():
        return None
    # 文字列順の _1, _10, _2 ではなく _1, _2, _10 の順にする。
    def natural_key(path: Path):
        return [int(part) if part.isdigit() else part
                for part in re.split(r"(\d+)", path.name)]

    hits = [p for p in sorted(figure_dir.glob("*.[pP][nN][gG]"), key=natural_key)
            if (not chapter_prefix or p.name.startswith(f"{chapter_prefix}_"))
            and re.search(rf"(?:^|_){re.escape(fig_no)}(?:_|\.png$)", p.name)]
    if caption:
        def compact(value: str) -> str:
            normalized = unicodedata.normalize("NFKC", value)
            return "".join(ch for ch in normalized if ch.isalnum())

        caption_key = compact(caption)
        def image_caption(path: Path) -> str:
            stem = path.stem
            if chapter_prefix and stem.startswith(f"{chapter_prefix}_"):
                stem = stem[len(chapter_prefix) + 1:]
            stem = re.sub(rf"^{re.escape(fig_no)}(?:_\d+)?_", "", stem)
            stem = re.sub(r"_p\d+$", "", stem)
            return compact(stem)

        exact_hits = [p for p in hits if caption_key and image_caption(p) == caption_key]
        caption_hits = exact_hits or [
            p for p in hits if caption_key and caption_key in compact(p.stem)
        ]
        if caption_hits:
            hits = caption_hits
            if caption_nth is not None:
                nth = caption_nth
    return hits[nth] if nth < len(hits) else None


# ------------------------------------------------------------- txt → Markdown


def txt_to_md(text: str, *, figure_dir: Path, md_dir: Path, source: str = "",
              chapter_prefix: str = "") -> str:
    """OCR 済みテキストを Markdown に変換する。"""
    # 同じページで図版マーカーが連続する場合も、各マーカーを独立ブロックにする。
    # 説明文がマーカーの閉じ括弧の直後に続く場合もある。一方、同じキャプションの
    # マーカーが続く場合は、誌面の同一コード例の続きであることが多いので、同名の
    # 画像が複数ある場合だけ分割する。
    marker_line = re.compile(
        rf"^〔\s*(?P<id>{VISUAL_ID})\s*(?P<caption>.*?)〕(?P<desc>.*)$"
    )
    table_line = re.compile(r"^〔\s*表[\d.]*\s*.*?〕.*$")
    lines = text.splitlines()
    normalized: list[str] = []
    for index, line in enumerate(lines):
        first = marker_line.match(line)
        previous = marker_line.match(lines[index - 1]) if index else None
        continuation = False
        if first and previous:
            same_previous = (
                first.group("id") == previous.group("id")
                and first.group("caption").strip() == previous.group("caption").strip()
            )
            has_second_image = find_figure_image(
                first.group("id"),
                figure_dir,
                nth=1,
                chapter_prefix=chapter_prefix,
                caption=first.group("caption").strip(),
                caption_nth=1,
            ) is not None
            continuation = same_previous and not has_second_image
        if (
            (first or table_line.match(line))
            and not continuation
            and normalized
            and normalized[-1] != ""
        ):
            normalized.append("")
        normalized.append(line)
        if index + 1 >= len(lines):
            continue
        second = marker_line.match(lines[index + 1])
        if not first or not second:
            continue
        same_caption = (
            first.group("id") == second.group("id")
            and first.group("caption").strip() == second.group("caption").strip()
        )
        has_second_image = find_figure_image(
            second.group("id"),
            figure_dir,
            nth=1,
            chapter_prefix=chapter_prefix,
            caption=second.group("caption").strip(),
            caption_nth=1,
        ) is not None
        if not same_caption or has_second_image:
            normalized.append("")
    text = "\n".join(normalized)
    blocks = [b.strip() for b in text.split("\n\n")]
    blocks = [b for b in blocks if b]

    title, chapter_no = "", ""
    out: list[str] = []
    missing: list[str] = []
    seen: dict[str, int] = {}   # 識別子ごとの出現順（キャプション一致のフォールバック）
    seen_caption: dict[tuple[str, str], int] = {}

    for b in blocks:
        if m := CHAPTER.match(b):
            chapter_no, title = m.group(1), m.group(2).strip()
            out.append(f"# {b}")
            continue
        if m := SECTION.match(b):
            out.append(f"## {b}")
            continue
        if m := NOTE.match(b):
            out.append("> **注記** " + " ".join(m.group(1).split()))
            continue
        if m := TABLE.match(b):
            # 表は画像化されていないので、キャプション＋行データを本文として残す。
            # 1 ブロックに収めるため、キャプション行と中身を単一改行でつなぐ。
            label = f"{m.group(1)} {m.group(2).strip()}".strip()
            body = m.group(3).strip()
            out.append(f"**{label}**" + ("\n" + body if body else ""))
            continue
        if m := FIGURE.match(b):
            fig_no, caption, desc = m.group(1), m.group(2).strip(), m.group(3).strip()
            label = f"{fig_no} {caption}".strip()
            nth = seen.get(fig_no, 0)
            seen[fig_no] = nth + 1
            caption_key = (fig_no, caption)
            caption_nth = seen_caption.get(caption_key, 0)
            seen_caption[caption_key] = caption_nth + 1
            img = find_figure_image(
                fig_no, figure_dir, nth, chapter_prefix, caption, caption_nth
            )
            if img:
                # ビューワからも素の Markdown からも辿れるよう相対パスで書く
                rel = Path(os.path.relpath(img, md_dir))
                out.append(f"![{label}]({rel.as_posix()})")
            else:
                missing.append(fig_no)
                out.append(f"![{label}](#)")  # 画像は後から差し替える
            if desc:
                out.append("\n".join(f"> {l}" for l in desc.splitlines()))
            continue
        if is_heading(b):
            out.append(f"### {b}")
            continue
        out.append(b)

    if missing:
        print(f"    図・コード画像が未抽出: {', '.join(missing)}", file=sys.stderr)

    if not title and blocks:
        head = blocks[0]
        if len(head) <= HEADING_MAX and "\n" not in head:
            title = head

    front = ["---", f"title: {title or '(無題)'}"]
    if chapter_no:
        front.append(f"chapter: '{chapter_no}'")
    if source:
        front.append(f"source: {source}")
    front.append("---")

    return "\n".join(front) + "\n\n" + "\n\n".join(out) + "\n"


# ---------------------------------------------------------- Markdown → ブロック

FRONT = re.compile(r"^---\n(.*?)\n---\n", re.S)
MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
MD_IMAGE = re.compile(r"^!\[(.*?)\]\((.*?)\)$")
# [![アイコン](…)](リンク先) の形。スライド全体の画像へのリンクなどに使う
MD_LINKED_IMAGE = re.compile(r"^\[!\[(.*?)\]\((.*?)\)\]\((.*?)\)$")
# 太字だけの行で始まるブロック＝表（キャプション＋行データ）
MD_TABLE = re.compile(r"^\*\*(.+?)\*\*(?:\n(.*))?$", re.S)


def link_destination(src: str) -> str:
    """Markdown のリンク先から <…> の囲みを除いたパス。

    囲みのないパスは空白を含んでもそのまま使う（変換した本文には
    「To someone VS To all.png」のような名前の図がある）。
    """
    src = src.strip()
    if src.startswith("<") and src.endswith(">"):
        return src[1:-1]
    return src


class _HTMLBlock(HTMLParser):
    """Track an enclosing HTML element across blank lines without changing it."""
    void = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.void:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in self.stack:
            index = len(self.stack) - 1 - self.stack[::-1].index(tag)
            del self.stack[index:]


def _raw_blocks(md: str):
    pending, parser, fence = [], None, None
    for part in md.split("\n\n"):
        if parser is None:
            lines = part.splitlines()
            if fence is None and lines and (match := re.match(r"^ {0,3}(`{3,}|~{3,})", lines[0])):
                fence = match.group(1)
                pending.append(part)
                lines = lines[1:]
            elif fence is not None:
                pending.append(part)
            if fence is not None:
                if any(re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line) for line in lines):
                    yield "\n\n".join(pending).strip()
                    pending, fence = [], None
                continue
        if parser is None and re.match(r"\s*<(?:[a-zA-Z][\w:-]*(?:\s|/?>)|!--)", part):
            parser = _HTMLBlock()
        if parser is not None:
            parser.feed(("\n\n" if pending else "") + part)
            pending.append(part)
            if parser.stack or parser.rawdata:
                continue
            yield "\n\n".join(pending).strip()
            pending, parser = [], None
        elif part.strip():
            yield part.strip()
    if pending:
        yield "\n\n".join(pending).strip()


def parse_md(md: str) -> tuple[dict, list[dict]]:
    """Markdown を (frontmatter, ブロック列) に分解する。"""
    meta: dict[str, str] = {}
    if m := FRONT.match(md):
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip("'\"")
        md = md[m.end():]

    raws: list[str] = []
    for raw in _raw_blocks(md):
        lines = raw.splitlines()
        # 画像だけの行が改行1つで続く場合も、1行ずつ図として扱う
        if len(lines) > 1 and all(MD_IMAGE.match(l) or MD_LINKED_IMAGE.match(l) for l in lines):
            raws += lines
        elif raw:
            raws.append(raw)

    blocks: list[dict] = []
    for i, raw in enumerate(raws):
        bid = f"b{i}"
        if m := MD_HEADING.match(raw):
            blocks.append({"id": bid, "type": "heading",
                           "level": len(m.group(1)), "text": m.group(2)})
        elif m := MD_IMAGE.match(raw):
            blocks.append({"id": bid, "type": "figure",
                           "caption": m.group(1), "src": m.group(2), "desc": ""})
        elif m := MD_LINKED_IMAGE.match(raw):
            blocks.append({"id": bid, "type": "link",
                           "caption": m.group(1), "src": m.group(2), "href": m.group(3)})
        elif m := MD_TABLE.match(raw):
            blocks.append({"id": bid, "type": "table",
                           "caption": m.group(1), "text": (m.group(2) or "").strip()})
        elif raw.startswith(">"):
            desc = "\n".join(re.sub(r"^>\s?", "", l) for l in raw.splitlines())
            # 図の直後の引用は、その図の説明文として畳み込む。
            # ただし注記は独立した断り書きなので巻き込まない。
            if (blocks and blocks[-1]["type"] == "figure" and not blocks[-1]["desc"]
                    and not desc.startswith("**注記**")):
                blocks[-1]["desc"] = desc
            else:
                blocks.append({"id": bid, "type": "quote", "text": desc})
        elif raw.startswith(("```", "~~~")):
            blocks.append({"id": bid, "type": "markdown", "text": raw})
        elif raw.startswith("<"):
            blocks.append({"id": bid, "type": "html", "text": raw})
        else:
            blocks.append({"id": bid, "type": "para", "text": raw})
    return meta, blocks


def blocks_to_md(meta: dict, blocks: list[dict]) -> str:
    """ブロック列を Markdown に戻す（ビューワの編集結果を書き戻すため）。"""
    out = []
    for b in blocks:
        t = b.get("type")
        if t == "heading":
            out.append("#" * int(b.get("level", 2)) + " " + b.get("text", ""))
        elif t == "figure":
            out.append(f"![{b.get('caption','')}]({b.get('src','#')})")
            if b.get("desc"):
                out.append("\n".join(f"> {l}" for l in b["desc"].splitlines()))
        elif t == "link":
            out.append(f"[![{b.get('caption','')}]({b.get('src','#')})]({b.get('href','#')})")
        elif t == "table":
            body = b.get("text", "")
            out.append(f"**{b.get('caption','')}**" + ("\n" + body if body else ""))
        elif t == "quote":
            out.append("\n".join(f"> {l}" for l in b.get("text", "").splitlines()))
        else:
            out.append(b.get("text", ""))

    body = "\n\n".join(out) + "\n"
    if not meta:
        # 前付けのない本文に空の前付けを足さない（読み込み時に段落扱いになり、保存のたびに増える）
        return body
    front = ["---"] + [f"{k}: {_quote(v)}" for k, v in meta.items()] + ["---"]
    return "\n".join(front) + "\n\n" + body


def _quote(v: str) -> str:
    """'0' のような数値に見える値は引用符を残す。書き戻しで型が変わらないように。"""
    s = str(v)
    return f"'{s}'" if re.fullmatch(r"-?\d+(\.\d+)?", s) else s


# ------------------------------------------------------------------- 本の組立


def load_book(md_dir: Path, title: str = "", asset_url=None) -> dict:
    """Keep Markdown image references intact; provide a separate display URL."""
    chapters = []
    for p in sorted(md_dir.rglob("*.[mM][dD]")):
        if any(part.startswith(".") for part in p.relative_to(md_dir).parts):
            continue
        if not p.resolve().is_relative_to(md_dir.resolve()):
            continue
        meta, blocks = parse_md(p.read_text(encoding="utf-8"))
        for block in blocks:
            if block["type"] not in ("figure", "link") or not asset_url:
                continue
            # 表示用 URL は別に持ち、src / href は保存用に書かれたまま残す
            for field, key in (("src", "url"), ("href", "link")):
                if field not in block:
                    continue
                try:
                    block[key] = asset_url(p, link_destination(block[field]))
                except ValueError:
                    block[key] = "#"
        rel = p.relative_to(md_dir).as_posix()
        chapters.append({"id": rel.removesuffix(".md"), "file": rel,
                         "title": meta.get("title", p.stem), "chapter": meta.get("chapter", ""),
                         "meta": meta, "blocks": blocks, "mtime": str(p.stat().st_mtime_ns)})
    return {"title": title or md_dir.name, "chapters": chapters}


def convert(store, item_id: str, only: str = "", force: bool = False):
    """Convert configured original text into body Markdown through shared storage."""
    item = store.item(item_id)
    original = item.directory("originals")
    body = item.directory("body")
    sources = sorted(original.rglob("*.[tT][xX][tT]"))
    sources = [p for p in sources if p.resolve().is_relative_to(original)
               and not any(x.startswith(".") for x in p.relative_to(original).parts)
               and (not only or only in p.name)]
    if not sources:
        raise FileNotFoundError("変換対象の .txt がありません")
    if not force and any((body / p.relative_to(original).with_suffix(".md")).exists() for p in sources):
        raise ValueError("変換先に本文があります。再生成する場合は --force を指定してください")
    for src in sources:
        rel = src.relative_to(original).with_suffix(".md").as_posix()
        dst = body / rel
        text = txt_to_md(src.read_text(encoding="utf-8"), figure_dir=item.directory("figures"),
                         md_dir=dst.parent, source=os.path.relpath(src, dst.parent),
                         chapter_prefix=src.stem.split("_", 1)[0])
        token = item.token("body", rel)
        store.save(token, text, create=not dst.exists(), force=force)
        print(f"{src.name} → {dst}")
