"""Build the file manifest and signed WinSparkle feed for a DarkSort release."""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

from winsparkle import prepare

from darksort.storage import atomic_bytes, atomic_json
from darksort.updates import MANIFEST, MAX_MANIFEST, REPO, bundle_manifest, version_key

SPARKLE = "http://www.andymatuschak.org/xml-namespaces/sparkle"
KEY_FILE = Path("packaging/update-public-key.txt")


def write_manifest(directory: Path, version: str) -> None:
    files = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file() and path != directory / MANIFEST:
            with path.open("rb") as stream:
                files[path.relative_to(directory).as_posix()] = {
                    "size": path.stat().st_size,
                    "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
                }
    manifest = {"format": 1, "platform": "windows-x64", "version": version, "files": files}
    bundle_manifest(manifest)
    atomic_json(directory / MANIFEST, manifest, max_bytes=MAX_MANIFEST)


def signed_appcast(root: Path, version: str, key: Path, notes: Path) -> Path:
    version_key(version)
    signing_tool = prepare(root) / "winsparkle-tool.exe"
    payload = root / "dist" / f"DarkSort-{version}-windows-x64.zip"
    public = (root / KEY_FILE).read_text(encoding="ascii").strip()
    if len(base64.b64decode(public, validate=True)) != 32:
        raise ValueError("The pinned public key is invalid.")
    signature = subprocess.check_output([str(signing_tool), "sign", "-f", str(key), str(payload)], text=True).strip()
    if len(base64.b64decode(signature, validate=True)) != 64:
        raise ValueError("The signer did not produce an Ed25519 signature.")
    subprocess.run(
        [str(signing_tool), "verify", "-p", public, "-s", signature, str(payload)], check=True,
    )
    size = payload.stat().st_size
    ET.register_namespace("sparkle", SPARKLE)
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "DarkSort · 正式版更新"
    ET.SubElement(channel, "link").text = f"{REPO}/releases/latest"
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = f"DarkSort {version}"
    changes = html.escape(notes.read_text(encoding="utf-8-sig").strip()).replace("\n", "<br>")
    ET.SubElement(item, "description").text = (
        f"<p><strong>下载大小 {size / 1024**2:.1f} MiB</strong></p><p>{changes}</p>"
    )
    ET.SubElement(item, "enclosure", {
        "url": f"{REPO}/releases/download/v{version}/{payload.name}",
        "length": str(size),
        "type": "application/zip",
        f"{{{SPARKLE}}}os": "windows-x64",
        f"{{{SPARKLE}}}version": version,
        f"{{{SPARKLE}}}shortVersionString": version,
        f"{{{SPARKLE}}}edSignature": signature,
    })
    destination = root / "dist" / "darksort-appcast.xml"
    atomic_bytes(destination, ET.tostring(rss, encoding="utf-8", xml_declaration=True))
    return destination


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    manifest = commands.add_parser("manifest")
    manifest.add_argument("directory", type=Path)
    manifest.add_argument("version")
    appcast = commands.add_parser("appcast")
    appcast.add_argument("version")
    appcast.add_argument("--key", type=Path, required=True)
    appcast.add_argument("--notes", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "manifest":
        write_manifest(args.directory, args.version)
    else:
        print(signed_appcast(Path(__file__).resolve().parents[1], args.version, args.key, args.notes))


if __name__ == "__main__":
    main()
