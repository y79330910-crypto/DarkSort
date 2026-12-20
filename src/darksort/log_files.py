from __future__ import annotations

import codecs
import os
import stat
from pathlib import Path

MAX_LOG_FILE_BYTES = 196_608
MAX_DIAGNOSTIC_BYTES = 64 * 1024 * 1024
LOG_BLOCK = 64 * 1024
MAX_LINE = 8192


def _encoding(sample: bytes) -> str:
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16-le" if sample.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
    if sample.startswith(codecs.BOM_UTF8):
        return "utf-8"
    if sample.isascii():
        return "ascii"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(sample, final=False)
    except UnicodeDecodeError:
        return "gb18030"
    return "utf-8"


def _lines(stream, length, encoding, cancelled, notes, *, skip_partial=False, end_cut=False):
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    pending, long_line = "", False
    while length > 0:
        if cancelled():
            return
        raw = stream.read(min(LOG_BLOCK, length))
        if not raw:
            notes.append("读取期间日志缩短，结果可能不完整。")
            return
        length -= len(raw)
        # A long ASCII startup sequence cannot tell us the encoding of later CJK errors.
        if encoding == "ascii" and not raw.isascii():
            position = stream.tell()
            encoding = _encoding(raw + stream.read(min(length, 4096)))
            stream.seek(position)
            decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        pieces = decoder.decode(raw, final=not length).split("\n")
        for index, part in enumerate(pieces):
            if len(pending) + len(part) > MAX_LINE:
                long_line = True
            pending += part[:MAX_LINE - len(pending)]
            if index == len(pieces) - 1:
                break
            if not skip_partial:
                yield pending.rstrip("\r").lstrip("\ufeff") + (" …[长行截断]" if long_line else "")
            pending, long_line, skip_partial = "", False, False
    if pending and not skip_partial and not end_cut:
        yield pending.rstrip("\r").lstrip("\ufeff") + (" …[长行截断]" if long_line else "")


def log_sections(path: Path, notes: list[str], cancelled):
    """Bounded local diagnostics only. AI attachments continue using load_log's short tail."""
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("请选择普通日志文件。")
        size = info.st_size
        encoding = _encoding(stream.read(min(LOG_BLOCK, size)))
        stream.seek(0)
        if size <= MAX_DIAGNOSTIC_BYTES:
            yield False, _lines(stream, size, encoding, cancelled, notes)
        else:
            half = MAX_DIAGNOSTIC_BYTES // 2
            notes.append("文件超过 64 MiB，仅分析首尾各 32 MiB。末段行号从该段首个完整行计算。")
            yield False, _lines(stream, half, encoding, cancelled, notes, end_cut=True)
            start = size - half
            if encoding.startswith("utf-16"):
                start += start % 2
            marker = "\n".encode(encoding)
            stream.seek(start - len(marker))
            aligned = stream.read(len(marker)) == marker
            yield True, _lines(stream, size - start, encoding, cancelled, notes, skip_partial=not aligned)
        end = os.fstat(stream.fileno())
        if end.st_mtime_ns != info.st_mtime_ns or end.st_size != info.st_size:
            notes.append("日志正在更新，本次仅检查打开时的范围。")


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
