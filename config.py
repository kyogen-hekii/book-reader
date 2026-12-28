"""User configuration; all configured paths are anchored to the TOML file."""
from dataclasses import dataclass
import ipaddress
from pathlib import Path, PurePosixPath
import re
import socket
import tomllib

APP_DIR = Path(__file__).resolve().parent
LOOPBACK = ("localhost", "127.0.0.1")
DEFAULT_FOLDERS = dict(body="book", notes="notes", cards="cards", figures="figures",
                       originals="original", exports="exports")


@dataclass(frozen=True)
class Library:
    id: str
    path: Path


@dataclass(frozen=True)
class Config:
    path: Path
    host: str
    port: int
    libraries: tuple[Library, ...]
    folders: dict[str, str]
    overrides: dict[str, dict[str, str]]
    claude: str
    chromium: str
    state: Path
    terminal_command: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = ()

    def folders_for(self, item_id: str) -> dict[str, str]:
        return self.folders | self.overrides.get(item_id, {})

    @property
    def local_only(self) -> bool:
        return self.host in LOOPBACK

    @property
    def self_host(self) -> str:
        """Address this machine uses to reach its own server (PDF printing)."""
        return "127.0.0.1" if self.local_only or self.host == "0.0.0.0" else self.host

    def accepts_host(self, name: str | None) -> bool:
        """Whether a request's Host names this server.

        A page on another site can point its own domain name at this address (DNS
        rebinding), so only known names are accepted. An IP address cannot be rebound.
        """
        name = (name or "").lower()
        if name in LOOPBACK:
            return True
        if self.local_only:
            return False
        try:
            ipaddress.ip_address(name)
            return True
        except ValueError:
            machine = socket.gethostname().lower()
            short = machine.split(".", 1)[0]
            return name in (machine, short, short + ".local", *self.allowed_hosts)


def _folders(value: dict) -> dict[str, str]:
    if not isinstance(value, dict) or value.keys() - DEFAULT_FOLDERS.keys():
        raise ValueError("folders / overrides に未知の種類があります")
    result = {}
    for role, name in value.items():
        if not isinstance(name, str) or not name or "\\" in name or ":" in name:
            raise ValueError(f"フォルダ指定が不正です: {role}")
        parts = PurePosixPath(name)
        if parts.is_absolute() or any(p in (".", "..") for p in name.split("/")):
            raise ValueError(f"本のフォルダ内の相対パスを指定してください: {role}")
        result[role] = name
    return result


def load(path: Path | None = None) -> Config:
    path = (path or APP_DIR / "config.toml").resolve()
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    server = data.get("server", {})
    host = server.get("host", "127.0.0.1")
    if host != "localhost":
        try:
            host = str(ipaddress.IPv4Address(str(host)))
        except ValueError:
            raise ValueError("server.host は localhost か IPv4 アドレス（全インターフェースは 0.0.0.0）を指定してください") from None
    allowed_hosts = server.get("allowed_hosts", [])
    if not isinstance(allowed_hosts, list) or any(
            not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9.-]+", name) for name in allowed_hosts):
        raise ValueError("server.allowed_hosts はホスト名（http:// やポートを含めない）の文字列配列で指定してください")
    port = server.get("port", 8010)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
        raise ValueError("port は 0〜65535 の整数を指定してください")
    libraries = []
    for entry in data.get("libraries", []):
        lib_id = entry.get("id", "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", lib_id):
            raise ValueError("libraries.id は英数字・ハイフン・下線で指定してください")
        if any(lib.id == lib_id for lib in libraries):
            raise ValueError(f"libraries.id が重複しています: {lib_id}")
        libraries.append(Library(lib_id, (path.parent / entry["path"]).resolve()))
    if not libraries:
        raise ValueError("libraries を1つ以上指定してください")
    folders = DEFAULT_FOLDERS | _folders(data.get("folders", {}))
    overrides = {key: _folders(value) for key, value in data.get("overrides", {}).items()}
    for item_id in overrides:
        if item_id.split("/", 1)[0] not in {lib.id for lib in libraries}:
            raise ValueError(f"overrides のライブラリが未登録です: {item_id}")
    for mapping in [folders] + [folders | value for value in overrides.values()]:
        names = list(mapping.values())
        if any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
               for i, a in enumerate(names) for b in names[i + 1:]):
            raise ValueError("種類ごとのフォルダは重ならないように指定してください")
    integrations = data.get("integrations", {})
    command = data.get("terminal", {}).get("command", [])
    if not isinstance(command, list) or any(not isinstance(arg, str) or "\0" in arg for arg in command):
        raise ValueError("terminal.command はコマンドと引数の文字列配列で指定してください")
    if command and not command[0]:
        raise ValueError("terminal.command のコマンドが空です")
    if command and ("/" in command[0] or "\\" in command[0]):
        command[0] = str((path.parent / command[0]).resolve())
    chromium = integrations.get("chromium", "")
    if chromium and ("/" in chromium or "\\" in chromium):
        chromium = str((path.parent / chromium).resolve())
    return Config(path, host, port, tuple(libraries), folders, overrides,
                  integrations.get("claude", "claude"), chromium,
                  (path.parent / data.get("runtime", {}).get("path", ".state")).resolve(), tuple(command),
                  tuple(name.lower() for name in allowed_hosts))
