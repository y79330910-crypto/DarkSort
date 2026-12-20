"""Sample legacy animation tracks and skin vertices in Spine's Y-up coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from math import acos, atan2, cos, degrees, hypot, radians, sin

from darksort.spine.model import (
    Animation,
    BlendMode,
    BoneChannel,
    Color,
    Deform,
    Ik,
    Mesh,
    Point,
    PreviewError,
    Region,
    Skeleton,
)


def mix(a: float, b: float, amount: float) -> float:
    return a + (b - a) * amount


def angle_delta(a: float, b: float) -> float:
    delta = b - a
    wrapped = (delta + 180) % 360 - 180
    return 180 if wrapped == -180 and delta > 0 else wrapped


@dataclass(slots=True)
class Local:
    x: float
    y: float
    sx: float
    sy: float
    angle: float
    flip_x: bool
    flip_y: bool


@dataclass(frozen=True, slots=True)
class World:
    x: float
    y: float
    sx: float
    sy: float
    angle: float
    sign_x: int
    sign_y: int
    xx: float
    xy: float
    yx: float
    yy: float

    def at(self, x: float, y: float) -> Point:
        return self.x + self.xx * x + self.xy * y, self.y + self.yx * x + self.yy * y


@dataclass(frozen=True, slots=True)
class Draw:
    attachment: Region | Mesh
    points: tuple[Point, ...]
    color: Color
    blend: BlendMode
    slot: int


@dataclass(frozen=True, slots=True)
class Pose:
    draws: tuple[Draw, ...]
    bones: tuple[tuple[Point, Point], ...]


def locals_at(skeleton: Skeleton, animation: Animation | None, time: float) -> list[Local]:
    locals_ = [Local(b.x, b.y, b.sx, b.sy, b.angle, b.flip_x, b.flip_y) for b in skeleton.bones]
    if animation is None:
        return locals_
    for (index, channel), track in animation.bones.items():
        bone = locals_[index]
        if channel == BoneChannel.FLIP_X:
            bone.flip_x = track.discrete(time, bone.flip_x)
        elif channel == BoneChannel.FLIP_Y:
            bone.flip_y = track.discrete(time, bone.flip_y)
        elif segment := track.segment(time):
            left, right, amount = segment
            if channel == BoneChannel.ROTATE:
                bone.angle += left[0] + angle_delta(left[0], right[0]) * amount
            elif channel == BoneChannel.TRANSLATE:
                bone.x += mix(left[0], right[0], amount)
                bone.y += mix(left[1], right[1], amount)
            else:
                bone.sx *= mix(left[0], right[0], amount)
                bone.sy *= mix(left[1], right[1], amount)
    return locals_


def world_transforms(skeleton: Skeleton, locals_: list[Local]) -> list[World]:
    worlds = []
    for definition, local in zip(skeleton.bones, locals_, strict=True):
        x, y, sx, sy, angle = local.x, local.y, local.sx, local.sy, local.angle
        sign_x, sign_y = 1 - 2 * local.flip_x, 1 - 2 * local.flip_y
        if definition.parent >= 0:
            parent = worlds[definition.parent]
            x, y = parent.at(x, y)
            if definition.inherit_scale:
                sx, sy = sx * parent.sx, sy * parent.sy
            if definition.inherit_rotation:
                angle += parent.angle
            sign_x, sign_y = sign_x * parent.sign_x, sign_y * parent.sign_y
        if not all(-1e9 <= component <= 1e9 for component in (x, y, sx, sy, angle)):
            raise PreviewError(f"{definition.name} · 骨骼变换超出范围")
        c, s = cos(radians(angle)), sin(radians(angle))
        worlds.append(
            World(
                x,
                y,
                sx,
                sy,
                angle,
                sign_x,
                sign_y,
                sign_x * c * sx,
                -sign_x * s * sy,
                sign_y * s * sx,
                sign_y * c * sy,
            )
        )
    return worlds


def apply_ik(
    skeleton: Skeleton,
    locals_: list[Local],
    worlds: list[World],
    constraint: Ik,
    amount: float,
    bend: int,
) -> list[World]:
    first = constraint.bones[0]
    joint, goal = worlds[first], worlds[constraint.target]
    dx, dy = (goal.x - joint.x) * joint.sign_x, (goal.y - joint.y) * joint.sign_y
    heading = atan2(dy, dx)
    if len(constraint.bones) == 1:
        desired = degrees(heading) - (180 if joint.sx < 0 else 0)
        locals_[first].angle += angle_delta(joint.angle, desired) * amount
        return world_transforms(skeleton, locals_)

    second = constraint.bones[1]
    elbow = worlds[second]
    ex, ey = (elbow.x - joint.x) * joint.sign_x, (elbow.y - joint.y) * joint.sign_y
    upper = hypot(ex, ey)
    lower = abs(skeleton.bones[second].length * elbow.sx)
    if upper < 1e-6 or lower < 1e-6:
        return worlds
    cosine = (dx * dx + dy * dy - upper * upper - lower * lower) / (2 * upper * lower)
    knee = acos(max(-1.0, min(1.0, cosine))) * bend
    upper_heading = heading - atan2(lower * sin(knee), upper + lower * cos(knee))
    joint_delta = angle_delta(degrees(atan2(ey, ex)), degrees(upper_heading))
    locals_[first].angle += joint_delta * amount

    lower_heading = upper_heading + knee
    child_heading = atan2(
        sin(lower_heading) * joint.sign_y * elbow.sign_y,
        cos(lower_heading) * joint.sign_x * elbow.sign_x,
    )
    desired = degrees(child_heading) - (180 if elbow.sx < 0 else 0)
    # Inherited rotation at full IK mix includes the first joint's entire correction.
    ancestor = second
    while ancestor != first and ancestor >= 0 and skeleton.bones[ancestor].inherit_rotation:
        ancestor = skeleton.bones[ancestor].parent
    carried = joint_delta if ancestor == first else 0
    locals_[second].angle += angle_delta(elbow.angle + carried, desired) * amount
    return world_transforms(skeleton, locals_)


def region_points(region: Region, bone: World, bounds: tuple[float, float, float, float]):
    left, top, right, bottom = bounds
    c, s = cos(radians(region.angle)), sin(radians(region.angle))
    points = []
    for u, v in ((left, top), (right, top), (right, bottom), (left, bottom)):
        x, y = (u - 0.5) * region.width * region.sx, (0.5 - v) * region.height * region.sy
        points.append(bone.at(region.x + x * c - y * s, region.y + x * s + y * c))
    return tuple(points)


def mesh_points(
    mesh: Mesh, bone: World, worlds: list[World], segment: tuple[Deform, Deform, float] | None
) -> tuple[Point, ...]:
    if not mesh.weights:
        if segment is None:
            return tuple(bone.at(x, y) for x, y in mesh.vertices)
        a, b, amount = segment
        return tuple(
            bone.at(
                x + mix(a.at(2 * i), b.at(2 * i), amount),
                y + mix(a.at(2 * i + 1), b.at(2 * i + 1), amount),
            )
            for i, (x, y) in enumerate(mesh.vertices)
        )
    points = []
    coordinate = 0
    for weights in mesh.weights:
        x = y = 0.0
        for influence in weights:
            lx, ly = influence.x, influence.y
            if segment is not None:
                a, b, amount = segment
                lx += mix(a.at(coordinate), b.at(coordinate), amount)
                ly += mix(a.at(coordinate + 1), b.at(coordinate + 1), amount)
            wx, wy = worlds[influence.bone].at(lx, ly)
            x += wx * influence.weight
            y += wy * influence.weight
            coordinate += 2
        points.append((x, y))
    return tuple(points)


def sample(
    skeleton: Skeleton,
    animation: Animation | None,
    time: float,
    skin: str,
    region_bounds: dict[str, tuple[float, float, float, float]],
) -> Pose:
    locals_ = locals_at(skeleton, animation, time)
    worlds = world_transforms(skeleton, locals_)
    for index, constraint in enumerate(skeleton.ik):
        amount, bend = constraint.mix, constraint.bend
        if animation and (track := animation.ik.get(index)) and (segment := track.segment(time)):
            a, b, fraction = segment
            amount, bend = mix(a[0], b[0], fraction), a[1]
        if amount:
            worlds = apply_ik(skeleton, locals_, worlds, constraint, amount, bend)

    defaults = skeleton.skins.get("default", {})
    chosen = skeleton.skins.get(skin, {})
    order = tuple(range(len(skeleton.slots)))
    if animation and animation.order:
        order = animation.order.discrete(time, order)
    draws = []
    for index in order:
        slot = skeleton.slots[index]
        name = slot.attachment
        if animation and (track := animation.attachments.get(index)):
            name = track.discrete(time, name)
        if not name:
            continue
        key = index, name
        attachment = chosen[key] if key in chosen else defaults.get(key)
        if attachment is None:
            continue
        color = slot.color
        if (
            animation
            and (track := animation.colors.get(index))
            and (segment := track.segment(time))
        ):
            a, b, amount = segment
            color = tuple(mix(x, y, amount) for x, y in zip(a, b, strict=True))
        color = tuple(
            max(0.0, min(1.0, a * b)) for a, b in zip(color, attachment.color, strict=True)
        )
        if not color[3]:
            continue
        bone = worlds[slot.bone]
        if isinstance(attachment, Mesh):
            if not attachment.triangles:
                continue
            skin_name = skin if key in chosen else "default"
            deform = animation.deform.get((skin_name, index, name)) if animation else None
            points = mesh_points(attachment, bone, worlds, deform.segment(time) if deform else None)
        else:
            bounds = region_bounds.get(attachment.path)
            if bounds is None:
                raise PreviewError(f"图集缺少当前骨骼使用的贴图区 {attachment.path}")
            points = region_points(attachment, bone, bounds)
        draws.append(Draw(attachment, points, color, slot.blend, index))
    bones = tuple(
        ((w.x, w.y), w.at(b.length, 0)) for w, b in zip(worlds, skeleton.bones, strict=True)
    )
    return Pose(tuple(draws), bones)
