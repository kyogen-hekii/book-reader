# 読書アプリ

本文の閲覧・読み上げ、Markdown ノートの編集、要約カードの編集・PDF・Anki 出力を、1つのローカルアプリで扱います。

## 起動

Python 3.11 以降を使用します。Windows と Linux で動きます。

Windows（PowerShell）:

```powershell
python -m pip install -r tools/reader/requirements.txt
python tools/reader/app.py
```

Linux（アプリのフォルダで。Debian は `python3-venv` が必要です）:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Debian で常駐させ、iPad など他の端末から使う手順は [deploy/README-debian.md](deploy/README-debian.md) にあります。以下の `python tools/reader/app.py` は、Linux では `.venv/bin/python app.py` に読み替えてください。

ブラウザで <http://localhost:8010/> を開き、対象を選びます。アプリのフォルダからなら `python app.py` でも起動できます。設定は `app.py` と同じ場所の `config.toml` を読みます。

| URL | 用途 |
| --- | --- |
| `/` | 対象の一覧・新規ファイル作成 |
| `/viewer?item=books/書名` | 本文の閲覧・読み上げ・編集 |
| `/notes?item=books/書名` | ノートの編集・選択範囲のカード化 |
| `/cards?item=books/書名` | カードの編集・画像加工・印刷・PDF・Anki |
| `/manage` | 管理表（本の置き場・本文の有無・材料の枚数・状態・優先度・メモ） |

上部の対象選択とリンクで、本と画面を切り替えます。本文・ノートがない本でも、ノートやカードファイルを新規作成できます。新規カードの章一覧には、本文とノートの章を表示します。

ノート画面の「印刷」または `Ctrl+P` で、開いているノートの本文だけを全ページ印刷できます。編集中の内容も反映し、一覧・Claude欄・操作ボタンは印刷しません。印刷ダイアログで「PDFに保存」も選べます。

カード画面の「ノート参照」で、右端にノートを開けます。同じ欄の「ノート／Claude」で切り替えます。参照するノートは専用の選択欄で選び、カードやカードファイルを切り替えてもノートと読んでいる位置を保ちます。「開く ↗」からノートの編集画面を別タブで開けます。

```powershell
# 設定・対象・外部コマンドを確認
python tools/reader/app.py check

# 別の設定を使う
python tools/reader/app.py --config D:/reading/config.toml

# ポートを今回だけ変える
python tools/reader/app.py --port 8020

# 原文の .txt を本文 Markdown に変換
python tools/reader/app.py convert --item "books/書名"
```

変換先に本文がある場合は停止します。再生成するときは `--force` を付けます。上書き前の本文はバックアップします。`--only 03` でファイル名に `03` を含む原文だけ変換できます。

### 他の端末から開く

既定ではこのPCからだけ開けます。`[server]` の `host` を `"0.0.0.0"`（または特定のIPv4アドレス）にすると、他の端末からも開けます。

```toml
[server]
host = "0.0.0.0"
port = 8010
allowed_hosts = ["reader.example.ts.net"] # IPアドレスとこのPCのホスト名は指定不要
```

認証はありません。ポートに届く人は、本の書き換えに加えて、ターミナルからこのPCのコマンドを実行できます。TailscaleやLANなど、信頼できる範囲だけに公開してください。URLのホスト名がこのPCの名前・IPアドレス・`allowed_hosts` のどれでもない接続と、別サイトからの書き込みは拒否します。

## 対象とフォルダ構成

`config.toml` の `libraries` が本を並べる場所です。その直下のフォルダが1つの対象になります。相対パスはすべて **設定ファイルの場所** が基準です。

```toml
[[libraries]]
id = "books"
path = "../../books"

# 別ドライブにも置けます。同名の本は libraries.id で区別します。
[[libraries]]
id = "reading"
path = "D:/reading"

[folders]
body = "book"
notes = "notes"
cards = "cards"
figures = "figures"
originals = "original"
exports = "exports"

# この本だけ、異なる名前や階層を使用する例
[overrides."reading/ある本"]
notes = "study/memos"
cards = "study/cards"
figures = "assets/images"
```

