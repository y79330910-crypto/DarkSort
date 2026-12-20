from dataclasses import replace
from datetime import date

import pytest

from darksort.companions import PAIRS, author_problems
from darksort.conflicts import Conflict, ConflictReport, FileStatus, Provider
from darksort.diagnostics import file_problems
from darksort.models import (
    Mod,
    OrderRule,
    Profile,
    ProfileEntry,
    ProfileLock,
    ScanResult,
    Source,
    WorkshopUpdate,
)
from darksort.profiles import profile_dict, resolve_entries
from darksort.scanning.discovery import Discovery
from darksort.search import ModLocation
from darksort.settings import Settings
from darksort.sorting import preview_order
from darksort.ui import companion_preview, dungeon
from darksort.ui.main_window import MainWindow
from darksort.ui.workshop_status import WorkshopStatusDialog


def make_mod(root, ident, name, source=Source.WORKSHOP):
    path = root / name
    path.mkdir()
    return Mod(str(path), source, name, workshop_id=ident, project_title=name)


def pair(root):
    return [
        make_mod(root, "3025352993", "Mesmer", Source.LOCAL),
        make_mod(root, "2200558948", "Lilith"),
    ]


def window_with(qtbot, root, mods):
    window = MainWindow(root / "data", auto_scan=False)
    qtbot.addWidget(window, before_close_func=lambda w: setattr(w, "maybe_save", lambda: True))
    window.on_scan_completed(Discovery(), ScanResult(mods))
    window.show()
    return window


@pytest.mark.parametrize("instruction", PAIRS)
def test_verified_ids_with_local_source_obey_manual_order_and_locks(tmp_path, instruction):
    patch = make_mod(tmp_path, instruction.source, "Local", Source.LOCAL)
    main = make_mod(tmp_path, instruction.target, "Original")
    others = [
        make_mod(tmp_path, rule.target, rule.target)
        for rule in PAIRS if rule.source == instruction.source and rule != instruction
    ]
    available = [patch, main, *others]
    a, b, *siblings = map(ProfileEntry.from_mod, available)
    profile = Profile("test", "test", [a, b, *siblings])
    rows = resolve_entries(profile.entries, available)
    assert not list(author_problems(profile, rows, available))
    assert a.reference.startswith("local:")
    profile.entries = [b, a, *siblings]
    rows = resolve_entries(profile.entries, available)
    (issue,) = author_problems(profile, rows, available)
    assert issue.level == "warning" and issue.companion == ("move", instruction.target)
    assert preview_order(profile, rows, {}).entries == (a, b, *siblings)
    assert preview_order(profile, rows, None).entries == (b, a, *siblings)
    profile.rules = [OrderRule(b.reference, a.reference)]
    override = preview_order(profile, rows, {})
    assert override.entries == (b, a, *siblings) and not override.blockers
    assert "保留用户规则" in override.notices[0]
    assert next(author_problems(profile, rows, available)).companion is None
    profile.rules = []
    profile.locks = [ProfileLock("锁定", (b.id, a.id))]
    assert preview_order(profile, rows, {}).entries == (b, a, *siblings)
    assert next(author_problems(profile, rows, available)).companion is None


def test_translation_has_four_independent_chapters_and_no_implicit_activation(tmp_path):
    translation = make_mod(tmp_path, "2430609285", "translation")
    numbers = ("901109970", "901942805", "1087665130", "2415700604")
    available = [translation] + [make_mod(tmp_path, wid, wid) for wid in numbers[:3]]
    profile = Profile("test", "test", [ProfileEntry.from_mod(translation)])
    rows = resolve_entries(profile.entries, available)
    cards = list(author_problems(profile, rows, available))
    assert len({c.key for c in cards}) == 4
    assert {c.companion for c in cards} == {
        ("add", numbers[0]), ("add", numbers[1]), ("add", numbers[2]), ("workshop", numbers[3]),
    }
    assert len(preview_order(profile, rows, {}).entries) == 1
    profile.entries.append(ProfileEntry.from_mod(available[1]))
    rows = resolve_entries(profile.entries, available)
    assert {c.key for c in author_problems(profile, rows, available)} == {
        c.key for c in cards if c.companion[1] != numbers[0]
    }


def test_expected_override_keeps_the_warning_and_explains_which_order_is_intended(tmp_path):
    patch, base = pair(tmp_path)
    path = "heroes/deovolente/deovolente.info.darkest"
    for mods, expectation in (([patch, base], "符合作者说明"), ([base, patch], "相反")):
        entries = resolve_entries(list(map(ProfileEntry.from_mod, mods)), mods)
        providers = tuple(Provider(i, m, path, 1, True) for i, m in enumerate(mods, 1))
        hit = Conflict(path, providers, FileStatus.OVERWRITE, providers[0])
        problem, = file_problems(entries, ConflictReport(conflicts=(hit,)))
        assert problem.level == "warning" and expectation in problem.advice
        assert problem.order_pair == tuple(row.entry.id for row in entries)


