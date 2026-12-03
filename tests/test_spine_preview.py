from pathlib import Path
from struct import pack

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QTransform

from darksort.actor_assets import Action
from darksort.spine.atlas import PM_IMAGE, Texture, load_textures, parse_atlas
from darksort.spine.binary import Reader
from darksort.spine.model import (
    WHITE,
    Animation,
    Bone,
    BoneChannel,
    Curve,
    Deform,
    Ik,
    Influence,
    Mesh,
    PreviewError,
    Region,
    Skeleton,
    Slot,
    Track,
)
from darksort.spine.pose import angle_delta, locals_at, sample
from darksort.spine.render import Preview
from darksort.ui.spine_preview import LoadedAction, SpinePreview

ROOT = Bone("root", -1, 0, 0, 1, 1, 0, 0, False, False, True, True)


@pytest.mark.parametrize(("names", "expected"), [
    (("combat_alt", "combat"), "combat"),
    (("combat_a", "combat_b"), "combat_a"),
])
def test_skill_replay_restores_the_action_default_clip(qtbot, names, expected):
    image = QImage(4, 4, PM_IMAGE)
    image.fill(QColor("red"))
    page, = parse_atlas("page.png\nsize: 4,4\nbody\nxy: 0,0\nsize: 4,4")
    texture = Texture(image, page.regions[0], QRectF(0, 0, 4, 4))
    slot = Slot("body", 0, WHITE, "body", False)
    region = Region("body", 0, 0, 1, 1, 0, 4, 4, WHITE)
    clips = tuple(Animation(name, 1) for name in names)
    skeleton = Skeleton((ROOT,), (slot,), (), {"default": {(0, "body"): region}}, clips)
    view = SpinePreview()
    qtbot.addWidget(view)
    view.canvas.use_software()
    view.action.addItem("combat", Action("combat", "tester.sprite.combat", None, None))
    view.show_loaded(LoadedAction(Preview(skeleton, {"body": texture}), QImage(), ""))
    assert view.clip.currentText() == expected
    view.clip.setCurrentIndex(1 - view.clip.currentIndex())
    view.set_time(0.5)

    assert view.play_actions(("combat",)) == "combat"
    assert view.clip.currentText() == expected
    assert view.seconds == 0 and view.timer.isActive()


def test_weighted_and_unweighted_deform_use_bezier_time_and_setup_geometry():
    curve = Curve(2, (0.0, 1.0, 1.0, 1.0))
    root = ROOT
    child = Bone("child", 0, 8, 0, 1, 1, 0, 3, False, False, True, True)
    uvs, triangles = ((0, 0), (1, 0), (0, 1)), ((0, 1, 2),)
    vertices = ((0, 0), (1, 0), (0, 1))
    weights = (
        (Influence(0, 0, 0, 0.25), Influence(1, 0, 0, 0.75)),
        (Influence(0, 1, 0, 1),),
        (Influence(0, 0, 1, 1),),
    )
    mesh = Mesh("weighted", uvs, triangles, (), weights, WHITE, 8)
    plain = Mesh("plain", uvs, triangles, vertices, (), WHITE, 6)
    slots = (Slot("weighted", 0, WHITE, "mesh", False), Slot("plain", 0, WHITE, "plain", False))
    skel = Skeleton(
        (root, child), slots, (), {"default": {(0, "mesh"): mesh, (1, "plain"): plain}}, ()
    )
    animation = Animation("move", 1)
    animation.bones[0, BoneChannel.TRANSLATE] = Track((0, 1), ((0, 0), (8, 0)), (curve,))
    animation.deform["default", 0, "mesh"] = Track(
        (0, 1), (Deform(0, ()), Deform(2, (4, 0))), (curve,)
    )
    animation.deform["default", 1, "plain"] = Track(
        (0, 1), (Deform(0, ()), Deform(0, (0, 4))), (Curve(),)
    )
    assert sample(skel, animation, 0, "default", {}).draws[0].points[0] == (6, 0)
    pose = sample(skel, animation, 0.5, "default", {})
    assert pose.draws[0].points[0] == pytest.approx((15.625, 0), abs=1e-3)
    assert pose.draws[1].points[0] == pytest.approx((7, 2), abs=1e-3)


def test_rotation_crosses_180_and_stepped_track_holds_until_next_key():
    skel = Skeleton((ROOT,), (), (), {}, ())
    animation = Animation("turn", 1)
    animation.bones[0, BoneChannel.ROTATE] = Track((0, 1), ((170,), (-170,)), (Curve(),))
    animation.bones[0, BoneChannel.TRANSLATE] = Track((0, 1), ((0, 0), (12, 0)), (Curve(1),))
    bone = locals_at(skel, animation, 0.5)[0]
    assert bone.angle == 180
    assert bone.x == 0
    assert locals_at(skel, animation, 1)[0].x == 12
    assert angle_delta(0, 180) == 180


def test_two_bone_ik_bends_towards_the_animated_target():
    upper = Bone("upper", 0, 0, 0, 1, 1, 0, 5, False, False, True, True)
    lower = Bone("lower", 1, 5, 0, 1, 1, 0, 5, False, False, True, True)
    goal = Bone("goal", 0, 6, 6, 1, 1, 0, 0, False, False, True, True)
    animation = Animation("aim", 1)
    animation.bones[3, BoneChannel.TRANSLATE] = Track((0, 1), ((0, 0), (-1, 0)), (Curve(),))
    skeleton = Skeleton((ROOT, upper, lower, goal), (), (Ik((1, 2), 3, 1, 1),), {}, ())
    pose = sample(skeleton, animation, 0.5, "default", {})
    assert pose.bones[2][1] == pytest.approx((5.5, 6))


