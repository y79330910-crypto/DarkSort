"""Decode the binary records used by Darkest Dungeon's Spine 2.1.27 exports."""

from __future__ import annotations

from collections.abc import Callable
from itertools import batched
from math import isfinite
from pathlib import Path
from struct import unpack_from

from darksort.spine.model import (
    Animation,
    BlendMode,
    Bone,
    BoneChannel,
    Color,
    Curve,
    Deform,
    Ik,
    Influence,
    Mesh,
    PreviewError,
    Region,
    Skeleton,
    Skin,
    Slot,
    Track,
)

MAX_SKEL = 8 * 1024 * 1024
MAX_ENTRIES = 4096
MAX_ARRAY = 131_072
MAX_TRIANGLES = 24_000


class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0
        self.nonessential = False
        self.triangles = 0
        self.frame_count = 0

    def error(self, message: str) -> PreviewError:
        return PreviewError(f"{message}（骨骼文件偏移 0x{self.offset:X}）")

    def take(self, size: int) -> int:
        offset = self.offset
        if offset + size > len(self.data):
            raise self.error("骨骼文件提前结束")
        self.offset += size
        return offset

    def byte(self) -> int:
        return self.data[self.take(1)]

    def flag(self) -> bool:
        value = self.byte()
        if value > 1:
            raise self.error("无效的布尔值")
        return bool(value)

    def blend(self) -> BlendMode:
        value = self.byte()
        try:
            return BlendMode(value)
        except ValueError as exc:
            raise self.error(f"不支持的插槽混合模式 {value}") from exc

    def uint(self) -> int:
        value = 0
        for shift in range(0, 35, 7):
            part = self.byte()
            if shift == 28 and part > 15:
                raise self.error("无效的变长整数")
            value |= (part & 127) << shift
            if part < 128:
                return value
        raise self.error("无效的变长整数")

    def sint(self) -> int:
        value = self.uint()
        return (value >> 1) ^ -(value & 1)

    def count(self, limit: int = MAX_ENTRIES, minimum_bytes: int = 1) -> int:
        value = self.uint()
        if value > limit or value * minimum_bytes > len(self.data) - self.offset:
            raise self.error("骨骼数据的数组长度无效或超出上限")
        return value

    def index(self, size: int) -> int:
        value = self.uint()
        if value >= size:
            raise self.error(f"骨骼数据索引 {value} 越界")
        return value

    def floats(self, size: int) -> tuple[float, ...]:
        values = unpack_from(f">{size}f", self.data, self.take(size * 4))
        if any(not isfinite(v) or abs(v) > 1e7 for v in values):
            raise self.error("骨骼数据含无效的浮点数")
        return values

    def time(self) -> float:
        (time,) = self.floats(1)
        if not 0 <= time <= 3600:
            raise self.error("关键帧时间超出范围")
        return time

    def string(self) -> str | None:
        value = self.uint()
        if value == 0:
            return None
        size = value - 1
        if size > 8192:
            raise self.error("骨骼字符串过长")
        start = self.take(size)
        try:
            return self.data[start : start + size].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise self.error("骨骼字符串不是 UTF-8") from exc

    def name(self) -> str:
        value = self.string()
        if not value:
            raise self.error("骨骼资源缺少名称")
        return value

    def color(self) -> Color:
        return tuple(value / 255 for value in self.data[self.take(4) : self.offset])

    def bend(self) -> int:
        direction = self.byte()
        if direction not in (1, 255):
            raise self.error("IK 弯曲方向无效")
        return 1 if direction == 1 else -1

    def curve(self) -> Curve:
        kind = self.byte()
        if kind == 2:
            control = self.floats(4)
            if not (0 <= control[0] <= 1 and 0 <= control[2] <= 1):
                raise self.error("贝塞尔关键帧的时间控制点无效")
            return Curve(kind, control)
        if kind not in (0, 1):
            raise self.error(f"不支持的关键帧曲线 {kind}")
        return Curve(kind)

    def track[T](
        self, read: Callable[[], T], *, continuous: bool = False, bone: bool = False,
    ) -> Track[T]:
        count = self.count(65_536, 5)
        self.frame_count += count
        if not count or self.frame_count > 160_000:
            raise self.error("关键帧数量无效或超出上限")
        times, values, curves = [], [], []
        split = 0
        for frame in range(count):
            times.append(self.time())
            if frame and times[-1] < times[-2]:
                if not (bone and continuous and not split and times[-1] == times[0] == 0):
                    raise self.error("关键帧时间未按顺序排列")
                split = frame
            values.append(read())
            if continuous and frame + 1 < count:
                curves.append(self.curve())
        if split:
            # Some re-exports append a stepped copy of a *subset* of the bone keys.
            # Keep the original interpolation only if the tail carries no new pose,
            # time, or duration. Never sort or discard conflicting animation data.
            first = dict(zip(times[:split], values[:split], strict=True))
            if (
                len(first) != split or times[-1] != times[split - 1]
                or any(c.kind != 1 for c in curves[split - 1:])
                or any(first.get(times[i]) != values[i] for i in range(split, count))
            ):
                raise self.error("关键帧时间未按顺序排列")
            times, values, curves = times[:split], values[:split], curves[:split - 1]
        return Track(tuple(times), tuple(values), tuple(curves))

    def bone(self, index: int) -> Bone:
        name = self.name()
        parent = self.index(index + 1) - 1
        transform = self.floats(6)
        flags = tuple(self.flag() for _ in range(4))
        if self.nonessential:
            self.take(4)  # Editor bone color.
        return Bone(name, parent, *transform, *flags)

    def attachment(self, key: str, bone_count: int) -> Region | Mesh | None:
        name = self.string() or key
        kind = self.byte()
        if kind == 0:
            path = self.string() or name
            return Region(path, *self.floats(7), self.color())
        if kind == 1:
            self.take(4 * self.count(MAX_ARRAY, 4))  # A collision polygon has no image.
            return None
        if kind not in (2, 3):
            raise self.error(f"不支持的附件类型 {kind}")
        path = self.string() or name
        coords = self.floats(self.count(MAX_ARRAY, 4))
        if len(coords) % 2:
            raise self.error("网格 UV 数量无效")
        uvs = tuple(batched(coords, 2))
        index_count = self.count(MAX_ARRAY, 2)
        indices = unpack_from(f">{index_count}H", self.data, self.take(index_count * 2))
        self.triangles += index_count // 3
        if index_count % 3 or any(index >= len(uvs) for index in indices):
            raise self.error("网格三角形索引无效")
        if self.triangles > MAX_TRIANGLES:
            raise self.error("网格三角形数量超出上限")
        if kind == 2:
            vertices = self.floats(self.count(MAX_ARRAY, 4))
            if len(vertices) != len(coords):
                raise self.error("网格顶点数量与 UV 不一致")
            weights, deform_size = (), len(vertices)
        else:
            vertices = ()
            raw = self.floats(self.count(MAX_ARRAY, 4))
            if raw:
                weights, deform_size = self.influences(raw, len(uvs), bone_count)
            else:
                # Some exports retain the mesh outline after removing all bone weights.
                indices, weights, deform_size = (), (), 0
        color = self.color()
        self.uint()  # Hull length, used by the editor.
        if self.nonessential:
            for _ in range(self.count(MAX_ARRAY)):
                self.uint()  # Edges supplied by the editor.
            self.take(8)
        return Mesh(
            path,
            uvs,
            tuple(batched(indices, 3)),
            tuple(batched(vertices, 2)),
            weights,
            color,
            deform_size,
        )

    def influences(
        self, raw: tuple[float, ...], vertex_count: int, bone_count: int
    ) -> tuple[tuple[tuple[Influence, ...], ...], int]:
        cursor, deform_size = 0, 0
        groups = []
        for _ in range(vertex_count):
            if cursor >= len(raw):
                raise self.error("带权重的网格缺少顶点")
            count = int(raw[cursor])
            if not 1 <= count <= 32 or count != raw[cursor] or cursor + 1 + count * 4 > len(raw):
                raise self.error("网格顶点的权重数量无效")
            cursor += 1
            influences = []
            for _ in range(count):
                index, x, y, weight = raw[cursor : cursor + 4]
                # 2.1.27 exports can contain small negative rounding residuals.
                if not index.is_integer() or not 0 <= index < bone_count or abs(weight) > 2:
                    raise self.error("网格顶点的权重或骨骼索引无效")
                influences.append(Influence(int(index), x, y, weight))
                cursor += 4
            groups.append(tuple(influences))
            deform_size += count * 2
        if cursor != len(raw):
            raise self.error("带权网格的数据长度与 UV 不一致")
        return tuple(groups), deform_size

    def skin(self, slot_count: int, bone_count: int) -> Skin:
        attachments = {}
        for _ in range(self.count(slot_count)):
            slot = self.index(slot_count)
            for _ in range(self.count()):
                name = self.name()
                attachments[slot, name] = self.attachment(name, bone_count)
        return attachments

    def slot_tracks(self, animation: Animation, slot_count: int) -> None:
        for _ in range(self.count(slot_count)):
            slot = self.index(slot_count)
            for _ in range(self.count(2)):
                channel = self.byte()
                if channel == 3:
                    animation.attachments[slot] = self.track(self.string)
                elif channel == 4:
                    animation.colors[slot] = self.track(self.color, continuous=True)
                else:
                    raise self.error(f"不支持的插槽关键帧类型 {channel}")

    def bone_tracks(self, animation: Animation, bone_count: int) -> None:
        for _ in range(self.count(bone_count)):
            bone = self.index(bone_count)
            for _ in range(self.count(5)):
                kind = self.byte()
                try:
                    channel = BoneChannel(kind)
                except ValueError as exc:
                    raise self.error(f"不支持的骨骼关键帧类型 {kind}") from exc
                if channel in (BoneChannel.FLIP_X, BoneChannel.FLIP_Y):
                    track = self.track(self.flag)
                elif channel == BoneChannel.ROTATE:
                    track = self.track(lambda: self.floats(1), continuous=True, bone=True)
                else:
                    track = self.track(lambda: self.floats(2), continuous=True, bone=True)
                animation.bones[bone, channel] = track

    def deforms(self, animation: Animation, skins: dict[str, Skin], slot_count: int) -> None:
        skin_names = tuple(skins)
        for _ in range(self.count(len(skins))):
            name = skin_names[self.index(len(skins))]
            for _ in range(self.count(slot_count)):
                slot = self.index(slot_count)
                for _ in range(self.count()):
                    key = self.name()
                    mesh = skins[name].get((slot, key))
                    if not isinstance(mesh, Mesh):
                        raise self.error(f"变形关键帧引用了不存在的网格 {key}")
                    animation.deform[name, slot, key] = self.track(
                        lambda: self.deform_frame(mesh.deform_size), continuous=True
                    )

    def deform_frame(self, size: int) -> Deform:
        count = self.count(size, 4)
        start = self.uint() if count else 0
        if start + count > size:
            raise self.error("网格变形的顶点偏移越界")
        return Deform(start, self.floats(count))

    def draw_orders(self, slot_count: int) -> Track[tuple[int, ...]] | None:
        times, values = [], []
        # Unlike other records, a draw-order frame stores its timestamp after its offsets.
        for _ in range(self.count(8192, 5)):
            if (len(values) + 1) * slot_count > 750_000:
                raise self.error("绘制顺序关键帧超出上限")
            moved, position = {}, -1
            for _ in range(self.count(slot_count, 2)):
                slot = self.index(slot_count)
                delta = self.uint()
                if delta >= 2**31:
                    delta -= 2**32
                target = slot + delta
                if slot <= position or not 0 <= target < slot_count or target in moved:
                    raise self.error("插槽绘制顺序无效")
                moved[target] = slot
                position = slot
            untouched = iter(sorted(set(range(slot_count)).difference(moved.values())))
            values.append(
                tuple(moved[i] if i in moved else next(untouched) for i in range(slot_count))
            )
            times.append(self.time())
            if len(times) > 1 and times[-1] < times[-2]:
                raise self.error("绘制顺序关键帧未按时间排列")
        return Track(tuple(times), tuple(values)) if times else None

    def animation(
        self, bones: int, slots: int, ik: int, skins: dict[str, Skin], events: int
    ) -> Animation:
        animation = Animation(self.name())
        self.slot_tracks(animation, slots)
        self.bone_tracks(animation, bones)
        for _ in range(self.count(ik)):
            index = self.index(ik)
            animation.ik[index] = self.track(
                lambda: (self.floats(1)[0], self.bend()), continuous=True
            )
        self.deforms(animation, skins, slots)
        animation.order = self.draw_orders(slots)
        for tracks in (
            animation.attachments,
            animation.colors,
            animation.bones,
            animation.ik,
            animation.deform,
        ):
            animation.duration = max(animation.duration, *(t.times[-1] for t in tracks.values()), 0)
        if animation.order:
            animation.duration = max(animation.duration, animation.order.times[-1])
        for _ in range(self.count(8192, 8)):
            animation.duration = max(animation.duration, self.time())
            self.index(events)
            self.sint()
            self.floats(1)
            if self.flag():
                self.string()
        return animation

    def skeleton(self) -> Skeleton:
        export_hash = self.string()
        version = self.string()
        # A DD1 re-export variant encodes exactly 02 20 00 (one space, null
        # version). It still has to pass every 2.1.27 record and EOF check.
        versionless = export_hash == " " and version is None and self.offset == 3
        if version != "2.1.27" and not versionless:
            raise self.error(f"Spine 版本 {version or '未知'}，预览支持 2.1.27")
        self.floats(2)  # Setup width and height.
        self.nonessential = self.flag()
        if self.nonessential:
            self.string()  # Editor image directory.
        bones = tuple(self.bone(i) for i in range(self.count()))
        if not bones:
            raise self.error("骨骼文件没有骨骼")
        ik = []
        for _ in range(self.count(512)):
            self.name()
            chain = tuple(self.index(len(bones)) for _ in range(self.count(2)))
            if not chain:
                raise self.error("IK 约束没有骨骼")
            ik.append(Ik(chain, self.index(len(bones)), self.floats(1)[0], self.bend()))
        slots = tuple(
            Slot(self.name(), self.index(len(bones)), self.color(), self.string(), self.blend())
            for _ in range(self.count())
        )
        default = self.skin(len(slots), len(bones))
        skins = {"default": default} if default else {}
        for _ in range(self.count(256)):
            name = self.name()
            if name in skins:
                raise self.error(f"骨骼皮肤名称重复：{name}")
            skins[name] = self.skin(len(slots), len(bones))
        event_count = self.count()
        for _ in range(event_count):
            self.name()
            self.sint()
            self.floats(1)
            self.string()
        animations = tuple(
            self.animation(len(bones), len(slots), len(ik), skins, event_count)
            for _ in range(self.count(256))
        )
        if self.offset != len(self.data):
            raise self.error("骨骼文件含无法解释的尾部数据")
        return Skeleton(bones, slots, tuple(ik), skins, animations)


def read_skeleton(path: Path) -> Skeleton:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_SKEL + 1)
        if len(data) > MAX_SKEL:
            raise PreviewError("骨骼文件大于 8 MiB")
        return Reader(data).skeleton()
    except (OSError, PreviewError) as exc:
        raise PreviewError(f"{path.name} · {exc}") from exc