種類ごとのフォルダは本の中の相対パスで指定します。重複する場所、別の種類を内包する場所、本の外への指定は受け付けません。存在しないノート・カードのフォルダは初回作成時に用意します。Markdown と図版はサブフォルダも読めます。`.bak` は編集対象に含めません。

`books/UMLモデリング基本レッスン/note/` は `notes/` に移行済みです。`book/` と `notes/` は内容が異なるため、本文と読書ノートとしてそれぞれ保持しています。

## 管理表

`/manage` は、`libraries` の本に加えて、リーダーでは開かない置き場（OCR 待ちの本など）の本も1つの表に並べます。同じ名前のフォルダが複数の置き場にあれば1行にまとめ、数は合計します（書名にマウスを重ねると置き場ごとの内訳が出ます）。

```toml
[manage]
file = "../../管理表.json"          # 手で入れる列の保存先。省略時は .state/manage.json
materials = ["pdf", "capture", "scan", "img", "audio"]   # 本のフォルダ内で、ファイル数を数えるフォルダ

[[manage.staging]]                  # 管理表にだけ並べる置き場。id は libraries と重ならないようにする
id = "raw_books"
path = "../../raw_books"
```

- 本文・ノート・カード・図の数は、`folders` と `overrides` の設定に従って数えます。`materials` のフォルダは、中のファイルを種類を問わず数えます。`.` で始まるファイル・フォルダは数えません。
- 「状態」は、未設定なら本文があるかどうかで「OCR済み／OCR待ち」を自動で表示します。手で選べるのは OCR待ち・OCR中・OCR済み・読書中・読了です。優先度は高・中・低、メモは1000文字までです。
- 手で入れた列は、変更するたびに `file` へ保存します。別の画面で先に保存されていた場合は409を返し、画面は読み込み直します。起動後の初回保存で、元のファイルを `.state/backups/<起動時刻>/_manage/` に残します。
- フォルダの名前を変えたり消したりしても、手で入れた内容は「見つからない」行として残ります。状態・優先度・メモを空にすると行が消えます。

## 画像・出典・保存

本文・ノート・カードの Markdown には、HTML タグと `style` 属性を混在させられます。カード画面のノート参照、印刷、PDF、Anki 出力にも反映します。HTML の画像も Markdown ファイルからの相対パスで指定できます。

```html
<div style="border:1px solid #aaa;padding:12px;border-radius:6px">
  <span style="color:#c2613c;font-weight:bold">重要なポイント</span><br>
  本文をここに書きます。
</div>
```

HTML は表示時に DOMPurify で処理します。スクリプト・イベント属性・ページ全体に作用する `style` 要素は表示に使用せず、保存する Markdown の原文は保持します。HTML を文字として見せる場合はコードブロックで囲んでください。DOMPurify とライセンスは `web/vendor/` に同梱し、`python tools/reader/scripts/vendor_html.py` で固定バージョンを再取得できます。

- Markdown の画像パスは、その Markdown ファイルの場所を基準に解決します。画面用のURLは保存するMarkdownへ書き込みません。
- ノートからカードへ転記するときは、カードの保存先に合わせて画像の相対パスを計算します。
- カードの `source:` は本のフォルダを基準にしたファイルパスと行番号です。既存の `source: book/...` も保持します。
- 保存時に更新時刻を確認します。外部で変更されていれば409を返し、画面で再読み込みまたは上書きを選びます。
- 起動後の初回保存で、元の内容を `.state/backups/<起動時刻>/<対象>/<種類>/<ファイル>` に保存します。保存は一時ファイルから置き換えます。
- PDF は `<exports>/pdf/`、Anki は `<exports>/anki/` に出力します。

