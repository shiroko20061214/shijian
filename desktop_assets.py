"""Refresh the pinned, offline Bootstrap resources used by the desktop application."""
import base64
import hashlib
import io
import json
import tarfile
import urllib.request
from pathlib import Path

DEST = Path(__file__).parent / "ntqq" / "ui" / "vendor"
ICONS = "chat-square-text layers folder2-open search people person clock download sliders x-lg arrow-up-right arrow-left arrow-right hdd-stack window-stack play-circle file-earmark-text database-check grid-1x2 moon-stars sun check2-circle three-dots arrow-clockwise info-circle collection chevron-down clipboard zoom-in journal-text".split()


def fetch(package, version, files):
    with urllib.request.urlopen(f"https://registry.npmjs.org/{package}/{version}", timeout=40) as r:
        meta = json.load(r)["dist"]
    with urllib.request.urlopen(meta["tarball"], timeout=60) as r:
        blob = r.read()
    digest = "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()
    if digest != meta["integrity"]:
        raise ValueError(f"{package}: integrity check failed")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for source, name in files:
            (DEST / name).write_bytes(archive.extractfile("package/" + source).read())


if __name__ == "__main__":
    DEST.mkdir(parents=True, exist_ok=True)
    fetch("bootstrap", "5.3.8", [("dist/css/bootstrap.min.css", "bootstrap.min.css"), ("LICENSE", "Bootstrap-LICENSE.txt")])
    fetch("bootstrap-icons", "1.13.1", [("LICENSE", "Bootstrap-Icons-LICENSE.txt")] +
          [(f"icons/{i}.svg", i + ".svg") for i in ICONS])

