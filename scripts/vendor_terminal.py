"""Download pinned browser terminal assets; no Node build is needed at runtime."""
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile
from urllib.request import urlopen

PACKAGES = {
    "@xterm/xterm": ("6.0.0", {"lib/xterm.js": "xterm.js", "css/xterm.css": "xterm.css"}),
    "@xterm/addon-fit": ("0.11.0", {"lib/addon-fit.js": "xterm-fit.js"}),
    "@xterm/addon-webgl": ("0.19.0", {"lib/addon-webgl.js": "xterm-webgl.js"}),
    "@xterm/addon-serialize": ("0.14.0", {"lib/addon-serialize.js": "xterm-serialize.js"}),
}
# Windows Terminal's default font. It ships inside Windows Terminal, not as a system font,
# so the browser needs its own copy. Only the subsets a terminal draws are kept.
FONT = ("@fontsource/cascadia-mono", "5.3.0", ("latin", "latin-ext", "symbols2", "braille"), (400, 700))


def fetch(name, version):
    with urlopen(f"https://registry.npmjs.org/{name}/{version}", timeout=30) as response:
        metadata = json.load(response)
    with urlopen(metadata["dist"]["tarball"], timeout=120) as response:
        payload = response.read()
    digest = "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode()
    if digest != metadata["dist"]["integrity"]:
        raise ValueError(f"Integrity check failed: {name}")
    return metadata, tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz")


def main():
    destination = Path(__file__).resolve().parents[1] / "web/vendor"
    for name, (version, files) in PACKAGES.items():
        metadata, archive = fetch(name, version)
        with archive:
            for source, target in (files | {"LICENSE": name.split("/")[-1] + "-LICENSE"}).items():
                if source == "LICENSE" and "package/LICENSE" not in archive.getnames():
                    # addon-serialize omits the project license from its npm tarball.
                    assert metadata["license"] == "MIT"
                    payload = (destination / "xterm-LICENSE").read_bytes()
                else:
                    payload = archive.extractfile("package/" + source).read()
                (destination / target).write_bytes(payload)
        print(name, version)

    name, version, subsets, weights = FONT
    _, archive = fetch(name, version)
    (destination / "fonts").mkdir(exist_ok=True)
    faces = []
    with archive:
        (destination / "cascadia-mono-LICENSE").write_bytes(archive.extractfile("package/LICENSE").read())
        for weight in weights:
            css = archive.extractfile(f"package/{weight}.css").read().decode("utf-8")
            for subset in subsets:
                stem = f"cascadia-mono-{subset}-{weight}-normal"
                face = re.search(rf"/\* {re.escape(stem)} \*/\n@font-face \{{.*?\}}", css, re.S).group(0)
                # Serve woff2 only; every browser that runs xterm.js 6 reads it.
                faces.append(re.sub(r"src: url\(\./files/([^)]+\.woff2)\) format\('woff2'\)[^;]*;",
                                    r"src: url(./fonts/\1) format('woff2');", face))
                file = f"files/{stem}.woff2"
                (destination / "fonts" / Path(file).name).write_bytes(archive.extractfile("package/" + file).read())
    (destination / "cascadia-mono.css").write_text("\n\n".join(faces) + "\n", encoding="utf-8")
    print(name, version)

    versions = {name: entry[0] for name, entry in PACKAGES.items()} | {FONT[0]: FONT[1]}
    (destination / "xterm-versions.json").write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
