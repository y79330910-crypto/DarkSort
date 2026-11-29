"""Fetch the pinned upstream WinSparkle tools used by Windows packaging."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

from darksort.storage import atomic_bytes

VERSION = "0.9.4"
SIZE = 27366440
SHA256 = "6037df37fc263bd1650a1c4949681a9d40ffe991d01f35892a406cb5d103c976"
ASSET = f"WinSparkle-{VERSION}"
URLS = (
    "https://api.github.com/repos/vslavik/winsparkle/releases/assets/487218456?download=1",
    f"https://github.com/vslavik/winsparkle/releases/download/v{VERSION}/{ASSET}.zip",
)
FILES = {
    "x64/Release/WinSparkle.dll": "WinSparkle.dll",
    "bin/winsparkle-tool.exe": "winsparkle-tool.exe",
    "COPYING": "WinSparkle-LICENSE.txt",
}


def prepare(root: Path) -> Path:
    archive_path = root / "build" / f"{ASSET}.zip"
    directory = root / "build" / ASSET
    if archive_path.is_file():
        payload = archive_path.read_bytes()
    else:
        for url in URLS:
            try:
                request = Request(url, headers={"Accept": "application/octet-stream", "User-Agent": "DarkSort build"})
                with urlopen(request, timeout=25) as response:
                    payload = response.read(SIZE + 1)
                if len(payload) == SIZE and hashlib.sha256(payload).hexdigest() == SHA256:
                    break
            except OSError:
                continue
        else:
            raise OSError("Unable to download the pinned WinSparkle release.")
        atomic_bytes(archive_path, payload)
    if len(payload) != SIZE or hashlib.sha256(payload).hexdigest() != SHA256:
        raise ValueError("The WinSparkle archive does not match the pinned SHA-256.")
    with ZipFile(archive_path) as archive:
        for source, filename in FILES.items():
            atomic_bytes(directory / filename, archive.read(f"{ASSET}/{source}"))
    return directory


if __name__ == "__main__":
    print(prepare(Path(__file__).resolve().parents[1]))
