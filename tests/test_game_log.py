from pathlib import Path

import pytest

from darksort import log_files
from darksort.log_diagnosis import (
    MAX_CLUSTERS,
    MAX_REPORT_BYTES,
    TextLog,
    collect_diagnostics,
    render_diagnostics,
    render_preview,
)
from darksort.log_resources import locate_resources
from darksort.models import ProfileEntry, ResolvedEntry, ScanResult
from darksort.operations import OperationLog
from darksort.scanning.discovery import Discovery
from darksort.ui.log_diagnosis import LogDiagnosisDialog
from darksort.ui.main_window import MainWindow

EON = "monsters/shade/shade_A/shade_A.art.darkest"
EMPTY = "dungeons/warrens/bonus.warrens.additional.1.mash.darkest"


def place(mod, relative, data=b"dummy"):
    path = Path(mod.path) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_long_game_log_keeps_startup_faults_and_late_fatal_without_expanding_ai(tmp_path, mods):
    source = tmp_path / "app.log"
    other = EON.replace("shade/shade_A", "other/alternate_A")
    place(mods[0], other)
    place(mods[1], EMPTY, b"")
    header = f"[ERROR] Could not open EON file '{EON}'\n"
    source.write_text(
        "[INFO] starting\n" + header + f"[ERROR] Could not open EON file '{EMPTY}'\n"
        + "[ERROR] Couldn't find bone: fxdot\n" * 8500
        + "".join(f"WARNING active {n}\n" for n in range(MAX_CLUSTERS + 60))
        + "FATAL access_token=private-value",
        encoding="utf-8",
    )
    before = source.stat().st_mtime_ns
    tail, clipped = log_files.load_log(source)
    assert clipped and "EON" not in tail
    row = ResolvedEntry(ProfileEntry.from_mod(mods[0]), mods[0])
    report = collect_diagnostics(
        OperationLog(tmp_path), external=source, rows=(row,), profile_name="test", installed=tuple(mods[:2]),
    )
    rendered = render_diagnostics(report)
    fatal, first, second, repeat = report.groups[:4]
    assert fatal.level == "FATAL" and "private-value" not in rendered
    assert "第 2 行" in first.first and "第 3 行" in second.first
    assert repeat.count == 8500 and "第 8503 行" in repeat.last
    assert "EON 打开失败 2" in rendered and "分组达到上限" in rendered
    assert "仅同名" in rendered and other in first.evidence[1].summary
    assert first.evidence[1].status == "candidate"
    assert first.evidence[1].related_mods == ((row.entry.id, mods[0].name),)
    match = second.evidence[1]
    assert match.status == "confirmed" and "空文件" in match.summary
    assert match.related_mods[0][0] == "library:" + mods[1].key and "未启用" in match.summary
    assert "请勿直接删除" in rendered
    assert source.stat().st_mtime_ns == before and len(rendered.encode()) <= MAX_REPORT_BYTES


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "gb18030"])
def test_streaming_preserves_boundaries_redaction_and_crlf(tmp_path, monkeypatch, encoding):
    source = tmp_path / "game.log"
    source.write_bytes((
        "INFO ready\r\n[ERROR] 错误：长剑 secret-value\r\n"
        + "  at stage\r\n[ERROR] 路径 D:\\Test\\Files\\personal.txt\r\n"
        + "WARNING 末段"
    ).encode(encoding))
    monkeypatch.setattr(log_files, "LOG_BLOCK", 19)
    report = collect_diagnostics(OperationLog(tmp_path), external=source, secret="secret-value")
    text = render_diagnostics(report)
    assert "第 2–3 行" in report.groups[0].first
    assert "长剑" in text and "末段" in text and "personal" not in text and "secret-value" not in text


def test_head_and_tail_do_not_splice_partial_lines_or_drop_aligned_first_line(tmp_path, monkeypatch):
    source = tmp_path / "huge.log"
    monkeypatch.setattr(log_files, "MAX_DIAGNOSTIC_BYTES", 128)
    tail = b"ERROR aligned\n".ljust(64, b"x")
    source.write_bytes(b"ERROR first\n" + b"A"*64 + b"\nERROR middle\n" + tail)
    text = render_diagnostics(collect_diagnostics(OperationLog(tmp_path), external=source))
    assert "ERROR first" in text and "ERROR aligned" in text and "ERROR middle" not in text
    assert "尾段第 1 行" in text and "仅分析首尾" in text
    source.write_bytes(b"ERROR first\n" + b"A"*64 + b"continued-" + tail)
    assert "ERROR aligned" not in render_diagnostics(collect_diagnostics(OperationLog(tmp_path), external=source))


