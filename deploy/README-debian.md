# Debian 13 での常駐運用

Debian 13（Python 3.13）のマシンで systemd から常駐起動し、iPad などのブラウザから使う手順です。
ユーザー `museg`、アプリ `/home/museg/book-reader`、本のデータは Samba の `data` 共有（`/srv/data`、Windows からは `\\macbook-12\data`）の中を前提にしています。
変える場合は `config.debian.toml` と `deploy/book-reader.service` の両方を合わせてください。

## 1. パッケージ

```bash
sudo apt update
sudo apt install -y git python3 python3-venv
# カードの PDF 出力を使う場合（ブラウザと日本語フォント）
sudo apt install -y chromium fonts-noto-cjk
```

チャットとターミナルの「Claudeを起動」を使う場合は、`museg` で Claude Code をインストールし、一度 `claude` を起動してログインしておきます。閲覧・編集・PDF・Anki だけなら不要です。

## 2. アプリ

`museg` で実行します。

```bash
cd /home/museg
git clone https://github.com/kyogen-hekii/book-reader.git
cd book-reader
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 3. データと設定

本のデータは Samba の `data` 共有に置きます。Windows からも同じ場所を開けるので、コピーや整理は Windows のエクスプローラーや robocopy でできます。

```text
/srv/data/                 Samba の data 共有（Windows からは \\macbook-12\data）
  books/                   OCR 済みで、リーダーで読める本
    書名/
      book/  notes/  cards/  figures/  original/  pdf/  exports/
  raw_books/               OCR 待ちの本と元画像。管理表（/manage）にだけ並び、リーダーでは開かない
    書名/
      capture/  scan/  img/  pdf/  audio/
  管理表.json              管理表で入力した状態・優先度・メモ（初回の保存で作られる）
```

OCR して `book/` ができた本は、`raw_books/書名` を `books/` の下へフォルダごと移します。同じ名前の本が両方にあるあいだは、管理表で1行にまとまります。

まず、共有の場所が `/srv/data` であることと、`museg` が書き込めることを確かめます。

```bash
testparm -s 2>/dev/null | sed -n '/^\[data\]/,/^\[/p'   # path = /srv/data であること
mkdir -p /srv/data/books /srv/data/raw_books
test -w /srv/data && test -w /srv/data/books && echo 書き込めます
```

`path` が違う場合は、`config.debian.toml` の `/srv/data` と、`deploy/book-reader.service` の `RequiresMountsFor=` を、その場所に直します。書き込めない場合は、Samba で書き込むユーザーと `museg` の権限をそろえます（ノート・カードの編集と、`管理表.json` の保存に書き込みが要ります）。

既存の本は、Windows の `books` フォルダを構成を変えずにコピーします。Windows の PowerShell から（`D:\workspace\books` は実際の場所に置き換え）:

```powershell
robocopy D:\workspace\books \\macbook-12\data\books /E /COPY:DAT /DCOPY:T /FFT /MT:16 /XJ
```

OCR 待ちの本も同じように `\\macbook-12\data\raw_books` へコピーします。

設定はリポジトリの `config.debian.toml` をそのまま使います。読み込めるか、本と外部コマンドが見つかるかを確認します。

```bash
.venv/bin/python app.py --config config.debian.toml check
```

本の件数が並び、`raw_books（管理表のみ）: /srv/data/raw_books (存在)` と `端末 (PTY): 利用可能` が出れば準備完了です。`Claude` と `Chromium` は、使わないなら `未検出` で構いません。

## 4. 常駐起動

```bash
sudo cp deploy/book-reader.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now book-reader
systemctl status book-reader --no-pager
```

Claude Code が `~/.local/bin` 以外にある場合（`command -v claude` で確認）は、ユニットの `Environment=PATH=` にそのフォルダを足すか、`config.debian.toml` の `claude` に絶対パスを書きます。

## 5. 確認

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8010/   # 200
curl -sS http://127.0.0.1:8010/api/health
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8010/api/manage   # 200（books と raw_books の一覧）
```

iPad のブラウザで `http://<host>:8010/` を開きます。`<host>` には Tailscale のマシン名（MagicDNS。例 `macbook-12`）か Tailscale の IP アドレス（`tailscale ip -4` で確認）を使います。iPad の Tailscale が有効なら、自宅でも外出先でも同じ URL で開けます。

「この宛先名では接続できません」と出たら、その URL のホスト名を `config.debian.toml` の `allowed_hosts` に足して再起動します。他サイトから名前を偽って接続させる攻撃を防ぐため、知らない名前は拒否します。

## 接続できる範囲

**このアプリに認証はありません。** 8010 番ポートに届く人は、本の閲覧・書き換えに加えて、ブラウザのターミナルから `museg` としてコマンドを実行できます。ルーターでこのポートを外部に公開しないでください。

`host = "0.0.0.0"` は自宅 LAN の全端末から届きます。Tailscale 経由だけに絞るには、ファイアウォールで制限します。ufw の例（SSH を先に許可しないと、リモートから入れなくなります）:

```bash
sudo apt install -y ufw
sudo ufw allow 22/tcp
sudo ufw allow in on tailscale0 to any port 8010 proto tcp
sudo ufw enable
```

LAN からの直接接続も使うなら、LAN のアドレス範囲を足します（例 `sudo ufw allow from 192.168.1.0/24 to any port 8010 proto tcp`）。

## 日常の操作

```bash
journalctl -u book-reader -f              # ログ
sudo systemctl restart book-reader        # 設定を変えた後（開いているターミナルは終了する）

# 更新
cd /home/museg/book-reader
git pull
.venv/bin/pip install -r requirements.txt
sudo systemctl restart book-reader
# ユニットが変わったとき
sudo cp deploy/book-reader.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart book-reader
```

- 編集前のファイルは `/home/museg/book-reader/.state/backups/` に残ります。管理表は、起動後の初回保存の前の `管理表.json` が `_manage/` の下に残ります。
- 起動しないときは `journalctl -u book-reader -n 50 --no-pager` を確認します。`Address already in use` なら、別のプロセスが 8010 番を使っています（`ss -ltnp 'sport = :8010'`）。
