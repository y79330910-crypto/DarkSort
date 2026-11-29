import logging
from pathlib import Path

from PySide6.QtCore import QThread, Signal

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