def test_exact_wins_over_basename_and_paths_never_leave_scanned_root(tmp_path, mods):
    expected = EON.casefold()
    place(mods[0], EON.replace("shade/shade_A", "other/other_A"))
    place(mods[1], EON)
    (tmp_path / "secret.txt").write_bytes(b"sensitive")
    notes = []
    result = locate_resources(
        {expected, "../secret.txt", "monsters/../../secret.txt", "C:/secret.txt"},
        tuple(mods[:2]), notes, lambda: False,
    )
    assert list(result) == [expected] and not notes
    assert len(result[expected]) == 1 and result[expected][0].mod == mods[1]
    assert result[expected][0].exact
    assert not locate_resources({expected}, tuple(mods), notes, lambda: True)


def test_empty_cancelled_or_giant_line(tmp_path, monkeypatch):
    path = tmp_path / "game.log"
    path.write_bytes(b"")
    ops = OperationLog(tmp_path)
    assert not collect_diagnostics(ops, external=path).groups
    monkeypatch.setattr(log_files, "MAX_LINE", 80)
    path.write_bytes(b"ERROR " + b"x"*300_000 + b"\nFATAL end")
    notes = []
    assert not [line for _, lines in log_files.log_sections(path, notes, lambda: True) for line in lines]
    result = render_diagnostics(collect_diagnostics(ops, external=path))
    assert "FATAL end" in result and "长行截断" in result


def test_recent_log_group_navigation_and_stale_read(qtbot, tmp_path, monkeypatch):
    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "game_locations", lambda: (tmp_path,))
    dialog = LogDiagnosisDialog(window)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.read_recent()
    assert "未找到" in dialog.status.text() and not dialog.copy_button.isEnabled()
    log = tmp_path / "app.log"
    log.write_text(
        f"ERROR Could not open EON file '{EON}'\n"
        "ERROR Couldn't find bone: fxdot\nERROR Couldn't find bone: fxdot\nWARNING minor",
        encoding="utf-8",
    )
    dialog.recent_button.click()
    qtbot.waitUntil(lambda: dialog.reader.active is None)
    assert dialog.groups.count() == 4 and dialog.groups.isVisible()
    text = dialog.preview.toPlainText()
    assert "shade_a.art.darkest" in dialog.groups.itemText(1)
    assert "找不到骨骼 · fxdot" in dialog.groups.itemText(2)
    dialog.groups.setCurrentIndex(2)
    assert dialog.preview.textCursor().block().text() == "ERROR · 2 次"
    assert len(dialog.preview.extraSelections()) == 1
    assert not dialog.jump_button.isEnabled() and text == dialog.preview.toPlainText()
    dialog.groups.setCurrentIndex(0)
    assert dialog.preview.textCursor().position() == 0
    assert not dialog.preview.extraSelections()
    dialog.read_recent()
    dialog.generate(TextLog("latest", "ERROR replacement"))
    qtbot.waitUntil(lambda: dialog.reader.active is None)
    assert "replacement" in dialog.preview.toPlainText() and dialog.groups.isHidden()
    stale = collect_diagnostics(window.operations, external=log)
    dialog.display_result(("old-profile", window.scan_result, stale, render_preview(stale)))
    assert "已变化" in dialog.status.text() and not dialog.export_button.isEnabled()
    dialog.generate(tmp_path / "missing.log")
    assert "无法读取" in dialog.status.text() and not dialog.copy_button.isEnabled()


def test_inactive_source_is_selected_and_jumpable_without_touching_the_combo(qtbot, tmp_path, mods):
    place(mods[0], EON)
    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window)
    window.on_scan_completed(Discovery(), ScanResult(mods=[mods[0]]))
    dialog = LogDiagnosisDialog(window)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.generate(TextLog("review", f"ERROR Could not open EON file '{EON}'"))
    qtbot.waitUntil(lambda: dialog.reader.active is None)
    assert dialog.related.currentData() == "library:" + mods[0].key
    assert dialog.jump_button.isEnabled()
    dialog.jump_button.click()
    assert window._detail_target.side == "library" and window._detail_target.identity == mods[0].key
