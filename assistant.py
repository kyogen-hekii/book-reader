"""Read-only Claude CLI integration with configuration-derived context."""
import json
import os
import shutil
import subprocess

SYSTEM_PROMPT = """あなたは読書ノート・要約カードの編集を手伝う相棒です。
必要なら Read/Grep で前後の文脈や原文を確かめてから答えてください。
- 日本語で簡潔に答える。
- 書き換え案は、選択ブロック全体を置換する完成形を ```replace フェンスに1つだけ入れる。
- 削除を勧める場合は空の ```replace フェンスを返す。
- ファイルを直接編集しない。書き換え案の適用はユーザーが決める。
"""
CARD_PROMPT = """
カードは `## 見出し {#id 属性…}` 単位で並び、直後に `source:` `tags:` を置けます。
- 置換案は `## ` から始まるカード全体とし、見出しの {#id …} を残す。
- 図は Markdown 画像と {trim bw=auto w=80 crop=x0,y0,x1,y1} で表す。
- {clear} で回り込みを解除、{space=N} で N mm の空きを入れる。
- 収まらなければ要点を残して削り、箇条書き・体言止めを使う。
- 図をテキスト図にする場合は、画像を読んでから ```nomnoml フェンスで描く。
  関連 [A]1-*[B]、継承 [親]<:-[子]、集約 [A]o-[B]、コンポジション [A]+-[B]。
- 穴埋めは {{c1::語}}。
"""


# Markers of the Claude session that may have started this server. A child Claude that
# inherits them skips saving its transcript and joins the parent's IDE connection.
# User settings such as CLAUDE_CODE_GIT_BASH_PATH are kept.
SESSION_ENV = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_CHILD_SESSION",
               "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_SSE_PORT",
               "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN")


def child_env() -> dict:
    return {key: value for key, value in os.environ.items() if key not in SESSION_ENV}


def simplify(event: dict) -> list[dict]:
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "init":
        return [{"t": "session", "id": event.get("session_id"), "model": event.get("model")}]
    if kind == "stream_event":
        delta = event.get("event", {}).get("delta", {})
        if delta.get("type") == "text_delta" and not event.get("parent_tool_use_id"):
            return [{"t": "text", "text": delta.get("text", "")}]
    if kind == "assistant":
        return [{"t": "tool", "name": block.get("name"),
                 "arg": str(block.get("input", {}).get("file_path") or block.get("input", {}).get("pattern") or "")}
                for block in event.get("message", {}).get("content", []) if block.get("type") == "tool_use"]
    if kind == "result":
        events = []
        if event.get("is_error"):
            events.append({"t": "error", "text": str(event.get("result") or event.get("errors") or "Claude がエラーを返しました")})
        return events + [{"t": "done", "session": event.get("session_id"),
                          "cost": event.get("total_cost_usd"), "error": event.get("is_error")}]
    return []


def start(store, request: dict):
    prompt = request.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("質問が空です")
    item, _, document = store.resolve(request.get("path", ""), editable=True)
    if not document.is_file():
        raise FileNotFoundError("質問対象のファイルがありません。先に保存してください")
    context = "\n対象: " + item.title + "\n開いているファイル: " + str(document) + "\n"
    context += "\n".join(f"{role}: {item.directory(role)}" for role in item.folders)
    executable = shutil.which(store.config.claude)
    if not executable:
        raise FileNotFoundError("設定した claude コマンドが見つかりません")
    command = [executable, "-p", "--output-format", "stream-json", "--verbose",
               "--include-partial-messages", "--tools", "Read,Grep,Glob",
               "--permission-mode", "default", "--strict-mcp-config", "--append-system-prompt",
               SYSTEM_PROMPT + context + (CARD_PROMPT if request.get("mode") == "card" else "")]
    for key, flag in (("session", "--resume"), ("model", "--model")):
        if request.get(key):
            command += [flag, str(request[key])]
    env = child_env()
    # stderr goes to a temporary file, avoiding a full pipe blocking stdout.
    import tempfile
    errors = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
    try:
        process = subprocess.Popen(command, cwd=item.root, env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8",
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        process.stdin.write(prompt)
        process.stdin.close()
    except Exception:
        errors.close()
        raise
    return process, errors