def test_id_not_just_name_and_no_duplicate_when_unresolved_or_covered_by_manual_rule(tmp_path):
    patch, base = pair(tmp_path)
    unrelated = replace(patch, workshop_id="2345")
    profile = Profile("test", "probe", [ProfileEntry.from_mod(unrelated)])
    assert not list(author_problems(profile, resolve_entries(profile.entries, [unrelated]), [base]))
    profile.entries = list(map(ProfileEntry.from_mod, [patch, base]))
    assert not list(author_problems(profile, resolve_entries(profile.entries, [patch]), [patch]))
    profile.entries.pop()
    rows = resolve_entries(profile.entries, [patch])
    (missing,) = author_problems(profile, rows, [patch])
    assert missing.companion == ("workshop", base.workshop_id)
    (disabled,) = author_problems(profile, rows, [patch, base])
    assert disabled.companion == ("add", base.workshop_id)
    assert missing.key != disabled.key
    profile.rules = [OrderRule(patch.reference, base.reference, "requires")]
    assert not list(author_problems(profile, rows, [patch, base]))
    assert preview_order(profile, rows, {}).problems[0].level == "error"


def test_dependency_preview_cancel_accept_and_undo_never_saves(qtbot, tmp_path, monkeypatch):
    patch, main = pair(tmp_path)
    window = window_with(qtbot, tmp_path, [patch, main])
    window.add_keys([patch.key])
    before = profile_dict(window.profile)
    path = window.store.path(window.profile.id)
    initial = path.read_bytes()
    window.inspect_problem(window.profile.entries[0].id)
    panel = window.utility.conflict_panel
    assert panel.current_problem.level == "error"
    assert window.plan_advice() and panel.companion.isVisible()
    assert window.utility.relations.count() == 1
    assert main.key in window.library_list.relation_marks
    seen = []

    def preview(_window, title, text, action):
        seen.append(text)
        return len(seen) == 2

    monkeypatch.setattr(companion_preview, "confirmation_dialog", preview)
    panel.companion.click()
    assert profile_dict(window.profile) == before
    panel.companion.click()
    assert "新增 → #02" in seen[-1] and "Lilith" in seen[-1]
    assert not window.author_advice and not window.plan_advice()
    assert [r.mod for r in window.resolved] == [patch, main]
    assert not window.profile.rules and path.read_bytes() == initial
    window.undo_stack.undo()
    assert profile_dict(window.profile) == before and window.author_advice
    window.undo_stack.redo()
    assert not window.author_advice and path.read_bytes() == initial


def test_missing_opens_only_companion_page_and_duplicate_install_requires_explicit_choice(
    qtbot, tmp_path, monkeypatch,
):
    patch, main = pair(tmp_path)
    other = make_mod(tmp_path, main.workshop_id, "Other")
    window = window_with(qtbot, tmp_path, [patch])
    window.add_keys([patch.key])
    pages = []
    monkeypatch.setattr(window, "open_workshop", lambda *, identifier: pages.append(identifier))
    window.resolve_companion(window.author_advice[0])
    assert pages == [main.workshop_id] and len(window.profile.entries) == 1
    window.on_scan_completed(Discovery(), ScanResult([patch, main, other]))
    monkeypatch.setattr(companion_preview.QInputDialog, "getItem", lambda *a: ("", False))
    window.resolve_companion(window.author_advice[0])
    assert len(window.profile.entries) == 1
    monkeypatch.setattr(companion_preview.QInputDialog, "getItem", lambda *a: (a[3][1], True))
    monkeypatch.setattr(companion_preview, "confirmation_dialog", lambda *_: True)
    window.resolve_companion(window.author_advice[0])
    assert window.resolved[1].mod == other and window.resolved[1].entry.pinned_path


def test_reorder_only_moves_a_block_and_refuses_a_new_inversion(qtbot, tmp_path, monkeypatch):
    patch, main = pair(tmp_path)
    extra = make_mod(tmp_path, "101", "Extra")
    window = window_with(qtbot, tmp_path, [patch, main, extra])
    window.add_keys([main.key, extra.key, patch.key])
    window.profile.rules = [OrderRule(extra.reference, patch.reference)]
    window.render_lists()
    errors = []
    monkeypatch.setattr(window, "error", lambda _title, reason: errors.append(reason))
    monkeypatch.setattr(companion_preview, "confirmation_dialog", lambda *_: True)
    window.resolve_companion(window.author_advice[0])
    assert errors and "违反已有排序规则" in errors[0]
    assert [r.mod for r in window.resolved] == [main, extra, patch]
    window.profile.rules = []
    members = tuple(r.entry.id for r in window.resolved[1:])
    window.profile.locks = [ProfileLock("fixed", members)]
    window.render_lists()
    window.resolve_companion(window.author_advice[0])
    assert [r.mod for r in window.resolved] == [extra, patch, main]
    assert window.profile.locks[0].members == members
    window.undo_stack.undo()
    assert [r.mod for r in window.resolved] == [main, extra, patch]


