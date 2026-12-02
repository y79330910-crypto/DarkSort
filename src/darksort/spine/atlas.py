"""Interpret legacy atlas pages and prepare their PNG regions for Qt rendering."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from math import ceil, floor
from pathlib import Path, PurePosixPath

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QImageReader, QTransform

from darksort.conflicts import safe_relative
from darksort.spine.model import PreviewError

MAX_ATLAS = 1024 * 1024
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 24 * 1024 * 1024
PM_IMAGE = QImage.Format.Format_RGBA8888_Premultiplied


@dataclass(frozen=True, slots=True)
class AtlasRegion:
    name: str
    x: int
    y: int
    width: int
    height: int
    original_width: int
    original_height: int
    offset_x: int
    offset_y: int
    rotated: bool

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        left = self.offset_x / self.original_width
        top = 1 - (self.offset_y + self.height) / self.original_height
        return (
            left,
            top,
            left + self.width / self.original_width,
            top + self.height / self.original_height,
        )


@dataclass(frozen=True, slots=True)
class AtlasPage:
    name: str
    width: int
    height: int
    premultiplied: bool
    regions: tuple[AtlasRegion, ...]


@dataclass(frozen=True, slots=True)
class Texture:
    image: QImage
    atlas: AtlasRegion
    source: QRectF

    def uv(self, u: float, v: float) -> tuple[float, float]:
        return (
            (self.source.x() + self.source.width() * u) / self.image.width(),
            (self.source.y() + self.source.height() * v) / self.image.height(),
        )


def int_fields(properties: dict[str, str], key: str, count: int, default=None):
    if key not in properties:
        if default is None:
            raise PreviewError(f"贴图图集缺少 {key}")
        return default
    pieces = properties[key].split(",")
    if len(pieces) != count:
        raise PreviewError(f"贴图图集的 {key} 字段无效")
    try:
        return tuple(int(v) for v in pieces)
    except ValueError as exc:
        raise PreviewError(f"贴图图集的 {key} 字段无效") from exc


def parse_region(name: str, props: dict[str, str]) -> AtlasRegion:
    if "bounds" in props:
        x, y, width, height = int_fields(props, "bounds", 4)
    else:
        x, y = int_fields(props, "xy", 2)
        width, height = int_fields(props, "size", 2)
    if "offsets" in props:
        dx, dy, original_width, original_height = int_fields(props, "offsets", 4)
    else:
        dx, dy = int_fields(props, "offset", 2, (0, 0))
        original_width, original_height = int_fields(props, "orig", 2, (width, height))
    rotation = props.get("rotate", "false").casefold()
    if rotation not in ("false", "0", "true", "90"):
        raise PreviewError(f"{name} · 不支持的贴图旋转 {rotation}")
    if (
        not 0 < width <= 8192
        or not 0 < height <= 8192
        or min(x, y, dx, dy) < 0
        or not dx + width <= original_width <= 32768
        or not dy + height <= original_height <= 32768
    ):
        raise PreviewError(f"{name} · 贴图区尺寸或裁切偏移无效")
    return AtlasRegion(
        name,
        x,
        y,
        width,
        height,
        original_width,
        original_height,
        dx,
        dy,
        rotation in ("true", "90"),
    )


def parse_atlas(text: str) -> tuple[AtlasPage, ...]:
    pages = []
    entries: list[tuple[str, dict[str, str]]] = []
    names = set()
    for raw in [*text.splitlines(), ""]:
        line = raw.strip()
        if not line:
            if not entries:
                continue
            name, props = entries[0]
            if safe_relative(name) is None or PurePosixPath(name).suffix.casefold() != ".png":
                raise PreviewError(f"图集纹理路径无效：{name}")
            width, height = int_fields(props, "size", 2, (0, 0))
            if min(width, height) < 0 or max(width, height) > 8192 or bool(width) != bool(height):
                raise PreviewError(f"{name} · 图集尺寸无效")
            regions = tuple(parse_region(region, values) for region, values in entries[1:])
            pages.append(AtlasPage(name, width, height, props.get("pma") == "true", regions))
            entries.clear()
        elif ":" in line:
            key, _, value = line.partition(":")
            if not entries:
                raise PreviewError("图集属性出现在文件名之前")
            entries[-1][1][key.strip()] = value.strip()
        else:
            if entries:
                if line in names:
                    raise PreviewError(f"贴图区名称重复：{line}")
                names.add(line)
                if len(names) > 4096:
                    raise PreviewError("贴图区数量超出上限")
            entries.append((line, {}))
        if len(pages) > 16:
            raise PreviewError("图集页数超出上限")
    if not pages:
        raise PreviewError("图集没有 PNG 页面")
    return tuple(pages)


def read_atlas(path: Path) -> tuple[AtlasPage, ...]:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_ATLAS + 1)
        if len(data) > MAX_ATLAS:
            raise PreviewError("图集文件大于 1 MiB")
        return parse_atlas(data.decode("utf-8-sig"))
    except (OSError, UnicodeError, PreviewError) as exc:
        raise PreviewError(f"{path.name} · {exc}") from exc


def read_png(path: Path, pixel_limit: int = MAX_PIXELS, *, premultiplied: bool = False) -> QImage:
    try:
        if not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            raise PreviewError(f"{path.name} · PNG 文件不存在或大于 64 MiB")
    except OSError as exc:
        raise PreviewError(f"{path.name} · {exc}") from exc
    reader = QImageReader(str(path), b"png")
    size = reader.size()
    if (
        not size.isValid()
        or max(size.width(), size.height()) > 8192
        or not 0 < size.width() * size.height() <= pixel_limit
    ):
        raise PreviewError(f"{path.name} · 无法识别 PNG 或纹理尺寸超出上限")
    image = reader.read()
    if image.isNull():
        raise PreviewError(f"{path.name} · PNG 解码失败（{reader.errorString()}）")
    if premultiplied:
        image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        image.reinterpretAsFormat(PM_IMAGE)
        return image
    return image.convertToFormat(PM_IMAGE)


def crop_texture(
    image: QImage, region: AtlasRegion, scale: float, uv: tuple[float, ...]
) -> Texture:
    u0, v0, u1, v1 = uv
    px, py, w, h = (v * scale for v in (region.x, region.y, region.width, region.height))
    # Keep the pixels needed for filtering and for legacy meshes with UVs outside their region.
    if region.rotated:
        left, top, right, bottom = px + v0 * h, py + (1 - u1) * w, px + v1 * h, py + (1 - u0) * w
    else:
        left, top, right, bottom = px + u0 * w, py + v0 * h, px + u1 * w, py + v1 * h
    x0, y0 = max(0, floor(left) - 1), max(0, floor(top) - 1)
    x1, y1 = min(image.width(), ceil(right) + 1), min(image.height(), ceil(bottom) + 1)
    cropped = image.copy(x0, y0, x1 - x0, y1 - y0)
    if region.rotated:
        cropped = cropped.transformed(
            QTransform().rotate(90), Qt.TransformationMode.FastTransformation
        )
        source = QRectF(y1 - py - w, px - x0, w, h)
    else:
        source = QRectF(px - x0, py - y0, w, h)
    if cropped.isNull():
        raise PreviewError(f"{region.name} · 无法裁切贴图区域")
    return Texture(cropped, region, source)


def load_textures(
    pages: tuple[AtlasPage, ...],
    locate: Callable[[str], Path | None],
    needed: dict[str, tuple[float, ...]],
    cancelled: Callable[[], bool],
) -> dict[str, Texture]:
    textures = {}
    pixels_left = MAX_PIXELS
    for page in pages:
        if cancelled():
            raise PreviewError("预览读取已取消")
        regions = [region for region in page.regions if region.name in needed]
        if not regions:
            continue
        path = locate(page.name)
        if path is None:
            raise PreviewError(f"图集找不到纹理 {page.name}")
        image = read_png(path, pixels_left, premultiplied=page.premultiplied)
        pixels_left -= image.width() * image.height()
        width, height = page.width or image.width(), page.height or image.height()
        if image.width() * height != image.height() * width:
            raise PreviewError(
                f"{path.name} · 纹理尺寸 {image.width()}×{image.height()} "
                f"与图集 {width}×{height} 不匹配"
            )
        scale = image.width() / width
        for region in regions:
            pw, ph = (
                (region.height, region.width) if region.rotated else (region.width, region.height)
            )
            if region.x + pw > width or region.y + ph > height:
                raise PreviewError(f"{region.name} · 贴图区超出 {page.name}")
            texture = crop_texture(image, region, scale, needed[region.name])
            pixels_left -= texture.image.width() * texture.image.height()
            if pixels_left < 0:
                raise PreviewError("纹理内存超出上限")
            textures[region.name] = texture
    return textures
