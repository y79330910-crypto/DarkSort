"""Exercise the local compatibility specimens without copying or exporting their assets."""

import argparse
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QTransform

from darksort.hero_archive import build_catalog
from darksort.models import Source
from darksort.profiles import read_profile_file, resolve_entries
from darksort.scanning.discovery import discover
from darksort.scanning.scanner import scan
from darksort.settings import Settings
from darksort.spine.atlas import PM_IMAGE
from darksort.spine.gl import GpuRenderer, GraphicsError
from darksort.spine.model import Mesh
from darksort.spine.render import Preview, pose_bounds
from darksort.storage import default_data_dir
from darksort.ui.spine_preview import load_action

SIZE = (550, 500)
SAMPLES = (
    ("crusader", "crusader_A", "idle", ""),
    ("vestal", "vestal_A", "combat", ""),
    ("orca", "orca_A", "idle", "2869512638"),
    ("orca", "orca_A", "combat", "2869512638"),
    ("vestal", "vestal_A", "idle", "3129401071"),
)


def software_frame(preview, pose, camera):
    frame = QImage(*SIZE, PM_IMAGE)
    frame.fill(Qt.GlobalColor.transparent)
    painter = QPainter(frame)
    painter.setWorldTransform(camera)
    preview.draw(painter, pose)
    painter.end()
    return frame


def alpha_overlap(a, b):
    a = a.convertToFormat(PM_IMAGE)
    b = b.convertToFormat(PM_IMAGE)
    masks = zip(a.constBits()[3::4], b.constBits()[3::4], strict=True)
    both, either = 0, 0
    for x, y in masks:
        both += x > 32 and y > 32
        either += x > 32 or y > 32
    assert either
    return both / either


def verify_fixture(hero, palette, action_name, mod_path, gpu):
    look = next(
        look
        for look in hero.appearances
        if look.palette == palette.casefold()
        and (not mod_path or any(asset.root == mod_path for asset in look.layers[0].files.values()))
    )
    action = next(action for action in look.actions() if action.name.casefold() == action_name)
    skel, atlas = action.skel.path(), action.atlas.path()
    source_files = {skel, atlas}

    def page(name):
        path = look.page(action, name)
        if path:
            source_files.add(path)
        return path

    preview = Preview.load(skel, atlas, page)
    clips = preview.skeleton.animations
    assert clips
    clip = clips[0]
    assert clip.duration > 0
    assert (
        any(curve.kind == 2 for track in clip.bones.values() for curve in track.curves)
        or clip.colors
    )
    pose = preview.pose(clip, 0)
    bounds = pose_bounds(pose)
    assert bounds.isValid()
    assert any(isinstance(draw.attachment, Mesh) for draw in pose.draws)
    has_deform = False
    if clip.deform:
        plain = replace(clip, deform={})
        for track in clip.deform.values():
            for time in track.times:
                animated = preview.pose(clip, time)
                unmodified = preview.pose(plain, time)
                if any(
                    a.points != b.points
                    for a, b in zip(animated.draws, unmodified.draws, strict=True)
                ):
                    has_deform = True
                    break
            if has_deform:
                break
        assert has_deform
    scale = 420 / max(bounds.width(), bounds.height())
    camera = (
        QTransform()
        .translate(SIZE[0] / 2, SIZE[1] / 2)
        .scale(scale, -scale)
        .translate(-bounds.center().x(), -bounds.center().y())
    )
    software = software_frame(preview, pose, camera)
    overlap = 1.0
    if gpu:
        gpu.bind(preview)
        rendered = gpu.draw(pose, *SIZE, camera, QColor(Qt.GlobalColor.transparent))
        overlap = alpha_overlap(rendered, software)
        assert overlap >= 0.97
    timestamps = {path: (path.stat().st_size, path.stat().st_mtime_ns) for path in source_files}
    timings, frames = [], set()
    for index in range(24):
        start = perf_counter()
        sample = preview.pose(clip, clip.duration * index / 24)
        frame = (
            gpu.draw(sample, *SIZE, camera, QColor(Qt.GlobalColor.transparent))
            if gpu
            else software_frame(preview, sample, camera)
        )
        timings.append((perf_counter() - start) * 1000)
        frames.add(sha256(frame.constBits()).digest())
    assert len(frames) >= 5
    assert all(
        (path.stat().st_size, path.stat().st_mtime_ns) == stamp
        for path, stamp in timestamps.items()
    )
    print(
        f"{hero.id:12} {action_name:6} {mod_path.name if mod_path else 'base':10} "
        f"bones={len(preview.skeleton.bones):3} clips={len(clips):2} "
        f"deform={has_deform!s:5} distinct={len(frames):2}/24 "
        f"overlap={overlap:.3f} median={median(timings):.1f}ms"
    )


