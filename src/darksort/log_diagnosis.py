from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from darksort import __version__
from darksort.conflicts import ConflictReport, FileStatus
from darksort.log_files import MAX_LOG_FILE_BYTES, load_log
from darksort.models import ResolvedEntry
from darksort.operations import LOG_BACKUPS, OperationLog
from darksort.redaction import redact_diagnostic_text as _safe
from darksort.scanning.content import RESOURCE_ROOTS

REPORT_VERSION = 1
MAX_GROUPS = 20
MAX_REPORT_BYTES = 64_000
LEVELS = {"FATAL": 0, "ERROR": 1, "WARNING": 2, "UNKNOWN": 3, "INFO": 4, "DEBUG": 5}
TIMESTAMP = re.compile(r"^\[?((?:\d{4}-\d\d-\d\d[T ])?\d\d:\d\d:\d\d(?:[.,]\d+)?)\]?\s*")
SEVERITY = re.compile(
    r"^\[?(CRITICAL|FATAL|ERROR|EXCEPTION|WARN(?:ING)?|INFO|DEBUG|警告|错误|致命)\b\]?\s*[:：-]?\s*",
    re.I,
)
LEVEL_ALIASES = {
    "CRITICAL": "FATAL", "EXCEPTION": "ERROR", "WARN": "WARNING",
    "警告": "WARNING", "错误": "ERROR", "致命": "FATAL",
}
TRACE_START = re.compile(r"^(?:Traceback \(most recent|Assert(?:ion)?\s+failed\b)", re.I)
CONTINUATION = re.compile(r"^\s+|^(?:at |File |Function:|Expression:|\w+(?:Error|Exception):)", re.I)
STACK = re.compile(r'File ["\']([^"\']+)["\'], line (\d+)(?:, in (.+))?')
VOLATILE = re.compile(r"0x[0-9a-f]+\b|\b((?:pid|tid|thread)\s*[=:]?\s*)\d+\b", re.I)
WORKSHOP = re.compile(
    r"(?:\bworkshop(?:[ _-]*id)?[ \t:=#]+|\bworkshop[/\\]content[/\\]262060[/\\])(\d{1,20})(?!\d)",
    re.I,
)
FILE_SUFFIX = r"(?:darkest|xml|json|png|atlas|loc2?|wav|bank|txt)"
RESOURCE = re.compile(
    r"\b((?:" + "|".join(re.escape(root) for root in sorted(RESOURCE_ROOTS)) +
    r")[\\/][^\n\r:;'\"<>|\[\]]{1,220}?\." + FILE_SUFFIX + r")\b", re.I,
)
FILENAME = re.compile(r"\b[\w.-]+\." + FILE_SUFFIX + r"\b", re.I)
OP_REFERENCE = re.compile(r"\b(?:operation|操作编号)\s*[:：]?\s*([a-f0-9]{16})\b", re.I)
QUOTED_NAME = re.compile(r"""["'“「]([^"'”」\n]{2,110})["'”」]""")
STATUS_LABELS = {
    "observed": "日志记录", "confirmed": "本机已查到",
    "candidate": "候选", "unverified": "待核实",
}
RESOURCE_ADVICE = {
    FileStatus.MISSING: "核对对应 Mod 的安装清单和磁盘文件。",
    FileStatus.OVERWRITE: "在冲突排查中比较各提供者和当前优先级。",
    FileStatus.ADDITIVE: "检查各提供者的资源定义和叠加方式。",
    FileStatus.UNKNOWN: "打开冲突详情，核实使用的是哪份资源。",
}


@dataclass(frozen=True)
class TextLog:
    name: str
    text: str
    clipped: bool = False


@dataclass(frozen=True)
class DiagnosticEvidence:
    evidence_id: str
    source: str
    scope: str
    status: Literal["observed", "confirmed", "candidate", "unverified"]
    summary: str
    operation_id: str = ""
    trace_id: str = ""
    related_mods: tuple[tuple[str, str], ...] = ()
    resource: str = ""
    advice: str = ""


@dataclass(frozen=True)
class DiagnosticGroup:
    level: str
    count: int
    first: str
    last: str
    evidence: tuple[DiagnosticEvidence, ...]


