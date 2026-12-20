"""Read Steam's local DD1 snapshot. Never query Steam, schedule downloads or edit ACFs."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import vdf

from darksort.models import Mod, ScanIssue, ScanResult, Source, WorkshopUpdate
from darksort.scanning.discovery import APP_ID

MAX_ACF = 16 * 1024 * 1024


def _number(value: object) -> int:
    if isinstance(value, str) and 0 < len(value) <= 20 and value.isascii() and value.isdecimal():
        return int(value)
    return 0


def _check_library(path: Path, installed: list[Mod], result: ScanResult) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError("清单是目录跳转或链接")
    with path.open("rb") as stream:
        raw = stream.read(MAX_ACF + 1)
    if len(raw) > MAX_ACF:
        raise ValueError("清单大于 16 MiB")
    state = vdf.loads(raw.decode("utf-8-sig")).get("AppWorkshop", {})
    if not isinstance(state, dict) or state.get("appid") != APP_ID:
        raise ValueError("未找到 DD1 工坊数据")
    items = state.get("WorkshopItemsInstalled")
    details = state.get("WorkshopItemDetails")
    if not isinstance(items, dict) or not isinstance(details, dict):
        raise ValueError("工坊安装或版本表不完整")
    for mod in installed:
        current, target = items.get(mod.workshop_id), details.get(mod.workshop_id)
        if not isinstance(current, dict) or not isinstance(target, dict):
            continue
        before, after = _number(current.get("manifest")), _number(target.get("latest_manifest"))
        old = _number(current.get("timeupdated"))
        new = _number(target.get("latest_timeupdated"))
        # A global NeedsUpdate flag or a different manifest alone is not a per-item update.
        if not before or not after or not 0 < old <= new <= 4_102_444_800:
            continue
        if before != after and old == new:
            continue
        result.workshop_checked += 1
        if before != after:
            result.workshop_updates.append(WorkshopUpdate(mod.key, old, new))


def check_workshop_versions(result: ScanResult) -> None:
    libraries = defaultdict(list)
    for mod in result.mods:
        if mod.source != Source.WORKSHOP or not mod.workshop_id:
            continue
        folder = Path(mod.path)
        base = folder.parent
        if (
            folder.name == mod.workshop_id and base.name == APP_ID
            and base.parent.name.casefold() == "content"
            and base.parent.parent.name.casefold() == "workshop"
        ):
            libraries[base.parent.parent / f"appworkshop_{APP_ID}.acf"].append(mod)
    for path, mods in libraries.items():
        try:
            _check_library(path, mods, result)
        except FileNotFoundError:
            continue
        except (ValueError, SyntaxError, OSError, TypeError, RecursionError) as exc:
            result.issues.append(ScanIssue(str(path), f"工坊版本无法核对，仍可管理 Mod：{exc}"))