Windowsで書いた画像パス（区切りの `\`、ファイル名と大文字・小文字が違うもの）は、Linuxでもそのまま表示できます。

フォルダ名を設定で変更する際は、実際のフォルダとMarkdown内の相対参照も合わせて変更してください。設定を書き換えるだけで既存データを自動移動する機能はありません。

## 外部コマンド

```toml
[integrations]
claude = "claude"
chromium = ""
```

Claude はログイン済みの CLI を使用し、開いている本のフォルダを作業場所にします。実際のフォルダ構成を指示に含め、許可するツールは `Read,Grep,Glob` です。書き換え案は画面で適用します。新規カードは保存してから質問できます。

### ブラウザ内のターミナル

ノート・カード画面の右側で「チャット／ターミナル」を切り替えられます。「Claudeを起動」で、本のフォルダでシェルを開き、その中で**対話型のClaude Code本体**を起動します。シェルは、WindowsではPowerShell（`pwsh`、なければWindows PowerShell）、Linuxではbash（`~/.bashrc` を読み込みます）です。Claudeを終了してもシェルは残ります。既存のチャットは上記の読み取り用CLIを使用します。

- 表示は xterm.js 6 と WebGL、端末はWindowsでは pywinpty の ConPTY、LinuxではPython標準の擬似端末（PTY）、通信は同じPythonサーバーのWebSocketです。WebGLが利用できないブラウザでは標準の描画に戻ります。
- 文字はWindows Terminalと同じCascadia Mono（同梱）、日本語はBIZ UDGothic（Windows標準）です。ない端末では、ブラウザの等幅の日本語フォントで表示します。
- このアプリをClaude CodeやVS Codeのターミナルから起動しても、その環境は端末に引き継ぎません。色を消す `NO_COLOR`、親セッションの印（会話の保存が止まる）、VS Codeやtmuxへの接続設定を外して起動します。
- 端末は本ごとに1つです。同じ本のノート・カード画面は同じ端末へ接続します。日本語入力、矢印キー、Ctrl+C、Claudeの権限確認をそのまま操作できます。
- ページの再読み込み・画面移動・接続切断ではClaudeを終了しません。ブラウザは再接続し、保存した画面と出力の続きから復元します。複数画面の端末サイズは共有し、最後に操作した画面のサイズを使います。
- 「文脈を入力」は、開いているファイル・選択範囲・現在のカードをClaudeの入力欄へ貼り付けます。確認してEnterで送信してください。
- Claudeがファイルを編集すると、ノート・カード画面は約2.5秒で変更を読み込みます。画面に未保存の変更がある場合は競合として扱います。
- 「終了」またはサーバーのCtrl+C（Linuxでは `systemctl stop` などのSIGTERMも）で、このアプリが起動した端末を終了します。サーバーを再起動した後はClaude側の `/resume` で会話を選び直せます。

### 開いている場所の書き出し

本文・ノート・カード画面は、表示中のファイルと選択範囲を `.state/focus.json` に書き出します。どのターミナルのClaudeからでも、このファイルを読めば「今ブラウザで開いているところ」がわかります。ブラウザ内のターミナルで起動したClaudeには、このファイルの場所を最初に伝えています。

```json
{
 "updated": "2026-10-11T21:03:12+09:00",
 "view": "notes",
 "book": "書名",
 "file": "C:\\…\\books\\書名\\notes\\19 調べる.md",
 "relative": "notes/19 調べる.md",
 "selection": {"start": 12, "end": 18, "text": "選択した文…"}
}
```

- `selection` の行番号は1から数え、`end` を含みます。本文画面は行番号を持たないため、選択した文字だけを書きます。読み上げ中は `reading` に今の文が入ります。
- カード画面は `card` に現在のカードのID・見出し・行範囲を書きます。
- 最後に操作・表示した画面の内容が残ります。右側のチャット・ターミナルを操作している間は、直前の選択を保ちます。ブラウザを閉じても消えないので、`updated` で新しさを確認してください。

起動するコマンドを変える場合は設定に指定します。コマンドと引数を配列で持ち、設定ファイルからの相対パスも使用できます。指定なし・空の配列なら、上記のシェルの中で `integrations.claude` を起動します。

```toml
[terminal]
command = []
# Claudeを起動せず、シェルだけを開く場合:
# command = ["pwsh", "-NoLogo"]   # Windows
# command = ["bash"]              # Linux
```

対話型Claudeのツール・権限はClaude自身の通常の設定に従います。権限の確認は端末に表示されます。別のWindows Terminalで起動済みの端末を自動で共有する機能はありません。Claudeの既存会話を移す場合は、その端末で `/bg` を実行し、ブラウザの端末でClaudeを終了してから `claude attach <id>` を使用します。

出力履歴はサーバーのメモリ内で最大約400万文字、ブラウザの画面保存はスクロール履歴2000行です。新しいタブから長時間稼働した端末へ接続する場合、上限より古い出力は復元できません。表示側の受信確認を待って送信し、大量の出力でブラウザの描画待ちが積み上がるのを防ぎます。

WASMの代替候補は [ghostty-web](https://github.com/coder/ghostty-web) です。現在はxterm.jsを使用しています。描画部分は `web/terminal.js`、端末管理・通信は `terminal.py` に分けています。

PDF 用のブラウザは、Windows では Chrome・Edge・Scoop・Playwright、Linux では Chromium・Chrome・Edge・Playwright から検出します。必要なら `chromium` に実行ファイルの絶対パスを指定できます。PDF 用には一時的な独立プロファイルを使用します。

Markdown・図の描画に使う JavaScript は `web/vendor/` に同梱しています。各パッケージのライセンスも同じ場所に置いています。カード画面の日本語WebフォントはGoogle Fontsから読み込み、取得できない場合はローカルの日本語フォントを使います。

## ファイル構成

```text
reader/
  app.py           HTTPサーバーとコマンドの入口
  config.toml      利用者の設定
  config.debian.toml  Debianで常駐させるときの設定
  config.py        設定の読み込み
  storage.py       対象・パス・保存・バックアップ
  books.py         本文の解析・変換
  cards.py         カード・画像・PDF・Anki
  manage.py        管理表の集計と保存
  assistant.py     Claude CLI
  terminal.py      端末（ConPTY / PTY）のセッション・WebSocket
  terminal.bashrc  Linuxの端末で開くbashの起動ファイル
  web/             5つのHTML、共通JS/CSS、描画ライブラリ
  tests/           設定・保存・画像・出力とブラウザ操作の確認
  scripts/         固定バージョンの端末表示ライブラリの取得
  deploy/          Debianの配置手順とsystemdユニット
  .state/          キャッシュ・バックアップ・確認結果