@dataclass(frozen=True)
class DiagnosticReport:
    groups: tuple[DiagnosticGroup, ...]
    notes: tuple[str, ...]
    omitted_groups: int


@dataclass(frozen=True)
class _Record:
    origin: str
    location: str
    level: str
    message: str
    details: str
    frame: str
    workshop_ids: tuple[str, ...]
    resources: tuple[str, ...]
    filenames: tuple[str, ...]
    operation_id: str = ""
    trace_id: str = ""

    @property
    def fingerprint(self) -> tuple:
        message = " ".join(VOLATILE.sub(r"\1<编号>", self.message).casefold().split())
        return self.origin, self.level, message, self.frame, self.workshop_ids, self.resources


def _path_key(path: str) -> str:
    return path.replace("\\", "/").casefold()


def _bounded_text(log: TextLog) -> TextLog:
    tail = log.text[-MAX_LOG_FILE_BYTES:]
    encoded = tail.encode("utf-8", errors="replace")
    clipped = len(tail) < len(log.text) or len(encoded) > MAX_LOG_FILE_BYTES
    if clipped:
        tail = encoded[-MAX_LOG_FILE_BYTES:].decode("utf-8", errors="ignore")
        if "\n" in tail:
            tail = tail.partition("\n")[2]
    return replace(log, text=tail, clipped=clipped or log.clipped)


def _record(origin, location, level, message, lines, secret, *, op_id="", trace_id="") -> _Record:
    raw = "\n".join(lines)
    match = list(STACK.finditer(raw))
    frame = ""
    if match:
        file, line, function = match[-1].groups()
        frame = f"{_path_key(file).rsplit('/', 1)[-1]}:{line} {function or ''}"
    else:
        frame = next((line.strip() for line in lines if line.lstrip().startswith(("at ", "Function:"))), "")
    return _Record(
        origin, location, level, _safe(message, secret)[:500], _safe(raw, secret)[:850],
        _safe(frame, secret)[:140],
        tuple(dict.fromkeys(WORKSHOP.findall(raw)))[:6],
        tuple(dict.fromkeys(map(_path_key, RESOURCE.findall(raw))))[:6],
        tuple(dict.fromkeys(name.casefold() for name in FILENAME.findall(raw)))[:6],
        op_id, trace_id,
    )


def _parse_text(log: TextLog, secret: str, *, origin: str = ""):
    label = _safe(log.name, secret)[:100]
    prefix = "尾段第" if log.clipped else "第"

    def current_record():
        interval = str(start) if start == end else f"{start}–{end}"
        op = OP_REFERENCE.search(header) if origin else None
        return _record(
            origin or label, f"{label} · {prefix} {interval} 行", level, header, lines, secret,
            op_id=op[1] if op else "",
        )

    lines, level, header, start, end = [], "UNKNOWN", "", 0, 0
    for number, line in enumerate(log.text.splitlines(), 1):
        if not line.strip():
            continue
        content = TIMESTAMP.sub("", line, count=1)
        severity = SEVERITY.match(content)
        if lines and not severity and CONTINUATION.match(line):
            if len(lines) < 9:
                lines.append(line)
            else:
                lines[-1] = line
            end = number
            continue
        if lines:
            yield current_record()
        start = end = number
        if severity:
            key = severity[1].upper()
            level = LEVEL_ALIASES.get(key, key)
            header = content[severity.end():]
        else:
            level = "ERROR" if TRACE_START.match(content) else "UNKNOWN"
            header = content
        lines = [line]
    if lines:
        yield current_record()


def _operation_records(events: list[dict], secret: str):
    for event in events:
        if event.get("status") != "failed":
            continue

        def field(key):
            value = event.get(key)
            return value if isinstance(value, str) else ""

        op_id, trace_id = (_safe(field(key), secret)[:60] for key in ("op_id", "trace_id"))
        title = " · ".join(_safe(field(key), secret)[:140] for key in ("name", "code", "error_type"))
        message = field("message")
        frames = event.get("frames")
        frame = frames[-1] if isinstance(frames, list) and frames and isinstance(frames[-1], str) else ""
        record = _record(
            "operations.jsonl", f"operations.jsonl · {_safe(field('time'), secret)[:40]}",
            "FATAL" if event.get("source") == "startup" else "ERROR",
            f"{title} {message}", [title, message, frame], secret, op_id=op_id, trace_id=trace_id,
        )
        yield replace(record, frame=_safe(frame, secret)[:140])