def test_legacy_draw_order_reorders_transparent_slots_at_key(tmp_path: Path):
    # Move setup slot 1 down one position at 0.5s. The offset is a signed 32-bit varint.
    binary = b"\x01\x01\x01\xff\xff\xff\xff\x0f" + pack(">f", 0.5)
    order = Reader(binary).draw_orders(2)
    assert order.discrete(0.49, (0, 1)) == (0, 1)
    assert order.discrete(0.5, (0, 1)) == (1, 0)
    p = tmp_path / "page.png"
    image = QImage(4, 2, QImage.Format.Format_RGBA8888)
    for y in range(2):
        for x in range(4):
            image.setPixelColor(x, y, QColor("red" if x < 2 else "lime"))
    assert image.save(str(p))
    pages = parse_atlas("page.png\nsize: 4, 2\nred\nxy: 0,0\nsize: 2,2\ngreen\nxy: 2,0\nsize: 2,2")
    slots = (
        Slot("front", 0, (1, 1, 1, 0.5), "red", False),
        Slot("back", 0, (1, 1, 1, 0.5), "green", False),
    )
    skin = {
        (i, name): Region(name, 0, 0, 1, 1, 0, 2, 2, WHITE)
        for i, name in enumerate(("red", "green"))
    }
    skel = Skeleton((ROOT,), slots, (), {"default": skin}, ())
    animation = Animation("order", 1, order=order)
    preview = Preview(
        skel,
        load_textures(
            pages, lambda _: p, dict.fromkeys(("red", "green"), (0, 0, 1, 1)), lambda: False
        ),
    )

    def pixel(seconds):
        frame = QImage(20, 20, PM_IMAGE)
        frame.fill(Qt.GlobalColor.transparent)
        painter = QPainter(frame)
        painter.translate(10, 10)
        painter.scale(8, -8)
        preview.draw(painter, preview.pose(animation, seconds))
        painter.end()
        return bytes(frame.constScanLine(10)[40:44])

    assert tuple(pixel(0.49)) == pytest.approx((64, 128, 0, 192), abs=2)
    assert tuple(pixel(0.50)) == pytest.approx((128, 64, 0, 192), abs=2)


def test_rotated_trimmed_region_maps_original_pixels_and_premultiplied_alpha(tmp_path: Path):
    upright = QImage(3, 2, QImage.Format.Format_RGBA8888)
    upright.fill(QColor(100, 30, 0, 128))  # File stores premultiplied RGB explicitly.
    upright.setPixelColor(2, 1, QColor(40, 20, 10, 255))
    packed = QImage(8, 8, QImage.Format.Format_RGBA8888)
    packed.fill(Qt.GlobalColor.transparent)
    painter = QPainter(packed)
    painter.drawImage(2, 3, upright.transformed(QTransform().rotate(-90)))
    painter.end()
    p = tmp_path / "page.png"
    assert packed.save(str(p))
    pages = parse_atlas(
        "page.png\nsize: 8,8\npma: true\npart\nrotate: true\n"
        "xy: 2,3\nsize: 3,2\norig: 5,4\noffset: 1,1"
    )
    texture = load_textures(pages, lambda _: p, {"part": (-0.2, 0, 1.2, 1)}, lambda: False)["part"]
    assert texture.atlas.bounds == pytest.approx((0.2, 0.25, 0.8, 0.75))
    x, y = round(texture.source.x()), round(texture.source.y())
    assert texture.image.pixelColor(x, y).getRgb() == pytest.approx((199, 60, 0, 128), abs=1)
    assert texture.image.pixelColor(x + 2, y + 1).getRgb() == (40, 20, 10, 255)
    assert texture.uv(-0.2, 0.5)[0] < texture.uv(0, 0.5)[0]


def test_invalid_version_and_atlas_path_report_specific_errors():
    with pytest.raises(PreviewError, match="Spine 版本 3.8"):
        Reader(b"\x00\x043.8").skeleton()
    with pytest.raises(PreviewError, match="图集纹理路径无效"):
        parse_atlas("../page.png\nsize: 32,32")


def test_software_mesh_has_no_double_blending_at_shared_edge(tmp_path):
    image = QImage(8, 8, QImage.Format.Format_RGBA8888)
    image.fill(QColor(190, 120, 30, 128))
    page = tmp_path / "page.png"
    assert image.save(str(page))
    mesh = Mesh(
        "mesh",
        ((0, 0), (1, 0), (1, 1), (0, 1)),
        ((0, 1, 2), (0, 2, 3)),
        ((-1, 1), (1, 1), (1, -1), (-1, -1)),
        (),
        WHITE,
        8,
    )
    skeleton = Skeleton(
        (ROOT,), (Slot("slot", 0, WHITE, "mesh", False),), (), {"default": {(0, "mesh"): mesh}}, ()
    )
    pages = parse_atlas("page.png\nsize: 8,8\nmesh\nxy: 0,0\nsize: 8,8")
    textures = load_textures(pages, lambda _: page, {"mesh": (0, 0, 1, 1)}, lambda: False)
    preview = Preview(skeleton, textures)
    out = QImage(20, 20, PM_IMAGE)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.translate(10, 10)
    painter.scale(8, -8)
    preview.draw(painter, preview.pose(None, 0))
    painter.end()
    assert all(out.pixelColor(x, y).alpha() == 128 for x in range(4, 16) for y in range(4, 16))
