from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from enum import IntEnum

type Point = tuple[float, float]
type Color = tuple[float, float, float, float]
type Skin = dict[tuple[int, str], Region | Mesh | None]
WHITE: Color = (1, 1, 1, 1)


class PreviewError(ValueError):
    pass


class BlendMode(IntEnum):
    NORMAL = 0
    ADDITIVE = 1
    MULTIPLY = 2
    SCREEN = 3


class BoneChannel(IntEnum):
    SCALE = 0
    ROTATE = 1
    TRANSLATE = 2
    FLIP_X = 5
    FLIP_Y = 6


@dataclass(frozen=True, slots=True)
class Bone:
    name: str
    parent: int
    x: float
    y: float
    sx: float
    sy: float
    angle: float
    length: float
    flip_x: bool
    flip_y: bool
    inherit_scale: bool
    inherit_rotation: bool


@dataclass(frozen=True, slots=True)
class Slot:
    name: str
    bone: int
    color: Color
    attachment: str | None
    blend: BlendMode


@dataclass(frozen=True, slots=True)
class Ik:
    bones: tuple[int, ...]
    target: int
    mix: float
    bend: int


@dataclass(frozen=True, slots=True)
class Region:
    path: str
    x: float
    y: float
    sx: float
    sy: float
    angle: float
    width: float
    height: float
    color: Color


@dataclass(frozen=True, slots=True)
class Influence:
    bone: int
    x: float
    y: float
    weight: float


@dataclass(frozen=True, slots=True)
class Mesh:
    path: str
    uvs: tuple[Point, ...]
    triangles: tuple[tuple[int, int, int], ...]
    vertices: tuple[Point, ...]
    weights: tuple[tuple[Influence, ...], ...]
    color: Color
    deform_size: int


@dataclass(frozen=True, slots=True)
class Curve:
    # Kind 0 is linear, kind 1 stepped, and kind 2 a cubic with unit endpoints.
    kind: int = 0
    control: tuple[float, ...] = ()

    def fraction(self, x: float) -> float:
        if self.kind == 0 or x in (0, 1):
            return x
        if self.kind == 1:
            return 0.0
        x1, y1, x2, y2 = self.control

        def bezier(t: float, a: float, b: float) -> float:
            s = 1 - t
            return 3 * s * t * (s * a + t * b) + t**3

        lo, hi = 0.0, 1.0
        for _ in range(16):
            middle = (lo + hi) / 2
            if bezier(middle, x1, x2) < x:
                lo = middle
            else:
                hi = middle
        return bezier((lo + hi) / 2, y1, y2)


@dataclass(frozen=True, slots=True)
class Track[T]:
    times: tuple[float, ...]
    values: tuple[T, ...]
    curves: tuple[Curve, ...] = ()

    def last_index(self, time: float) -> int:
        return bisect_right(self.times, time) - 1

    def discrete(self, time: float, default: T) -> T:
        index = self.last_index(time)
        return default if index < 0 else self.values[index]

    def segment(self, time: float) -> tuple[T, T, float] | None:
        index = self.last_index(time)
        if index < 0:
            return None
        left = self.values[index]
        if index == len(self.times) - 1:
            return left, left, 0.0
        amount = (time - self.times[index]) / (self.times[index + 1] - self.times[index])
        return left, self.values[index + 1], self.curves[index].fraction(amount)


@dataclass(frozen=True, slots=True)
class Deform:
    start: int
    offsets: tuple[float, ...]

    def at(self, index: int) -> float:
        offset = index - self.start
        return self.offsets[offset] if 0 <= offset < len(self.offsets) else 0.0


@dataclass(slots=True)
class Animation:
    name: str
    duration: float = 0
    bones: dict[tuple[int, BoneChannel], Track] = field(default_factory=dict)
    attachments: dict[int, Track[str | None]] = field(default_factory=dict)
    colors: dict[int, Track[Color]] = field(default_factory=dict)
    ik: dict[int, Track[tuple[float, int]]] = field(default_factory=dict)
    deform: dict[tuple[str, int, str], Track[Deform]] = field(default_factory=dict)
    order: Track[tuple[int, ...]] | None = None


@dataclass(frozen=True, slots=True)
class Skeleton:
    bones: tuple[Bone, ...]
    slots: tuple[Slot, ...]
    ik: tuple[Ik, ...]
    skins: dict[str, Skin]
    animations: tuple[Animation, ...]
