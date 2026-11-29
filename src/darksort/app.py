from __future__ import annotations

import argparse
import logging
import sys
import tempfile
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, QLockFile, QTimer, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from darksort import __version__
from darksort.operations import LOG_BACKUPS, LOG_BYTES, OperationLog
from darksort.storage import default_data_dir
from darksort.ui.main_window import MainWindow
from darksort.ui.theme import apply_theme
from darksort.ui.updates import UpdateController
from darksort.updates import apply_staged_update, forward_to_active, packaged


def report_update_ready(marker: Path) -> None:
    # The installer supplies a new, private temporary directory for this acknowledgement.
    if (marker.name == "ready" and marker.parent.name.startswith("darksort-update-start-")
            and marker.parent.parent.resolve() == Path(tempfile.gettempdir()).resolve()):
        with marker.open("x", encoding="ascii") as stream:
            stream.write(__version__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="DarkSort · 暗黑地牢 Mod 配置管理",
        epilog="界面无法打开时，可用 --diagnostic-report <文件> 导出脱敏日志。",
    )
    parser.add_argument("--data-dir", type=Path, help="使用独立数据目录（测试与便携部署）")
    parser.add_argument("--no-auto-scan", action="store_true", help="启动时不自动扫描")
    parser.add_argument("--apply-update", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--update-ready", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--update-error", help=argparse.SUPPRESS)
    parser.add_argument("--update-probe", action="store_true", help=argparse.SUPPRESS)
    arguments = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(arguments)
    data_dir = (args.data_dir or default_data_dir()).expanduser().resolve()
    if args.apply_update:
        folder, pid = args.apply_update
        if not packaged() or not pid.isascii() or not pid.isdecimal() or not 0 < int(pid) < 2**32:
            return 1
        return apply_staged_update(Path(sys.executable), folder, int(pid), data_dir, no_auto_scan=args.no_auto_scan)
    if packaged() and not args.update_probe and forward_to_active(Path(sys.executable), arguments, __version__):
        return 0
    return run_app(args, data_dir)


def configure_log(data_dir: Path) -> RotatingFileHandler | None:
    try:
        handler = RotatingFileHandler(
            data_dir / "darksort.log", maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS,
            encoding="utf-8", delay=True,
        )
        logging.basicConfig(
            level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s",
        )
        return handler
    except Exception:
        return None


def run_app(args: argparse.Namespace, data_dir: Path) -> int:
    operations = OperationLog(data_dir)
    app = window = handler = None
    previous_hook, previous_thread_hook = sys.excepthook, threading.excepthook

    def report_exception(kind, error, traceback):
        if not isinstance(error, Exception):
            previous_hook(kind, error, traceback)
            return
        on_main_thread = threading.current_thread() is threading.main_thread()
        operation = operations.failure(
            "app.unhandled", "ui" if on_main_thread else "worker", error, code="APP_UNHANDLED",
        )
        if window and on_main_thread and not args.update_probe:
            QMessageBox.critical(
                window, "操作失败",
                f"操作意外终止。可在「工具 → 操作记录」查看。\n操作编号：{operation.op_id}",
            )

    def report_thread_exception(info):
        if isinstance(info.exc_value, Exception):
            operations.failure("thread.unhandled", "worker", info.exc_value, code="THREAD_UNHANDLED")
        else:
            previous_thread_hook(info)

    sys.excepthook, threading.excepthook = report_exception, report_thread_exception
    try:
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            app = QApplication(sys.argv[:1])
            lock = QLockFile(str(data_dir / "darksort.lock"))
            if not lock.tryLock(0):
                if not args.update_probe and not args.update_ready:
                    QMessageBox.information(
                        None, "DarkSort 已在运行", "此数据目录已被另一个 DarkSort 使用。"
                    )
                return 1
            handler = configure_log(data_dir)
            app.setApplicationName("DarkSort")
            app.setOrganizationName("DarkSort")
            QLocale.setDefault(QLocale("zh_CN"))
            translator = QTranslator(app)
            translator.load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
            app.installTranslator(translator)
            apply_theme(app)
            window = MainWindow(
                data_dir, auto_scan=not (args.no_auto_scan or args.update_probe), operations=operations,
            )
            if args.update_probe:
                app.processEvents()
                return 0
            window.updates = UpdateController(window, no_auto_scan=args.no_auto_scan)
            app.aboutToQuit.connect(window.updates.close)
            window.show()
            try:
                logging.info("DarkSort started; data directory: %s", data_dir)
            except Exception:
                pass
            if args.update_ready:
                QTimer.singleShot(0, window, lambda: report_update_ready(args.update_ready))
            elif args.update_error:
                QTimer.singleShot(0, window, lambda: QMessageBox.warning(window, "已恢复旧版", args.update_error))
            else:
                window.updates.start()
        except Exception as exc:
            operation = operations.failure("app.startup", "startup", exc, code="APP_STARTUP_FAILED")
            if app is not None and not args.update_probe and not args.update_ready:
                QMessageBox.critical(
                    None, "DarkSort 启动失败",
                    f"无法启动 DarkSort。\n{exc}\n\n操作编号：{operation.op_id}",
                )
            return 1
        return app.exec()
    finally:
        sys.excepthook, threading.excepthook = previous_hook, previous_thread_hook
        if handler:
            logging.getLogger().removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