def verify_catalog(heroes, gpu):
    """Check the first action the UI selects, without installing any test assets."""
    animated = still = fallback = failed = 0
    for hero in heroes:
        try:
            if not hero.appearances:
                raise ValueError("缺少外观")
            look = hero.appearances[0]
            action = next(iter(look.actions()), None)
            loaded = load_action(look, action, lambda: False)
            if not loaded.preview:
                if loaded.portrait.isNull() or not any(loaded.portrait.constBits()[3::4]):
                    raise ValueError(loaded.reason)
                fallback += 1
                print(f"STATIC {hero.id}: {loaded.reason}")
                continue
            preview = loaded.preview
            clips = preview.skeleton.animations
            clip = next((c for c in clips if c.name == action.name), clips[0] if clips else None)
            pose = preview.pose(clip, 0)
            bounds = pose_bounds(pose)
            if not bounds.isValid():
                raise ValueError("首帧缺少可见几何")
            scale = 420 / max(bounds.width(), bounds.height())
            camera = (
                QTransform().translate(SIZE[0] / 2, SIZE[1] / 2).scale(scale, -scale)
                .translate(-bounds.center().x(), -bounds.center().y())
            )
            raster = software_frame(preview, pose, camera)
            if not any(raster.constBits()[3::4]):
                raise ValueError("首帧没有可见像素")
            if gpu:
                gpu.bind(preview)
                frame = gpu.draw(pose, *SIZE, camera, QColor(Qt.GlobalColor.transparent))
                overlap = alpha_overlap(frame, raster)
                if overlap < 0.97:
                    raise ValueError(f"渲染轮廓不一致：{overlap:.3f}")
            if clip and clip.duration:
                animated += 1
            else:
                still += 1
        except (ValueError, OSError) as exc:
            failed += 1
            print(f"FAIL {hero.id}: {exc}")
    print(f"默认动作 {animated}，单帧 {still}，静态回退 {fallback}，失败 {failed}")
    if failed or not animated + still:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--require-gpu", action="store_true")
    parser.add_argument("--catalog-profile", type=Path, help="按此方案检查本机完整图鉴，替代固定样本")
    options = parser.parse_args()
    app = QGuiApplication([])
    settings = Settings.load(options.data_dir)
    locations = discover(settings)
    if not locations.games:
        parser.error("DarkSort 未找到 DD1 安装目录")
    mods = scan(locations.roots, excluded_paths=settings.excluded_paths).mods
    # A local conversion may retain the original PublishedFileId. Do not silently
    # substitute its assets for the Workshop specimen named in SAMPLES.
    ids = {mod.workshop_id: Path(mod.path) for mod in mods if mod.source == Source.WORKSHOP}
    rows = ()
    if options.catalog_profile:
        profile = read_profile_file(options.catalog_profile)
        rows = tuple(resolve_entries(profile.entries, mods))
        if any(not row.mod for row in rows):
            parser.error("方案含未匹配项，请先核对本机安装")
    else:
        for hero, _, _, mod in SAMPLES:
            if mod and mod not in ids:
                parser.error(f"本机缺少验证样本 {hero} · Workshop {mod}")
    heroes = {hero.id: hero for hero in build_catalog(locations.games[0], tuple(mods), rows).heroes}
    gpu = None
    try:
        gpu = GpuRenderer()
    except GraphicsError:
        if options.require_gpu:
            raise
    try:
        print(f"Qt {app.platformName()} · {'OpenGL' if gpu else 'QPainter'}")
        if options.catalog_profile:
            verify_catalog(heroes.values(), gpu)
            return
        for hero, palette, action, mod in SAMPLES:
            verify_fixture(heroes[hero], palette, action, ids[mod] if mod else None, gpu)
    finally:
        if gpu:
            gpu.close()


if __name__ == "__main__":
    main()
