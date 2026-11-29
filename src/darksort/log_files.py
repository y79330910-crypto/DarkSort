from __future__ import annotations

import codecs
from pathlib import Path

MAX_LOG_FILE_BYTES = 196_608


def load_log(path: Path) -> tuple[str, bool]:
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        stream.seek(0)
        header = stream.read(3)
        start = max(0, size - MAX_LOG_FILE_BYTES)
        if header.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16-le" if header.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
            stream.seek(start - start % 2)
            text = stream.read(MAX_LOG_FILE_BYTES + 1).decode(encoding, errors="replace").lstrip("\ufeff")
            if start and "\n" in text:
                text = text.partition("\n")[2]
        else:
            stream.seek(start)
            raw = stream.read(MAX_LOG_FILE_BYTES)
            if start and b"\n" in raw:
                raw = raw.partition(b"\n")[2]
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gb18030", errors="replace")
    return text, bool(start)
