"""Vendor the pinned HTML sanitizer and its license from npm, verifying integrity."""
import base64
import hashlib
import io
import json
from pathlib import Path
import tarfile
from urllib.request import urlopen

VERSION = "3.4.16"
destination = Path(__file__).resolve().parents[1] / "web" / "vendor"
with urlopen(f"https://registry.npmjs.org/dompurify/{VERSION}", timeout=30) as response:
    package = json.load(response)
distribution = package["dist"]
with urlopen(distribution["tarball"], timeout=30) as response:
    archive = response.read()
actual = "sha512-" + base64.b64encode(hashlib.sha512(archive).digest()).decode()
if actual != distribution["integrity"]:
    raise ValueError("DOMPurify integrity verification failed")
with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package_tar:
    for source, target in (("dist/purify.min.js", "purify.min.js"), ("LICENSE", "dompurify-LICENSE")):
        (destination / target).write_bytes(package_tar.extractfile("package/" + source).read())
(destination / "html-versions.json").write_text(json.dumps({"dompurify": {
    "version": VERSION, "url": distribution["tarball"], "integrity": actual,
}}, indent=2) + "\n", encoding="utf-8")
print("Vendored DOMPurify", VERSION)
