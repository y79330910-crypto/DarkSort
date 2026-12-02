import logging
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QRunnable, Qt, QThread, QThreadPool, Signal, Slot

from darksort.operations import OperationLog
from darksort.scanning.discovery import discover
from darksort.scanning.scanner import scan
from darksort.settings import Settings


class ScanWorker(QThread):
    progress = Signal(int, int, str)
    completed = Signal(object, object)
    failed = Signal(str)

    def __init__(
        self, settings: Settings, cache_path: Path, *, operations: OperationLog, refresh=False,
        parent=None,
    ):
        super().__init__(parent)
        self.settings = settings
        self.cache_path = cache_path
        self.refresh = refresh
        self.operations = operations
        self.operation = None

    def run(self) -> None:
        self.operation = operation = self.operations.start("mods.scan", "worker")
        try:
            discovery = discover(self.settings)
            if self.isInterruptionRequested():
                self.operations.record(operation, "cancelled")
                return
            result = scan(
                discovery.roots,
                self.cache_path,
                excluded_paths=self.settings.excluded_paths,
                progress=self.progress.emit,
                cancelled=self.isInterruptionRequested,
                refresh=self.refresh,
            )
            result.issues[:0] = discovery.issues
        except Exception as exc:
            self.operations.record(operation, "failed", code="SCAN_FAILED", error=exc)
            try:
                logging.error("Scan failed; operation %s", operation.op_id)
            except Exception:
                pass
            self.failed.emit(f"{exc}\n操作编号：{operation.op_id}")
            return
        self.operations.record(operation, "cancelled" if result.cancelled else "succeeded")
        self.completed.emit(discovery, result)


class ReadSignals(QObject):
    done = Signal(object, object, str)


class ReadJob(QRunnable):
    def __init__(self, read):
        super().__init__()
        self.read = read
        self.cancelled = Event()
        self.signals = ReadSignals()

    def run(self):
        result, failure = None, ""
        try:
            if not self.cancelled.is_set():
                result = self.read(self.cancelled.is_set)
        except (OSError, ValueError, RuntimeError) as exc:
            failure = str(exc) or type(exc).__name__
        except Exception:
            logging.exception("Background read failed")
            failure = "读取本地资源时发生内部错误"
        if self.cancelled.is_set():
            result = None
        try:
            self.signals.done.emit(self, result, failure)
        except RuntimeError:
            # Qt can tear down the signal object while the application exits.
            pass


class LatestRead(QObject):
    """Keep one running read and coalesce subsequent requests to the newest one."""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.active = None
        self.pending = None

    def submit(self, read):
        self.cancel()
        self.pending = read
        self.advance()

    def cancel(self):
        self.pending = None
        if self.active is not None:
            self.active.cancelled.set()

    def advance(self):
        if self.active is not None or self.pending is None:
            return
        self.active = job = ReadJob(self.pending)
        self.pending = None
        job.signals.done.connect(self.finish, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    @Slot(object, object, str)
    def finish(self, job, result, failure):
        self.active = None
        if not job.cancelled.is_set():
            if failure:
                self.failed.emit(failure)
            else:
                self.completed.emit(result)
        self.advance()
