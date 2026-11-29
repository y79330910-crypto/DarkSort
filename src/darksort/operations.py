from __future__ import annotations

import json
import logging
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from time import monotonic
from traceback import extract_tb
from uuid import uuid4

from darksort import __version__
from darksort.redaction import redact

LOG_BYTES = 1024 * 1024
LOG_BACKUPS = 2
RECORD_BYTES = 8 * 1024
EVENT_VERSION = 1


@dataclass(frozen=True)
class Operation:
    op_id: str
    trace_id: str
    parent_id: str | None
    name: str
    source: str
    started_at: float
    tool_version: int | None


class _OperationHandler(RotatingFileHandler):
    def handleError(self, record):
        raise


class OperationLog:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "operations.jsonl"
        self._lock = Lock()

    def start(
        self, name: str, source: str, *, parent: Operation | None = None, version: int | None = None,
    ) -> Operation:
        op_id = uuid4().hex[:16]
        operation = Operation(
            op_id, parent.trace_id if parent else op_id, parent.op_id if parent else None,
            name, source, monotonic(), version,
        )
        self.record(operation, "started")
        return operation

    def record(
        self, operation: Operation, status: str, *, code: str = "",
        error: BaseException | None = None, secret: str = "",
    ) -> None:
        try:
            event = {
                "version": EVENT_VERSION,
                "app_version": __version__,
                "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "op_id": operation.op_id,
                "trace_id": operation.trace_id,
                "parent_id": operation.parent_id,
                "name": operation.name,
                "source": operation.source,
                "tool_version": operation.tool_version,
                "status": status,
            }
            if status != "started":
                event["elapsed_ms"] = round((monotonic() - operation.started_at) * 1000)
            if code:
                event["code"] = code
            if error is not None:
                event["error_type"] = type(error).__name__
                event["message"] = self._clean(str(error), secret)[:600]
                event["frames"] = [
                    self._clean(f"{Path(frame.filename).name}:{frame.lineno} {frame.name}", secret)[:140]
                    for frame in extract_tb(error.__traceback__, limit=-8)
                ]
            self._write(event)
        except Exception:
            # Diagnostic failures must stay outside the operation and its exception handling.
            return

    def failure(self, name: str, source: str, error: BaseException, *, code: str) -> Operation:
        operation = self.start(name, source)
        self.record(operation, "failed", code=code, error=error)
        return operation

    def _clean(self, text: str, secret: str) -> str:
        return redact(text.replace(str(self.path.parent), "<数据目录>"), secret)

    def _write(self, event: dict) -> None:
        payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        if len(payload.encode("utf-8")) >= RECORD_BYTES:
            return
        with self._lock:
            handler = _OperationHandler(
                self.path, maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8", delay=True,
            )
            try:
                record = logging.LogRecord("darksort.operations", logging.INFO, "", 0, payload, (), None)
                handler.handle(record)
            finally:
                handler.close()

    def paths(self) -> tuple[Path, ...]:
        return tuple(
            self.path.with_name(f"{self.path.name}.{index}") for index in range(LOG_BACKUPS, 0, -1)
        ) + (self.path,)

    def read(self, *, limit: int = 200) -> tuple[list[dict], tuple[str, ...]]:
        events = deque(maxlen=limit)
        warnings = []
        with self._lock:
            for path in self.paths():
                try:
                    with path.open("rb") as stream:
                        start = max(0, stream.seek(0, 2) - LOG_BYTES)
                        stream.seek(start)
                        raw = stream.read(LOG_BYTES)
                except FileNotFoundError:
                    continue
                except OSError:
                    warnings.append(f"无法读取 {path.name}。")
                    continue
                if start:
                    raw = raw.partition(b"\n")[2]
                for line in raw.splitlines():
                    try:
                        event = json.loads(line)
                        if isinstance(event, dict) and event.get("version") == EVENT_VERSION:
                            events.append(event)
                    except (ValueError, RecursionError):
                        continue
        return list(events), tuple(warnings)

    def clear(self) -> tuple[str, ...]:
        failures = []
        with self._lock:
            for path in self.paths():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    failures.append(path.name)
        return tuple(failures)


def format_operation(event: dict, *, secret: str = "") -> str:
    def field(name: str) -> str:
        value = event.get(name)
        return redact(str(value), secret)[:600] if type(value) in (str, int) else ""

    title = f"{field('time')}  {field('name')}  {field('status')}"
    identity = f"操作 {field('op_id')} · 追踪 {field('trace_id')}"
    if parent := field("parent_id"):
        identity += f" · 上级 {parent}"
    details = " · ".join(value for value in (
        field("source"), f"{field('elapsed_ms')} ms" if field("elapsed_ms") else "",
        field("code"), field("error_type"), field("message"),
    ) if value)
    frames = event.get("frames")
    lines = (
        [redact(frame, secret)[:140] for frame in frames[:8] if isinstance(frame, str)]
        if isinstance(frames, list) else []
    )
    return "\n".join(line for line in (title, identity, details, *lines) if line)
