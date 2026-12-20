"""Load and draw a single skeleton without a dependency on catalog or widget state."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QImage, QPainter, QPainterPath, QTransform

from darksort.spine.atlas import PM_IMAGE, Texture, load_textures, read_atlas
from darksort.spine.binary import read_skeleton
from darksort.spine.model import Animation, BlendMode, Mesh, Point, PreviewError, Skeleton
from darksort.spine.pose import Pose, sample

QUAD_UVS = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
COMPOSITION = {
    BlendMode.NORMAL: QPainter.CompositionMode.CompositionMode_SourceOver,
    BlendMode.ADDITIVE: QPainter.CompositionMode.CompositionMode_Plus,
    BlendMode.MULTIPLY: QPainter.CompositionMode.CompositionMode_Multiply,
    BlendMode.SCREEN: QPainter.CompositionMode.CompositionMode_Screen,
}


@dataclass(frozen=True, slots=True)
class Triangle:
    i: int
    j: int
    k: int
    origin: Point
    inverse: tuple[float, float, float, float]


def source_triangles(mesh: Mesh, texture: Texture) -> tuple[Triangle, ...]:
    source = texture.source
    points = [
        (source.x() + u * source.width(), source.y() + v * source.height()) for u, v in mesh.uvs
    ]
    triangles = []
    for i, j, k in mesh.triangles:
        x, y = points[i]
        a, b = points[j][0] - x, points[k][0] - x
        c, d = points[j][1] - y, points[k][1] - y
        area = a * d - b * c
        if abs(area) > 1e-8:
            triangles.append(Triangle(i, j, k, (x, y), (d / area, -b / area, -c / area, a / area)))
    return tuple(triangles)


def pose_bounds(pose: Pose) -> QRectF:
    points = [point for draw in pose.draws if draw.color[3] > 0 for point in draw.points]
    if not points:
        return QRectF()
    xs, ys = zip(*points, strict=True)
    return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


@lru_cache(maxsize=256)
def tint_table(value: int) -> bytes:
    return bytes((i * value + 127) // 255 for i in range(256))


def tint_image(image: QImage, color: tuple[int, int, int]) -> QImage:
    pixels = bytearray(image.constBits())
    for channel, value in enumerate(color):
        if value != 255:
            pixels[channel::4] = pixels[channel::4].translate(tint_table(value))
    return QImage(pixels, image.width(), image.height(), image.bytesPerLine(), PM_IMAGE).copy()


class Preview:
    def __init__(self, skeleton: Skeleton, textures: dict[str, Texture]):
        self.skeleton = skeleton
        self.textures = textures
        self.region_bounds = {key: value.atlas.bounds for key, value in textures.items()}
        attachments = [
            attachment
            for skin in skeleton.skins.values()
            for attachment in skin.values()
            if attachment is not None and attachment.path in textures
        ]
        self.uvs = {
            id(attachment): tuple(
                textures[attachment.path].uv(u, v)
                for u, v in (attachment.uvs if isinstance(attachment, Mesh) else QUAD_UVS)
            )
            for attachment in attachments
        }
        self.triangles = {
            id(attachment): source_triangles(attachment, textures[attachment.path])
            for attachment in attachments
            if isinstance(attachment, Mesh) and attachment.triangles
        }
        self.tints: OrderedDict[tuple[str, tuple[int, int, int]], QImage] = OrderedDict()
        self.tint_bytes = 0

    @classmethod
    def load(
        cls,
        skel: Path,
        atlas: Path,
        locate_page: Callable[[str], Path | None],
        cancelled: Callable[[], bool] = lambda: False,
    ) -> Preview:
        skeleton = read_skeleton(skel)
        if cancelled():
            raise PreviewError("预览读取已取消")
        pages = read_atlas(atlas)
        paths = {}
        for skin in skeleton.skins.values():
            for attachment in skin.values():
                if attachment is None or isinstance(attachment, Mesh) and not attachment.triangles:
                    continue
                left, top, right, bottom = paths.setdefault(attachment.path, (0, 0, 1, 1))
                if isinstance(attachment, Mesh):
                    us, vs = zip(*attachment.uvs, strict=True)
                    paths[attachment.path] = (
                        min(left, min(us)),
                        min(top, min(vs)),
                        max(right, max(us)),
                        max(bottom, max(vs)),
                    )
        textures = load_textures(pages, locate_page, paths, cancelled)
        if not textures:
            raise PreviewError("骨骼与图集没有可配对的贴图区")
        # A valid skeleton and an all-transparent placeholder PNG would otherwise
        # run a playback timer on an empty canvas. Mixed / partial atlases are fine.
        for texture in textures.values():
            if cancelled():
                raise PreviewError("预览读取已取消")
            if any(texture.image.constBits()[3::4]):
                break
        else:
            raise PreviewError("该动作匹配的纹理全部透明，请核对外观包或切换其他动作")
        return cls(skeleton, textures)

    def pose(self, clip: Animation | None, seconds: float, skin: str = "default") -> Pose:
        pose = sample(self.skeleton, clip, seconds, skin, self.region_bounds)
        for draw in pose.draws:
            if draw.color[3] and draw.attachment.path not in self.textures:
                raise PreviewError(f"图集缺少当前骨骼使用的贴图区 {draw.attachment.path}")
        return pose

    def image(self, path: str, tint: tuple[int, int, int]) -> QImage:
        image = self.textures[path].image
        if tint == (255, 255, 255):
            return image
        key = path, tint
        if key in self.tints:
            self.tints.move_to_end(key)
            return self.tints[key]
        tinted = tint_image(image, tint)
        size = tinted.sizeInBytes()
        if size <= 12 * 1024 * 1024:
            while self.tints and self.tint_bytes + size > 12 * 1024 * 1024:
                _, expired = self.tints.popitem(last=False)
                self.tint_bytes -= expired.sizeInBytes()
            self.tints[key] = tinted
            self.tint_bytes += size
        return tinted

    def draw(self, painter: QPainter, pose: Pose) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for draw in pose.draws:
            if not draw.color[3]:
                continue
            image = self.image(draw.attachment.path, tuple(round(v * 255) for v in draw.color[:3]))
            painter.setOpacity(draw.color[3])
            painter.setCompositionMode(COMPOSITION[draw.blend])
            if isinstance(draw.attachment, Mesh):
                for triangle in self.triangles[id(draw.attachment)]:
                    paint_triangle(painter, image, draw.points, triangle)
            else:
                paint_region(
                    painter, image, self.textures[draw.attachment.path].source, draw.points
                )
        painter.restore()


def paint_region(
    painter: QPainter, image: QImage, source: QRectF, points: tuple[Point, ...]
) -> None:
    (x, y), (u, v), _, (s, t) = points
    mapping = QTransform(u - x, v - y, s - x, t - y, x, y)
    painter.save()
    painter.setWorldTransform(mapping, True)
    painter.drawImage(QRectF(0, 0, 1, 1), image, source)
    painter.restore()


def paint_triangle(
    painter: QPainter,
    image: QImage,
    points: tuple[Point, ...],
    triangle: Triangle,
) -> None:
    (x, y), (u, v), (s, t) = points[triangle.i], points[triangle.j], points[triangle.k]
    a, b, c, d = u - x, s - x, v - y, t - y
    if abs(a * d - b * c) < 1e-8:
        return
    ia, ib, ic, id_ = triangle.inverse
    m00, m01 = a * ia + b * ic, a * ib + b * id_
    m10, m11 = c * ia + d * ic, c * ib + d * id_
    ox, oy = triangle.origin
    mapping = QTransform(m00, m10, m01, m11, x - m00 * ox - m01 * oy, y - m10 * ox - m11 * oy)
    clip = QPainterPath(QPointF(x, y))
    clip.lineTo(u, v)
    clip.lineTo(s, t)
    clip.closeSubpath()
    painter.save()
    painter.setClipPath(clip)
    painter.setWorldTransform(mapping, True)
    painter.drawImage(0, 0, image)
    painter.restore()
