import subprocess
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from darksort.conflicts import Conflict, ConflictReport, FileStatus, Provider
from darksort.log_diagnosis import TextLog, collect_diagnostics, render_diagnostics
from darksort.log_files import MAX_LOG_FILE_BYTES, load_log
from darksort.models import ProfileEntry, ResolvedEntry
from darksort.operations import OperationLog
from darksort.ui.log_diagnosis import LogDiagnosisDialog
from darksort.ui.main_window import MainWindow

FIXTURES = Path(__file__).parent / "fixtures" / "log_diagnosis"
RESOURCE = "heroes/crusader/skill2.info.darkest"


def test_game_log_uses_distinct_ids_and_resources_and_keeps_rare_fatal(tmp_path, mods):
    entries = tuple(ResolvedEntry(ProfileEntry.from_mod(mod), mod) for mod in mods)
    conflict = Conflict(RESOURCE, (Provider(1, mods[0], RESOURCE, None, True),), FileStatus.MISSING)
    text, clipped = load_log(FIXTURES / "game-errors.txt")
    report = collect_diagnostics(
        OperationLog(tmp_path), external=TextLog("game-errors.txt", text, clipped), rows=entries,
        conflicts=ConflictReport(conflicts=(conflict,)), profile_name="证据测试",
    )
    assert [(group.level, group.count) for group in report.groups] == [
        ("FATAL", 1), ("ERROR", 2), ("ERROR", 1), ("ERROR", 1), ("WARNING", 1),
    ]
    repeated = report.groups[1]
    assert "第 1–2 行" in repeated.first and "第 3–4 行" in repeated.last
    assert repeated.evidence[1].status == "confirmed"
    assert repeated.evidence[1].related_mods == ((entries[0].entry.id, mods[0].name),)
    assert repeated.evidence[2].resource == RESOURCE
    assert repeated.evidence[2].status == "confirmed"
    assert report.groups[-1].evidence[1].status == "candidate"
    rendered = render_diagnostics(report)
    assert "独立的启动异常" in rendered and "预计覆盖" not in rendered
    assert "核对对应 Mod 的安装清单和磁盘文件。" in rendered
    assert "fake-fixture-secret" not in rendered and "Private Files" not in rendered
    assert all(
        item.evidence_id in rendered for group in report.groups for item in group.evidence
    )
    assert not (tmp_path / "operations.jsonl").exists()


def test_tail_numbers_and_encoding_preserve_log_source(tmp_path):
    path = tmp_path / "utf16.txt"
    path.write_text(("INFO 长日志\n" * MAX_LOG_FILE_BYTES) + "ERROR 尾部故障\n", encoding="utf-16")
    content, clipped = load_log(path)
    report = collect_diagnostics(
        OperationLog(tmp_path), external=TextLog(path.name, content, clipped),
    )
    assert clipped
    assert "尾段第" in report.groups[0].first
    assert "尾部故障" in render_diagnostics(report)


def test_app_log_rotation_and_unfinished_operation_line(tmp_path):
    ops = OperationLog(tmp_path)
    ops.path.write_bytes((FIXTURES / "operations.jsonl").read_bytes())
    (tmp_path / "darksort.log.1").write_text(
        "2026-01-01 10:10:00,000 ERROR resource check failed\n", encoding="utf-8",
    )
    (tmp_path / "darksort.log").write_text(
        "2026-01-01 10:10:01,000 ERROR resource check failed\n"
        "2026-01-01 10:10:01,001 ERROR Scan failed; operation 0123456789abcdef\n",
        encoding="utf-8",
    )
    report = collect_diagnostics(ops)
    assert [(g.level, g.count) for g in report.groups] == [("FATAL", 1), ("ERROR", 2)]
    evidence = report.groups[0].evidence[0]
    assert evidence.operation_id == "0123456789abcdef"
    assert evidence.trace_id == "0abc0abc0abc0abc"
    assert "darksort.log.1" in report.groups[1].first
    assert "fake-fixture-password" not in render_diagnostics(report)


def test_operation_writer_keeps_only_current_and_two_backups(tmp_path, monkeypatch):
    monkeypatch.setattr("darksort.operations.LOG_BYTES", 1024)
    ops = OperationLog(tmp_path)
    for _ in range(30):
        last = ops.start("test.rotation", "test")
        ops.record(last, "succeeded")
    assert {path.name for path in tmp_path.iterdir()} == {path.name for path in ops.paths()}
    assert all(path.stat().st_size <= 1024 for path in ops.paths())
    assert ops.read()[0][-1]["op_id"] == last.op_id


def test_diagnostic_dialog_exports_preview_and_recovers_after_failure(
    qtbot, tmp_path, monkeypatch,
):
    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window)
    input_file = FIXTURES / "game-errors.txt"
    monkeypatch.setattr(
        "darksort.ui.log_diagnosis.QFileDialog.getOpenFileName", lambda *_: (str(input_file), ""),
    )
    dialog = LogDiagnosisDialog(window)
    qtbot.addWidget(dialog)
    dialog.open_log()
    expected = dialog.preview.toPlainText()
    assert "独立的启动异常" in expected
    dialog.copy_report()
    assert QApplication.clipboard().text() == expected
    output = tmp_path / "report.txt"
    monkeypatch.setattr(
        "darksort.ui.log_diagnosis.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (str(output), ""),
    )
    dialog.export_report()
    assert output.read_text(encoding="utf-8") == expected
    output.write_text("原内容", encoding="utf-8")
    dialog.export_report()
    assert output.read_text(encoding="utf-8") == "原内容"

    def fail(*_args, **_kwargs):
        raise RuntimeError("test diagnostics failure")

    with monkeypatch.context() as patcher:
        patcher.setattr("darksort.ui.log_diagnosis.collect_diagnostics", fail)
        dialog.read_application_log()
        assert "操作编号" in dialog.status.text() and not dialog.export_button.isEnabled()
        assert window.profile.name
        window.render_lists()
    dialog.open_log()
    assert dialog.export_button.isEnabled() and dialog.preview.toPlainText() == expected


def test_headless_report_can_run_when_qt_import_fails_and_preserves_existing_output(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252:strict")
    guard = '''
import sys
class BlockQt:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'PySide6':
            raise ImportError("test startup without Qt")
sys.meta_path.insert(0, BlockQt())
from darksort.cli import main
raise SystemExit(main())
'''
    args = [sys.executable, "-B", "-c", guard, "--data-dir", str(tmp_path)]
    failed_startup = subprocess.run(args, capture_output=True, timeout=20)
    assert failed_startup.returncode != 0
    output = tmp_path / "report.txt"
    export = subprocess.run(
        [*args, "--diagnostic-report", str(output)], capture_output=True, timeout=20,
    )
    assert export.returncode == 0, export.stderr
    assert b"Exported the redacted DarkSort diagnostic report." in export.stdout
    report = output.read_text(encoding="utf-8")
    assert "APP_IMPORT_FAILED" in report and "test startup without Qt" in report
    assert "本次未提供当前方案证据" in report
    retry = subprocess.run(
        [*args, "--diagnostic-report", str(output)], capture_output=True, timeout=20,
    )
    assert retry.returncode == 1
    assert b"The report already exists." in retry.stderr
    assert output.read_text(encoding="utf-8") == report
