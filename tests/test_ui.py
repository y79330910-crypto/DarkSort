import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QListWidget,
    QMenu,
    QMessageBox,
    QProxyStyle,
    QStyle,
    QToolButton,
)

from darksort.adapters.dson import SavedMod
from darksort.adapters.saves import mods_for_slot
from darksort.models import (
    ModGroup,
    OrderRule,
    ProfileEntry,
    ProfileGroup,
    ProfileLock,
    ScanResult,
    ScanRoot,
    Source,
)
from darksort.profiles import read_profile_file
from darksort.save_bindings import SaveBindings
from darksort.scanning.discovery import Discovery
from darksort.scanning.metadata import parse_mod
from darksort.search import ModLocation
from darksort.settings import DEFAULT_THEME, Settings
from darksort.ui import dungeon, tianyi
from darksort.ui.ai_dialogs import ModTextDialog
from darksort.ui.appearance import RelationList
from darksort.ui.drag_feedback import motion_enabled
from darksort.ui.feature_guide import FeatureGuideDialog
from darksort.ui.file_replacements import FileImportDialog, FilePackDialog
from darksort.ui.group_panel import ModGroupDialog, NewGroupButton
from darksort.ui.local_mods import NewModDialog, WorkshopCopyDialog
from darksort.ui.main_window import MainWindow
from darksort.ui.mod_list import MIME, ROLE, GroupDragHandle, column_rects
from darksort.ui.mod_menu import ModMenuDialog
from darksort.ui.path_dialog import PathDialog
from darksort.ui.plan_dialogs import HistoryDialog
from darksort.ui.profile_dialogs import ProfileImportDialog, ProfileManagerDialog
from darksort.ui.theme import apply_theme


def make_window(qtbot, tmp_path, mods):
    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window, before_close_func=lambda w: setattr(w, "maybe_save", lambda: True))
    window.on_scan_completed(Discovery(), ScanResult(mods=mods))
    window.show()
    return window


def filter_list(bar, text):
    bar.set_mode("filter")
    bar.query.setText(text)
    bar.advance()


def test_dual_lists_batch_add_search_reorder_remove_and_save(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    assert window.library_list.count() == 3
    window.library_list.item(0).setSelected(True)
    window.library_list.item(1).setSelected(True)
    window.add_selected()
    assert len(window.profile.entries) == 2
    assert window.library_list.count() == 1
    assert window.dirty
    initial = list(window.profile.entries)
    window.profile_list.clearSelection()
    window.profile_list.item(1).setSelected(True)
    window.nudge(-1)
    assert window.profile.entries == initial[::-1]
    window.save_profile()
    assert not window.dirty
    assert window.store.load(window.profile.id).entries == initial[::-1]
    filter_list(window.library_search, "not present")
    assert window.library_list.count() == 0
    window.library_search.clear_filters()
    assert window.library_list.count() == 1
    window.profile_list.clearSelection()
    window.profile_list.item(0).setSelected(True)
    window.remove_selected()
    assert len(window.profile.entries) == 1
    # Leave the test window clean to avoid the interactive close prompt.
    window.save_profile()


def test_drop_routes_move_and_preserves_filtered_order(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.handle_drop("profile", {"side": "library", "values": [m.key for m in mods]}, 0)
    original = list(window.profile.entries)
    window.handle_drop("profile", {"side": "profile", "values": [0, 2]}, 3)
    assert window.profile.entries == [original[1], original[0], original[2]]
    before = list(window.profile.entries)
    filter_list(window.profile_search, "甲")
    window.handle_drop("profile", {"side": "profile", "values": [0]}, 3)
    assert window.profile.entries == before
    window.save_profile()


def test_background_scan_keeps_qt_event_loop_responsive(qtbot, tmp_path, monkeypatch):
    import darksort.ui.worker as worker_module

    def slow_scan(*args, **kwargs):
        time.sleep(0.25)
        return ScanResult()

    monkeypatch.setattr(worker_module, "discover", lambda _: Discovery())
    monkeypatch.setattr(worker_module, "scan", slow_scan)
    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window)
    timer_ticks = []
    timer = QTimer(window)
    timer.setInterval(15)
    timer.timeout.connect(lambda: timer_ticks.append(True))
    timer.start()
    window.start_scan()
    qtbot.waitUntil(lambda: window.worker is None, timeout=3000)
    assert len(timer_ticks) >= 5
    assert window.scan_button.isEnabled()


def test_cancelled_scan_preserves_previous_results(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.on_scan_completed(Discovery(), ScanResult(cancelled=True))
    assert window.mods == mods
    assert window.library_list.count() == 3


def test_switch_profile_and_cancel_unsaved_switch(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    first_id = window.profile.id
    second = window.store.new("第二个")
    window.populate_profiles()
    window.add_keys([mods[0].key])
    monkeypatch.setattr(window, "maybe_save", lambda: False)
    window.profile_combo.setCurrentIndex(window.profile_combo.findData(second.id))
    assert window.profile.id == first_id
    assert window.profile_combo.currentData() == first_id
    window.save_profile()
    monkeypatch.setattr(window, "maybe_save", lambda: True)
    window.profile_combo.setCurrentIndex(window.profile_combo.findData(second.id))
    assert window.profile.id == second.id
    assert window.profile.entries == []
    window.profile_combo.setCurrentIndex(window.profile_combo.findData(first_id))
    assert len(window.profile.entries) == 1
    assert window.profile_list.item(0).data(ROLE)["number"] == 1


def test_json_import_previews_named_backups_and_suggests_unique_names(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path / "data", mods)
    original = window.profile
    files = [
        ("无光远征", original.name, mods[0]), ("初代挑战", original.name, mods[1]),
        ("默认配置", original.name, mods[2]), ("临时备份", "深红庭院", mods[0]),
    ]
    paths = [tmp_path / f"{filename}.json" for filename, _, _ in files]
    for path, (_, title, mod) in zip(paths, files, strict=True):
        window.store.export_file(replace(original, name=title, entries=[ProfileEntry.from_mod(mod)]), path)
    imports = iter([*paths, paths[0]])
    expected = iter([
        ("无光远征", mods[0]), ("初代挑战", mods[1]), ("默认配置 (2)", mods[2]),
        ("深红庭院", mods[0]), ("无光远征 (2)", mods[0]),
    ])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(next(imports)), ""))

    def confirm(dialog):
        suggested, mod = next(expected)
        assert dialog.name.text() == suggested
        assert "1 个计划 Mod" in dialog.preview.toPlainText() and mod.name in dialog.preview.toPlainText()
        assert dialog.confirm.isEnabled()
        if suggested == "无光远征 (2)":
            dialog.name.setText(" 无光远征 ")
            assert not dialog.confirm.isEnabled()
            dialog.name.setText(" 无光布局 ")
            assert dialog.confirm.isEnabled()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ProfileImportDialog, "exec", confirm)
    names = ["无光远征", "初代挑战", "默认配置 (2)", "深红庭院", "无光布局"]
    for name, mod in zip(names, [*mods, mods[0], mods[0]], strict=True):
        window.import_profile()
        assert window.profile.name == name and window.resolved[0].mod == mod
    assert window.store.load(original.id) == original
    assert {profile.name for profile in window.store.list()[0]} == {*names, original.name}
    assert len({profile.id for profile in window.store.list()[0]}) == 6


def test_profile_manager_disambiguates_existing_duplicates_renames_and_deletes(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path / "data", mods)
    window.add_keys([mods[0].key])
    assert window.save_profile()
    first = window.profile
    second = window.store.new(first.name, [ProfileEntry.from_mod(mods[1])])
    snapshot = window.history.capture(first, "改名前")
    first_slot, second_slot = tmp_path / "profile_0/persist.game.json", tmp_path / "profile_1/persist.game.json"
    window.save_bindings.set(first_slot, first.id)
    window.save_bindings.set(second_slot, second.id)
    window.add_keys([mods[2].key])

    manager = ProfileManagerDialog(window)
    qtbot.addWidget(manager)
    manager.show()
    assert manager.plans.count() == 2 and mods[0].name in manager.preview.toPlainText()
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("第一份远征", True))
    manager.rename.click()
    assert window.profile.name == "第一份远征" and window.profile.id == first.id
    assert window.store.load(first.id).entries == first.entries
    assert window.profile_combo.currentText() == "第一份远征" and window.dirty
    assert window.save_bindings.get(first_slot) == first.id
    assert snapshot.id in {saved.id for saved in window.history.list(first.id)[0]}
    window.undo_stack.undo()
    assert window.profile.name == "第一份远征" and not window.dirty
    window.undo_stack.redo()
    assert window.profile.name == "第一份远征" and window.dirty

    other_row = next(i for i in range(manager.plans.count()) if manager.plans.item(i).data(ROLE).id == second.id)
    manager.plans.setCurrentRow(other_row)
    assert mods[1].name in manager.preview.toPlainText() and mods[0].name not in manager.preview.toPlainText()
    choices = iter([QMessageBox.ButtonRole.RejectRole, QMessageBox.ButtonRole.DestructiveRole])

    def answer(box):
        assert second.name in box.text() and "解除 1 项档位绑定" in box.text()
        role = next(choices)
        next(button for button in box.buttons() if box.buttonRole(button) == role).click()

    monkeypatch.setattr(QMessageBox, "exec", answer)
    manager.delete.click()
    assert window.store.load(second.id) == second and window.save_bindings.get(second_slot) == second.id
    manager.delete.click()
    assert manager.plans.count() == 1 and window.profile.id == first.id and window.dirty
    assert window.save_bindings.get(second_slot) is None and window.save_bindings.get(first_slot) == first.id
    assert not window.store.path(second.id).exists()
    backup, = (window.data_dir / "deleted-profiles").glob("*.json")
    assert read_profile_file(backup) == second


def test_deleting_final_plan_recovers_from_a_failed_binding_update(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    original = window.profile
    target = tmp_path / "saved/persist.game.json"
    window.save_bindings.set(target, original.id)

    def fail(_mapping):
        raise OSError("binding file locked")

    with monkeypatch.context() as patch:
        patch.setattr(window.save_bindings, "write", fail)
        with pytest.raises(OSError, match="binding file locked"):
            window.delete_profile(original.id)
    assert window.store.list()[0] == [original] and window.profile == original
    assert window.save_bindings.get(target) == original.id
    assert not list((window.data_dir / "deleted-profiles").glob("*.json"))

    window.delete_profile(original.id)
    assert window.profile.id != original.id and window.profile.name == "默认配置"
    assert not window.profile.entries and window.store.list()[0] == [window.profile]
    assert window.save_bindings.get(target) is None
    assert Settings.load(window.data_dir).last_profile == window.profile.id


def test_keyboard_save_shortcut(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mods[0].key])
    qtbot.waitExposed(window)
    window.raise_()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    query = window.library_search.query
    query.setFocus()
    qtbot.waitUntil(lambda: QApplication.focusWidget() is query)
    QApplication.processEvents()
    qtbot.keyClick(
        query, Qt.Key.Key_S, modifier=Qt.KeyboardModifier.ControlModifier
    )
    qtbot.waitUntil(lambda: not window.dirty)


@pytest.mark.parametrize(
    "choice,allowed,dirty", [("取消", False, True), ("放弃改动", True, True), ("保存", True, False)]
)
def test_unsaved_dialog_decisions(qtbot, tmp_path, mods, choice, allowed, dirty):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mods[0].key])

    def choose():
        dialog = QApplication.activeModalWidget()
        next(button for button in dialog.buttons() if button.text() == choice).click()

    QTimer.singleShot(0, choose)
    assert window.maybe_save() is allowed
    assert window.dirty is dirty


def test_export_cannot_write_into_game_directory(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path / "data", mods)
    game = tmp_path / "game"
    game.mkdir()
    window.discovery = Discovery(games=[game])
    destination = game / "persist.game.json"
    destination.write_bytes(b"original game bytes")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(destination), ""))
    errors = []
    monkeypatch.setattr(window, "error", lambda *a: errors.append(a))
    window.export_profile()
    assert destination.read_bytes() == b"original game bytes"
    assert errors


