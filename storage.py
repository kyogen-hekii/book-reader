"""Logical item/role/file paths, configured folders, and shared conflict-safe saves."""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from threading import RLock
from urllib.parse import quote, unquote, urlsplit
import os
import re
import shutil
import tempfile

from config import Config

EDITABLE = ("body", "notes", "cards")
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}


def reference_path(base: Path, reference: str) -> Path:
    """File that a relative reference in Markdown points to.

    Windows accepts either separator and any letter case. References written there
    keep working on Linux, where the exact name is preferred when it exists.
    """
    path = (base / unquote(reference).replace("\\", "/")).resolve()
    if os.name == "nt" or os.path.exists(path):
        return path
    found = Path(path.anchor)
    for part in path.parts[1:]:
        entry = found / part
        if not os.path.exists(entry):
            try:
                names = sorted(os.listdir(found))
            except OSError:
                return path
            name = next((name for name in names if name.casefold() == part.casefold()), None)
            if name is None:
                return path
            entry = found / name
        found = entry
    return found.resolve()


class Conflict(Exception):
    def __init__(self, mtime):
        self.mtime = mtime


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    root: Path
    folders: dict[str, str]

    def directory(self, role: str) -> Path:
        if role not in self.folders:
            raise ValueError("未知の種類です")
        result = (self.root / self.folders[role]).resolve()
        if not result.is_relative_to(self.root):
            raise ValueError("対象フォルダの外を参照しています")
        return result

    def token(self, role: str, name: str = "") -> str:
        return f"{self.id}/{role}" + (f"/{name}" if name else "")


class Store:
    def __init__(self, config: Config):
        self.config = config
        self.lock = RLock()
        self.backed_up: set[Path] = set()
        self.backup_run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")

    def items(self) -> list[Item]:
        return self._items_in(self.config.libraries)

    def staging_items(self) -> list[Item]:
        """Books in places the management table lists but the reader does not open."""
        return self._items_in(self.config.staging)

    def _items_in(self, libraries) -> list[Item]:
        found = []
        for lib in libraries:
            if not lib.path.is_dir():
                continue
            for directory in sorted(lib.path.iterdir()):
                root = directory.resolve()
                if not directory.is_dir() or directory.name.startswith(".") or not root.is_relative_to(lib.path):
                    continue
                item_id = f"{lib.id}/{directory.name}"
                found.append(Item(item_id, directory.name, root, self.config.folders_for(item_id)))
        return found

    def item(self, item_id: str) -> Item:
        item = next((i for i in self.items() if i.id == item_id), None)
        if not item:
            raise FileNotFoundError("対象が見つかりません")
        return item

    @staticmethod
    def safe_name(name: str) -> str:
        if not isinstance(name, str) or not name or re.search(r'[\\<>:"|?*\x00-\x1f]', name):
            raise ValueError("ファイル名が不正です")
        if PurePosixPath(name).is_absolute() or any(p in ("", ".", "..") or p.startswith(".") or p.endswith((".", " "))
                                                   or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", p)
                                                   for p in name.split("/")):
            raise ValueError("ファイル名が不正です")
        return name

    def resolve(self, token: str, editable=False) -> tuple[Item, str, Path]:
        parts = token.split("/", 3)
        if len(parts) != 4:
            raise ValueError("対象 / 種類 / ファイルを指定してください")
        item = self.item("/".join(parts[:2]))
        role = parts[2]
        if editable and role not in EDITABLE:
            raise ValueError("この種類は編集できません")
        base = item.directory(role)
        path = (base / self.safe_name(parts[3])).resolve()
        if not path.is_relative_to(base):
            raise ValueError("対象フォルダの外を参照しています")
        if editable and path.suffix.lower() != ".md":
            raise ValueError("Markdown ファイルを指定してください")
        return item, role, path

    def files(self, item: Item, role: str, images=False) -> list[str]:
        base = item.directory(role)
        if not base.is_dir():
            return []
        result = []
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(base).as_posix()
            if any(part.startswith(".") for part in path.relative_to(base).parts):
                continue
            if path.is_file() and path.resolve().is_relative_to(base) and (
                path.suffix.lower() in IMAGES if images else path.suffix.lower() == ".md"
            ):
                result.append(rel)
        return result

    def catalog(self) -> list[dict]:
        return [{"id": item.id, "title": item.title,
                 "counts": {role: len(self.files(item, role)) for role in EDITABLE}}
                for item in self.items()]

    @staticmethod
    def mtime(path: Path) -> str | None:
        return str(path.stat().st_mtime_ns) if path.is_file() else None

    def backup(self, token: str, path: Path):
        if path.is_file() and path not in self.backed_up:
            dst = self.config.state / "backups" / self.backup_run / token
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dst)
            self.backed_up.add(path)

    def save(self, token: str, text: str, mtime: str | None = None, *, create=False, force=False) -> str:
        if not isinstance(text, str):
            raise ValueError("本文は文字列で指定してください")
        with self.lock:
            _, _, path = self.resolve(token, editable=True)
            now = self.mtime(path)
            if create:
                if path.exists():
                    raise Conflict(now)
            elif now is None:
                raise FileNotFoundError("ファイルが見つかりません")
            elif not force and now != mtime:
                raise Conflict(now)
            self.backup(token, path)
            self._replace(path, text)
            return self.mtime(path)

    @staticmethod
    def _replace(path: Path, text: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".reader-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            Path(temporary).replace(path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def write_state(self, name: str, text: str) -> Path:
        """Replace a runtime file such as focus.json under the state folder."""
        path = self.config.state / name
        self._replace(path, text)
        return path

    def asset_token(self, item: Item, path: Path) -> str:
        path = path.resolve()
        for role in item.folders:
            base = item.directory(role)
            if path.is_relative_to(base):
                return item.token(role, path.relative_to(base).as_posix())
        raise ValueError("設定されたフォルダの外を参照しています")

    @staticmethod
    def file_url(token: str) -> str:
        return "/files/" + quote(token, safe="/")

    def asset_url(self, item: Item, base: Path, src: str) -> str:
        parsed = urlsplit(src)
        if parsed.scheme or src.startswith("//") or src.startswith("#"):
            return src
        path = reference_path(base.parent, parsed.path)
        return self.file_url(self.asset_token(item, path))

    def document(self, token: str, template=None) -> dict:
        item, role, path = self.resolve(token, editable=True)
        exists = path.is_file()
        if not exists and (role != "cards" or template is None):
            raise FileNotFoundError("ファイルが見つかりません")
        return {"text": path.read_text(encoding="utf-8") if exists else template(path.stem),
                "mtime": self.mtime(path), "item": item.id, "title": item.title, "kind": role,
                "file": path.relative_to(item.directory(role)).as_posix()}
