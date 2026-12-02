from pathlib import Path
from struct import pack

from PySide6.QtGui import QColor, QImage

from darksort.adapters.dson import name_hash
from darksort.hero_archive import Origin, build_catalog
from darksort.models import Mod, ProfileEntry, ScanResult, Source
from darksort.profiles import resolve_entries
from darksort.scanning.discovery import Discovery
from darksort.ui.main_window import MainWindow


def write(root: Path, relative: str, data: bytes | str):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return path


def png(root: Path, relative: str, color: str):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    assert image.save(str(path))
    return path


def loc2(key: str, title: str) -> bytes:
    text = title.encode("utf-8") + b"\0"
    return (
        pack("<III", 4120, 4128, 4140)
        + b"\0" * 4096
        + pack("<III", name_hash(key.encode()), 0, 1)
        + pack("<II", 0, 1)
        + pack("<III", 0, len(text), 256)
        + text
    )


def test_local_catalog_discovers_dlc_and_layers_replacement_textures(tmp_path):
    game = tmp_path / "game"
    write(
        game,
        "heroes/tester/tester.info.darkest",
        'weapon: .name "tester_weapon_0" .dmg 4 6 .crit 8% .spd 2\n'
        'armour: .hp 19 .def 8%\ncombat_skill: .id "hit" .level 0\n'
        '.launch 12 .target ~23 .effect "Test effect"',
    )
    write(game, "heroes/tester/anim/tester.sprite.idle.skel", b"unused")
    write(game, "heroes/tester/anim/tester.sprite.idle.atlas", b"unused")
    png(game, "heroes/tester/tester_A/anim/tester.sprite.idle.png", "red")
    write(game, "dlc/123_test/features/addon/heroes/addon/addon.info.darkest", "armour: .hp 2")
    first, second, hero = tmp_path / "first", tmp_path / "second", tmp_path / "hero"
    relative = "heroes/tester/tester_A/anim/tester.sprite.idle.png"
    first_png, second_png = png(first, relative, "green"), png(second, relative, "blue")
    write(first, "modfiles.txt", f"{relative} {first_png.stat().st_size}\n")
    write(hero, "heroes/Example/Example.info.darkest", "armour: .hp 3")
    write(hero, "localization/example_schinese.loc2", loc2("hero_class_name_Example", "试验职业"))
    a, b, custom = (
        Mod(str(folder), Source.LOCAL, label)
        for folder, label in ((first, "上方皮肤"), (second, "下方皮肤"), (hero, "新职业"))
    )
    installed = (a, b, custom)
    entries = [ProfileEntry.from_mod(mod) for mod in (a, b)]
    catalog = build_catalog(game, installed, tuple(resolve_entries(entries, list(installed))))
    records = {item.id: item for item in catalog.heroes}
    assert records["addon"].origin == Origin.DLC
    assert records["Example"].name == "试验职业"
    assert not records["Example"].active
    tester = records["tester"]
    assert tester.origin == Origin.BASE
    assert dict(tester.stats)["伤害"] == "4–6"
    assert tester.skills[0].levels[0]["effect"] == ("Test effect",)
    assert [mod.active for mod in tester.mods] == [True, True]
    look = tester.appearances[0]
    action = look.actions()[0]
    assert action.skel.path() == game / "heroes/tester/anim/tester.sprite.idle.skel"
    assert look.page(action, "tester.sprite.idle.png") == first_png
    reverse = tuple(resolve_entries(entries[::-1], list(installed)))
    new_look = next(
        h for h in build_catalog(game, installed, reverse).heroes if h.id == "tester"
    ).appearances[0]
    assert new_look.page(new_look.actions()[0], "tester.sprite.idle.png") == second_png
    disabled = next(h for h in build_catalog(game, installed, ()).heroes if h.id == "tester")
    assert any("上方皮肤（未启用）" in look.label for look in disabled.appearances)


def test_independent_window_loads_only_selection_and_releases_failed_preview(qtbot, tmp_path):
    game = tmp_path / "game"
    write(game, "heroes/tester/tester.info.darkest", "armour: .hp 4")
    write(game, "heroes/tester/anim/tester.sprite.sample.skel", b"\0\x043.8")
    write(game, "heroes/tester/anim/tester.sprite.sample.atlas", "broken")
    png(game, "heroes/tester/tester_A/tester_portrait_roster.png", "#b9ccaa")
    window = MainWindow(tmp_path / "data", auto_scan=False)
    qtbot.addWidget(window)
    window.on_scan_completed(Discovery(games=[game]), ScanResult())
    window.show()
    widths = window.panes.sizes()
    menu = next(action.menu() for action in window.menuBar().actions() if action.text() == "工具")
    next(action for action in menu.actions() if action.text() == "英雄档案馆…").trigger()
    archive = window.hero_archive
    assert archive.isWindow()
    qtbot.waitUntil(lambda: archive.list.count() == 1, timeout=5000)
    assert archive.preview.read.active is None
    assert archive.preview.loaded is None
    archive.list.setCurrentRow(0)
    qtbot.waitUntil(lambda: "Spine 版本 3.8" in archive.preview.status.text(), timeout=5000)
    assert not archive.preview.canvas.static.isNull()
    assert archive.preview.canvas.scene is None
    archive.preview.close_preview.click()
    assert archive.preview.canvas.static.isNull()
    assert archive.preview.loaded is None
    assert not archive.preview.timer.isActive()
    archive.close()
    assert window.hero_archive is None
    assert window.panes.sizes() == widths