```

整理前のツールとUMLのテキストは `.state/migration/legacy-tools.zip` と `uml-before.zip` に保存しています。

## 確認

```powershell
python -m unittest discover -s tools/reader/tests -v
```

```bash
.venv/bin/python -m unittest discover -s tests -v
```

任意のブラウザ確認は `node tools/reader/tests/browser.mjs` です。この作業場所の `playwright-core` と、ダウンロード済みまたはインストール済みのChromiumを使用します。アプリを動かすPythonは `READER_PYTHON` で指定できます。他の場所では `READER_PLAYWRIGHT_PACKAGE` に Playwright を解決できる `package.json`、`READER_CHROMIUM` にブラウザを指定できます。検証用ファイルは一時フォルダに作り、実際の書籍は表示だけ確認します（なければ省略します）。スクリーンショットは `.state/verification/` に保存します。

Windowsでは実際のConPTY、Linuxでは実際のPTYを使って日本語、サイズ変更、Ctrl+C、複数接続、再接続、描画の受信確認を検証します。ブラウザ確認はテスト用の対話プログラムを起動し、AIへのリクエストを送りません。起動中のアプリに対して `node tools/reader/tests/claude-smoke.mjs` を実行すると、Claude本体の起動画面だけを確認できます（質問は送信しません）。

端末用のJavaScript・CSS・フォント（Cascadia Mono、OFL-1.1）・ライセンスは `web/vendor/` に同梱しています。取得スクリプトは `python tools/reader/scripts/vendor_terminal.py` です。npmの固定バージョンとSHA-512を確認して取得し、アプリ利用時のNode・npmインストールは不要です。
