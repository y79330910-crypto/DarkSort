import json
from pathlib import Path
from struct import pack

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QMenu

from darksort.adapters.dson import name_hash
from darksort.hero_archive import Origin, build_catalog
from darksort.models import Mod, ProfileEntry, ScanResult, Source
from darksort.profiles import resolve_entries
from darksort.scanning.discovery import Discovery
from darksort.search import ModLocation
from darksort.ui.hero_details import SkillPanel, TrinketPanel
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


def test_compiled_colour_prefix_is_not_part_of_the_searchable_hero_name(tmp_path):
    write(tmp_path, "heroes/test/test.info.darkest", "armour: .hp 3")
    write(tmp_path, "localization/example_schinese.loc2",
          loc2("hero_class_name_test", "<c>Ab{zy|冰霜骑士</c>"))
    hero, = build_catalog(tmp_path, (), ()).heroes
    assert hero.name == "冰霜骑士"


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
    assert tester.skills[0].levels[0].fields["effect"] == ("Test effect",)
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


def test_catalog_reads_level_effects_and_class_locked_trinkets(qtbot, tmp_path):
    game = tmp_path / "game"
    write(
        game,
        "heroes/tester/tester.info.darkest",
        'weapon: .name "tester_weapon_1" .dmg 7 10 .spd 3\n'
        'weapon: .name "tester_weapon_0" .dmg 3 5 .spd 2\n'
        'armour: .name "tester_armour_0" .hp 18 .spd 1\n'
        'armour: .name "tester_armour_1" .hp 24 .spd 2\n'
        'combat_skill: .id "hit" .level 0 .launch 12 .target @~23 .valid_modes testbeast '
        '.effect "test_dot" "engine_bookkeeping"\n'
        'combat_skill: .id "hit" .level 1 .launch 12 .target ~23 .effect "unknown"',
    )
    write(game, "heroes/tester/tester.art.darkest", 'combat_skill: .id "hit" .anim "attack"')
    write(
        game,
        "effects/base.effects.darkest",
        'effect: .name "test_dot" .target target .chance 110% .dotbleed 3 .duration 2 '
        '.on_hit true .on_miss false .buff_ids "badge" "custom"\n'
        'effect: .name "engine_bookkeeping" .target performer .health_damage 987 .has_description false',
    )
    write(
        game,
        "raid/camping/test.camping_skills.json",
        json.dumps(
            {
                "skills": [
                    {
                        "id": "rest",
                        "level": 0,
                        "cost": 2,
                        "hero_classes": ["tester"],
                        "effects": [
                            {
                                "type": "health_heal_max_health_percent",
                                "amount": 0.25,
                                "selection": "party",
                                "chance": {"code": "a", "amount": 0.75},
                            }
                        ],
                    }
                ]
            }
        ),
    )
    write(
        game,
        "shared/buffs/test.buffs.json",
        json.dumps(
            {
                "buffs": [
                    {
                        "id": "badge",
                        "stat_type": "combat_stat_add",
                        "stat_sub_type": "defense_rating",
                        "amount": 0.04,
                        "rule_type": "firstroundonly",
                        "is_false_rule": True,
                    },
                    {
                        "id": "custom",
                        "stat_type": "upgrade_discount",
                        "stat_sub_type": "life_force",
                    },
                    *(
                        {
                            "id": f"damage_{bound}",
                            "stat_type": "combat_stat_multiply",
                            "stat_sub_type": f"damage_{bound}",
                            "amount": -0.33,
                            "rule_type": "actorStatus",
                            "rule_data": {"string": "poisoned"},
                        }
                        for bound in ("low", "high")
                    ),
                ]
            }
        ),
    )
    write(
        game,
        "trinkets/base.entries.trinkets.json",
        json.dumps(
            {
                "entries": [
                    {
                        "id": "badge",
                        "hero_class_requirements": ["tester"],
                        "rarity": "rare",
                        "buffs": ["badge", "custom", "damage_low", "damage_high"],
                        "attack_skill_additional_effects": ["test_dot"],
                    },
                    {"id": "general", "hero_class_requirements": [], "rarity": "common"},
                ]
            }
        ),
    )
    write(
        game,
        "localization/test_schinese.loc2",
        loc2("str_inventory_title_trinketbadge", "训练纹章"),
    )
    write(game, "localization/rarities_schinese.loc2", loc2("trinket_rarity_rare", "稀有"))
    write(
        game,
        "localization/effects_schinese.loc2",
        loc2(
            "buff_stat_tooltip_upgrade_discount_life_force",
            "获得4%%<c>ABCDE\x7f生命之力</c>\r\n<提示>",
        ),
    )
    write(game, "localization/modes_schinese.loc2", loc2("str_skill_mode_info_testbeast", "<猛兽>"))
    png(game, "panels/icons_equip/trinket/inv_trinket+badge.png", "orange")
    (hero,) = build_catalog(game, (), ()).heroes
    assert dict(hero.stats)["伤害"] == "3–5"
    assert dict(hero.stats_at(1, 1))["速度"] == "5"
    assert dict(hero.stats_at(1, 1))["生命"] == "24"
    hit, rest = hero.skills
    assert hit.actions == ("attack",)
    assert hit.levels[0].fields["target"] == ("@~23",)
    effect, hidden = hit.levels[0].effects
    assert not hidden.visible
    assert ("流血伤害", "3") in effect.facts
    assert ("配置概率", "110%") in effect.facts
    assert ("持续", "2") in effect.facts
    dodge, custom = effect.modifiers
    assert (dodge.label, dodge.change, dodge.condition) == ("闪避", "+4%", "首回合后")
    assert "条件取反 首回合" in dodge.details
    assert custom.description == "获得4%生命之力\n<提示>"
    assert hit.levels[1].effects[0].facts == (("状态", "未找到效果定义"),)
    assert rest.levels[0].effects[0].name == "恢复最大生命 25%"
    assert ("目标", "全队") in rest.levels[0].effects[0].facts
    assert ("配置概率", "75%") in rest.levels[0].effects[0].facts
    (item,) = hero.trinkets
    assert (item.name, item.rarity) == ("训练纹章", "稀有")
    assert item.icon.path().name == "inv_trinket+badge.png"
    assert item.modifiers[:2] == effect.modifiers
    assert item.triggered_effects == (("攻击时追加", effect),)

    skills = SkillPanel()
    trinkets = TrinketPanel()
    qtbot.addWidget(skills)
    qtbot.addWidget(trinkets)
    skills.set_skills(hero.skills)
    text = skills.detail.toPlainText()
    assert "施加流血，每回合 3 点伤害" in text
    assert "命中时 · 基础概率 110% · 持续 2 回合" in text
    assert "首回合后" in text
    assert "获得4%生命之力\n<提示>" in text
    assert "姿态限制 · 猛兽" in text
    assert "test_dot" not in text and "987" not in text and "%<c>" not in text
    skills.details.click()
    text = skills.detail.toPlainText()
    assert all(
        value in text for value in ("test_dot", "engine_bookkeeping", "987", "动作 · attack")
    )
    skills.details.click()
    skills.level.setCurrentIndex(1)
    assert skills.detail.toPlainText() == "效果配置可在详细数据中查看"
    skills.table.setCurrentCell(1, 0)
    assert "恢复最大生命值的 25%" in skills.detail.toPlainText()
    trinkets.set_items(hero.trinkets)
    text = trinkets.detail.toPlainText()
    assert "攻击时追加" in text
    assert text.count("伤害 -33%") == 1 and "最小伤害" not in text
    assert "面对处于腐蚀状态的敌人时" in text
    trinkets.details.click()
    assert (
        "damage_low" in trinkets.detail.toPlainText()
        and "damage_high" in trinkets.detail.toPlainText()
    )


