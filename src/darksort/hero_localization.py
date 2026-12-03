"""Read only the localization keys needed by the hero archive."""

from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from os import fstat
from pathlib import PurePosixPath
from struct import iter_unpack, unpack_from
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from darksort.actor_assets import LocalAsset
from darksort.adapters.dson import name_hash

LANGUAGES = ("schinese", "english")
MAX_LOCALIZATION = 16 * 1024 * 1024
ENTRY_IDS = re.compile(rb"""<entry\b[^<>]*?\bid\s*=\s*["']([^"']+)["']""")


def resource_bytes(asset: LocalAsset, limit: int) -> bytes:
    with asset.path().open("rb") as stream:
        size = fstat(stream.fileno()).st_size
        if size > limit:
            raise ValueError(f"{asset.relative} · 文件超出大小限制")
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError(f"{asset.relative} · 读取期间文件发生变化")
    return data


@lru_cache(maxsize=8192)
def localization_hash(key: str) -> int:
    return name_hash(key.encode("utf-8"))


def compiled_strings(data: bytes, requested: set[str], legacy: bool) -> dict[str, str]:
    start = 4104 if legacy else 4108
    if len(data) < start:
        raise ValueError("本地化文件头不完整")
    if legacy:
        values, text = unpack_from("<II", data)
        groups = values
    else:
        groups, values, text = unpack_from("<III", data)
    if (
        not start <= groups <= values <= text <= len(data)
        or (groups - start) % 12
        or (values - groups) % 8
        or (text - values) % 12
    ):
        raise ValueError("本地化索引位置无效")

    hashes = {key: localization_hash(key) for key in requested}
    counts = Counter(hashes.values())
    wanted = {value: key for key, value in hashes.items() if counts[value] == 1}
    result = {}
    view = memoryview(data)
    for hash_value, a, b in iter_unpack("<III", view[start:groups]):
        key = wanted.get(hash_value)
        if key is None or key in result:
            continue
        if legacy:
            groups_for_key = [(b, a)]
        else:
            if a + b > (values - groups) // 8:
                raise ValueError("本地化字符串组索引越界")
            groups_for_key = iter_unpack("<II", view[groups + a * 8 : groups + (a + b) * 8])
        for index, count in groups_for_key:
            if index + count > (text - values) // 12:
                raise ValueError("本地化字符串索引越界")
            records = view[values + index * 12 : values + (index + count) * 12]
            for relative, size, _ in iter_unpack("<III", records):
                end = text + relative + size
                if not size or end > len(data) or data[end - 1] != 0:
                    raise ValueError("本地化字符串长度无效")
                try:
                    value = data[text + relative : end - 1].decode("utf-8").strip()
                except UnicodeDecodeError:
                    continue
                if value and "\0" not in value and len(value) <= 512:
                    result[key] = value
                    break
            if key in result:
                break
    return result


def read_names(
    assets: list[LocalAsset],
    requested: set[str],
    issues: list[str],
    cancelled,
) -> dict[tuple[str, str], str]:
    names = {}
    formats = {".loc2": 0, ".loc": 1, ".xml": 2}
    ordered = sorted(
        assets,
        key=lambda asset: (
            formats[PurePosixPath(asset.relative).suffix.casefold()],
            asset.relative.casefold(),
        ),
    )
    for asset in ordered:
        if cancelled() or not requested:
            break
        path = PurePosixPath(asset.relative.casefold())
        pending = {
            lang: requested - {key for language, key in names if language == lang}
            for lang in LANGUAGES
        }
        try:
            if path.suffix in (".loc2", ".loc"):
                lang = next(
                    (
                        lang
                        for lang in LANGUAGES
                        if path.stem == lang or path.stem.endswith(f"_{lang}")
                    ),
                    None,
                )
                if lang and pending[lang]:
                    values = compiled_strings(
                        resource_bytes(asset, MAX_LOCALIZATION),
                        pending[lang],
                        path.suffix == ".loc",
                    )
                    names.update({(lang, key): value for key, value in values.items()})
            elif any(pending.values()):
                data = resource_bytes(asset, MAX_LOCALIZATION)
                wanted = {key.encode("utf-8") for keys in pending.values() for key in keys}
                if not data.startswith((b"\xff\xfe", b"\xfe\xff")) and not any(
                    match[1] in wanted for match in ENTRY_IDS.finditer(data)
                ):
                    continue
                root = fromstring(data)
                for language in root.findall(".//language"):
                    lang = language.get("id", "").casefold()
                    if not pending.get(lang):
                        continue
                    for entry in language.findall("entry"):
                        key = entry.get("id", "")
                        if key in pending[lang] and entry.text:
                            value = entry.text.strip()
                            if 0 < len(value) <= 512:
                                names.setdefault((lang, key), value)
        except (OSError, ValueError, ParseError, DefusedXmlException) as exc:
            issues.append(f"{asset.root.name} / {path.name} · {exc}")
    return names
