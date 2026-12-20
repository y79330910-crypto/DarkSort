"""Small authored fixtures; no DD1 or Workshop asset is distributed with the tests."""

from struct import pack

import pytest
from PySide6.QtGui import QColor, QImage, QPainter

from darksort.actor_assets import Appearance, ArtLayer, LocalAsset
from darksort.spine.atlas import PM_IMAGE, load_textures, parse_atlas
from darksort.spine.binary import Reader
from darksort.spine.model import BlendMode, PreviewError, Region
from darksort.spine.render import Preview
from darksort.ui.spine_preview import load_action

BODY = (
    pack(">ff", 2.0, 2.0) + b"\x00"  # size, no editor information
    + b"\x01\x05root\x00" + pack(">6f", 0, 0, 1, 1, 0, 0) + b"\x00\x00\x01\x01"
    + b"\x00\x01\x05body\x00\xff\xff\xff\xff\x05body"
)
LEGACY = b"\x02 \x00"
STANDARD = b"\x02 \x072.1.27"


def actor(header=STANDARD, blend=0):
    return header + BODY + bytes([blend]) + b"\x00" * 4


def test_versionless_reexport_still_must_parse_each_record_and_reach_eof():
    assert Reader(actor(LEGACY)).skeleton() == Reader(actor()).skeleton()
    for header in (b"\x00\x00", b"\x02 \x01", b"\x02 \x043.8", b"\x02x\x00"):
        with pytest.raises(PreviewError, match="Spine 版本"):
            Reader(actor(header)).skeleton()
    for malformed in (actor(LEGACY)[:-1], actor(LEGACY) + b"\0"):
        with pytest.raises(PreviewError):
            Reader(malformed).skeleton()
    with pytest.raises(PreviewError, match="混合模式"):
        Reader(actor(LEGACY, 4)).skeleton()
    with pytest.raises(PreviewError, match="布尔值"):
        Reader(b"\x02").flag()


def test_all_transparent_animation_returns_a_static_portrait_and_reason(tmp_path, monkeypatch):
    folder = tmp_path / "heroes/test"
    (folder / "anim").mkdir(parents=True)
    (folder / "anim/idle.skel").write_bytes(actor())
    (folder / "anim/idle.atlas").write_text(
        "page.png\nsize: 2, 2\nbody\nxy: 0,0\nsize: 2,2", encoding="utf-8",
    )
    image = QImage(2, 2, PM_IMAGE)
    image.fill(QColor(0, 0, 0, 0))
    assert image.save(str(folder / "anim/page.png"))
    image.fill(QColor("green"))
    assert image.save(str(folder / "test_portrait_roster.png"))
    files = {
        path.relative_to(folder).as_posix(): LocalAsset(tmp_path, path.relative_to(tmp_path).as_posix())
        for path in folder.rglob("*") if path.is_file()
    }
    look = Appearance("test", "", (ArtLayer("fixture", files),))
    model = Reader(actor()).skeleton()
    model.skins["default"] = {(0, "body"): Region("body", 0, 0, 1, 1, 0, 2, 2, (1, 1, 1, 1))}
    monkeypatch.setattr("darksort.spine.render.read_skeleton", lambda _: model)
    fallback = load_action(look, look.actions()[0], lambda: False)
    assert fallback.preview is None and "全部透明" in fallback.reason
    assert not fallback.portrait.isNull() and fallback.portrait.pixelColor(0, 0).alpha() == 255
    image.fill(QColor(0, 0, 0, 0))
    image.setPixelColor(0, 1, QColor("red"))
    assert image.save(str(folder / "anim/page.png"))
    assert load_action(look, look.actions()[0], lambda: False).preview is not None


@pytest.mark.parametrize(("blend", "expected"), [
    (BlendMode.NORMAL, (100, 200, 50)),
    (BlendMode.ADDITIVE, (150, 255, 250)),
    (BlendMode.MULTIPLY, (20, 78, 39)),
    (BlendMode.SCREEN, (130, 222, 211)),
])
def test_slot_modes_decode_and_composite_instead_of_treating_every_nonzero_as_additive(
    tmp_path, blend, expected,
):
    model = Reader(actor(blend=blend)).skeleton()
    assert model.slots[0].blend is blend
    model.skins["default"] = {(0, "body"): Region("body", 0, 0, 1, 1, 0, 2, 2, (1, 1, 1, 1))}
    file = tmp_path / "page.png"
    image = QImage(2, 2, PM_IMAGE)
    image.fill(QColor(100, 200, 50))
    assert image.save(str(file))
    atlas = parse_atlas("page.png\nsize: 2, 2\nbody\nxy: 0,0\nsize: 2,2")
    preview = Preview(model, load_textures(atlas, lambda _: file, {"body": (0, 0, 1, 1)}, lambda: False))
    frame = QImage(16, 16, PM_IMAGE)
    frame.fill(QColor(50, 100, 200))
    painter = QPainter(frame)
    painter.translate(8, 8)
    painter.scale(7, -7)
    preview.draw(painter, preview.pose(None, 0))
    painter.end()
    assert frame.pixelColor(8, 8).getRgb() == pytest.approx((*expected, 255), abs=1)


def _track(keys, *, bone=True):
    data = bytes([len(keys)]) + b"".join(pack(">ffB", *row) for row in keys)[:-1]
    reader = Reader(data)
    return reader.track(lambda: reader.floats(1), continuous=True, bone=bone)


def test_repeat_tail_retains_interpolation_and_rejects_different_keys_or_duration():
    prefix = [(0, 0, 0), (1, 2, 0), (2, 0, 1)]
    repeat = [(0, 0, 1), (2, 0, 1)]
    actual = _track(prefix + repeat)
    assert actual == _track(prefix)
    assert actual.segment(0.5) == ((0.0,), (2.0,), 0.5)
    for suffix in (
        [(0, 9, 1), (2, 0, 1)], [(0, 0, 1), (1, 2, 1)], [(0, 0, 0), (2, 0, 1)],
        [(0, 0, 1), (0.5, 0, 1), (2, 0, 1)], [(1, 2, 1), (2, 0, 1)],
    ):
        with pytest.raises(PreviewError, match="未按顺序"):
            _track(prefix + suffix)
    with pytest.raises(PreviewError, match="未按顺序"):
        _track(prefix + repeat, bone=False)