def test_mod_menu_skill_action_and_original_compare_use_exact_resources(qtbot, tmp_path):
    game, mod_root = tmp_path / "game", tmp_path / "skin"
    write(game, "heroes/other/other.info.darkest", "armour: .hp 2")
    write(
        game,
        "heroes/tester/tester.info.darkest",
        'armour: .hp 16\ncombat_skill: .id "hit" .level 0 .launch 21 .target @~23',
    )
    write(game, "heroes/tester/tester.art.darkest", 'combat_skill: .id "hit" .anim "attack"')
    for motion in ("idle", "attack"):
        basename = f"tester.sprite.{motion}"
        write(game, f"heroes/tester/anim/{basename}.skel", b"\0\x043.8")
        write(
            game,
            f"heroes/tester/anim/{basename}.atlas",
            f"{basename}.png\nsize: 8,8\nbody\nxy: 0,0\nsize: 8,8",
        )
        png(game, f"heroes/tester/tester_A/anim/{basename}.png", "red")
        png(mod_root, f"heroes/tester/tester_A/anim/{basename}.png", "green")
    png(game, "heroes/tester/tester_A/tester_portrait_roster.png", "orange")
    mod = Mod(str(mod_root), Source.LOCAL, "换肤测试包", skin_targets=("tester",))
    window = MainWindow(tmp_path / "data", auto_scan=False)
    qtbot.addWidget(window, before_close_func=lambda w: setattr(w, "maybe_save", lambda: True))
    window.profile.entries = [ProfileEntry.from_mod(mod)]
    window.on_scan_completed(Discovery(games=[game]), ScanResult(mods=[mod]))
    window.show()
    location = ModLocation("profile", window.profile.entries[0].id)
    view = window.profile_list
    window.show_mod_context_menu(view, QPoint(5, 5), "profile", location, [location])
    menu = next(menu for menu in view.findChildren(QMenu) if menu.objectName() == "modContextMenu")
    next(action for action in menu.actions() if action.text() == "在英雄档案馆查看").trigger()
    menu.hide()
    archive = window.hero_archive
    qtbot.waitUntil(lambda: archive.hero is not None and archive.preview.loaded is not None)
    assert archive.list.count() == 1
    assert archive.hero.id == "tester"
    assert archive.skills.target.caption.text() == "友方 · 多目标"
    archive.tabs.setCurrentIndex(1)
    table = archive.skills.table
    qtbot.mouseClick(
        table.viewport(),
        Qt.MouseButton.LeftButton,
        pos=table.visualItemRect(table.item(0, 0)).center(),
    )
    qtbot.waitUntil(
        lambda: (
            archive.preview.action.currentText() == "attack"
            and any(resource.name.endswith("attack.png") for resource in archive.resource_records)
        )
    )
    assert {r.kind: r.source for r in archive.resource_records} == {
        "骨骼": "原版",
        "图集": "原版",
        "纹理": "换肤测试包",
        "头像": "原版",
    }
    archive.preview.compare.click()
    qtbot.waitUntil(
        lambda: any(r.kind == "纹理" and r.source == "原版" for r in archive.resource_records)
    )
    assert archive.preview.action.currentText() == "attack"
    archive.preview.compare.click()
    qtbot.waitUntil(
        lambda: any(r.kind == "纹理" and r.source == "换肤测试包" for r in archive.resource_records)
    )
    archive.clear_mod_filter()
    assert archive.list.count() == 2
    archive.close()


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
    menu_bar = window.menuBar()
    actions = menu_bar.actions()
    help_action = next(action for action in actions if action.text() == "帮助")
    archive_action = actions[actions.index(help_action) + 1]
    assert archive_action.text() == "英雄档案馆" and archive_action.menu() is None
    assert all(not action.text().startswith("永不妥协") for action in help_action.menu().actions())
    tools = next(action.menu() for action in actions if action.text() == "工具")
    assert all(not action.text().startswith("英雄档案馆") for action in tools.actions())
    archive_button = menu_bar.actionGeometry(archive_action).center()
    qtbot.mouseClick(menu_bar, Qt.MouseButton.LeftButton, pos=archive_button)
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
