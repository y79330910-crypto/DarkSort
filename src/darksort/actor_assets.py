"""Darkest Dungeon actor art lookup, independent of the catalog and the renderer."""

from __future__ import annotations

import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from darksort.conflicts import safe_relative


@dataclass(frozen=True, slots=True)
class LocalAsset:
    root: Path
    relative: str

    def path(self) -> Path:
        relative = safe_relative(self.relative)
        if relative is None:
            raise ValueError(f"不安全的资源路径：{self.relative}")
        path = self.root
        for part in ("", *relative.split("/")):
            path = path / part
            info = path.lstat()
            if (
                stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError(f"资源路径指向其他位置：{relative}")
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"资源不是普通文件：{relative}")
        return path


@dataclass(frozen=True, slots=True)
class ArtLayer:
    label: str
    files: dict[str, LocalAsset]  # Actor-relative paths, with original spelling kept by LocalAsset.

    def palettes(self) -> dict[str, str]:
        names = {}
        for key, asset in self.files.items():
            palette, _, subpath = key.partition("/")
            if palette not in ("anim", "fx") and (
                subpath.startswith("anim/")
                or "/" not in subpath
                and subpath.endswith("_portrait_roster.png")
            ):
                original = asset.relative.split("/")[-len(key.split("/"))]
                names.setdefault(palette, original)
        return names


@dataclass(frozen=True, slots=True)
class Action:
    name: str
    stem: str
    skel: LocalAsset | None
    atlas: LocalAsset | None


@dataclass(frozen=True, slots=True)
class Appearance:
    label: str
    palette: str
    layers: tuple[ArtLayer, ...]

    def prefixes(self) -> tuple[str, ...]:
        return (f"{self.palette}/anim/", "anim/") if self.palette else ("anim/",)

    def portrait(self) -> LocalAsset | None:
        prefix = f"{self.palette}/" if self.palette else ""
        for layer in self.layers:
            for directory in dict.fromkeys((prefix, "")):
                for key, asset in layer.files.items():
                    if (
                        key.startswith(directory)
                        and "/" not in key[len(directory) :]
                        and key.endswith(("_portrait_roster.png", "_guild_header.png"))
                    ):
                        return asset
        return None

    def actions(self) -> tuple[Action, ...]:
        parts: dict[str, dict[str, LocalAsset]] = {}
        for layer in self.layers:
            for prefix in self.prefixes():
                for relative, asset in layer.files.items():
                    if not relative.startswith(prefix):
                        continue
                    file = PurePosixPath(relative)
                    if file.suffix in (".skel", ".atlas"):
                        parts.setdefault(file.stem, {}).setdefault(file.suffix, asset)
        results = []
        for stem, files in parts.items():
            original = PurePosixPath(next(iter(files.values())).relative).stem
            action = original.split(".", 2)[-1] if ".sprite." in original.casefold() else original
            results.append(Action(action, stem, files.get(".skel"), files.get(".atlas")))
        return tuple(
            sorted(results, key=lambda action: (action.name.casefold() != "idle", action.stem))
        )

    def page(self, action: Action, name: str) -> Path | None:
        asset = self.page_asset(action, name)
        return asset.path() if asset else None

    def source(self, asset: LocalAsset) -> str:
        key = "/".join(asset.relative.split("/")[2:]).casefold()
        return next(
            (layer.label for layer in self.layers if layer.files.get(key) == asset),
            asset.root.name,
        )

    def page_asset(self, action: Action, name: str) -> LocalAsset | None:
        relative = safe_relative(name)
        if not relative:
            return None
        atlas_folder = ""
        if action.atlas:
            actor_path = PurePosixPath(*action.atlas.relative.split("/")[2:])
            segments = actor_path.parts
            if "anim" in (p.casefold() for p in segments[:-1]):
                index = next(i for i, p in enumerate(segments[:-1]) if p.casefold() == "anim")
                atlas_folder = "/".join(segments[index + 1 : -1])
                if atlas_folder:
                    atlas_folder += "/"
        for layer in self.layers:
            for prefix in self.prefixes():
                for subpath in dict.fromkeys((atlas_folder + relative, relative)):
                    asset = layer.files.get(prefix + subpath.casefold())
                    if asset:
                        return asset
        return None
