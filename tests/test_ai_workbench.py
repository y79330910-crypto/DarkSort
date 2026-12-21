"""The assistant must still be useful without credentials, consent or a network."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QUrl

from darksort.ai_client import AIError, AIProvider, AISettingsStore
from darksort.log_diagnosis import TextLog
from darksort.models import ScanResult, WorkshopUpdate
from darksort.profiles import profile_dict
from darksort.scanning.discovery import Discovery
from darksort.search import ModLocation
from darksort.ui.ai_dialogs import AISettingsDialog
from darksort.ui.log_diagnosis import LogDiagnosisDialog
from darksort.ui.main_window import MainWindow
from darksort.ui.mod_text_batch import BatchScopeDialog


@pytest.fixture
def window(tmp_path, qtbot, mods):
    for mod in mods:
        Path(mod.path).mkdir(parents=True)
    w = MainWindow(tmp_path / "manager", auto_scan=False)
    qtbot.addWidget(w, before_close_func=lambda window: setattr(window, "maybe_save", lambda: True))
    w.on_scan_completed(Discovery(), ScanResult(
        mods=mods, workshop_checked=2,
        workshop_updates=[WorkshopUpdate(mods[1].key, 1733500800, 1733587200)],
    ))
    w.add_keys([m.key for m in mods])
    return w


def fake_provider():
    return AIProvider.from_input("http://localhost:3377/v1", "demo", "fictional-token")


def test_local_question_no_setup_or_write_links_use_identity_after_reorder(window, monkeypatch):
    w = window
    monkeypatch.setattr(w, "configure_ai", lambda: pytest.fail("local question requested an API key"))
    a = w.open_ai_assistant()
    original = profile_dict(w.profile)
    a.editor.setPlainText("我有哪些 Mod 需要更新？")
    a.local_only.click()
    assert "补丁" not in a.latest_evidence
    assert "#02 乙 Mod" in a.latest_evidence and "#01" not in a.latest_evidence
    assert a.prepare().lookup.matches == (w.resolved[1].entry.id,)
    assert a.prepare().evidence == a.latest_evidence
    assert a.transcript == [("local", a.latest_evidence)] and a.pending is None
    assert profile_dict(w.profile) == original
    target = w.resolved[1].entry.id
    a.follow_link(QUrl("darksort-row:0/2"))
    assert w.assistant_plan_selection() == target
    w.handle_drop("profile", {"side": "profile", "values": [1]}, 0)
    a.follow_link(QUrl("darksort-row:0/2"))
    assert w.assistant_plan_selection() == target and "#01" in a.status.text()
    assert "#01 乙 Mod" in a.prepare().evidence
    a.follow_link(QUrl("darksort-row:0/1"))
    assert "已移出" in a.status.text()
    a.follow_link(QUrl("https://invalid.example/"))
    assert w.assistant_plan_selection() == target
    a.check_item.click()
    assert a.attachment and "#01 乙 Mod" in a.attachment.text
    w.undo_stack.undo()
    with pytest.raises(AIError, match="重新核对"):
        a.prepare()
    a.detach.click()
    assert a.attachment is None and a.local_only.isVisible()


def test_workshop_permission_is_not_included_in_plan_tools_or_otherwise_shared(window):
    a = window.open_ai_assistant()
    a.editor.setPlainText("我有哪些 Mod 需要更新？")
    a.tool_scope.setCurrentIndex(a.tool_scope.findData("plan"))
    plan = a.prepare().tool_access
    assert "workshop_updates" not in plan.allowed_names
    assert plan.invoke("workshop_updates", {}, None).code == "TOOL_SEND_DENIED"
    a.tool_scope.setCurrentIndex(a.tool_scope.findData("workshop"))
    allowed = a.prepare()
    assert not allowed.evidence and allowed.tool_access.allowed_names == ("workshop_updates",)
    result = allowed.tool_access.invoke("workshop_updates", {}, None)
    assert result.succeeded and result.value["total"] == 1
    assert result.value["items"][0]["number"] == 2
    assert allowed.tool_access.invoke("plan_order", {}, None).code == "TOOL_SEND_DENIED"
    assert allowed.tool_access.invoke("operations_list", {}, None).code == "TOOL_SEND_DENIED"
    a.check_workshop.click()
    assert a.tool_scope.currentData() == "" and not a.prepare().tool_access


def test_settings_can_reuse_only_on_explicit_click_without_writing(tmp_path, qtbot, monkeypatch):
    normal_dir, trial_dir = tmp_path / "normal", tmp_path / "trial"
    normal_dir.mkdir()
    trial_dir.mkdir()
    existing = AISettingsStore(normal_dir)
    trial = AISettingsStore(trial_dir)
    existing.path.write_text("not a live setting", encoding="utf-8")
    calls = []
    monkeypatch.setattr("darksort.ui.ai_dialogs.default_data_dir", lambda: normal_dir)

    def mock_load(self):
        calls.append(self.path)
        return replace(fake_provider(), remember_key=True), ""

    monkeypatch.setattr(AISettingsStore, "load", mock_load)
    standard = AISettingsDialog(trial, AIProvider())
    qtbot.addWidget(standard)
    assert standard.reuse is None
    (trial_dir / "preview.ready").write_text("DarkSort 0.22.0 Preview", encoding="utf-8")
    preview = AISettingsDialog(trial, AIProvider())
    qtbot.addWidget(preview)
    assert preview.reuse and calls == [] and not trial.path.exists()
    preview.reuse.click()
    assert preview.session_only and preview.provider == fake_provider()
    assert not preview.provider.remember_key and calls == [existing.path]
    assert not trial.path.exists() and "fictional-token" not in preview.api_key.text()
    assert existing.path.read_text(encoding="utf-8") == "not a live setting"


def test_new_connection_requires_another_send_and_preview_stays_local(window, monkeypatch):
    def configure():
        previous = window.ai_provider
        window.ai_provider = fake_provider()
        window.assistant.provider_changed(previous)
    monkeypatch.setattr(window, "configure_ai", configure)
    a = window.open_ai_assistant()
    monkeypatch.setattr(a.job, "start", lambda *_, **__: pytest.fail("unexpected external request"))
    a.check_plan.click()
    a.send.click()
    assert a.pending is None and a.attachment is not None and "尚未发送" in a.status.text()
    assert "fictional-token" not in repr(a.prepare().messages)
    assert not a.history and len(a.transcript) == 1


def test_one_log_group_has_isolated_tool_scope_and_clickable_evidence(window, qtbot):
    dialog = LogDiagnosisDialog(window)
    qtbot.addWidget(dialog)
    dialog.show()
    log = "[ERROR] Could not open EON file 'heroes/local/local.art.darkest'\n[WARN] unrelated second detail"
    dialog.generate(TextLog("只读日志", log))
    qtbot.waitUntil(lambda: dialog.reader.active is None)
    assert dialog.groups.count() == 3
    dialog.groups.setCurrentIndex(1)
    dialog.ask_button.click()
    a = window.assistant
    assert a.mode == "log" and not a.is_busy()
    assert "[E001]" in a.latest_evidence and "unrelated" not in a.latest_evidence
    assert "darksort-ref:0/E001" in a.chat.toHtml()
    a.tool_scope.setCurrentIndex(a.tool_scope.findData("diagnostics"))
    access = a.prepare().tool_access
    assert access.allowed_names == ("diagnostics_report",)
    assert access.invoke("operations_list", {}, None).code == "TOOL_SEND_DENIED"
    result = access.invoke("diagnostics_report", {}, None)
    assert result.succeeded and "unrelated" not in str(result.value) and "E001" in str(result.value)
    a.detach.click()
    assert a.tool_scope.currentData() == "" and not a.send.isEnabled()
    assert "操作" in a.tool_scope.itemText(1)


def test_game_log_query_diagnoses_locally_before_any_send(tmp_path, window, qtbot, monkeypatch):
    (tmp_path / "app.log").write_text(
        "[ERROR] Could not open EON file 'heroes/local/local.art.darkest'\n"
        + "normal game data\n" * 12000 + "[WARN] latest message",
        encoding="utf-8",
    )
    monkeypatch.setattr(window, "game_locations", lambda: [tmp_path])
    window.ai_provider = fake_provider()
    a = window.open_ai_assistant()
    monkeypatch.setattr(a.job, "start", lambda *_, **__: pytest.fail("automatically transmitted game log"))
    a.editor.setPlainText("帮我看看最近的游戏日志")
    a.send.click()
    qtbot.waitUntil(lambda: not a.is_busy(), timeout=5000)
    assert not a.pending and a.mode == "log"
    brief = a.attachment.text
    assert "第 1 行" in brief and "Could not open EON" in brief
    assert "normal game data" not in brief and str(tmp_path) not in brief
    assert a.prepare().messages[-1][1].count("Could not open EON") == 1


@pytest.mark.parametrize("change", ("stop", "profile", "edit", "provider", "failure"))
def test_stale_or_stopped_incremental_reply_never_survives(window, qtbot, monkeypatch, change):
    release = Event()
    window.ai_provider = fake_provider()
    a = window.open_ai_assistant()

    def delayed(_provider, _prompt, _messages, **kwargs):
        kwargs["partial"]("半句回复。")
        release.wait(4)
        if change == "failure":
            raise AIError("服务连接中断")
        return "迟到的最终答复。"

    monkeypatch.setattr("darksort.ui.ai_dialogs.request_chat", delayed)
    a.stream.setChecked(True)
    a.editor.setPlainText("普通提问")
    a.send.click()
    try:
        qtbot.waitUntil(lambda: "半句回复" in a.chat.toPlainText(), timeout=3500)
        assert not a.last_answer and not a.history
        if change == "stop":
            a.stop_wait.click()
        elif change == "profile":
            window.activate_profile(window.store.new("另一个方案"))
        elif change == "edit":
            window.handle_drop("profile", {"side": "profile", "values": [2]}, 0)
        elif change == "provider":
            old = window.ai_provider
            window.ai_provider = replace(old, model="other")
            a.provider_changed(old)
        if change != "failure":
            assert not a.pending and a.job.results is None
    finally:
        release.set()
    qtbot.waitUntil(lambda: not a.is_busy(), timeout=5000)
    assert not a.last_answer and not a.history and not a.partial
    assert "半句回复" not in a.chat.toPlainText() and "迟到" not in a.chat.toPlainText()
    if change == "failure":
        assert a.editor.toPlainText() == "普通提问" and "服务连接中断" in a.status.text()


def test_unsafe_markup_or_invented_numbers_cannot_turn_into_links(window):
    w = window
    a = w.open_ai_assistant()
    w.navigate(ModLocation("profile", w.resolved[1].entry.id), select=True)
    a.check_workshop.click()
    a.pending = a.prepare()
    a.receive('**更新**建议#02。#03 #999 <a href="file:///not-a-link">run</a><img src="file:///disabled">')
    html = a.chat.toHtml()
    assert "darksort-row:1/2" in html and "darksort-row:1/3" not in html and "darksort-row:1/999" not in html
    assert 'href="file:' not in html and "<img " not in html
    assert "未在本机" in a.status.text()
    assert w.assistant_plan_selection() == w.resolved[1].entry.id


def test_scope_change_invalidates_prior_proposal(window):
    a = window.open_ai_assistant(mode="sort")
    a.sort_range.setText("2-3")
    a.pending = a.prepare()
    a.receive('{"order":[3,2],"notes":["对比"]}')
    assert a.proposal and a.proposal[0].only == (2, 3) and a.review.isVisible()
    a.sort_range.setText("1-2")
    assert not a.proposal and not a.review.isVisible()
    a.sort_range.setText("2-4")
    assert not a.send.isEnabled() and "超出" in a.context.text()
    a.sort_range.setText("1-2")
    window.handle_drop("profile", {"side": "profile", "values": [2]}, 0)
    with pytest.raises(AIError, match="重新填写"):
        a.prepare()
    assert not a.send.isEnabled()


def test_paste_keeps_first_error_without_retaining_whole_input(window, qtbot):
    a = window.open_ai_assistant()
    long = "[ERROR] Could not open EON file 'heroes/custom/custom.art.darkest'\n" + "IGNORED-NORMAL\n" * 15000
    a.attach_log(long, "手动粘贴")
    qtbot.waitUntil(lambda: not a.is_busy(), timeout=5000)
    assert "Could not open EON" in a.attachment.text and "第 1 行" in a.attachment.text
    assert "IGNORED-NORMAL" not in a.attachment.text and not a.history
    assert not a.pending and a.attachment.brief.report is not None


def test_batch_scope_preview_is_exact_and_commits_only_requested_fields(window, qtbot, monkeypatch):
    source = r"说明  位置D:\PrivateFolder\Test"
    installed = [replace(m, description=source) for m in window.mods]
    window.on_scan_completed(Discovery(), ScanResult(mods=installed))
    window.ai_provider = fake_provider()
    window.navigate(ModLocation("profile", window.resolved[1].entry.id), select=True)
    preview = BatchScopeDialog(window)
    qtbot.addWidget(preview)
    assert preview.scope.currentData() == "selected" and len(preview.tasks) == 1
    preview.scope.setCurrentIndex(preview.scope.findData("plan"))
    assert len(preview.tasks) == 3
    preview.scope.setCurrentIndex(preview.scope.findData("selected"))
    preview.fields.setCurrentIndex(preview.fields.findData("translation"))
    data = preview.content.toPlainText()
    assert "PrivateFolder" not in data and "fictional-token" not in data
    row, = json.loads(data)["mods"]
    assert row["fields"] == ["translation"] and row["title"] == "乙 Mod"
    submitted = []

    def mock_reply(_provider, _prompt, body, **_):
        submitted.append(body)
        return '{"mods":[{"id":1,"translation":"中文简介","alias":"非请求字段"}]}'

    monkeypatch.setattr("darksort.ui.ai_dialogs.request_text", mock_reply)
    assert not window.settings.mod_translations and not window.mod_text_batch.running
    preview.confirm()
    window.mod_text_batch.start_tasks(preview.tasks)
    qtbot.waitUntil(lambda: not window.mod_text_batch.running, timeout=4000)
    assert submitted == [data] and not window.settings.mod_aliases
    assert window.settings.mod_translations == {installed[1].reference: "中文简介"}
    preview.rebuild()
    assert not preview.run.isEnabled() and "没有需要补齐" in preview.content.toPlainText()


def test_first_configuration_does_not_start_a_whole_library_request(window, monkeypatch):
    monkeypatch.setattr(window, "configure_ai", lambda: setattr(window, "ai_provider", fake_provider()))
    monkeypatch.setattr(window.mod_text_batch.job, "start", lambda *_, **__: pytest.fail("sent without review"))
    window.batch_text_action.trigger()
    assert not window.mod_text_batch.running and "尚未发送" in window.statusBar().currentMessage()


def test_an_attached_health_check_can_be_locally_refocused(window):
    panel = window.open_ai_assistant()
    panel.check_plan.click()
    panel.editor.setPlainText("哪些需要更新？")
    assert panel.local_only.isEnabled()
    panel.local_only.click()
    assert not panel.attachment and "全方案" not in panel.latest_evidence
    assert "乙 Mod" in panel.latest_evidence and not panel.job.results