def test_group_collapse_preserves_order_and_removing_anchor_keeps_group(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    draft = list(window.profile.entries)
    window.profile.groups = [ProfileGroup(draft[0].id, "一组")]
    window.render_lists()
    group = window.profile_list.item(0)
    target = window.profile_list.visualItemRect(group).center()
    qtbot.mouseClick(window.profile_list.viewport(), Qt.MouseButton.LeftButton, pos=target)
    assert window.profile_list.count() == 1
    assert window.profile.entries == draft
    filter_list(window.profile_search, mods[1].name)
    assert window.profile_list.item(1).data(ROLE)["number"] == 2
    window.remove_indices([0])
    assert window.profile.groups == [ProfileGroup(draft[1].id, "一组")]


def test_plan_drop_preserves_the_view_and_honors_folded_boundaries(qtbot, tmp_path, mods):
    installed = [replace(mods[-1], name=f"测试 {i:03}", path=str(tmp_path / f"mod{i}")) for i in range(120)]
    window = make_window(qtbot, tmp_path, installed)
    window.add_keys([mod.key for mod in installed[:-1]])
    plan = window.profile_list
    before = window.profile.entries.copy()
    folded = ProfileGroup(before[25].id, "折叠标题")
    next_group = ProfileGroup(before[29].id, "下一标题")
    window.edit_profile("测试标题", replace(window.profile, groups=[folded, next_group]))
    window.collapsed_groups.add(folded.anchor)
    window.render_lists()
    assert window.can_reorder_manually() and not plan.reorder_blocked
    header = next(plan.item(i) for i in range(plan.count()) if plan.item(i).data(ROLE).get("group") == folded.anchor)
    assert plan.boundary_at(header, False) == 25 and plan.boundary_at(header, True) == 29
    assert plan.drop_position(plan.visualItemRect(header).bottomLeft() + QPoint(8, 0))[1] == 29
    window.handle_drop("profile", {"side": "profile", "entry_ids": [before[21].id], "values": [21]}, 29)
    assert window.profile.entries[24:28] == before[25:29]
    assert window.profile.entries[28] == before[21]
    window.undo_stack.undo()
    QApplication.processEvents()
    bar = plan.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    anchor = plan.scroll_anchor()
    assert anchor and bar.value() > 0
    window.handle_drop("profile", {"side": "library", "values": [installed[-1].key]}, 60)
    QApplication.processEvents()
    assert window.resolved[60].mod == installed[-1] and plan.scroll_anchor() == anchor
    previous = bar.value()
    plan.drag_scroll.follow(QPoint(5, plan.viewport().height() - 1))
    assert plan.drag_scroll.timer.isActive()
    plan.drag_scroll.tick()
    assert bar.value() > previous
    plan.clear_drop_line()
    assert not plan.drag_scroll.timer.isActive()


def test_drag_feedback_distinguishes_appending_from_reordering(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    first = ModGroup("一组", "#75b9ea", (ProfileEntry.from_mod(mods[0]),))
    second = ModGroup("二组", "#ac8be0", (ProfileEntry.from_mod(mods[1]),))
    window.save_mod_group(first)
    window.save_mod_group(second)
    window.show_utility_page(window.utility.groups_page)
    shelf = window.utility.group_shelf
    shelf.expand_all(True)
    tree = shelf.tree
    library = window.library_list
    root = tree.topLevelItem(0)
    child_point = tree.visualItemRect(root.child(0)).center()
    mime = QMimeData()
    mime.setData(MIME, json.dumps({
        "side": "library", "profile_id": window.profile.id, "values": [mods[2].key],
    }).encode())

    def enter(view, point):
        event = QDragEnterEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        event.source = lambda: library
        view.dragEnterEvent(event)
        assert event.isAccepted()

    enter(window.profile_list, window.profile_list.viewport().rect().center())
    assert window.profile_list.reflow.destination == 0 and not window.profile_list.reflow.isHidden()
    window.profile_list.clear_drop_line()
    assert window.profile_list.reflow.isHidden()

    enter(tree, child_point)
    assert tree.drop_cue.label == "加入此组"
    assert tree.drop_cue.geometry().center().y() == tree.visualItemRect(root).center().y()
    event = QDropEvent(QPointF(child_point), Qt.DropAction.MoveAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    event.source = lambda: library
    tree.dropEvent(event)
    assert event.isAccepted() and tree.drop_cue.isHidden()
    qtbot.waitUntil(lambda: len(window.profile.mod_groups[0].members) == 2)
    assert window.profile.mod_groups[0].members[-1].reference == mods[2].reference
    assert "已将 1 项加入「一组」" in window.statusBar().currentMessage()

    tree.drop_source = tree
    tree.dragged = first.id, first.members[0].id
    target = tree.topLevelItem(1).child(0)
    assert not tree.update_drop_feedback(tree.visualItemRect(target).center())
    assert tree.drop_cue.rejected and tree.drop_cue.label == "仅可在组内调序"
    tree.clear_drop()
    assert tree.drop_cue.isHidden()


def test_plan_drag_moves_only_the_preview_rows_and_marks_the_committed_row(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    plan = window.profile_list
    plan.setCurrentRow(0)
    first = window.profile.entries[0].id
    upper = plan.visualItemRect(plan.item(1))
    lower = plan.visualItemRect(plan.item(2))
    point = lower.topLeft() + QPoint(12, 3)
    plan.drag_values = (0,)
    plan.begin_reflow(plan)
    plan.update_drop_position(point)
    preview = plan.reflow
    assert preview.gap == upper.height() and preview.destination == 2
    assert preview.kept == [1, 2]
    preview.animation.setCurrentTime(preview.animation.duration())
    assert preview.position(0) - preview.scroll == upper.top() - upper.height()
    assert preview.position(1) - preview.scroll == lower.top()
    assert plan.visualItemRect(plan.item(2)) == lower
    point.setY(preview.gap_top() - preview.scroll + preview.gap // 2)

    original = list(window.profile.entries)
    mime = QMimeData()
    mime.setData(MIME, json.dumps({
        "side": "profile", "profile_id": window.profile.id, "entry_ids": [first], "values": [0],
    }).encode())
    event = QDropEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    event.source = lambda: plan
    plan.dropEvent(event)
    assert event.isAccepted() and preview.isHidden()
    qtbot.waitUntil(lambda: not plan.drop_landing.isHidden())
    assert window.profile.entries == [original[1], original[0], original[2]]
    assert plan.drop_landing.geometry() == plan.visualItemRect(plan.item(1)).adjusted(3, 1, -3, -1)
    qtbot.mouseClick(plan.viewport(), Qt.MouseButton.LeftButton,
                     pos=plan.visualItemRect(plan.item(0)).center())
    assert plan.drop_landing.isHidden()


@pytest.mark.parametrize("theme", [DEFAULT_THEME, dungeon.KEY, tianyi.KEY])
def test_group_member_drag_opens_a_full_slot_and_commits_at_that_slot(qtbot, tmp_path, mods, theme):
    window = make_window(qtbot, tmp_path, mods)
    window.set_theme(theme)
    members = tuple(ProfileEntry.from_mod(mod) for mod in mods)
    group = ModGroup("分组", "#75b9ea", members)
    window.save_mod_group(group)
    window.show_utility_page(window.utility.groups_page)
    tree = window.utility.group_shelf.tree
    root = tree.topLevelItem(0)
    first, last = root.child(0), root.child(2)
    tree.dragged = group.id, members[0].id
    payload = {"side": "group-member", "profile_id": window.profile.id,
               "members": [[group.id, members[0].id]]}
    mime = QMimeData()
    mime.setData(MIME, json.dumps(payload).encode())
    point = tree.visualItemRect(last).bottomLeft() + QPoint(12, -2)
    enter = QDragEnterEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    enter.source = lambda: tree
    tree.dragEnterEvent(enter)
    preview = tree.reflow
    assert enter.isAccepted() and not preview.isHidden()
    assert preview.gap == tree.visualItemRect(first).height()
    assert preview.destination == (last, True)
    assert not preview.grab().isNull()
    point.setY(preview.gap_top() - preview.scroll + preview.gap // 2)
    drop = QDropEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop.source = lambda: tree
    tree.dropEvent(drop)
    assert drop.isAccepted() and preview.isHidden()
    qtbot.waitUntil(lambda: window.profile.mod_groups[0].members == (*members[1:], members[0]))
    assert tree.drop_landing.isVisible() == motion_enabled(tree.drop_landing)


@pytest.mark.parametrize("theme", [DEFAULT_THEME, dungeon.KEY])
def test_group_handle_drag_keeps_expanded_members_with_their_header(qtbot, tmp_path, mods, theme):
    window = make_window(qtbot, tmp_path, mods)
    window.set_theme(theme)
    first = ModGroup("界面", "#75b9ea", (ProfileEntry.from_mod(mods[0]),))
    second = ModGroup("其他", "#ac8be0", tuple(ProfileEntry.from_mod(mod) for mod in mods[1:]))
    window.save_mod_group(first)
    window.save_mod_group(second)
    window.show_utility_page(window.utility.groups_page)
    shelf = window.utility.group_shelf
    shelf.expand_all(True)
    tree = shelf.tree
    source_root, destination_root = tree.topLevelItem(0), tree.topLevelItem(1)
    source = tree.itemWidget(source_root, 0).findChild(GroupDragHandle)
    mime = QMimeData()
    mime.setData(MIME, json.dumps(source.payload).encode())
    point = tree.visualItemRect(destination_root.child(1)).center()
    enter = QDragEnterEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    enter.source = lambda: source
    tree.dragEnterEvent(enter)
    preview = tree.reflow
    assert enter.isAccepted() and not preview.isHidden()
    assert preview.gap == (tree.visualItemRect(source_root).height()
                           + tree.visualItemRect(source_root.child(0)).height())
    assert preview.slot == len(preview.kept)
    assert not preview.grab().isNull()
    point.setY(preview.gap_top() - preview.scroll + preview.gap // 2)
    drop = QDropEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop.source = lambda: source
    tree.dropEvent(drop)
    assert drop.isAccepted() and preview.isHidden()
    _, finish = source.result
    finish()
    assert window.profile.mod_groups == [second, first]
    assert tree.topLevelItem(1).child(0).data(0, ROLE).entry.id == first.members[0].id


def test_drag_return_reuses_card_and_stops_on_new_input(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    view = window.library_list
    view.setCurrentRow(0)

    class CancelledDrag:
        def __init__(self, _source):
            self.card = None

        def setMimeData(self, _mime):
            pass

        def setPixmap(self, card):
            self.card = card

        def setHotSpot(self, _point):
            pass

        def exec(self, _actions, _default):
            assert not self.card.isNull()
            assert self.card.deviceIndependentSize().width() >= view.visualItemRect(view.item(0)).width()
            return Qt.DropAction.IgnoreAction

    monkeypatch.setattr("darksort.ui.mod_list.QDrag", CancelledDrag)
    view.startDrag(Qt.DropAction.MoveAction)
    assert not view.drag_return.isHidden()
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                     pos=view.visualItemRect(view.item(1)).center())
    assert view.currentRow() == 1 and view.drag_return.isHidden()
    assert not window.profile.entries

    class NoMotionStyle(QProxyStyle):
        def styleHint(self, hint, option=None, widget=None, returnData=None):
            if hint == QStyle.StyleHint.SH_Widget_Animation_Duration:
                return 0
            return super().styleHint(hint, option, widget, returnData)

    style = NoMotionStyle()
    style.setParent(view.drag_return)
    view.drag_return.setStyle(style)
    view.startDrag(Qt.DropAction.MoveAction)
    assert view.drag_return.isHidden()


def test_folding_keeps_unaffected_widgets_and_refreshes_button_state(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    library = window.library_list
    library.clearSelection()
    assert not window.library_add_button.isEnabled() and not window.plan_remove_button.isEnabled()
    library.setCurrentRow(0)
    assert window.library_add_button.isEnabled()
    window.library_add_button.click()
    entry = window.profile.entries[0]
    group = ModGroup("一组", "#75b9ea", (entry,))
    window.save_mod_group(group)
    window.edit_profile("添加计划标题", replace(window.profile, groups=[ProfileGroup(entry.id, "标题")]))
    untouched = library.item(0)
    plan = window.profile_list
    plan.setCurrentRow(1)
    assert window.plan_remove_button.isEnabled() and window.locate_button.isEnabled()
    window.toggle_group(plan.item(0))
    assert plan.count() == 1 and library.item(0) is untouched
    assert not window.plan_remove_button.isEnabled() and not window.locate_button.isEnabled()
    window.toggle_group(plan.item(0))
    assert plan.count() == 2 and plan.item(1).data(ROLE)["entry_id"] == entry.id

    shelf = window.utility.group_shelf
    root = shelf.tree.topLevelItem(0)
    control = shelf.headers[group.id]
    shelf.expand_all(False)
    assert shelf.tree.topLevelItem(0) is root and not root.isExpanded()
    assert shelf.headers[group.id] is control and control.accessibleName() == "展开分组"
    shelf.expand_all(True)
    assert root.isExpanded() and control.accessibleName() == "折叠分组"


def test_workbench_drops_and_batch_removal_use_the_selected_rows(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mods[0].key, mods[1].key])
    a, b = window.profile.entries
    first = ModGroup("甲组", "#75b9ea", (a, b))
    second = ModGroup("乙组", "#75b9ea", (a,))
    empty = ModGroup("空组", "#75b9ea")
    window.edit_profile("建立分组", replace(window.profile, mod_groups=[first, second, empty]))
    window.show_utility_page(window.utility.groups_page)
    shelf = window.utility.group_shelf
    tree = shelf.tree

    def drop(view, source, payload, pos):
        mime = QMimeData()
        mime.setData(MIME, json.dumps(payload).encode())
        landed = []
        view.dropEvent(SimpleNamespace(source=lambda: source, mimeData=lambda: mime,
                                      position=lambda: QPointF(pos), acceptProposedAction=lambda: landed.append(True),
                                      ignore=lambda: landed.append(False)))
        assert landed == [True]

    grip = next(handle for handle in tree.findChildren(GroupDragHandle) if handle.payload["group_id"] == empty.id)
    assert grip.isEnabled()
    drop(tree, grip, grip.payload, tree.visualItemRect(tree.topLevelItem(0)).topLeft() + QPoint(4, 1))
    grip.result[1]()
    assert [group.id for group in window.profile.mod_groups] == [empty.id, first.id, second.id]

    drop(tree, window.profile_list, {"side": "profile", "values": [0, 1], "entry_ids": [a.id, b.id]},
         tree.visualItemRect(tree.topLevelItem(0)).center())
    qtbot.waitUntil(lambda: window.profile.mod_groups[0].members == (a, b))
    new_groups = []
    monkeypatch.setattr(window, "edit_mod_group", lambda **kwargs: new_groups.append(kwargs["members"]))
    drop(shelf.findChild(NewGroupButton), window.library_list, {"side": "library", "values": [mods[2].key]}, QPoint())
    qtbot.waitUntil(lambda: bool(new_groups))
    assert new_groups[0][0].reference == mods[2].reference and window.profile.entries == [a, b]

    tree.topLevelItem(0).setExpanded(True)
    tree.topLevelItem(1).setExpanded(True)
    picked = tree.topLevelItem(0).child(0)
    tree.setCurrentItem(picked)
    tree.topLevelItem(1).child(1).setSelected(True)
    before = window.profile.mod_groups.copy()
    shelf.member_menu(tree.visualItemRect(picked).center())
    menu = visible_mod_menu(tree)
    menu_action(menu, "移出所选 2 项").trigger()
    menu.hide()
    assert [group.members for group in window.profile.mod_groups] == [(b,), (a,), (a,)]
    assert window.profile.entries == [a, b]
    window.undo_stack.undo()
    assert window.profile.mod_groups == before

    filter_list(window.library_search, mods[2].name)
    window.handle_drop("library", {"side": "profile", "values": [0]}, 0)
    assert window._temporary_target == ModLocation("library", mods[0].key)
    assert window.library_list.currentItem().data(ROLE)["value"] == mods[0].key
    assert window.profile.mod_groups == before
    window.undo_stack.undo()
    window.plan_menu_commands(a.id, [0])["remove_with_groups"].run()
    assert window.profile.entries == [b]
    assert all(a.reference not in {member.reference for member in group.members} for group in window.profile.mod_groups)
    window.undo_stack.undo()
    assert window.profile.entries == [a, b] and window.profile.mod_groups == before


def test_sort_preview_creates_snapshot_before_changing_the_working_order(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    draft = list(window.profile.entries)
    window.profile.rules = [OrderRule(draft[2].reference, draft[0].reference)]
    monkeypatch.setattr(
        "darksort.ui.main_window.SortPreviewDialog.exec", lambda _: QDialog.DialogCode.Accepted
    )
    window.sort_profile(rules_only=True)
    snapshots, errors = window.history.list(window.profile.id)
    assert not errors
    assert snapshots[0].profile.entries == draft
    assert window.profile.entries == [draft[1], draft[2], draft[0]]
    assert window.store.load(window.profile.id).entries == []
    assert window.save_profile()


@pytest.mark.parametrize(("preview", "selected"), [
    ("paper", "ice"), (tianyi.KEY, tianyi.KEY), (dungeon.KEY, dungeon.KEY),
])
def test_theme_preview_reverts_on_cancel_and_persists_on_accept(
    qtbot, tmp_path, mods, monkeypatch, preview, selected,
):
    window = make_window(qtbot, tmp_path, mods)
    app = QApplication.instance()
    original_stylesheet = app.styleSheet()

    def cancelling(dialog):
        dialog.choose(preview)
        assert app.property("darksortTheme") == preview
        assert (tianyi.SKY in app.styleSheet()) == (preview == tianyi.KEY)
        assert (dungeon.WAX in app.styleSheet()) == (preview == dungeon.KEY)
        assert window.dungeon_torch.isVisible() == (preview == dungeon.KEY)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr("darksort.ui.main_window.AppearanceDialog.exec", cancelling)
    window.edit_appearance()
    assert app.property("darksortTheme") == DEFAULT_THEME
    assert app.styleSheet() == original_stylesheet
    assert window.dungeon_torch.isHidden()

    def accepting(dialog):
        dialog.choose(selected)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("darksort.ui.main_window.AppearanceDialog.exec", accepting)
    window.edit_appearance()
    assert Settings.load(tmp_path).theme == selected
    assert app.property("darksortTheme") == selected
    assert window.dungeon_torch.isVisible() == (selected == dungeon.KEY)


def test_tianyi_art_uses_only_space_below_relations(qtbot):
    app = QApplication.instance()
    previous_theme = app.property("darksortTheme") or DEFAULT_THEME
    try:
        apply_theme(app, tianyi.KEY)
        view = RelationList(objectName="relationList")
        qtbot.addWidget(view)
        view.addItems(["中文补丁", "Long English Mod Name with a dependency"])
        view.resize(230, 360)
        view.show()
        qtbot.waitUntil(view.portrait.isVisible)
        portrait = view.portrait.geometry()
        assert portrait.top() > view.visualItemRect(view.item(1)).bottom()
        assert portrait.bottom() == view.viewport().rect().bottom()
        assert portrait.width() == portrait.height()
        assert portrait.width() >= view.viewport().width() * 0.88
        assert view.portrait.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        view.resize(170, 360)
        qtbot.waitUntil(lambda: view.portrait.width() < portrait.width())
        assert view.portrait.isVisible()
        assert view.portrait.geometry().bottom() == view.viewport().rect().bottom()

        view.resize(230, view.visualItemRect(view.item(1)).bottom() + 62)
        qtbot.waitUntil(view.portrait.isHidden)
        assert view.verticalScrollBar().maximum() == 0
        view.resize(230, 360)
        qtbot.waitUntil(view.portrait.isVisible)

        view.addItems(["另一项关联"] * 40)
        qtbot.waitUntil(lambda: view.verticalScrollBar().maximum() > 0)
        qtbot.waitUntil(view.portrait.isHidden)
        view.clear()
        qtbot.waitUntil(view.portrait.isVisible)
        apply_theme(app, "paper")
        qtbot.waitUntil(view.portrait.isHidden)
    finally:
        apply_theme(app, previous_theme)


def test_dungeon_relation_watermark_allows_scrolling_and_clicks(qtbot):
    app = QApplication.instance()
    previous_theme = app.property("darksortTheme") or DEFAULT_THEME
    view = RelationList(objectName="relationList")
    qtbot.addWidget(view)
    view.resize(238, 324)
    view.show()
    try:
        apply_theme(app, dungeon.KEY)
        viewport = view.viewport()
        assert view.portrait.isHidden()
        empty = viewport.grab().toImage()
        assert any(
            empty.pixelColor(x, y).lightness() > 40
            for y in range(empty.height() // 2, empty.height(), 8)
            for x in range(0, empty.width(), 8)
        )

        view.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        view.addItems([f"关联 {number}" for number in range(40)])
        bar = view.verticalScrollBar()
        qtbot.waitUntil(lambda: bar.maximum() > 0)
        bar.setValue(bar.maximum())
        last = view.item(view.count() - 1)
        target = view.visualItemRect(last).center()
        assert viewport.rect().contains(target)
        assert viewport.childAt(target) is None
        qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=target)
        assert view.currentItem() is last

        view.clear()
        apply_theme(app, "paper")
        plain = viewport.grab().toImage()
        assert plain.pixelColor(0, 0) == plain.pixelColor(plain.width() // 2, plain.height() - 20)
    finally:
        apply_theme(app, previous_theme)


def test_dungeon_torch_light_steps_are_local_to_the_workbench(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.set_theme(dungeon.KEY)
    meter = window.dungeon_torch
    shade = window.centralWidget().torch_shade
    entries = list(window.profile.entries)
    assert meter.isVisible() and shade.isVisible()
    assert meter.level == shade.level == 25

    for expected in (50, 75, 100, 100):
        qtbot.mouseClick(meter, Qt.MouseButton.LeftButton)
        assert meter.level == shade.level == expected and shade.isVisible()
    for expected in (75, 50, 25, 0, 0):
        qtbot.mouseClick(meter, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        assert meter.level == shade.level == expected
    assert "0%" in meter.toolTip()
    assert shade.isVisible()

    library = window.library_list
    first = library.item(0)
    qtbot.mouseClick(library.viewport(), Qt.MouseButton.LeftButton, pos=library.visualItemRect(first).center())
    assert library.currentItem() is first
    assert entries == window.profile.entries and not window.dirty

    window.set_theme(tianyi.KEY)
    assert meter.isHidden() and shade.isHidden()
    window.set_theme(dungeon.KEY)
    assert meter.isVisible() and shade.isVisible()
    meter.setFocus()
    qtbot.keyClick(meter, Qt.Key.Key_Space)
    assert meter.level == shade.level == 25
    window.set_theme(window.settings.theme)


def test_list_searches_keep_independent_text_filters_and_plan_order(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mods[0].key, mods[1].key])
    draft = list(window.profile.entries)
    filter_list(window.library_search, "无匹配")
    assert window.library_list.count() == 0
    assert window.profile_list.count() == 2
    window.library_search.set_mode("locate")
    window.library_search.query.setText(mods[2].name)
    window.library_search.advance()
    assert window.library_list.count() == 1
    assert window.library_list.item(0).data(ROLE)["temporary"]
    window.add_visible()
    assert window.profile.entries == draft
    filter_list(window.profile_search, mods[1].name)
    assert window.profile_list.count() == 1
    window.library_search.set_mode("filter")
    assert window.library_search.query.text() == "无匹配"
    window.library_search.clear_filters()
    assert window.profile_list.count() == 1


def test_locate_search_reveals_a_match_in_collapsed_group(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    original = list(window.profile.entries)
    window.profile.groups = [ProfileGroup(original[0].id, "成组")]
    window.collapsed_groups.add(original[0].id)
    window.render_lists()
    bar = window.profile_search
    bar.query.setText(mods[1].name)
    assert window.profile_list.count() == 1
    assert bar.count.text() == "1 命中"

    qtbot.keyClick(bar.query, Qt.Key.Key_Return)
    assert window.profile_list.count() == 4
    assert window.profile_list.currentItem().data(ROLE)["entry_id"] == original[1].id
    assert window.profile_list.search_marks == {1}
    assert window.profile.entries == original
    assert bar.count.text() == "1/1"
    assert not window.profile_list.reorder_blocked


def test_locate_cycles_both_directions_without_changing_batch_selection(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    window.profile_list.item(0).setSelected(True)
    window.profile_list.item(2).setSelected(True)
    entries = window.profile.entries
    query = window.profile_search.query
    qtbot.waitExposed(window)
    window.activateWindow()
    query.setFocus()
    qtbot.waitUntil(lambda: QApplication.focusWidget() is query)
    query.setText("ｍｏｄ")
    qtbot.keyClick(query, Qt.Key.Key_Return)
    assert window._detail_target == ModLocation("profile", entries[0].id)
    qtbot.keyClick(query, Qt.Key.Key_Return, modifier=Qt.KeyboardModifier.ShiftModifier)
    assert window._detail_target == ModLocation("profile", entries[2].id)
    assert window.selected_profile_indices() == [0, 2]
    assert window.profile_search.count.text() == "3/3"


def test_selected_skin_reveals_its_hero_and_keeps_the_plan(qtbot, tmp_path, mods):
    hero = replace(mods[0], name="辉石战士", hero_definitions=("glint",))
    skin = replace(mods[1], name="辉石战士皮肤", skin_targets=("glint",))
    window = make_window(qtbot, tmp_path, [hero, skin, mods[2]])
    window.add_keys([hero.key])
    origin = ModLocation("library", skin.key)
    window.navigate(origin)
    item = window.utility.relations.item(0)
    assert "对应人物" in item.text()
    assert window.profile_list.relation_marks == {0}
    window.profile_search.set_condition("status", "missing")
    assert window.profile_list.count() == 0

    window.reveal_relation(window.utility.relations.item(0).data(ROLE))
    assert window.profile_search.conditions["status"] == "missing"
    assert window.profile_list.item(0).data(ROLE)["temporary"]
    assert window.detail_title.text() == hero.name
    assert len(window.profile.entries) == 1
    assert window._relation_anchor == origin
    assert window.utility.subject.text() == skin.name
    window.return_to_relation_origin()
    assert window.detail_title.text() == skin.name
    assert window.profile_list.count() == 0
    assert window._temporary_target is None


def test_relation_uses_entry_id_after_reorder_and_restores_collapsed_group(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    first, target, group = window.profile.entries
    window.profile.rules = [OrderRule(first.reference, target.reference, "requires")]
    source = ModLocation("profile", first.id)
    window.render_lists()
    window.navigate(source)
    saved_card = window.utility.relations.item(0).data(ROLE)
    window.profile.entries = [first, group, target]
    window.profile.groups = [ProfileGroup(group.id, "候选组")]
    window.collapsed_groups = {group.id}
    window.render_lists()
    assert window.profile_list.count() == 2
    window.reveal_relation(saved_card)
    assert window.profile_list.count() == 4
    assert window.profile_list.currentItem().data(ROLE)["entry_id"] == target.id
    assert window.utility.subject.text() == first.name
    window.return_to_relation_origin()
    assert window.collapsed_groups == {group.id}
    assert window.profile_list.count() == 2
    assert window.profile.entries == [first, group, target]


def test_offscreen_relation_indicator_jumps_and_preserves_previous_scroll(qtbot, tmp_path, mods):
    installed = [
        replace(
            mods[0], name=f"样例 Mod {i:02}", path=str(tmp_path / f"local-{i}"),
            source=Source.LOCAL, workshop_id=None,
        )
        for i in range(36)
    ]
    window = make_window(qtbot, tmp_path, installed)
    window.resize(1030, 670)
    window.add_keys([mod.key for mod in installed])
    first = window.profile.entries[5]
    last = window.profile.entries[-1]
    window.profile.rules = [OrderRule(first.reference, last.reference, "requires")]
    window.render_lists()
    window.navigate(ModLocation("profile", first.id))
    view = window.profile_list
    scrollbar = view.verticalScrollBar()
    scrollbar.setValue(58)
    qtbot.waitUntil(lambda: any("下方有" in tooltip for _, _, tooltip in view.relationship_hits))
    pill = next(rect for rect, identity, tip in view.relationship_hits if identity == last.id and "下方有" in tip)
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=pill.center())
    assert window.detail_title.text() == last.name
    assert scrollbar.value() > 58
    assert window.utility.subject.text() == first.name
    qtbot.waitUntil(lambda: view.viewport().rect().contains(view.visualItemRect(view.currentItem())))
    window.return_to_relation_origin()
    assert scrollbar.value() == 58
    assert window.detail_title.text() == first.name
    assert not window.selected_profile_indices()


def test_global_search_prefers_exact_id_for_grouped_available_mod(qtbot, tmp_path, mods, monkeypatch):
    installed = [mods[0], mods[1], replace(mods[2], description="与 1002 同时使用")]
    window = make_window(qtbot, tmp_path, installed)
    entry = ProfileEntry.from_mod(mods[1])
    unresolved = ProfileEntry("离线组员", Source.LOCAL, str(tmp_path / "offline"))
    group = ModGroup("候选", "#75b9ea", (entry, unresolved))
    window.profile.mod_groups = [group]
    window.render_lists()
    target = ModLocation("library", mods[1].key)

    def choose(dialog):
        dialog.query.setText("１００２")
        assert dialog.results.count() == 2
        assert dialog.results.item(0).data(ROLE) == target
        dialog.choose(dialog.results.item(0))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("darksort.ui.main_window.GlobalSearchDialog.exec", choose)
    qtbot.waitExposed(window)
    window.activateWindow()
    query = window.library_search.query
    query.setFocus()
    qtbot.waitUntil(lambda: QApplication.focusWidget() is query)
    qtbot.keyClick(query, Qt.Key.Key_F, modifier=Qt.KeyboardModifier.ControlModifier)
    qtbot.waitUntil(lambda: window._detail_target == target)
    assert window.library_list.currentItem().data(ROLE)["value"] == mods[1].key
    assert window.detail_title.text() == entry.name
    assert not window.profile.entries
    assert window.profile.mod_groups == [group]

    opened, copied = [], []
    monkeypatch.setattr("darksort.ui.workshop.steam_protocol_registered", lambda: False)

    def open_link(url):
        opened.append(url)
        return True

    monkeypatch.setattr("darksort.ui.workshop.dispatch_url", open_link)
    monkeypatch.setattr(QApplication, "clipboard", lambda: SimpleNamespace(setText=copied.append))
    window.workshop_button.click()
    window.copy_workshop_id()
    assert opened == ["https://steamcommunity.com/sharedfiles/filedetails/?id=1002"]
    assert copied == ["1002"]


def test_ambiguous_relation_lists_distinct_install_candidates(qtbot, tmp_path, mods, monkeypatch):
    hero = replace(mods[0], name="辉石战士", hero_definitions=("glint",))
    duplicate = replace(hero, path=str(tmp_path / "另一份"))
    skin = replace(mods[1], name="辉石战士皮肤", skin_targets=("glint",))
    window = make_window(qtbot, tmp_path, [hero, duplicate, skin])
    window.navigate(ModLocation("library", skin.key))
    relation = window.utility.relations.item(0).data(ROLE)
    assert relation.location == "匹配多项"
    assert relation.target is None
    assert {choice.target.identity for choice in relation.choices} == {hero.key, duplicate.key}
    assert window.detail_title.text() == skin.name

    def choose(dialog):
        choices = dialog.findChild(QListWidget, "globalResults")
        index = next(i for i in range(choices.count()) if choices.item(i).data(ROLE).identity == duplicate.key)
        choices.setCurrentRow(index)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("darksort.ui.main_window.QDialog.exec", choose)
    window.reveal_relation(relation)
    assert window._detail_target == ModLocation("library", duplicate.key)
    assert window._relation_anchor == ModLocation("library", skin.key)


def test_association_to_unmatched_group_member_keeps_return_available(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mods[0].key])
    source = window.profile.entries[0]
    member = ProfileEntry("离线前置", Source.LOCAL, str(tmp_path / "missing"))
    group = ModGroup("候选", "#75b9ea", (member,))
    window.profile.mod_groups.append(group)
    window.profile.rules.append(OrderRule(source.reference, member.reference, "requires"))
    window.render_lists()
    window.navigate(ModLocation("profile", source.id))
    relation = window.utility.relations.item(0).data(ROLE)
    assert relation.location == "分组 · 候选"

    window.reveal_relation(relation)
    assert window.utility.tabs.currentWidget() == window.utility.groups_page
    assert window.utility.relation_navigation.isVisible()
    assert window.utility.group_shelf.tree.currentItem().data(0, ROLE).entry == member
    assert window.detail_title.text() == member.name
    window.return_to_relation_origin()
    assert window.utility.tabs.currentWidget() == window.utility.relation_page
    assert not window.utility.relation_navigation.isVisible()
    assert window.detail_title.text() == source.name


def test_history_diff_hides_cascading_position_changes(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    snapshot = window.history.capture(window.profile, "完整方案")
    window.remove_indices([0])
    dialog = HistoryDialog(window.history, window.profile, window, snapshot_id=snapshot.id)
    qtbot.addWidget(dialog)
    assert dialog.diff.rowCount() == 1
    assert dialog.diff.item(0, 2).text() == "加入"
    assert "顺延 2" in dialog.diff_summary.text()
    dialog.hide_unchanged.setChecked(False)
    assert dialog.diff.rowCount() == 3
    dialog.restore_button.click()
    assert dialog.restored.entries == snapshot.profile.entries
    assert len(window.profile.entries) == 2


def test_lock_moves_as_a_unit_and_can_be_disabled_and_enabled(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    a, b, c = window.profile.entries
    monkeypatch.setattr("darksort.ui.main_window.QInputDialog.getText", lambda *a, **k: ("配套包", True))
    window.profile_list.item(0).setSelected(True)
    window.profile_list.item(2).setSelected(True)
    window.lock_selected()
    assert window.profile.entries == [a, c, b]
    assert window.profile.locks[0].members == (a.id, c.id)

    window.profile_list.clearSelection()
    window.profile_list.item(1).setSelected(True)
    assert window.profile_list.lock_selection == {0}
    window.handle_drop("profile", {"side": "profile", "values": [1]}, 3)
    assert window.profile.entries == [b, a, c]
    window.nudge(-1)
    assert window.profile.entries == [a, c, b]

    window.remove_selected()
    assert window.profile.entries == [b]
    lock, = window.profile.library_locks
    assert not window.profile.mod_groups
    assert [member.id for member in lock.members] == [a.id, c.id]
    window.save_profile()
    assert window.store.load(window.profile.id).library_locks == [lock]
    window.add_keys([mods[2].key])
    assert [entry.id for entry in window.profile.entries] == [b.id, a.id, c.id]
    assert window.profile.locks[0].members == (a.id, c.id)


def visible_mod_menu(view, mode=None):
    return next((menu for menu in view.findChildren(QMenu, "modContextMenu")
                 if menu.isVisible() and (mode is None or menu.property("menuMode") == mode)), None)


def switch_mod_menu(qtbot, view, menu, mode):
    if mode is not None and menu.property("menuMode") != mode:
        action = menu_action(menu, "显示详细选项" if mode == "full" else "返回常用选项")
        qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
        qtbot.waitUntil(lambda: visible_mod_menu(view, mode) is not None)
        return visible_mod_menu(view, mode)
    return menu


def open_mod_context(qtbot, view, row, *, mode="full"):
    point = view.visualItemRect(view.item(row)).center()
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.RightButton, pos=point)
    menu = visible_mod_menu(view)
    if menu is None:
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, view.viewport().mapToGlobal(point))
        QApplication.sendEvent(view.viewport(), event)
        menu = visible_mod_menu(view)
    assert menu is not None and menu.isVisible()
    return switch_mod_menu(qtbot, view, menu, mode)


def menu_action(menu, text):
    for action in menu.actions():
        if action.text() == text:
            return action
        if action.menu():
            try:
                return menu_action(action.menu(), text)
            except LookupError:
                continue
    raise LookupError(text)


def test_plan_context_adds_rule_using_exact_target_search(qtbot, tmp_path, mods, monkeypatch):
    first = mods[0]
    original = "Camp Helper"
    second = replace(mods[1], name=original)
    same_name = replace(mods[2], name=original)
    window = make_window(qtbot, tmp_path, [first, second, same_name])
    window.add_keys([first.key, second.key])
    window.save_mod_display({second.reference: "营地助手"}, {})
    window.render_lists()

    def choose(dialog):
        assert dialog.rule_target
        assert first.reference not in {record.target.identity for record in dialog.records}
        dialog.query.setText(original)
        captions = [dialog.results.item(index).text() for index in range(dialog.results.count())]
        assert len(captions) == 2
        assert "营地助手" in captions[0] and "计划 #2" in captions[0] and second.path in captions[0]
        assert "可用" in captions[1] and same_name.path in captions[1]
        for query in (
            "营地助手",
            "１００２",
            "steam://url/CommunityFilePage/1002",
            "https://steamcommunity.com/sharedfiles/filedetails/?id=1002&searchtext=camp",
        ):
            dialog.query.setText(query)
            assert dialog.results.count() == 1
            assert dialog.results.item(0).data(ROLE).identity == second.reference
        dialog.choose(dialog.results.item(0))
        return dialog.result()

    monkeypatch.setattr("darksort.ui.search.GlobalSearchDialog.exec", choose)
    menu = open_mod_context(qtbot, window.profile_list, 0)
    menu_action(menu, "添加排序规则…").trigger()
    menu.hide()
    dialog = window.rule_dialog
    assert dialog.selected == [(first.reference,), ()]
    target_button = dialog.target_buttons[1]
    assert target_button.isVisible() and target_button.width() >= 160
    qtbot.mouseClick(target_button, Qt.MouseButton.LeftButton)
    assert dialog.selected == [(first.reference,), (second.reference,)]
    dialog.add.click()
    assert window.profile.rules == [OrderRule(first.reference, second.reference)]
    window.undo_stack.undo()
    assert not window.profile.rules


def test_rule_targets_shift_click_individually_across_searches(qtbot, tmp_path, mods, monkeypatch):
    source, first, middle = mods
    last = replace(first, name="其他配套", workshop_id="1003", path=str(tmp_path / "1003"))
    installed = [source, first, middle, last]
    window = make_window(qtbot, tmp_path, installed)
    window.add_keys([mod.key for mod in installed])

    def choose(dialog):
        dialog.show()
        view = dialog.results

        def shift_click(row):
            qtbot.mouseClick(
                view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier,
                pos=view.visualItemRect(view.item(row)).center(),
            )

        shift_click(0)
        shift_click(2)
        assert [view.item(row).checkState() for row in range(3)] == [
            Qt.CheckState.Checked, Qt.CheckState.Unchecked, Qt.CheckState.Checked,
        ]
        shift_click(2)
        assert view.item(2).checkState() == Qt.CheckState.Unchecked
        shift_click(0)
        assert not dialog.jump.isEnabled()
        shift_click(0)
        dialog.query.setText(last.name)
        assert view.count() == 1 and view.item(0).checkState() == Qt.CheckState.Unchecked
        shift_click(0)
        dialog.query.setText("没有匹配项")
        assert view.count() == 0 and dialog.jump.isEnabled() and "已选 2 项" in dialog.summary.text()
        dialog.jump.click()
        return dialog.result()

    monkeypatch.setattr("darksort.ui.search.GlobalSearchDialog.exec", choose)
    window.edit_rules(first=source.reference)
    dialog = window.rule_dialog
    dialog.target_buttons[1].click()
    assert dialog.selected == [(source.reference,), (first.reference, last.reference)]
    assert "2 组" in dialog.add.text()
    dialog.add.click()
    assert window.profile.rules == [
        OrderRule(source.reference, first.reference),
        OrderRule(source.reference, last.reference),
    ]


def test_rule_dialog_copies_mod_targets_by_drag_from_all_three_lists(qtbot, tmp_path, mods, monkeypatch):
    planned, *available = mods
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([planned.key])
    members = tuple(ProfileEntry.from_mod(mod) for mod in available)
    window.save_mod_group(ModGroup("配套模组", "#75b9ea", members))
    window.show_utility_page(window.utility.groups_page)
    window.edit_rules()
    dialog = window.rule_dialog
    assert not dialog.isModal()
    assert QApplication.activeModalWidget() is None
    destination = dialog.list.viewport()
    expected_drop = 0

    class DragToRule:
        def __init__(self, source):
            self.source = source

        def setMimeData(self, mime):
            self.mime = mime

        def setPixmap(self, _):
            pass

        def setHotSpot(self, _):
            pass

        def exec(self, actions, default_action):
            assert default_action == Qt.DropAction.MoveAction
            point = QPointF(destination.rect().center())
            drag_args = (point, actions, self.mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            enter = QDragEnterEvent(*drag_args)
            enter.source = lambda: self.source
            QApplication.sendEvent(destination, enter)
            assert enter.isAccepted() == (expected_drop is not None)
            assert dialog.drop_highlight == expected_drop
            if expected_drop is not None:
                drop = QDropEvent(*drag_args)
                drop.source = lambda: self.source
                QApplication.sendEvent(destination, drop)
                assert drop.isAccepted() and drop.dropAction() == Qt.DropAction.CopyAction
                assert dialog.drop_highlight is None

    monkeypatch.setattr("darksort.ui.mod_list.QDrag", DragToRule)
    plan = window.profile_list
    plan.item(0).setSelected(True)
    plan.startDrag(Qt.DropAction.MoveAction)
    assert dialog.selected == [(planned.reference,), ()]

    expected_drop = 1
    library = window.library_list
    dragged_references = tuple(library.item(i).data(ROLE)["reference"] for i in range(library.count()))
    library.selectAll()
    library.startDrag(Qt.DropAction.MoveAction)
    assert dialog.selected == [(planned.reference,), dragged_references]

    destination = dialog.target_buttons[1]
    expected_drop = None
    plan.startDrag(Qt.DropAction.MoveAction)
    assert dialog.selected[1] == dragged_references

    expected_drop = 1
    group_tree = window.utility.group_shelf.tree
    member = group_tree.topLevelItem(0).child(0)
    group_tree.setCurrentItem(member)
    group_tree.startDrag(Qt.DropAction.MoveAction)
    assert dialog.selected == [(planned.reference,), (members[0].reference,)]
    assert window.profile.mod_groups[0].members == members
    assert len(window.profile.entries) == 1 and library.count() == 2
    assert not window.profile.rules

    dialog.add.click()
    dialog.save_requested.emit()
    assert window.profile.rules == [OrderRule(planned.reference, members[0].reference)]
    assert window.rule_dialog is None
    window.undo_stack.undo()
    assert not window.profile.rules


def test_modeless_rule_dialog_preserves_changes_made_in_main_window(qtbot, tmp_path, mods, monkeypatch):
    first, second, third = mods
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([first.key])
    window.save_profile()
    original = window.profile.id
    other = window.store.new("另一个方案")
    window.edit_rules(first=first.reference, second=second.reference, prerequisite=True)
    dialog = window.rule_dialog
    assert dialog.relation.currentData() == "requires" and not dialog.relation.isEnabled()
    notices = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, title, _body: notices.append(title))

    window.activate_profile(other)
    dialog.add.click()
    assert notices == ["方案已切换"] and not window.profile.rules
    assert window.rule_dialog is dialog and not dialog.drag_enabled

    window.activate_profile(window.store.load(original))
    newer_rule = OrderRule(third.reference, first.reference)
    window.edit_profile("编辑排序规则", replace(window.profile, rules=[newer_rule]))
    dialog.add.click()
    assert notices == ["方案已切换", "规则已变化"] and window.profile.rules == [newer_rule]
    window.undo_stack.undo()

    window.add_keys([third.key])
    dialog.add.click()
    assert window.profile.rules == [OrderRule(first.reference, second.reference, "requires")]
    assert [row.mod.key for row in window.resolved] == [first.key, third.key, second.key]
    assert window.rule_dialog is None


def test_linked_mod_folder_and_metadata_actions_follow_clicked_row(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    view = window.profile_list
    view.item(0).setSelected(True)
    view.item(1).setSelected(True)
    window.lock_selected(quick=True)
    view.clearSelection()
    opened, tagged = [], []
    monkeypatch.setattr("darksort.ui.main_window.QDesktopServices.openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    monkeypatch.setattr(window, "change_tags", lambda selected, **_: tagged.extend(selected))

    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualItemRect(view.item(1)).center())
    assert window.profile_selection.text() == "2 已选"
    assert window._detail_mod == mods[1]
    window.open_folder_button.click()

    menu = open_mod_context(qtbot, view, 0)
    assert window._detail_mod == mods[0] and window.selected_profile_indices() == [1]
    menu_action(menu, "打开 Mod 文件夹").trigger()
    menu_action(menu, "编辑标签…").trigger()
    assert menu_action(menu, "打开创意工坊").isEnabled()
    assert menu_action(menu, "匹配此 Mod…").isEnabled()
    menu.hide()
    assert [Path(path) for path in opened] == [Path(mods[1].path), Path(mods[0].path)]
    assert tagged == [mods[0]]
    window.remove_selected()
    assert [member.reference for member in window.profile.library_locks[0].members] == [
        mod.reference for mod in mods[:2]
    ]
    assert not window.profile.mod_groups


def test_undo_redo_restores_full_link_and_tracks_saved_state(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    assert not window.undo_action.isEnabled()
    window.add_keys([mod.key for mod in mods])
    count = window.undo_stack.count()
    window.handle_drop("profile", {"side": "profile", "values": [0]}, 0)
    assert window.undo_stack.count() == count
    view = window.profile_list
    view.item(0).setSelected(True)
    view.item(1).setSelected(True)
    window.lock_selected(quick=True)
    initial = [entry.id for entry in window.profile.entries]
    lock, = window.profile.locks
    window.remove_indices([1])
    assert [entry.id for entry in window.profile.library_locks[0].members] == initial[:2]
    assert not window.profile.mod_groups
    assert window.save_profile() and not window.dirty

    qtbot.waitExposed(window)
    window.raise_()
    window.activateWindow()
    view.setFocus()
    qtbot.waitUntil(lambda: window.isActiveWindow() and view.hasFocus())
    qtbot.keyClick(view, Qt.Key.Key_Z, modifier=Qt.KeyboardModifier.ControlModifier)
    assert window.dirty and [entry.id for entry in window.profile.entries] == initial
    assert not window.profile.mod_groups and window.profile.locks == [lock]
    qtbot.keyClick(view, Qt.Key.Key_Z, modifier=Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert not window.dirty and [entry.id for entry in window.profile.library_locks[0].members] == initial[:2]
    qtbot.keyClick(view, Qt.Key.Key_Z, modifier=Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(view, Qt.Key.Key_Y, modifier=Qt.KeyboardModifier.ControlModifier)
    assert not window.dirty
    window.undo_action.trigger()
    window.remove_indices([2])
    assert not window.redo_action.isEnabled()
    window.activate_profile(window.store.new("另一方案"))
    assert not window.undo_action.isEnabled() and not window.redo_action.isEnabled()


def test_share_preview_creates_independent_plan_and_keeps_unmatched_row(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path / "data", mods)
    window.add_keys([mods[2].key, mods[0].key])
    source_id = window.profile.id
    path = tmp_path / "分享.darksort.zip"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(path), ""))
    window.export_share_package()
    assert path.is_file() and window.dirty
    previews = []

    def confirm(dialog):
        assert dialog.name.text() == "分享"
        previews.append(dialog.preview.toPlainText())
        if len(previews) == 1:
            return QDialog.DialogCode.Rejected
        dialog.name.setText("远征分享")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ProfileImportDialog, "exec", confirm)
    monkeypatch.setattr(window, "maybe_save", lambda: True)
    window.import_share_package()
    assert window.profile.id == source_id and len(window.store.list()[0]) == 1
    window.import_share_package()
    assert window.profile.id != source_id and window.profile.name == "远征分享" and not window.dirty
    assert "1 已匹配 · 1 待匹配" in previews[0]
    assert [row.mod for row in window.resolved] == [None, mods[0]]
    assert window.store.load(source_id).entries == []


def test_load_and_match_group_template_as_undoable_draft(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path / "data", mods)
    group = ModGroup("皮肤组", "#bd99e8", (ProfileEntry.from_mod(mods[2]), ProfileEntry.from_mod(mods[1])))
    assert window.save_mod_group(group)
    file = tmp_path / "模板.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(file), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(file), ""))
    monkeypatch.setattr("darksort.ui.main_window.confirmation_dialog", lambda *a: True)
    window.export_group_template(group.id)
    assert file.is_file()
    window.activate_profile(window.store.new("新方案"))
    window.import_group_template()
    imported, = window.profile.mod_groups
    assert imported.id != group.id and imported.color == group.color and not window.profile.entries
    window.undo_action.trigger()
    assert not window.profile.mod_groups and not window.dirty
    window.redo_action.trigger()
    assert window.profile.mod_groups == [imported] and window.dirty
    monkeypatch.setattr(window, "choose_installed_mod", lambda _: mods[2])
    window.relink_group_member(imported.id, imported.members[0].id)
    window.apply_mod_group(imported.id, "profile")
    assert [row.mod for row in window.resolved] == [mods[2], mods[1]]


def test_workshop_button_falls_back_and_unmatched_mod_has_browser_and_copy_actions(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    entry = ProfileEntry("待匹配 Mod", Source.WORKSHOP, "", workshop_id="123456789")
    window.profile.entries = [entry]
    window.render_lists()
    window.navigate(ModLocation("profile", entry.id), select=True)
    assert window.workshop_button.isVisible()
    opened, copied = [], []

    def open_link(url):
        opened.append(url)
        return url.startswith("https://")

    monkeypatch.setattr("darksort.ui.workshop.steam_protocol_registered", lambda: True)
    monkeypatch.setattr("darksort.ui.workshop.dispatch_url", open_link)
    monkeypatch.setattr(QApplication, "clipboard", lambda: SimpleNamespace(setText=copied.append))
    website = "https://steamcommunity.com/sharedfiles/filedetails/?id=123456789"
    client = "steam://url/CommunityFilePage/123456789"

    window.workshop_button.click()
    assert opened == [client, website] and "浏览器" in window.statusBar().currentMessage()
    menu_action(window.workshop_button.menu(), "在浏览器打开工坊").trigger()
    assert opened == [client, website, website]
    menu = open_mod_context(qtbot, window.profile_list, 0)
    menu_action(menu, "打开创意工坊").trigger()
    menu_action(menu, "复制工坊链接").trigger()
    menu.hide()
    assert opened[-2:] == [client, website] and copied == [website]


def test_local_workshop_association_persists_and_keeps_native_plan_and_save_identity(qtbot, tmp_path, monkeypatch):
    game = tmp_path / "game"
    folder = game / "mods" / "local"
    folder.mkdir(parents=True)
    xml = folder / "project.xml"
    original = b"<project><Title>Local title</Title></project>"
    xml.write_bytes(original)
    local = parse_mod(folder, Source.LOCAL)
    workshop = replace(local, source=Source.WORKSHOP, path=str(tmp_path / "123456"), workshop_id="123456")
    window = make_window(qtbot, tmp_path / "data", [local, workshop])
    window.add_keys([local.key])
    window.save_profile()
    saved = window.store.load(window.profile.id).entries[0]
    url = "https://steamcommunity.com/sharedfiles/filedetails/?id=123456"
    inputs = iter([(url + "&searchtext=test", True), ("654321", True), ("", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kwargs: next(inputs))
    menu = open_mod_context(qtbot, window.profile_list, 0)
    menu_action(menu, "关联创意工坊…").trigger()
    menu.hide()

    assert Settings.load(window.data_dir).mod_workshop_links == {local.reference: "123456"}
    assert window.search_records["profile"][0].rank("123456") == 0
    assert window.workshop_button.isVisible() and window._detail_workshop_id == "123456"
    assert window.store.load(window.profile.id).entries[0] == saved
    assert saved.source == Source.LOCAL and saved.workshop_id is None and not window.dirty
    assert window.resolved[0].mod == local and xml.read_bytes() == original
    assert mods_for_slot(window.resolved, window.mods, [game]) == (SavedMod("Local title", "mod_local_source"),)

    opened = []
    monkeypatch.setattr("darksort.ui.main_window.open_workshop_page", lambda identifier, **_: opened.append(identifier) or "Steam")
    window.workshop_button.click()
    assert opened == ["123456"]
    window.associate_workshop(local)
    assert window.workshop_identifier(local) == "654321"
    assert window.workshop_identifier(workshop) == "123456"
    window.associate_workshop(local)
    assert Settings.load(window.data_dir).mod_workshop_links == {}
    assert not window.workshop_identifier(local)


def test_scan_exclusion_context_menu_and_restore_repopulate_library(qtbot, tmp_path, monkeypatch):
    root = tmp_path / "mods"
    ignored = root / "DD Mod Lib"
    legacy = root / "old_mod"
    for folder in (ignored, legacy):
        folder.mkdir(parents=True)
    installed = [parse_mod(path, Source.LOCAL) for path in (ignored, legacy)]
    window = make_window(qtbot, tmp_path / "data", installed)
    window.settings = Settings(auto_detect=False, local_paths=[str(root)])
    view = window.library_list
    row = next(row for row in range(view.count()) if view.item(row).data(ROLE)["value"] == installed[0].key)
    menu = open_mod_context(qtbot, view, row)
    menu_action(menu, "从扫描中排除").trigger()
    menu.hide()
    qtbot.waitUntil(lambda: window.worker is None and window.available_keys == {installed[1].key}, timeout=4000)
    assert Settings.load(window.data_dir).excluded_paths == [str(ignored)]
    assert ignored.is_dir()

    def restore(dialog):
        assert dialog.excluded.item(0).text() == str(ignored)
        dialog.excluded.item(0).setSelected(True)
        dialog.restore_exclusions()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PathDialog, "exec", restore)
    window.edit_paths()
    qtbot.waitUntil(lambda: window.worker is None and len(window.available_keys) == 2, timeout=4000)
    assert not Settings.load(window.data_dir).excluded_paths


def test_workshop_resource_transfer_hides_source_and_updates_without_losing_current_plan(qtbot, tmp_path, mods, monkeypatch):
    original = mods[0]
    root = Path(original.path) / "fe_flow"
    root.mkdir(parents=True)
    source = root / "title_bg.png"
    source.write_bytes(b"workshop title")
    game = tmp_path / "game"
    executable = game / "_windows/win64/Darkest.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"test only")
    window = make_window(qtbot, tmp_path / "data", mods)
    window.discovery = Discovery(games=[game])
    window.add_keys([original.key, mods[1].key])
    first, second = window.profile.entries
    window.profile.groups = [ProfileGroup(first.id, "保留标题")]
    window.profile.locks = [ProfileLock("有源条目", (first.id, second.id))]
    window.render_lists()
    other = window.store.new("另一个方案", [ProfileEntry.from_mod(original)])
    window.save_profile()
    dialog = FilePackDialog(window)
    qtbot.addWidget(dialog)
    previews = []

    def approve(preview):
        previews.append(preview.rows)
        assert preview.confirm.isEnabled()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FileImportDialog, "exec", approve)
    dialog.import_mod(original)
    pack = dialog.selected()
    assert pack.origin.workshop_id == "1001"
    assert previews == [(("fe_flow/title_bg.png", "新增"),)]
    assert window.profile.entries == [second] and not window.profile.locks
    assert window.profile.groups == [ProfileGroup(second.id, "保留标题")]
    assert window.store.load(other.id).entries[0].reference == original.reference
    assert original.key in window.mods_by_key and original.key not in window.available_keys
    assert not (game / "fe_flow/title_bg.png").exists() and source.read_bytes() == b"workshop title"
    window.undo_stack.undo()
    assert window.profile.entries == [first, second]
    window.undo_stack.redo()

    source.write_bytes(b"workshop title updated")
    dialog.check_updates()
    assert "有更新" in dialog.list.currentItem().text()
    dialog.update_pack()
    assert dialog.selected().revision != pack.revision
    assert "有更新" not in dialog.list.currentItem().text()
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog.remove_pack()
    assert window.file_packs.list() == ([], [])
    assert original.key in window.available_keys and source.read_bytes() == b"workshop title updated"


def test_saved_group_can_be_dragged_and_toggled_and_marks_shared_members(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mods[2].key])
    view = window.library_list
    for index in range(view.count()):
        view.item(index).setSelected(True)
    library_order = window.selected_library_keys()

    def name_group(dialog):
        dialog.title.setText("机器人系列")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ModGroupDialog, "exec", name_group)
    menu = open_mod_context(qtbot, view, 0)
    submenu = menu_action(menu, "分组管理").menu()
    menu_action(submenu, "新建分组…").trigger()
    menu.hide()
    group, = window.profile.mod_groups
    shared = ModGroup("玩法拓展", "#bd99e8", (group.members[0],))
    assert window.save_mod_group(shared)
    marks = view.item(0).data(ROLE)["group_colors"]
    assert marks == (group.color, shared.color)
    shelf = window.utility.group_shelf
    shelf.search.setText("机器人")
    assert shelf.tree.topLevelItemCount() == 1
    item = shelf.tree.topLevelItem(0)
    assert item.childCount() == 2 and item.isExpanded()
    handle = shelf.tree.itemWidget(item, 0).findChild(GroupDragHandle)
    plan = window.profile_list
    destination = plan

    class DropOnList:
        def __init__(self, source):
            self.source = source

        def setMimeData(self, mime):
            self.mime = mime

        def setPixmap(self, _pixmap):
            pass

        def setHotSpot(self, _hotspot):
            pass

        def exec(self, _action):
            rect = destination.visualItemRect(destination.item(0)) if destination.count() else destination.viewport().rect()
            accepted = []
            destination.dropEvent(SimpleNamespace(
                source=lambda: self.source, mimeData=lambda: self.mime,
                position=lambda: QPointF(rect.center().x(), rect.top() + 1),
                acceptProposedAction=lambda: accepted.append(True), ignore=lambda: None,
            ))
            assert accepted == [True]

    monkeypatch.setattr("darksort.ui.mod_list.QDrag", DropOnList)

    def drag_group(grip):
        grip.origin = QPoint(0, 0)
        grip.mouseMoveEvent(SimpleNamespace(
            position=lambda: QPointF(60, 0), buttons=lambda: Qt.MouseButton.LeftButton,
        ))

    drag_group(handle)
    qtbot.waitUntil(lambda: len(window.profile.entries) == 3)
    assert [row.mod.key for row in window.resolved] == [*library_order, mods[2].key]
    header = shelf.tree.itemWidget(shelf.tree.topLevelItem(0), 0)
    shortcut = next(control for control in header.findChildren(QToolButton)
                    if control.accessibleName() == "整组移出计划")
    shortcut.click()
    assert [row.mod.key for row in window.resolved] == [mods[2].key]
    assert window.library_list.count() == 2 and shelf.tree.topLevelItem(0).childCount() == 2
    header = shelf.tree.itemWidget(shelf.tree.topLevelItem(0), 0)
    next(control for control in header.findChildren(QToolButton) if control.accessibleName() == "整组加入计划").click()
    assert len(window.profile.entries) == 3
    destination = view
    header = shelf.tree.itemWidget(shelf.tree.topLevelItem(0), 0)
    drag_group(header.findChild(GroupDragHandle))
    qtbot.waitUntil(lambda: len(window.profile.entries) == 1)
    assert window.resolved[0].mod == mods[2] and view.count() == 2
    assert window.save_profile()
    assert window.store.load(window.profile.id).mod_groups == [group, shared]


def test_right_click_preserves_multiselect_and_creates_visible_lock(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    a, b, c = window.profile.entries
    view = window.profile_list
    view.item(0).setSelected(True)
    view.item(2).setSelected(True)
    choices = []

    def confirm(_parent, _title, changes, _action):
        choices.append(changes)
        return len(choices) == 2

    monkeypatch.setattr("darksort.ui.main_window.confirmation_dialog", confirm)
    menu = open_mod_context(qtbot, view, 2)
    assert window.selected_profile_indices() == [0, 2]
    assert menu_action(menu, "批量添加标签…").isEnabled()
    assert menu_action(menu, "标记颜色").menu() is not None
    action = menu_action(menu, "联锁选中项")
    assert action.isEnabled()
    action.trigger()
    assert window.profile.entries == [a, b, c] and not window.profile.locks
    assert "#03 → #02" in choices[0]
    action.trigger()
    menu.hide()
    assert window.profile.entries == [a, c, b]
    assert view.item(0).data(ROLE)["lock"] == view.item(1).data(ROLE)["lock"]
    assert view.pulsing_lock == a.id

    view.clearSelection()
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualItemRect(view.item(1)).center())
    assert window.profile_selection.text() == "2 已选"
    qtbot.mouseClick(
        view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
        pos=view.visualItemRect(view.item(0)).center(),
    )
    assert window.profile_selection.text() == "0 已选"
    qtbot.waitUntil(lambda: view.findChild(QMenu, "modContextMenu") is None)
    menu = open_mod_context(qtbot, view, 0)
    assert menu_action(menu, "解除联锁").isEnabled()
    menu_action(menu, "解除联锁").trigger()
    menu.hide()
    assert not window.profile.locks and window.profile.entries == [a, c, b]


@pytest.mark.parametrize("separated", [False, True], ids=["adjacent", "separated"])
def test_right_click_locks_selected_plan_entries_while_filtered(
    qtbot, tmp_path, mods, monkeypatch, separated,
):
    first = replace(mods[0], name="配套本体")
    patch = replace(mods[2], name="配套补丁")
    hidden = mods[1]
    ordered = [first, hidden, patch] if separated else [first, patch, hidden]
    window = make_window(qtbot, tmp_path, ordered)
    window.add_keys([mod.key for mod in ordered])
    before = window.profile.entries.copy()
    filter_list(window.profile_search, "配套")
    view = window.profile_list
    assert view.count() == 2 and view.reorder_blocked
    view.item(0).setSelected(True)
    view.item(1).setSelected(True)
    previews = []

    def confirm(_parent, _title, changes, _action):
        previews.append(changes)
        return len(previews) == 2

    monkeypatch.setattr("darksort.ui.main_window.confirmation_dialog", confirm)
    menu = open_mod_context(qtbot, view, 1)
    action = menu_action(menu, "联锁选中项")
    assert action.isEnabled()
    if separated:
        action.trigger()
        assert window.profile.entries == before and not window.profile.locks
        assert f"#02 → #03  {hidden.name}" in previews[0]
        assert f"#03 → #02  {patch.name}" in previews[0]
    action.trigger()
    menu.hide()
    assert len(previews) == (2 if separated else 0)
    assert [entry.name for entry in window.profile.entries] == [first.name, patch.name, hidden.name]
    assert window.profile.locks[0].members == tuple(entry.id for entry in window.profile.entries[:2])
    assert window.profile_search.filter_query == "配套" and view.count() == 2
    assert view.reorder_blocked
    window.undo_stack.undo()
    assert window.profile.entries == before and not window.profile.locks
    assert window.profile_search.filter_query == "配套"


def test_badges_explain_and_follow_current_dd1_priority(qtbot, tmp_path, mods, monkeypatch):
    relative = "heroes/crusader/crusader.info.darkest"
    for index, mod in enumerate(mods):
        root = Path(mod.path)
        root.mkdir(parents=True)
        if index < 2:
            resource = root / relative
            resource.parent.mkdir(parents=True)
            resource.write_bytes(bytes([index]))
            (root / "modfiles.txt").write_text(f"{relative} 1\n", encoding="utf-8")
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    window.profile.rules = [OrderRule(mods[2].reference, "workshop:999", "requires")]
    window.render_lists()
    qtbot.waitUntil(lambda: window.file_report is not None, timeout=5000)
    report = window.file_report
    assert window.problem_buttons["warning"].text() == "警告 2"
    assert window.problem_buttons["error"].text() == "需处理 1"

    view = window.profile_list
    view.item(0).setSelected(True)
    view.item(1).setSelected(True)
    flag = column_rects(view.visualItemRect(view.item(1)), True)["status"].center()
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=flag)
    panel = window.utility.conflict_panel
    assert window.utility.tabs.currentWidget() is panel
    assert window.selected_profile_indices() == [0, 1]
    assert panel.title.text() == "英雄数值文件被覆盖"
    assert "甲 Mod" in panel.message.text()
    assert panel.targets.item(1).text().startswith("被覆盖")
    assert not panel.rule.isHidden()
    panel.rule.click()
    dialog = window.rule_dialog
    assert dialog.selected == [(mods[0].reference,), (mods[1].reference,)]
    dialog.swap.click()
    assert dialog.selected == [(mods[1].reference,), (mods[0].reference,)]
    dialog.reject()
    assert len(window.profile.rules) == 1
    assert panel.technical.isHidden()
    panel.files.click()
    assert panel.technical.toPlainText() == relative
    panel.ask.click()
    assert window.assistant.attachment.kind == "problem"
    attached = window.assistant.prepare().messages[-1][1]
    assert "甲 Mod" in attached and relative not in attached
    window.assistant.hide()

    window.problem_buttons["warning"].click()
    assert [view.item(i).data(ROLE)["number"] for i in range(view.count())] == [1, 2]
    window.problem_buttons["error"].click()
    assert view.count() == 1 and view.item(0).data(ROLE)["number"] == 3
    assert panel.title.text() == "少了一个需要的 Mod"
    assert panel.rule.isHidden()
    window.clear_problem_button.click()
    assert view.count() == 3

    window.handle_drop("profile", {"side": "profile", "values": [1]}, 0)
    assert window.file_report is report
    window.inspect_problem(window.profile.entries[0].id)
    assert "乙 Mod" in panel.message.text()
    panel.targets.itemClicked.emit(panel.targets.item(1))
    assert window._detail_target == ModLocation("profile", window.profile.entries[1].id)


def test_missing_install_is_only_marked_after_scan(qtbot, tmp_path, mods):
    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window, before_close_func=lambda w: setattr(w, "maybe_save", lambda: True))
    window.profile.entries = [ProfileEntry.from_mod(mods[0])]
    window.render_lists()
    assert window.problem_buttons["error"].text() == "需处理 0"
    assert "扫描本机" in window.utility.conflict_panel.status.text()
    window.on_scan_completed(Discovery(), ScanResult())
    assert window.problem_buttons["error"].text() == "需处理 1"
    assert window.plan_problems[0].title == "找不到这个 Mod"


def test_ignore_red_is_persisted_and_can_be_restored_without_changing_rules(qtbot, tmp_path, mods):
    for mod in mods[:2]:
        Path(mod.path).mkdir(parents=True)
    window = make_window(qtbot, tmp_path, mods[:2])
    window.add_keys([mod.key for mod in mods[:2]])
    first, second = window.profile.entries
    window.profile.rules = [
        OrderRule(first.reference, second.reference),
        OrderRule(second.reference, first.reference),
    ]
    window.render_lists()
    window.problem_buttons["error"].click()
    panel = window.utility.conflict_panel
    issue = panel.current_problem
    assert issue.level == "error" and window.problem_buttons["error"].text() == "需处理 2"
    panel.fill_ignore_menu()
    next(action for action in panel.ignore_menu.actions() if "所有红色提醒" in action.text()).trigger()
    assert window.problem_buttons["error"].text() == "需处理 0"
    assert window.plan_preview.blockers
    assert Settings.load(tmp_path).ignored_problems[window.profile.id] == [issue.key]
    panel.ignored_button.click()
    assert panel.current_problem == issue and "已忽略" in panel.badge.text()
    panel.fill_ignore_menu()
    menu_action(panel.ignore_menu, "恢复这条").trigger()
    assert window.problem_buttons["error"].text() == "需处理 2"
    assert not Settings.load(tmp_path).ignored_problems


def test_uncertain_path_stays_out_of_yellow_and_ignore_follows_change_in_winner(qtbot, tmp_path, mods):
    overlap = "heroes/crusader/crusader.art.darkest"
    unknown = "shared/extra.json"
    for index, mod in enumerate(mods):
        root = Path(mod.path)
        paths = (overlap, unknown) if index < 2 else (unknown,)
        for path in paths:
            file = root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(bytes([index]))
        (root / "modfiles.txt").write_text("\n".join(f"{path} 1" for path in paths), encoding="utf-8")
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mod.key for mod in mods])
    qtbot.waitUntil(lambda: window.file_report is not None, timeout=5000)
    assert window.problem_buttons["warning"].text() == "警告 2"
    assert window.profile.entries[2].id not in window.problem_levels
    window.show_conflicts()
    panel = window.utility.conflict_panel
    panel.review.click()
    assert panel.current_problem.level == "review"
    panel.overview.click()
    assert panel.current_problem.level == "warning"
    muted = panel.current_problem
    panel.fill_ignore_menu()
    menu_action(panel.ignore_menu, "忽略这条").trigger()
    assert window.problem_buttons["warning"].text() == "警告 0"
    window.handle_drop("profile", {"side": "profile", "values": [1]}, 0)
    assert window.problem_buttons["warning"].text() == "警告 2"
    assert panel.current_problem is not None and panel.current_problem.key != muted.key
    assert "乙 Mod" in panel.message.text()


def test_grouping_candidates_is_per_profile_and_does_not_activate(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    group = ModGroup("候选", "#75b9ea", tuple(ProfileEntry.from_mod(mod) for mod in mods[:2]))
    assert window.save_mod_group(group)
    assert not window.profile.entries and window.library_list.count() == 3
    assert all("暂存" not in window.utility.tabs.tabText(i) for i in range(window.utility.tabs.count()))
    window.apply_mod_group(group.id, "profile")
    assert len(window.profile.entries) == 2
    window.remove_indices([0])
    window.save_profile()
    previous = window.profile.id
    window.activate_profile(window.store.new("其它方案"))
    assert not window.profile.mod_groups and window.library_list.count() == 3
    assert window.store.load(previous).mod_groups == [group]


def test_group_member_menu_and_drag_inside_group_and_into_plan(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    members = tuple(ProfileEntry.from_mod(mod) for mod in mods)
    group = ModGroup("皮肤预设", "#75b9ea", members)
    window.save_mod_group(group)
    window.show_utility_page(window.utility.groups_page)
    tree = window.utility.group_shelf.tree
    root = tree.topLevelItem(0)
    tree.setCurrentItem(root.child(0))
    window.utility.group_shelf.member_menu(tree.visualItemRect(root.child(0)).center())
    menu = switch_mod_menu(qtbot, tree, visible_mod_menu(tree), "full")
    assert menu_action(menu, "编辑别名、简介与备注…").isEnabled()
    assert menu_action(menu, "设置前置…").isEnabled()
    assert menu_action(menu, "打开创意工坊").isEnabled()
    menu.hide()

    landed = []
    destination = tree

    class Drag:
        def __init__(self, source):
            self.source = source

        def setMimeData(self, mime):
            self.mime = mime

        def setPixmap(self, _):
            pass

        def setHotSpot(self, _):
            pass

        def exec(self, _actions, _default_action):
            position = (tree.visualItemRect(tree.topLevelItem(0).child(2)).bottomLeft()
                        if destination is tree else QPoint(5, 5))
            destination.dropEvent(SimpleNamespace(
                source=lambda: self.source, mimeData=lambda: self.mime, position=lambda: QPointF(position),
                acceptProposedAction=lambda: landed.append(True), ignore=lambda: landed.append(False),
            ))

    monkeypatch.setattr("darksort.ui.mod_list.QDrag", Drag)
    tree.startDrag(Qt.DropAction.MoveAction)
    qtbot.waitUntil(lambda: window.profile.mod_groups[0].members[0] == members[1])
    assert window.profile.mod_groups[0].members == (members[1], members[2], members[0])
    assert not window.profile.entries
    window.undo_stack.undo()
    assert window.profile.mod_groups == [group]

    destination = window.profile_list
    tree.setCurrentItem(tree.topLevelItem(0).child(1))
    tree.startDrag(Qt.DropAction.MoveAction)
    qtbot.waitUntil(lambda: bool(window.profile.entries))
    assert landed == [True, True] and window.resolved[0].mod == mods[1]


def test_group_batch_drop_previews_final_positions_and_keeps_shared_members(qtbot, tmp_path, mods, monkeypatch):
    first, linked, companion = mods
    extra_a, extra_b, prerequisite = [
        replace(linked, name=name, path=str(tmp_path / workshop_id), workshop_id=workshop_id)
        for name, workshop_id in (("首组新增", "1004"), ("次组新增", "1005"), ("新增前置", "1006"))
    ]
    window = make_window(qtbot, tmp_path, [*mods, extra_a, extra_b, prerequisite])
    window.add_keys([first.key, linked.key, companion.key])
    entries = window.profile.entries.copy()
    lock = ProfileLock("现有联锁", (entries[1].id, entries[2].id))
    groups = [
        ModGroup("甲分组", "#75b9ea", (entries[1], ProfileEntry.from_mod(extra_a))),
        ModGroup("乙分组", "#bd99e8", (entries[1], ProfileEntry.from_mod(extra_b))),
    ]
    rules = [OrderRule(extra_b.reference, prerequisite.reference, "requires")]
    window.edit_profile("建立测试分组", replace(window.profile, locks=[lock], mod_groups=groups, rules=rules))
    undo_index = window.undo_stack.index()
    window.show_utility_page(window.utility.groups_page)
    tree = window.utility.group_shelf.tree
    plan = window.profile_list
    prompts = []
    allow = False

    def confirm(_owner, title, message, button):
        assert title == "确认 Mod 位置变化" and button == "确认拖入"
        assert window.profile.entries == entries
        prompts.append(message)
        return allow

    class Drag:
        def __init__(self, source):
            self.source = source

        def setMimeData(self, mime):
            self.mime = mime

        def setPixmap(self, _pixmap):
            pass

        def setHotSpot(self, _):
            pass

        def exec(self, _actions, _default):
            top = plan.visualItemRect(plan.item(0)).top()
            accepted = []
            plan.dropEvent(SimpleNamespace(
                source=lambda: self.source, mimeData=lambda: self.mime, position=lambda: QPointF(5, top + 1),
                acceptProposedAction=lambda: accepted.append(True), ignore=lambda: accepted.append(False),
            ))
            assert accepted == [True]

    monkeypatch.setattr("darksort.ui.main_window.confirmation_dialog", confirm)
    monkeypatch.setattr("darksort.ui.mod_list.QDrag", Drag)

    def drag():
        tree.clearSelection()
        roots = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        for root in roots:
            root.setExpanded(True)
        tree.setCurrentItem(roots[0].child(0))
        for root in roots:
            for index in range(root.childCount()):
                root.child(index).setSelected(True)
        assert len(tree.selectedItems()) == 4
        tree.startDrag(Qt.DropAction.MoveAction)

    drag()
    qtbot.waitUntil(lambda: len(prompts) == 1)
    assert f"#02 → #01  {linked.name}" in prompts[0]
    assert f"#03 → #02  {companion.name}" in prompts[0]
    assert prompts[0].count(linked.name) == 1
    assert window.profile.entries == entries and window.undo_stack.index() == undo_index
    allow = True
    drag()
    qtbot.waitUntil(lambda: window.undo_stack.index() == undo_index + 1)
    assert [row.mod.key for row in window.resolved] == [
        mod.key for mod in (linked, companion, extra_a, extra_b, first, prerequisite)
    ]
    assert window.profile.entries[:2] == entries[1:] and window.profile.locks == [lock]
    assert window.profile.mod_groups == groups
    window.undo_stack.undo()
    assert window.profile.entries == entries


def test_group_batch_drop_restores_the_entire_inactive_lock(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    window.add_keys([mods[0].key])
    active = window.profile.entries[0]
    lock_members = tuple(ProfileEntry.from_mod(mod) for mod in mods[1:])
    locked = ModGroup("预存联锁", "#75b9ea", lock_members, locked=True)
    another = ModGroup("另一组", "#bd99e8", (active,))
    window.edit_profile("建立分组", replace(window.profile, mod_groups=[locked, another]))
    monkeypatch.setattr("darksort.ui.main_window.confirmation_dialog", lambda *_: True)
    window.drop_group_members("profile", [[locked.id, lock_members[1].id], [another.id, active.id]], 0)
    assert window.profile.entries == [*lock_members, active]
    assert window.profile.locks == [ProfileLock(locked.title, tuple(entry.id for entry in lock_members))]


def test_four_workbench_panes_can_collapse_and_restore_widths(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    split = window.panes
    normal = split.sizes()
    window.resize(1030, 650)
    for index in range(split.count()):
        split.setSizes(normal)
        window.toggle_pane(split.widget(index))
        assert split.sizes()[index] == 0
        window.toggle_pane(split.widget(index))
        assert split.sizes()[index] > 0
    split.setSizes([0, 110, 275, 620])
    assert split.sizes()[0] == 0 and split.sizes()[3] > 390
    window.close()
    saved = Settings.load(tmp_path)
    assert saved.pane_sizes[0] == 0 and saved.pane_sizes[3] > 390
    reopened = make_window(qtbot, tmp_path, mods)
    assert reopened.panes.sizes()[0] == 0 and reopened.panes.sizes()[3] > 390


def test_detail_note_and_double_click_dialog_store_the_same_local_note(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    mod = mods[0]
    window.navigate(ModLocation("library", mod.key))
    window.detail_note.setText("从小框记录")
    window.detail_note.editingFinished.emit()
    assert Settings.load(tmp_path).mod_notes == {mod.reference: "从小框记录"}

    def edit(dialog):
        assert dialog.note.text() == "从小框记录"
        dialog.alias.setText("显示名称")
        dialog.translation.setPlainText("重新写的简介")
        dialog.note.setText("从窗口改的备注")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ModTextDialog, "exec", edit)
    qtbot.mouseDClick(window.detail_title, Qt.MouseButton.LeftButton)
    assert window.detail_title.text() == "显示名称"
    assert window.detail_description.toPlainText() == "重新写的简介"
    assert window.detail_note.text() == "从窗口改的备注"
    window.activate_profile(window.store.new("另一份方案"))
    window.navigate(ModLocation("library", mod.key))
    assert window.detail_note.text() == "从窗口改的备注"
    assert Settings.load(tmp_path).mod_notes[mod.reference] == "从窗口改的备注"


def test_prerequisites_apply_as_one_edit_and_guard_removal(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    a, b, c = mods
    group = ModGroup("候选补丁", "#75b9ea", (ProfileEntry.from_mod(a),))
    window.save_mod_group(group)
    window.profile.rules = [OrderRule(a.reference, b.reference, "requires"),
                            OrderRule(b.reference, c.reference, "requires")]
    window.render_lists()
    window.apply_mod_group(group.id, "profile")
    assert [row.mod for row in window.resolved] == mods
    window.undo_stack.undo()
    assert not window.profile.entries
    window.undo_stack.redo()
    assert not window.remove_indices([1])
    assert "仍需要" in window.statusBar().currentMessage()
    assert window.remove_indices([0])
    assert [row.mod for row in window.resolved] == mods[1:]
    assert window.remove_indices([0, 1])
    window.profile.rules.append(OrderRule(c.reference, a.reference, "requires"))
    window.add_keys([a.key])
    assert not window.profile.entries and "循环" in window.statusBar().currentMessage()
    window.profile.rules.pop()
    window.file_tool_keys = {c.key}
    window.add_keys([a.key])
    assert not window.profile.entries and "无法启用前置" in window.statusBar().currentMessage()


@pytest.mark.parametrize("cleanup", [False, True])
def test_tools_create_copy_and_uninstall_from_the_normal_menus(qtbot, tmp_path, monkeypatch, cleanup):
    game = tmp_path / "game"
    executable = game / "_windows/win64/Darkest.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"test")
    source = tmp_path / "workshop/456"
    (source / "heroes").mkdir(parents=True)
    (source / "heroes/change.darkest").write_bytes(b"mod data")
    original = b"<project><Title>Workshop Mod</Title></project>"
    (source / "project.xml").write_bytes(original)
    workshop = parse_mod(source, Source.WORKSHOP)
    window = make_window(qtbot, tmp_path / "data", [workshop])
    roots = [ScanRoot(game / "mods", Source.LOCAL), ScanRoot(source.parent, Source.WORKSHOP)]
    window.discovery = Discovery(games=[game], roots=roots)
    window.settings = Settings(auto_detect=False, game_path=str(game), workshop_paths=[str(source.parent)])
    tools = next(action.menu() for action in window.menuBar().actions() if action.text() == "工具")

    opened = []
    monkeypatch.setattr("darksort.ui.main_window.QDesktopServices.openUrl",
                        lambda url: opened.append(Path(url.toLocalFile())) or True)

    def new(dialog):
        dialog.title.setText("我的空模组")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(NewModDialog, "exec", new)
    menu_action(tools, "新建空模组…").trigger()
    qtbot.waitUntil(lambda: window.worker is None)
    blank, = opened
    assert blank.parent == game / "mods" and (blank / "project.xml").is_file()
    local = parse_mod(blank, Source.LOCAL)

    window.add_keys([workshop.key, local.key])
    upstream, dependency = window.profile.entries
    window.profile.locks = [ProfileLock("配套", (upstream.id, dependency.id))]
    window.profile.rules = [OrderRule(upstream.reference, dependency.reference, "requires")]
    window.render_lists()
    window.navigate(ModLocation("profile", upstream.id))
    monkeypatch.setattr(WorkshopCopyDialog, "exec", lambda _: QDialog.DialogCode.Accepted)
    menu_action(tools, "工坊 Mod 转为本地…").trigger()
    qtbot.waitUntil(lambda: window.worker is None)
    converted = window.resolved[0].mod
    assert converted and converted.source == Source.LOCAL and converted.workshop_id == "456"
    assert Path(converted.path, "heroes", "change.darkest").read_bytes() == b"mod data"
    assert (source / "project.xml").read_bytes() == original
    assert window.profile.entries[0].id == upstream.id
    assert window.profile.locks[0].members == (upstream.id, dependency.id)
    assert window.profile.rules[0].first == converted.reference
    window.save_mod_group(ModGroup("本地副本", "#75b9ea", (window.profile.entries[0],)))

    confirmations = []
    trash = tmp_path / "trash"
    trash.mkdir()

    class TrashFile:
        def __init__(self, file):
            self.path = Path(file)

        def moveToTrash(self):
            self.path.rename(trash / self.path.name)
            return True

    monkeypatch.setattr("darksort.ui.main_window.QFile", TrashFile)
    monkeypatch.setattr("darksort.ui.main_window.require_game_stopped", lambda: None)
    def confirm(_, title, detail, button, *, option):
        confirmations.append((title, detail, button))
        option.setChecked(cleanup)
        return True

    monkeypatch.setattr("darksort.ui.main_window.confirmation_dialog", confirm)
    menu = open_mod_context(qtbot, window.profile_list, 0)
    menu_action(menu, "卸载本地 Mod…").trigger()
    menu.hide()
    qtbot.waitUntil(lambda: window.worker is None)
    if cleanup:
        assert not window.profile.entries and not window.profile.mod_groups[0].members
        assert blank.is_dir() and "联锁组会整组移出" in confirmations[0][1]
        window.undo_stack.undo()
    assert window.resolved[0].mod is None and window.resolved[0].entry.id == upstream.id
    assert not Path(converted.path).exists() and (trash / Path(converted.path).name).is_dir()
    assert window.profile.name in confirmations[0][1] and source.is_dir()


def test_context_menu_switch_and_custom_items_are_applied_per_list(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    view = window.library_list
    row = next(i for i in range(view.count()) if view.item(i).data(ROLE)["value"] == mods[0].key)
    menu = open_mod_context(qtbot, view, row, mode=None)
    assert menu.property("menuMode") == "full"
    assert menu_action(menu_action(menu, "文件与扫描").menu(), "从扫描中排除").isEnabled()
    assert menu_action(menu_action(menu, "计划与分组").menu(), "设置前置…").isEnabled()
    assert menu_action(menu_action(menu, "创意工坊").menu(), "在 Steam 取消订阅…").isEnabled()
    menu.setActiveAction(menu_action(menu, "返回常用选项"))
    qtbot.keyClick(menu, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: visible_mod_menu(view, "quick") is not None)
    menu = visible_mod_menu(view, "quick")
    assert [action.text() for action in menu.actions() if not action.isSeparator()] == [
        "加入计划", "分组管理", "编辑别名、简介与备注…", "打开 Mod 文件夹", "打开创意工坊", "显示详细选项",
    ]
    assert window.settings.mod_menu_mode == "full"
    menu = switch_mod_menu(qtbot, view, menu, "full")
    menu.hide()

    def customize(dialog):
        dialog.mode.setCurrentIndex(dialog.mode.findData("quick"))
        assert dialog.tabs.currentWidget() is dialog.lists["library"]
        presets = {"library": ("exclude", "add"), "profile": ("requires",), "group": ("locate",)}
        for side, keys in presets.items():
            choices = dialog.lists[side]
            for index in range(choices.count()):
                item = choices.item(index)
                checked = item.data(ROLE) in keys
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            for destination, key in enumerate(keys):
                index = next(i for i in range(choices.count()) if choices.item(i).data(ROLE) == key)
                choices.insertItem(destination, choices.takeItem(index))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ModMenuDialog, "exec", customize)
    view_menu = next(action.menu() for action in window.menuBar().actions() if action.text() == "视图")
    menu_action(view_menu, "右键菜单设置…").trigger()
    saved = Settings.load(tmp_path)
    assert saved.mod_menu_mode == "quick"
    assert saved.mod_menu_items == {"library": ["exclude", "add"], "profile": ["requires"], "group": ["locate"]}
    qtbot.waitUntil(lambda: not visible_mod_menu(view))
    menu = open_mod_context(qtbot, view, row, mode=None)
    assert menu.property("menuMode") == "quick"
    assert [action.text() for action in menu.actions() if not action.isSeparator()] == [
        "从扫描中排除", "加入计划", "显示详细选项",
    ]
    menu.hide()
    window.add_keys([mods[0].key])
    menu = open_mod_context(qtbot, window.profile_list, 0, mode="quick")
    assert [action.text() for action in menu.actions() if not action.isSeparator()] == [
        "设置前置…", "显示详细选项",
    ]
    menu.hide()


def test_previous_implicit_quick_menu_upgrades_to_detailed(tmp_path):
    Settings(mod_menu_mode="quick").save(tmp_path)
    assert Settings.load(tmp_path).mod_menu_mode == "full"
    Settings(mod_menu_mode="quick", mod_menu_items={"library": []}).save(tmp_path)
    assert Settings.load(tmp_path).mod_menu_mode == "quick"


def test_library_context_can_join_as_lock_or_under_heading_in_one_edit(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    first, second, required = mods
    window.profile.rules = [OrderRule(first.reference, required.reference, "requires")]
    window.render_lists()
    view = window.library_list
    positions = {view.item(i).data(ROLE)["value"]: i for i in range(view.count())}
    view.clearSelection()
    for mod in (first, second):
        view.item(positions[mod.key]).setSelected(True)
    start = window.undo_stack.count()
    menu = open_mod_context(qtbot, view, positions[first.key])
    menu_action(menu, "加入计划并联锁").trigger()
    menu.hide()
    assert window.undo_stack.count() == start + 1
    assert {row.mod for row in window.resolved[:2]} == {first, second} and window.resolved[-1].mod == required
    assert window.profile.locks[0].members == tuple(entry.id for entry in window.profile.entries[:2])
    window.undo_stack.undo()
    assert not window.profile.entries and not window.profile.locks

    view.clearSelection()
    qtbot.waitUntil(lambda: not visible_mod_menu(view))
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kw: ("预设标题", True))
    menu = open_mod_context(qtbot, view, positions[first.key])
    menu_action(menu, "加入计划并设标题…").trigger()
    menu.hide()
    assert [row.mod for row in window.resolved] == [first, required]
    assert window.profile.groups == [ProfileGroup(window.profile.entries[0].id, "预设标题")]


def test_available_lock_can_be_saved_activated_and_unlocked(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    first, second, required = mods
    window.profile.rules = [OrderRule(first.reference, required.reference, "requires")]
    window.render_lists()
    view = window.library_list

    def row_index(mod):
        return next(i for i in range(view.count()) if view.item(i).data(ROLE)["value"] == mod.key)

    for mod in (first, second):
        view.item(row_index(mod)).setSelected(True)
    menu = open_mod_context(qtbot, view, row_index(first))
    menu_action(menu, "联锁选中项").trigger()
    menu.hide()
    [lock] = window.profile.library_locks
    assert not window.profile.mod_groups and not window.profile.entries and not window.profile.locks
    assert view.count() == len(mods) and view.item(row_index(first)).data(ROLE)["available_locked"]
    assert window.save_profile()
    window.activate_profile(window.store.load(window.profile.id))
    assert window.profile.library_locks == [lock] and not window.profile.mod_groups

    view.clearSelection()
    view.item(row_index(second)).setSelected(True)
    assert view.lock_selection == {first.key} and window.library_selection.text() == "2 已选"
    window.handle_drop("profile", {"side": "library", "values": [second.key]}, 0)
    grouped_mods = [member.reference for member in lock.members]
    assert [row.entry.reference for row in window.resolved] == [*grouped_mods, required.reference]
    [active] = window.profile.locks
    assert active.members == tuple(entry.id for entry in window.profile.entries[:2])
    assert not window.profile.library_locks
    assert window.remove_indices([0]) and not window.profile.mod_groups
    assert [member.reference for member in window.profile.library_locks[0].members] == grouped_mods
    qtbot.waitUntil(lambda: not visible_mod_menu(view))
    menu = open_mod_context(qtbot, view, row_index(second))
    menu_action(menu, "解除联锁").trigger()
    menu.hide()
    assert not window.profile.library_locks and not window.profile.mod_groups
    window.add_keys([second.key])
    assert [row.mod for row in window.resolved] == [required, second] and not window.profile.locks


def test_available_lock_includes_linked_prerequisites_and_requires_every_install(qtbot, tmp_path, mods):
    first, second, dependent = mods
    window = make_window(qtbot, tmp_path, mods)
    window.lock_available([first.key, second.key])
    window.profile.rules = [OrderRule(dependent.reference, first.reference, "requires")]
    window.render_lists()
    window.on_scan_completed(Discovery(), ScanResult(mods=[first, dependent]))
    window.add_keys([dependent.key])
    assert not window.profile.entries and not window.profile.locks
    assert second.name in window.statusBar().currentMessage()
    window.on_scan_completed(Discovery(), ScanResult(mods=mods))
    window.add_keys([dependent.key])
    assert [row.mod for row in window.resolved] == [dependent, first, second]
    assert window.profile.locks[0].members == tuple(entry.id for entry in window.profile.entries[1:])
    window.unlock_selected(indices=[1])
    assert not window.profile.locks and not window.profile.library_locks and not window.profile.mod_groups


def test_library_manual_drop_uses_the_animated_slot_for_the_whole_lock(qtbot, tmp_path, mods):
    window = make_window(qtbot, tmp_path, mods)
    view = window.library_list
    bar = window.library_search
    bar.build_menu()
    sort_menu = menu_action(bar.menu, "浏览排序").menu()
    assert menu_action(sort_menu, "手动排序").isChecked()
    assert view.manual_order
    first, second, last = window.library_keys
    window.lock_available([first, second])
    mime = QMimeData()
    mime.setData(MIME, json.dumps({
        "side": "library", "profile_id": window.profile.id, "values": [second],
    }).encode())
    point = view.visualItemRect(view.item(2)).bottomLeft() + QPoint(12, -2)
    view.drag_values = (1,)
    enter = QDragEnterEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    enter.source = lambda: view
    view.dragEnterEvent(enter)
    assert enter.isAccepted() and not view.reflow.isHidden()
    assert view.reflow.kept == [2] and view.reflow.destination == 3
    assert view.reflow.gap == view.visualItemRect(view.item(0)).height() * 2
    point.setY(view.reflow.gap_top() - view.reflow.scroll + view.reflow.gap // 2)
    drop = QDropEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop.source = lambda: view
    view.dropEvent(drop)
    assert drop.isAccepted() and view.reflow.isHidden() and not view.drag_scroll.timer.isActive()
    qtbot.waitUntil(lambda: window.library_keys == [last, first, second])
    assert not view.drop_landing.isHidden()
    window.undo_stack.undo()
    assert window.library_keys == [first, second, last]
    window.undo_stack.redo()
    assert window.library_keys == [last, first, second]

    window.add_keys([first])
    window.profile_list.drag_values = (1,)
    entry = window.profile.entries[1]
    mime.setData(MIME, json.dumps({
        "side": "profile", "profile_id": window.profile.id, "entry_ids": [entry.id], "values": [1],
    }).encode())
    point = view.visualItemRect(view.item(0)).topLeft() + QPoint(12, 2)
    enter = QDragEnterEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    enter.source = lambda: window.profile_list
    view.dragEnterEvent(enter)
    assert enter.isAccepted() and view.reflow.destination == 0
    point.setY(view.reflow.gap_top() - view.reflow.scroll + view.reflow.gap // 2)
    drop = QDropEvent(QPointF(point), Qt.DropAction.MoveAction, mime,
                      Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    drop.source = lambda: window.profile_list
    view.dropEvent(drop)
    assert drop.isAccepted()
    qtbot.waitUntil(lambda: window.library_keys == [first, second, last])
    assert not window.profile.entries and not window.profile.mod_groups
    window.undo_stack.undo()
    assert len(window.profile.entries) == 2
    assert Settings.load(tmp_path).library_order == [last, first, second]


def test_library_manual_order_preserves_filtered_and_unavailable_positions(qtbot, tmp_path, mods):
    installed = [
        replace(mods[-1], name=f"{i:02d} {'Shown' if i % 2 == 0 else 'Hidden'}", path=str(tmp_path / f"mod{i}"))
        for i in range(6)
    ]
    Settings(library_sort="name").save(tmp_path)
    window = make_window(qtbot, tmp_path, installed)
    bar, view = window.library_search, window.library_list
    order = [mod.key for mod in installed]
    window.handle_drop("library", {"side": "library", "values": [order[0]]}, 4)
    assert window.library_keys == order
    bar.set_order("manual")
    filter_list(bar, "Shown")
    assert view.count() == 3
    boundary = view.boundary_at(view.item(2), False)
    window.handle_drop("library", {"side": "library", "values": [order[0]]}, boundary)
    expected = [order[i] for i in (1, 2, 3, 0, 4, 5)]
    assert window.library_keys == expected
    assert not window.dirty
    bar.clear_filters()
    bar.set_order("name_desc")
    assert window.library_keys == order[::-1]
    newcomers = [replace(installed[0], name="00 New", path=str(tmp_path / "new"))]
    window.on_scan_completed(Discovery(), ScanResult(mods=installed[:1] + installed[2:] + newcomers))
    bar.set_order("manual")
    assert window.library_keys == expected[1:] + [newcomers[0].key]
    window.on_scan_completed(Discovery(), ScanResult(mods=installed + newcomers))
    assert window.library_keys == expected + [newcomers[0].key]
    restarted = make_window(qtbot, tmp_path, installed + newcomers)
    assert restarted.library_search.order == "manual" and restarted.library_keys == window.library_keys


def test_library_context_can_locate_grouped_mod_and_match_pending_entry(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    picked, active, _ = mods
    pending = ProfileEntry("待匹配测试", Source.LOCAL, "")
    entry = ProfileEntry.from_mod(active)
    window.profile.entries = [pending, entry]
    window.profile.rules = [OrderRule(pending.reference, entry.reference)]
    group = ModGroup("已有分组", "#75b9ea", (ProfileEntry.from_mod(picked),))
    window.profile.mod_groups = [group]
    window.render_lists()
    view = window.library_list
    index = next(i for i in range(view.count()) if view.item(i).data(ROLE)["value"] == picked.key)

    menu = open_mod_context(qtbot, view, index)
    sub = menu_action(menu_action(menu, "分组管理").menu(), "在分组中定位").menu()
    assert menu_action(sub, group.title)
    menu_action(sub, group.title).trigger()
    assert window.utility.tabs.currentWidget() == window.utility.groups_page
    assert window.utility.group_shelf.tree.currentItem().data(0, ROLE).entry.id == group.members[0].id

    def match(picker):
        assert {record.target.identity for record in picker.records} == {pending.id}
        picker.choose(picker.results.item(0))
        return picker.result()

    monkeypatch.setattr("darksort.ui.main_window.GlobalSearchDialog.exec", match)
    menu_action(menu, "匹配待定位条目…").trigger()
    menu.hide()
    assert window.resolved[0].mod == picked and window.profile.entries[0].id == pending.id
    assert window.profile.rules[0].first == picked.reference


def test_help_menu_opens_searchable_feature_guide(qtbot, tmp_path, mods, monkeypatch):
    window = make_window(qtbot, tmp_path, mods)
    opened = []

    def inspect(dialog):
        opened.append(dialog.windowTitle())
        assert dialog.tree.topLevelItemCount() == 6
        dialog.query.setText("回收站")
        assert "卸载本地 Mod" in dialog.path.text()
        assert "Windows 回收站" in dialog.description.text()
        dialog.query.setText("右键菜单设置")
        assert dialog.path.text() == "视图 → 右键菜单设置…"
        dialog.query.setText("找不到的功能样例")
        assert dialog.tree.topLevelItemCount() == 0 and not dialog.path.text()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(FeatureGuideDialog, "exec", inspect)
    help_menu = next(action.menu() for action in window.menuBar().actions() if action.text() == "帮助")
    menu_action(help_menu, "功能与入口…").trigger()
    assert opened == ["功能与入口"]


def test_main_window_reopens_the_same_slot_after_switching_to_bound_profile(
    qtbot, tmp_path, mods, monkeypatch
):
    window = make_window(qtbot, tmp_path / "data", mods)
    target = tmp_path / "Slot.json"
    target.write_text(json.dumps({"base_root": {"applied_ugcs_1_0": {}}}), encoding="utf-8")
    raw = target.read_bytes()
    bound = window.store.new("绑定测试")
    SaveBindings(window.data_dir).set(target, bound.id)
    visited = []

    def choose(dialog):
        visited.append(dialog.profile.id)
        if len(visited) == 1:
            dialog.select_path(target)
            dialog.open_bound_profile()
            return QDialog.DialogCode.Accepted
        assert dialog.state.path == target.resolve()
        assert dialog.bound_profile.id == bound.id
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr("darksort.ui.save_dialog.discover_slots", lambda _: [])
    monkeypatch.setattr("darksort.ui.main_window.SaveDialog.exec", choose)
    previous = window.profile.id
    window.manage_saves()
    assert visited == [previous, bound.id]
    assert window.profile.id == bound.id
    assert target.read_bytes() == raw
