import sys
import threading
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from darksort import app
from darksort.ai_client import AIProvider
from darksort.classification import classify_mod
from darksort.models import Profile, ProfileEntry, ResolvedEntry, ScanResult
from darksort.operations import OperationLog, format_operation
from darksort.scanning.discovery import Discovery
from darksort.tool_runtime import PLAN_READ, LookupContext, SortContext, core_tools
from darksort.ui.ai_dialogs import AIRequest
from darksort.ui.main_window import MainWindow
from darksort.ui.operations import OperationLogDialog


def test_version_permissions_and_parameters_for_core_tools(tmp_path, mods):
    operations = OperationLog(tmp_path)
    registry = core_tools(operations)
    entries = [ProfileEntry.from_mod(mod) for mod in mods]
    rows = [ResolvedEntry(entry, mod) for entry, mod in zip(entries, mods, strict=True)]
    classes = {mod.key: classify_mod(mod) for mod in mods}
    profile = Profile("profile", "测试", entries)
    context = LookupContext(rows, classes)
    neutral = {"source": "test", "context": context}

    denied = registry.invoke("plan.lookup", {"question": "#1"}, permissions=set(), **neutral)
    invalid = registry.invoke(
        "plan.lookup", {"question": "#1", "path": "example.log"}, permissions={PLAN_READ},
        **neutral,
    )
    unknown = registry.invoke(
        "plan.lookup", {"question": "#1"}, version=2, permissions={PLAN_READ}, **neutral,
    )
    result = registry.invoke("plan.lookup", {"question": "#1"}, permissions={PLAN_READ}, **neutral)
    sorted_result = registry.invoke(
        "plan.sort.preview", {"rules_only": True}, context=SortContext(profile, rows, classes, {}),
        permissions={PLAN_READ}, source="test",
    )

    assert denied.code == "TOOL_DENIED"
    assert invalid.code == "TOOL_INVALID_ARGUMENTS"
    assert unknown.code == "TOOL_UNKNOWN"
    assert result.succeeded and result.value.focus == entries[0].id
    assert sorted_result.succeeded and tuple(entries) == sorted_result.value.entries
    assert profile.entries == entries
    events, warnings = operations.read()
    assert not warnings
    assert events[-1]["tool_version"] == 1
    assert events[-1]["op_id"] == sorted_result.operation.op_id
    assert "example.log" not in operations.path.read_text(encoding="utf-8")


def test_unwritable_operation_log_does_not_stop_core_tool(tmp_path):
    operations = OperationLog(tmp_path)
    operations.path.mkdir()
    result = core_tools(operations).invoke(
        "plan.lookup", {"question": "计划里有哪些 Mod？"},
        context=LookupContext([], {}), permissions={PLAN_READ}, source="test",
    )
    assert result.succeeded
    assert operations.read()[1]


def test_scan_and_queued_conflict_check_share_a_trace(qtbot, tmp_path, mods, monkeypatch):
    window = MainWindow(tmp_path, auto_scan=False)
    qtbot.addWidget(window, before_close_func=lambda _: setattr(window, "maybe_save", lambda: True))
    window.profile.entries = [ProfileEntry.from_mod(mods[0])]
    Path(mods[0].path).mkdir(parents=True)
    monkeypatch.setattr("darksort.ui.worker.discover", lambda _: Discovery())
    monkeypatch.setattr("darksort.ui.worker.scan", lambda *_args, **_kwargs: ScanResult(mods=mods))

    window.start_scan()
    qtbot.waitUntil(lambda: window.file_report is not None and window.file_worker is None)
    events, _ = window.operations.read()
    scan = next(e for e in events if e["name"] == "mods.scan" and e["status"] == "succeeded")
    check = next(e for e in events if e["name"] == "conflicts.check" and e["status"] == "succeeded")
    assert check["op_id"] != scan["op_id"]
    assert check["parent_id"] == scan["op_id"]
    assert check["trace_id"] == scan["trace_id"]


def test_global_thread_and_startup_exceptions_have_tracebacks(qapp, tmp_path, monkeypatch):
    saved_hooks = (sys.excepthook, threading.excepthook)

    def fail_thread():
        raise RuntimeError("测试后台异常")

    def fail_startup(*_args, **_kwargs):
        try:
            raise ValueError("测试全局异常")
        except ValueError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
        thread = threading.Thread(target=fail_thread)
        thread.start()
        thread.join()
        raise OSError("测试启动异常")

    monkeypatch.setattr(app, "QApplication", lambda _: qapp)
    monkeypatch.setattr(app, "MainWindow", fail_startup)
    args = SimpleNamespace(update_probe=True, update_ready=None, no_auto_scan=True)
    assert app.run_app(args, tmp_path) == 1
    assert (sys.excepthook, threading.excepthook) == saved_hooks
    events, _ = OperationLog(tmp_path).read()
    assert {e["code"] for e in events if e["status"] == "failed"} == {
        "APP_UNHANDLED", "THREAD_UNHANDLED", "APP_STARTUP_FAILED",
    }
    assert all(e["frames"] for e in events if e["status"] == "failed")


def test_caught_ai_worker_exception_has_an_operation_number(qtbot, tmp_path, monkeypatch):
    operations = OperationLog(tmp_path)
    job = AIRequest(None, operations)
    secret = "private-test-value"

    def fail_request(*_args, **_kwargs):
        raise RuntimeError(f"Unexpected failure with {secret}")

    monkeypatch.setattr("darksort.ui.ai_dialogs.request_chat", fail_request)
    provider = AIProvider.from_input("https://example.invalid/v1", "test", secret)
    with qtbot.waitSignal(job.failed) as failure:
        job.start(provider, "test", (("user", "test"),))
    events, _ = operations.read()
    event = events[-1]
    assert event["code"] == "AI_UNEXPECTED"
    assert event["op_id"] in failure.args[0]
    assert event["frames"]
    assert secret not in operations.path.read_text(encoding="utf-8")


def test_operation_dialog_copies_redacted_records_and_clears_only_operations(
    qtbot, tmp_path, monkeypatch,
):
    operations = OperationLog(tmp_path)
    op = operations.start("test.failure", "test")
    secret = "example-private-credential"
    try:
        raise ValueError(f"Authorization: Bearer {secret}")
    except ValueError as exc:
        operations.record(op, "failed", code="TEST_FAILED", error=exc, secret=secret)
    other_file = tmp_path / "darksort.log"
    other_file.write_text("保留", encoding="utf-8")
    backup = operations.paths()[-2]
    backup.write_text(operations.path.read_text(encoding="utf-8"), encoding="utf-8")
    dialog = OperationLogDialog(operations)
    qtbot.addWidget(dialog)
    dialog.copy_records()
    copied = QApplication.clipboard().text()
    assert op.op_id in copied and "TEST_FAILED" in copied and secret not in copied
    assert secret not in format_operation(operations.read()[0][-1])
    monkeypatch.setattr("darksort.ui.operations.confirmation_dialog", lambda *_: False)
    dialog.clear_records()
    assert operations.path.exists()
    monkeypatch.setattr("darksort.ui.operations.confirmation_dialog", lambda *_: True)
    dialog.clear_records()
    assert not any(path.exists() for path in operations.paths())
    assert other_file.read_text(encoding="utf-8") == "保留"
