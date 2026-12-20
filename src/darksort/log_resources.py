"""Find resource evidence in scanned installations. Never open a path from a log."""

from __future__ import annotations

import os
import stat
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from darksort.models import Mod
from darksort.resource_import import is_redirect, relative_path

MAX_FALLBACK_DIRS = 12_000
MAX_FALLBACK_FILES = 160_000


@dataclass(frozen=True)
class Match:
    mod: Mod
    relative: str
    size: int
    exact: bool


def locate_resources(
    wanted: set[str], mods: tuple[Mod, ...], notes: list[str], cancelled,
) -> dict[str, list[Match]]:
    """Match exact relative paths, then same-named definitions under the same resource root.

    Only use filenames from directory enumeration for I/O. For example, an EON path can
    refer to a monster packaged under a different monster's folder by a skin author.
    """
    targets, aliases = {}, defaultdict(lambda: defaultdict(list))
    for path in wanted:
        try:
            parts = relative_path(path).casefold().split("/")
        except ValueError:
            continue
        if not 2 <= len(parts) <= 20:
            continue
        node = targets
        for part in parts:
            node = node.setdefault(part, {})
        node[None] = path
        if parts[-1].endswith((".info.darkest", ".art.darkest", ".skel")):
            aliases[parts[0]][parts[-1]].append(path)
    matches, candidates = defaultdict(list), defaultdict(list)
    if not targets:
        return matches
    unavailable = fallback_dirs = fallback_files = 0
    limited = False
    for mod in mods:
        if cancelled():
            break
        root = Path(mod.path)
        try:
            info = root.lstat()
            if is_redirect(info) or not stat.S_ISDIR(info.st_mode):
                unavailable += 1
                continue
            todo = [(root, "", targets, {})]
            while todo:
                if cancelled():
                    return matches
                directory, prefix, names, nearby = todo.pop()
                with os.scandir(directory) as entries:
                    for child in entries:
                        name = child.name.casefold()
                        next_names = names.get(name)
                        if nearby:
                            fallback_files += 1
                            if fallback_files > MAX_FALLBACK_FILES:
                                limited, nearby = True, {}
                        if next_names is None and not nearby:
                            continue
                        entry = child.stat(follow_symlinks=False)
                        if is_redirect(entry):
                            continue
                        relative = prefix + child.name
                        if stat.S_ISREG(entry.st_mode):
                            if next_names and None in next_names:
                                matches[next_names[None]].append(Match(mod, relative, entry.st_size, True))
                            elif name in nearby:
                                for key in nearby[name]:
                                    if len(candidates[key]) < 30:
                                        candidates[key].append(Match(mod, relative, entry.st_size, False))
                        elif stat.S_ISDIR(entry.st_mode) and not name.startswith(".") and name != "_template":
                            extra = aliases.get(name, {}) if not prefix else nearby
                            if extra and not next_names:
                                fallback_dirs += 1
                                if fallback_dirs > MAX_FALLBACK_DIRS:
                                    limited = True
                                    continue
                            if next_names or extra:
                                todo.append((child.path, relative + "/", next_names or {}, extra))
        except OSError:
            unavailable += 1
    if unavailable:
        notes.append(f"{unavailable} 个 Mod 目录未能完整核对，资源归属可能不全。")
    if limited:
        notes.append("同名候选搜索达到上限，仅列出已找到的候选。")
    for key, hits in candidates.items():
        if not matches.get(key):
            matches[key] = hits
    return matches