class _PlanEvidence:
    def __init__(self, rows, conflicts, scope: str, secret: str):
        self.scope = scope
        self.secret = secret
        self.workshop = defaultdict(list)
        self.installed = defaultdict(list)
        self.mod_names = defaultdict(list)
        self.resources = {}
        self.names = defaultdict(list)
        for row in rows:
            mod = row.mod
            link = (row.entry.id, _safe(mod.name if mod else row.entry.name, secret)[:110])
            self.mod_names[link[1].casefold()].append(link)
            if mod:
                self.installed[mod.key].append(link)
            workshop_id = mod.workshop_id if mod and mod.workshop_id else row.entry.workshop_id
            if workshop_id:
                self.workshop[workshop_id].append((link, mod is not None))
        if conflicts and not (conflicts.cancelled or conflicts.failed):
            for hit in conflicts.conflicts:
                key = _path_key(hit.path)
                self.resources[key] = hit
                self.names[key.rsplit("/", 1)[-1]].append(key)

    def find(self, record: _Record):
        for wid in record.workshop_ids[:3]:
            matches = self.workshop.get(wid, [])
            status = "confirmed" if len(matches) == 1 and matches[0][1] else "candidate" if matches else "unverified"
            yield DiagnosticEvidence(
                "", "当前方案 · Workshop 标识", self.scope, status,
                f"日志提到 Workshop {wid}，当前方案匹配 {len(matches)} 项。",
                record.operation_id, record.trace_id, tuple(link for link, _ in matches[:5]),
            )
        if not record.workshop_ids:
            names = tuple(dict.fromkeys(name.casefold() for name in QUOTED_NAME.findall(record.details)))
            named_mods = tuple(dict.fromkeys(
                link for name in names for link in self.mod_names.get(name, ())
            ))[:5]
            if named_mods:
                yield DiagnosticEvidence(
                    "", "当前方案 · 日志中的名称", self.scope, "candidate",
                    "日志中的名称与方案条目一致。",
                    record.operation_id, record.trace_id, named_mods,
                )
        keys = [path for path in record.resources if path in self.resources]
        by_filename = not keys
        if by_filename:
            keys = list(dict.fromkeys(path for name in record.filenames for path in self.names.get(name, ())))
        for key in keys[:3]:
            hit = self.resources[key]
            providers = hit.providers
            if hit.status == FileStatus.MISSING and not by_filename:
                providers = tuple(provider for provider in providers if provider.listed and provider.size is None)
            links = tuple(dict.fromkeys(
                link for provider in providers for link in self.installed.get(provider.mod.key, ())
            ))[:5]
            candidate = by_filename or hit.status == FileStatus.UNKNOWN
            yield DiagnosticEvidence(
                "", "当前方案 · 文件冲突检查", self.scope, "candidate" if candidate else "confirmed",
                f"{'仅文件名相同 · ' if by_filename else ''}{hit.status.value}",
                record.operation_id, record.trace_id, links, _safe(hit.path, self.secret),
                "按日志补齐资源相对路径后再核实。" if candidate else RESOURCE_ADVICE.get(hit.status, ""),
            )
        if not keys and record.resources:
            yield DiagnosticEvidence(
                "", "日志中的资源路径", self.scope, "unverified", "当前报告未提供这份资源的归属证据。",
                record.operation_id, record.trace_id, resource=_safe(record.resources[0], self.secret),
            )


