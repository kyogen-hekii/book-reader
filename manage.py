"""Management table: every book across libraries and staging places, with hand-entered fields."""
from datetime import datetime
import json
import os
from pathlib import Path

from storage import Conflict, Item, Store

STATUSES = ("OCR待ち", "OCR中", "OCR済み", "読書中", "読了")
PRIORITIES = ("高", "中", "低")
FIELDS = ("status", "priority", "memo")
MEMO_LIMIT = 1000


def _count(base: Path, root: Path) -> int:
    """Count files without following directory links; counting reads no content, so no per-file resolve."""
    if not base.is_dir() or not base.is_relative_to(root):
        return 0
    total = 0
    for _, dirs, files in os.walk(base):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        total += sum(1 for name in files if not name.startswith("."))
    return total


def _counts(store: Store, item: Item) -> dict[str, int]:
    counts = {role: len(store.files(item, role)) for role in ("body", "notes", "cards")}
    counts["figures"] = len(store.files(item, "figures", images=True))
    for name in store.config.materials:
        counts[name] = _count((item.root / name).resolve(), item.root)
    return counts


def load(store: Store) -> tuple[dict[str, dict], str | None]:
    path = store.config.manage_file
    if not path.is_file():
        return {}, None
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("books", {}) if isinstance(data, dict) else {}
    return {title: entry for title, entry in entries.items() if isinstance(entry, dict)}, store.mtime(path)


def table(store: Store) -> dict:
    """One row per book title; a title found in several places is merged and its counts summed."""
    rows: dict[str, dict] = {}
    for kind, items in (("library", store.items()), ("staging", store.staging_items())):
        for item in items:
            place = item.id.split("/", 1)[0]
            row = rows.setdefault(item.title, {"title": item.title, "item": None, "places": [], "counts": {}, "detail": {}})
            counts = _counts(store, item)
            row["places"].append(place)
            row["detail"][place] = counts
            for key, value in counts.items():
                row["counts"][key] = row["counts"].get(key, 0) + value
            if kind == "library" and not row["item"]:
                row["item"] = item.id
    entries, mtime = load(store)
    # Entries whose folder was renamed or removed stay visible so they can be cleared.
    for title in entries.keys() - rows.keys():
        rows[title] = {"title": title, "item": None, "places": [], "counts": {}, "detail": {}}
    for row in rows.values():
        entry = entries.get(row["title"], {})
        row.update({key: entry.get(key, "") for key in FIELDS})
        row["auto"] = "OCR済み" if row["counts"].get("body") else "OCR待ち"
    places = [{"id": lib.id, "kind": "library", "exists": lib.path.is_dir()} for lib in store.config.libraries]
    places += [{"id": lib.id, "kind": "staging", "exists": lib.path.is_dir()} for lib in store.config.staging]
    return {"rows": sorted(rows.values(), key=lambda row: row["title"]), "mtime": mtime, "places": places,
            "materials": list(store.config.materials), "statuses": list(STATUSES), "priorities": list(PRIORITIES)}


def _clean(fields) -> dict[str, str]:
    if not isinstance(fields, dict) or fields.keys() - set(FIELDS):
        raise ValueError("項目が不正です")
    status, priority, memo = (fields.get(key, "") for key in FIELDS)
    if status not in ("",) + STATUSES:
        raise ValueError("状態が不正です")
    if priority not in ("",) + PRIORITIES:
        raise ValueError("優先度が不正です")
    if not isinstance(memo, str) or len(memo) > MEMO_LIMIT:
        raise ValueError(f"メモは{MEMO_LIMIT}文字以内の文字列で指定してください")
    return {"status": status, "priority": priority, "memo": memo.strip()}


def save(store: Store, title, fields, mtime) -> str | None:
    """Replace one book's hand-entered fields; mtime guards against edits from another screen."""
    clean = _clean(fields)
    with store.lock:
        path = store.config.manage_file
        entries, now = load(store)
        known = {item.title for item in store.items() + store.staging_items()} | entries.keys()
        if not isinstance(title, str) or title not in known:
            raise ValueError("管理表にない本です")
        if now != mtime:
            raise Conflict(now)
        if any(clean.values()):
            entries[title] = {**clean, "updated": datetime.now().astimezone().isoformat(timespec="seconds")}
        else:
            entries.pop(title, None)
        store.backup("_manage/" + path.name, path)
        store._replace(path, json.dumps({"books": dict(sorted(entries.items()))}, ensure_ascii=False, indent=1) + "\n")
        return store.mtime(path)
