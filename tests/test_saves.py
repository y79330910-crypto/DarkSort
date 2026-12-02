from __future__ import annotations

import sys
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from darksort.adapters import saves
from darksort.adapters.dson import UGCS, DsonDocument, DsonField, SavedMod
from darksort.models import OrderRule, ProfileEntry, ProfileLock, ScanRoot, Source
from darksort.profiles import resolve_entries
from darksort.save_bindings import compare_slot
from darksort.scanning.metadata import parse_mod
from darksort.scanning.scanner import scan

WORKSHOP = SavedMod("1234567890", "Steam")
LOCAL = SavedMod("本地标题", "mod_local_source")


def make_save(*, revision=28385, in_raid=False, mods=(WORKSHOP, LOCAL)):
    header = (0xB101, revision << 16, 64, 0, 0, 0, 64, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    persistent = DsonField(
        "persistent_ugcs",
        children=(DsonField(UGCS, children=(DsonField("3", children=()),)),),
    )
    fields = (
        DsonField("inraid", body_offset=0, raw=bytes([int(in_raid)])),
        DsonField(UGCS, children=()),
        persistent,
        DsonField("counter", raw=b"\x03\x00\x00\x00"),
        DsonField("counter", raw=b"\x12\x00\x00\x00"),
    )
    return DsonDocument(header, (DsonField("base_root", children=fields),)).with_mods(mods).encode()


def make_target(tmp_path, data):
    target = tmp_path / "profile_3" / "persist.game.json"
    target.parent.mkdir()
    target.write_bytes(data)
    return target


def local_mod(game, directory, title):
    folder = game / "mods" / directory
    folder.mkdir(parents=True)
    project = folder / "project.xml"
    project.write_text(f"<project><Title>{escape(title)}</Title></project>", encoding="utf-8")
    return parse_mod(folder, Source.LOCAL)


@pytest.mark.parametrize("target_mods", [(LOCAL, WORKSHOP), (), (WORKSHOP,)])
def test_dson_rewrite_preserves_other_fields_and_opaque_duplicate_values(tmp_path, target_mods):
    original = make_save()
    target = make_target(tmp_path, original)
    state = saves.read_slot(target)
    plan = saves.prepare_write(state, target_mods)
    before, after = DsonDocument.read(original), DsonDocument.read(plan.payload)
    assert before.mods() == (WORKSHOP, LOCAL)
    assert after.mods() == target_mods
    assert before.outside_mods() == after.outside_mods()
    assert after.encode() == plan.payload
    assert target.read_bytes() == original


@pytest.mark.parametrize("version,active", [(11234, False), (28385, True)])
def test_unknown_revision_or_raid_can_be_read_but_not_prepared(tmp_path, version, active):
    state = saves.read_slot(make_target(tmp_path, make_save(revision=version, in_raid=active)))
    assert state.mods == (WORKSHOP, LOCAL)
    assert state.read_only_reason
    with pytest.raises(ValueError):
        saves.prepare_write(state, ())


def test_decoded_list_uses_numeric_keys_and_imports_unknown_as_placeholder(tmp_path):
    raw = b'{"base_root":{"applied_ugcs_1_0":{"10":{"name":"test","source":"other"},"2":{"name":"123","source":"Steam"}}}}'
    state = saves.read_slot(make_target(tmp_path, raw))
    assert [item.name for item in state.mods] == ["123", "test"]
    assert state.read_only_reason
    entries = saves.entries_from_slot(state, [])
    assert entries[0].workshop_id == "123"
    assert entries[1].name.startswith("test") and not entries[1].path


def test_native_fresh_campaign_json_is_readable_as_an_empty_mod_list(tmp_path):
    raw = b'{"version":2,"data":{"totalelapsed":0,"inraid":true,"raiddungeon":"tutorial","estatename":"New Estate"}}'
    target = make_target(tmp_path, raw)
    state = saves.read_slot(target)
    assert state.mods == () and state.read_only_reason
    assert target.read_bytes() == raw


def test_local_mapping_requires_an_installed_game_mod_and_uses_xml_title(tmp_path):
    game = tmp_path / "Game"
    mod = local_mod(game, "different-directory-name", " 本地标题 & 补丁 ")
    assert mod.name == "本地标题 & 补丁"
    resolved = resolve_entries([ProfileEntry.from_mod(mod)], [mod])
    assert saves.mods_for_slot(resolved, [mod], [game]) == (SavedMod(" 本地标题 & 补丁 ", LOCAL.source),)
    with pytest.raises(ValueError, match="目标游戏的 mods 目录"):
        saves.mods_for_slot(resolved, [mod], [tmp_path / "Other Game"])


def test_title_checks_are_exact_and_use_the_target_installation(tmp_path):
    game, other = tmp_path / "game", tmp_path / "other"
    upper = local_mod(game, "upper", "TestName")
    lower = local_mod(game, "lower", "testname")
    elsewhere = local_mod(other, "copy", "TestName")
    installed = [upper, lower, elsewhere]
    resolved = resolve_entries([ProfileEntry.from_mod(mod) for mod in (upper, lower)], installed)
    desired = (SavedMod("TestName", LOCAL.source), SavedMod("testname", LOCAL.source))
    assert saves.mods_for_slot(resolved, installed, [game, other]) == desired
    state = saves.read_slot(make_target(tmp_path, make_save(mods=desired)))
    assert not state.read_only_reason
    comparison = compare_slot(state, installed, resolved, game_roots=[game, other])
    assert comparison.previous_positions == (0, 1)
    mixed = resolve_entries([ProfileEntry.from_mod(mod) for mod in (upper, elsewhere)], installed)
    with pytest.raises(ValueError, match="多套游戏安装"):
        saves.mods_for_slot(mixed, installed, [game, other])


def test_excluded_or_new_same_title_directory_blocks_application(tmp_path):
    game = tmp_path / "game"
    installed_mod = local_mod(game, "first", "Same title")
    hidden = local_mod(game, "excluded", "Same title")
    installed = scan([ScanRoot(game / "mods", Source.LOCAL)], excluded_paths=[hidden.path]).mods
    assert [mod.path for mod in installed] == [installed_mod.path]
    rows = resolve_entries([ProfileEntry.from_mod(installed_mod)], installed)
    with pytest.raises(ValueError, match="标题不唯一") as error:
        saves.mods_for_slot(rows, installed, [game])
    assert "excluded" in str(error.value)


@pytest.mark.parametrize("titles, old, path_index, repaired", [
    ((" Title ",), ("Title",), (0,), True),
    ((" Title ", "Title "), ("Title",), (None,), False),
    ((" Title ", "Title"), ("Title",), (1,), False),
    ((" Title ",), ("Title", " Title "), (None, 0), False),
])
def test_legacy_title_matching_requires_a_single_unclaimed_installation(
    tmp_path, titles, old, path_index, repaired,
):
    game = tmp_path / "game"
    installed = [local_mod(game, str(i), title) for i, title in enumerate(titles)]
    state = saves.read_slot(make_target(tmp_path, make_save(mods=tuple(SavedMod(s, LOCAL.source) for s in old))))
    matches = saves.match_slot_mods(state, installed, game_roots=[game])
    entries = saves.entries_from_slot(state, installed, game_roots=[game])
    assert [entry.path for entry in entries] == [installed[i].path if i is not None else "" for i in path_index]
    assert any(match.repair for match in matches) is repaired
    if repaired:
        hidden = local_mod(game, "hidden", "Title ")
        assert hidden not in installed
        assert not saves.entries_from_slot(state, installed, game_roots=[game])[0].path


def test_invalid_xml_identifies_file_and_existing_oversized_title_can_be_corrected(tmp_path):
    game = tmp_path / "game"
    long_title = "中" * 50
    mod = local_mod(game, "mod_dir", long_title)
    resolved = resolve_entries([ProfileEntry.from_mod(mod)], [mod])
    old = SavedMod(long_title, LOCAL.source)
    state = saves.read_slot(make_target(tmp_path, make_save(mods=(old,))))
    assert not state.read_only_reason
    with pytest.raises(ValueError, match="127 个 UTF-8 字节"):
        saves.mods_for_slot(resolved, [mod], [game])
    with pytest.raises(ValueError):
        saves.prepare_write(state, (old,))
    assert DsonDocument.read(saves.prepare_write(state, (LOCAL,)).payload).mods() == (LOCAL,)
    project = Path(mod.path) / "project.xml"
    project.write_text("<project><Title>A & B</Title></project>", encoding="utf-8")
    with pytest.raises(ValueError, match="project.xml 解析失败") as error:
        saves.mods_for_slot(resolved, [mod], [game])
    assert str(project) in str(error.value)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows save dialog and transaction")
def test_imported_legacy_title_repairs_in_place_with_restore(qtbot, tmp_path, monkeypatch):
    from darksort.profiles import ProfileStore
    from darksort.ui import save_dialog

    monkeypatch.setattr(saves, "require_game_stopped", lambda: None)
    monkeypatch.setattr(save_dialog, "discover_slots", lambda _: [])
    monkeypatch.setattr(save_dialog.QMessageBox, "information", lambda *_: None)
    previews = []

    def confirm(_dialog, _title, text, _button):
        previews.append(text)
        return True

    monkeypatch.setattr(save_dialog, "confirmation_dialog", confirm)
    game = tmp_path / "game"
    installed = [local_mod(game, "folder", " 本地标题 & 补丁 ")]
    original = make_save(mods=(SavedMod("本地标题 & 补丁", LOCAL.source),))
    stored = SavedMod(" 本地标题 & 补丁 ", LOCAL.source)
    target = make_target(tmp_path, original)
    state = saves.read_slot(target)
    data = tmp_path / "data"
    profile = ProfileStore(data).new("从档位新建方案", saves.entries_from_slot(state, installed, game_roots=[game]))
    rows = resolve_entries(profile.entries, installed)
    dialog = save_dialog.SaveDialog(data, [], [game], installed, rows, profile=profile, initial_path=target)
    qtbot.addWidget(dialog)
    assert "可修正标题" in dialog.saved_view.toPlainText()
    assert "仅方案 0" in dialog.difference.text() and "仅档位 0" in dialog.difference.text()
    dialog.apply_button.click()
    assert '原位 · 修正标题 "本地标题 & 补丁" → " 本地标题 & 补丁 "' in previews[0]
    assert "移除" not in previews[0] and "加入" not in previews[0]
    applied = saves.read_slot(target)
    assert applied.mods == (stored,)
    [backup], errors = dialog.backups.list(target)
    assert not errors and (backup.directory / target.name).read_bytes() == original
    saves.commit(dialog.backups.prepare_restore(applied, backup), dialog.backups)
    assert target.read_bytes() == original


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ReplaceFileW transaction")
def test_native_replace_backup_restore_and_reject_stale_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "require_game_stopped", lambda: None)
    original = make_save()
    target = make_target(tmp_path, original)
    store = saves.SaveBackups(tmp_path / "data")
    plan = saves.prepare_write(saves.read_slot(target), (LOCAL,))
    backup = saves.commit(plan, store)
    assert backup is not None and (backup.directory / target.name).read_bytes() == original
    assert saves.read_slot(target).mods == (LOCAL,)
    with pytest.raises(OSError, match="已经|已改变"):
        saves.commit(plan, store)
    stored = store.list(target)[0][0]
    restore = store.prepare_restore(saves.read_slot(target), stored)
    assert saves.commit(restore, store) is not None
    assert target.read_bytes() == original
    assert not list(target.parent.glob(".darksort-*"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing and recovery")
def test_partial_replace_restores_missing_target_and_retains_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "require_game_stopped", lambda: None)
    original = make_save()
    target = make_target(tmp_path, original)
    store = saves.SaveBackups(tmp_path / "data")
    plan = saves.prepare_write(saves.read_slot(target), ())

    def partial_replace(path: Path, _pending: Path, displaced: Path):
        path.rename(displaced)
        raise OSError("simulated interrupted replacement")

    monkeypatch.setattr(saves, "replace_with_displaced", partial_replace)
    with pytest.raises(OSError, match="原始备份"):
        saves.commit(plan, store)
    assert target.read_bytes() == original
    assert len(store.list(target)[0]) == 1
    assert not list(target.parent.glob(".darksort-*"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows save dialog and transaction")
@pytest.mark.parametrize("constraint", ["none", "requires", "lock"])
def test_save_dialog_applies_preview_to_selected_copy_and_records_history(
    qtbot, tmp_path, monkeypatch, constraint,
):
    from darksort.history import ProfileHistory
    from darksort.profiles import ProfileStore
    from darksort.ui import save_dialog

    monkeypatch.setattr(saves, "require_game_stopped", lambda: None)
    monkeypatch.setattr(save_dialog, "discover_slots", lambda _: [])
    monkeypatch.setattr(save_dialog, "confirmation_dialog", lambda *_: True)
    monkeypatch.setattr(save_dialog.QMessageBox, "information", lambda *_: None)
    game = tmp_path / "game"
    folder = game / "mods" / "content"
    folder.mkdir(parents=True)
    (folder / "project.xml").write_text("<project><Title>本地标题</Title></project>", encoding="utf-8")
    workshop_folder = tmp_path / "workshop" / WORKSHOP.name
    workshop_folder.mkdir(parents=True)
    (workshop_folder / "project.xml").write_text(
        "<project><Title>工坊测试</Title></project>", encoding="utf-8",
    )
    installed = [parse_mod(folder, Source.LOCAL), parse_mod(workshop_folder, Source.WORKSHOP)]
    entries = [ProfileEntry.from_mod(mod) for mod in installed]
    data_dir = tmp_path / "data"
    profile = ProfileStore(data_dir).new("应用测试", entries)
    if constraint == "requires":
        profile.rules.append(OrderRule(entries[0].reference, entries[1].reference, kind="requires"))
    elif constraint == "lock":
        profile.locks.append(ProfileLock("测试联锁", tuple(entry.id for entry in entries)))
    original = make_save()
    target = make_target(tmp_path, original)
    resolved = resolve_entries(profile.entries, installed)
    dialog = save_dialog.SaveDialog(data_dir, [], [game], installed, resolved, profile=profile)
    qtbot.addWidget(dialog)
    dialog.slots.addItem("隔离档位", str(target))
    dialog.slots.setCurrentIndex(1)
    assert dialog.apply_button.isEnabled()
    assert "28385" in dialog.status.text()
    dialog.apply_button.click()
    assert saves.read_slot(target).mods == (LOCAL, WORKSHOP)
    backups, errors = dialog.backups.list(target)
    assert not errors and len(backups) == 1
    assert (backups[0].directory / target.name).read_bytes() == original
    snapshots, errors = ProfileHistory(data_dir).list(profile.id)
    assert not errors and snapshots[0].profile.entries == profile.entries


def test_binding_displays_the_right_profile_and_keeps_slot_bytes(qtbot, tmp_path, monkeypatch):
    from darksort.profiles import ProfileStore
    from darksort.save_bindings import SaveBindings
    from darksort.ui import save_dialog

    monkeypatch.setattr(save_dialog, "discover_slots", lambda _: [])
    raw = make_save()
    target = make_target(tmp_path, raw)
    store = ProfileStore(tmp_path)
    current = store.new("当前方案")
    bound = store.new("远征方案", [ProfileEntry("工坊测试", Source.WORKSHOP, "", WORKSHOP.name)])
    dialog = save_dialog.SaveDialog(tmp_path, [], [], [], [], profile=bound, initial_path=target)
    qtbot.addWidget(dialog)
    dialog.bind_button.click()
    assert SaveBindings(tmp_path).get(target) == bound.id
    assert target.read_bytes() == raw

    other = save_dialog.SaveDialog(tmp_path, [], [], [], [], profile=current, initial_path=target)
    qtbot.addWidget(other)
    assert "远征方案" in other.binding_text.text()
    assert "工坊测试" in other.desired_view.toPlainText()
    assert "仅档位 1" in other.difference.text()
    assert not other.apply_button.isEnabled()
    other.switch_button.click()
    assert other.switch_to == bound.id
    assert target.read_bytes() == raw

    dialog.unbind_button.click()
    assert SaveBindings(tmp_path).get(target) is None


def test_refresh_discovers_new_slots_and_keeps_manually_opened_copy(qtbot, tmp_path, monkeypatch):
    from darksort.ui import save_dialog

    slots = []
    monkeypatch.setattr(save_dialog, "discover_slots", lambda _: slots.copy())
    (tmp_path / "manual").mkdir()
    (tmp_path / "steam").mkdir()
    manual = make_target(tmp_path / "manual", make_save())
    dialog = save_dialog.SaveDialog(tmp_path / "data", [], [], [], [], initial_path=manual)
    qtbot.addWidget(dialog)
    new = make_target(tmp_path / "steam", make_save(mods=()))
    slots.append(saves.Slot("新档", new.resolve()))
    dialog.refresh_slots()
    assert dialog.slots.currentData() == str(manual.resolve())
    assert dialog.slots.findData(str(new.resolve())) > 0
    dialog.select_path(new)
    assert not dialog.state.mods


def test_backup_dialog_can_change_location_and_trash_only_the_selected_backup(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QListWidget, QPushButton

    from darksort.settings import Settings
    from darksort.ui import save_dialog
    from darksort.ui.main_window import MainWindow

    original = make_save()
    target = make_target(tmp_path, original).resolve()
    plan = saves.prepare_write(saves.read_slot(target), (LOCAL,))
    data = tmp_path / "data"
    owner = MainWindow(data, auto_scan=False)
    qtbot.addWidget(owner)
    old_backup = owner.save_backup_store().capture(plan)
    folder, trash = tmp_path / "custom", tmp_path / "trash"
    folder.mkdir()
    trash.mkdir()
    monkeypatch.setattr(save_dialog, "discover_slots", lambda _: [])
    monkeypatch.setattr(save_dialog.QFileDialog, "getExistingDirectory", lambda *_: str(folder))
    confirmations = []
    monkeypatch.setattr(save_dialog, "confirmation_dialog",
                        lambda _, title, detail, button: confirmations.append((title, detail, button)) or True)

    class TrashFile:
        def __init__(self, name):
            self.path = Path(name)

        def moveToTrash(self):
            assert self.path == old_backup.directory
            self.path.rename(trash / self.path.name)
            return True

    monkeypatch.setattr(save_dialog, "QFile", TrashFile)
    dialog = save_dialog.SaveDialog(
        data, [], [], [], [], initial_path=target, backup_store=owner.save_backup_store(),
        change_backup_directory=owner.change_save_backup_directory,
    )
    qtbot.addWidget(dialog)

    def inspect(backup_window):
        buttons = {button.text(): button for button in backup_window.findChildren(QPushButton)}
        items = backup_window.findChild(QListWidget)
        buttons["更改备份位置…"].click()
        assert dialog.backups.root == folder and items.count() == 1
        new = dialog.backups.capture(plan)
        assert new.directory.is_relative_to(folder)
        buttons["使用默认位置"].click()
        assert items.count() == 2
        for index in range(items.count()):
            if items.item(index).toolTip() == str(old_backup.directory):
                items.setCurrentRow(index)
                break
        buttons["删除所选…"].click()
        assert items.count() == 1 and new.directory.is_dir()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", inspect)
    dialog.backup_button.click()
    assert target.read_bytes() == original and (trash / old_backup.directory.name).is_dir()
    assert target.parent.name in confirmations[0][1] and str(old_backup.directory) in confirmations[0][1]
    settings = Settings.load(data)
    assert settings.previous_backup_directories == [str(folder)] and not settings.save_backup_directory