def test_preview_does_not_commit_a_stale_draft(qtbot, tmp_path, monkeypatch):
    patch, main = pair(tmp_path)
    window = window_with(qtbot, tmp_path, [patch, main])
    window.add_keys([patch.key])

    def rescan(*_):
        window.on_scan_completed(Discovery(), ScanResult([patch]))
        return True

    monkeypatch.setattr(companion_preview, "confirmation_dialog", rescan)
    window.resolve_companion(window.author_advice[0])
    assert len(window.resolved) == 1 and window.author_advice[0].companion[0] == "workshop"


def test_workshop_status_jumps_to_the_right_list_and_rejects_stale_results(qtbot, tmp_path):
    patch, main = pair(tmp_path)
    window = window_with(qtbot, tmp_path, [patch, main])
    changes = [WorkshopUpdate(main.key, 1700000000, 1750000000)]
    window.on_scan_completed(Discovery(), ScanResult([patch, main], workshop_checked=1, workshop_updates=changes))
    assert window.workshop_notice.isVisible()
    dialog = WorkshopStatusDialog(window)
    qtbot.addWidget(dialog)
    assert dialog.table.item(0, 1).text() == "未启用"
    dialog.locate()
    assert window._detail_target == ModLocation("library", main.key)
    window.add_keys([main.key])
    other = WorkshopStatusDialog(window)
    qtbot.addWidget(other)
    assert other.table.item(0, 1).text() == "第 1 项"
    other.locate()
    assert window._detail_target == ModLocation("profile", window.profile.entries[0].id)
    window.on_scan_completed(Discovery(), ScanResult([patch]))
    other.locate()
    assert "变化" in other.hint.text()
    assert not window.workshop_notice.isVisible()


def test_winter_lights_are_optional_seasonal_and_do_not_edit_profile(qtbot, tmp_path):
    assert dungeon.winter_enabled(None, date(2026, 12, 25))
    assert dungeon.winter_enabled(None, date(2027, 1, 5))
    assert not dungeon.winter_enabled(None, date(2027, 1, 6))
    assert not dungeon.winter_enabled(False, date(2026, 12, 25))
    window = window_with(qtbot, tmp_path, [])
    window.set_theme("dungeon")
    meter = window.dungeon_torch
    before = window.winter_action.isChecked()
    window.winter_action.trigger()
    assert meter.winter != before
    assert Settings.load(window.data_dir).winter_lights == meter.winter
    assert window.winter_calendar.isVisible()
    window.winter_calendar.trigger()
    assert not window.winter_calendar.isVisible() and meter.winter == before
    assert Settings.load(window.data_dir).winter_lights is None
    meter.set_winter(True)
    while meter.level < 100:
        meter.click()
    assert "雪夜驿站" in meter.toolTip()
    lit = meter.grab().toImage()
    meter.set_winter(False)
    assert lit != meter.grab().toImage()
    assert not window.dirty
    window.set_theme("nightfall")
    assert meter.isHidden()


def test_shrinking_keeps_a_visible_selection_without_stealing_an_intentional_scroll(qtbot, tmp_path):
    mods = [make_mod(tmp_path, str(i), f"entry {i:02d}") for i in range(50)]
    window = window_with(qtbot, tmp_path, mods)
    window.resize(1536, 945)
    view = window.library_list
    qtbot.waitUntil(lambda: view.count() == 50 and view.viewport().height() >= 380)
    view.setCurrentRow(35)
    current = view.currentItem()
    view.scrollToItem(current, view.ScrollHint.PositionAtBottom)
    window.resize(1366, 728)
    qtbot.waitUntil(lambda: window.dock.compact)
    assert view.viewport().rect().contains(view.visualItemRect(current).center())
    window.resize(1536, 945)
    view.scrollToTop()
    window.resize(1366, 728)
    qtbot.waitUntil(lambda: window.dock.compact)
    assert view.verticalScrollBar().value() == 0


def test_small_window_returns_space_to_lists_and_explicit_expand_wins(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, [])
    window.resize(1366, 728)
    qtbot.waitUntil(lambda: window.dock.compact and window.dock.height() == 64)
    full = window.profile_list.viewport().height()
    assert not window.dock.sort[2].isVisible()
    window.dock.detail_button.click()
    qtbot.waitUntil(lambda: window.dock.sort[2].isVisible() and window.dock.height() >= 121)
    assert window.profile_list.viewport().height() <= full - 48
    window.resize(1320, 700)
    assert not window.dock.compact
    window.dock.detail_button.click()
    assert window.dock.compact
    window.toggle_dock()
    window.toggle_dock()
    assert window.dock.isVisible()