def collect_diagnostics(
    operations: OperationLog, *, external: TextLog | None = None,
    rows: tuple[ResolvedEntry, ...] = (), conflicts: ConflictReport | None = None,
    profile_name: str = "", secret: str = "",
) -> DiagnosticReport:
    records, notes = [], []
    if external is None:
        events, warnings = operations.read()
        records.extend(_operation_records(events, secret))
        linked = {row.operation_id for row in records if row.operation_id}
        notes.extend(warnings)
        base = operations.path.parent / "darksort.log"
        filenames = [base.with_name(f"{base.name}.{i}") for i in range(LOG_BACKUPS, 0, -1)] + [base]
        for path in filenames:
            try:
                content, clipped = load_log(path)
            except FileNotFoundError:
                continue
            except OSError:
                notes.append(f"无法读取 {path.name}。")
                continue
            records.extend(
                row for row in _parse_text(TextLog(path.name, content, clipped), secret, origin=base.name)
                if row.operation_id not in linked
            )
            if clipped:
                notes.append(f"{path.name} 仅读取文件尾段。")
        notes.append("操作记录限最近 200 条事件。")
    else:
        source = _bounded_text(external)
        records.extend(_parse_text(source, secret))
        if source.clipped:
            notes.append("输入较长，行号基于读取到的尾段。")

    scope = f"当前方案「{_safe(profile_name, secret)[:100]}」 · 生成报告时" if profile_name else "本次读取范围"
    plan = _PlanEvidence(rows, conflicts, scope, secret) if profile_name else None
    if not profile_name:
        notes.append("本次未提供当前方案证据。")
    elif not conflicts or conflicts.cancelled or conflicts.failed:
        notes.append("当前方案没有完整的文件冲突检查结果。")
    if not records:
        notes.append("读取范围内没有可用的日志记录。")

    significant = [row for row in records if LEVELS[row.level] <= LEVELS["WARNING"]]
    if records and not significant:
        notes.append("读取范围内未识别出明确的错误或警告，已保留代表记录。")
    clusters: dict[tuple, list[_Record]] = defaultdict(list)
    for row in significant or records:
        clusters[row.fingerprint].append(row)
    ranked = sorted(clusters.values(), key=lambda group: LEVELS[group[0].level])
    groups, next_id = [], 1
    for bucket in ranked[:MAX_GROUPS]:
        first, last = bucket[0], bucket[-1]
        evidence = [DiagnosticEvidence(
            "", first.location, "本次日志片段", "observed", first.details,
            first.operation_id, first.trace_id,
        )]
        if last is not first and last.operation_id and last.operation_id != first.operation_id:
            evidence.append(DiagnosticEvidence(
                "", last.location, "本次日志片段", "observed", "本组最近一次记录。",
                last.operation_id, last.trace_id,
            ))
        if plan:
            evidence.extend(plan.find(first))
        numbered = tuple(
            replace(item, evidence_id=f"E{index:03d}")
            for index, item in enumerate(evidence, next_id)
        )
        next_id += len(numbered)
        groups.append(DiagnosticGroup(first.level, len(bucket), first.location, last.location, numbered))
    return DiagnosticReport(tuple(groups), tuple(notes), max(0, len(ranked) - len(groups)))


def render_diagnostics(report: DiagnosticReport) -> str:
    text = f"DarkSort 脱敏诊断报告 · 格式 v{REPORT_VERSION} · 应用 {__version__}\n"
    text += "\n".join(f"- {note}" for note in report.notes) + "\n"
    omitted = report.omitted_groups
    for index, group in enumerate(report.groups):
        lines = [f"\n{group.level} · {group.count} 次", f"首例 {group.first}", f"末例 {group.last}"]
        next_step = next((item.advice for item in group.evidence if item.advice), "")
        if not next_step:
            next_step = (
                "按操作编号查看操作记录及同一追踪编号下的事件。"
                if group.evidence[0].operation_id else "核对首例附近的日志和当时启用的方案。"
            )
        for item in group.evidence:
            lines.extend((f"[{item.evidence_id}] {STATUS_LABELS[item.status]} · {item.source} · {item.scope}", item.summary))
            if item.operation_id:
                lines.append(f"操作 {item.operation_id} · 追踪 {item.trace_id or '未记录'}")
            if item.related_mods:
                lines.append("关联 Mod · " + "、".join(label for _, label in item.related_mods))
            if item.resource:
                lines.append("资源 · " + item.resource)
        lines.append("建议核对 · " + next_step)
        section = "\n".join(lines) + "\n"
        if len((text + section).encode("utf-8")) > MAX_REPORT_BYTES - 150:
            omitted += len(report.groups) - index
            break
        text += section
    if omitted:
        text += f"\n还有 {omitted} 组未展示，可缩小日志范围后重新生成。\n"
    return text


def write_diagnostics(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
