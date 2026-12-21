from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from darksort import __version__
from darksort.conflicts import ConflictReport, FileStatus
from darksort.log_files import MAX_LOG_FILE_BYTES, load_log, log_sections, pasted_sections
from darksort.log_resources import locate_resources
from darksort.models import Mod, ResolvedEntry
from darksort.operations import LOG_BACKUPS, OperationLog
from darksort.redaction import redact_diagnostic_text as _safe
from darksort.scanning.content import RESOURCE_ROOTS

REPORT_VERSION = 1
MAX_GROUPS = 20
MAX_CLUSTERS = 512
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
FILE_SUFFIX = r"(?:darkest|xml|json|png|atlas|skel|csv|loc2?|wav|bank|txt)"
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
    extended: bool = False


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


def _parse_text(log: TextLog, secret: str, *, origin: str = "", source_lines=None):
    label = _safe(log.name, secret)[:100]
    prefix = "尾段第" if log.clipped else "第"
    previous = None

    def current_record():
        nonlocal previous
        interval = str(start) if start == end else f"{start}–{end}"
        location = f"{label} · {prefix} {interval} 行"
        # DD1 can repeat the very same asset error many thousands of times per raid.
        if source_lines is not None and len(lines) == 1 and previous and previous[0] == (level, header):
            return replace(previous[1], location=location)
        op = OP_REFERENCE.search(header) if origin else None
        result = _record(
            origin or label, location, level, header, lines, secret,
            op_id=op[1] if op else "",
        )
        previous = ((level, header), result) if len(lines) == 1 else None
        return result

    lines, level, header, start, end = [], "UNKNOWN", "", 0, 0
    source = log.text.splitlines() if source_lines is None else source_lines
    for number, line in enumerate(source, 1):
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


def _file_records(path: Path, notes: list[str], secret: str, cancelled):
    for clipped, lines in log_sections(path, notes, cancelled):
        yield from _parse_text(TextLog(path.name, "", clipped), secret, source_lines=lines)


def _paste_records(log: TextLog, notes: list[str], secret: str, cancelled):
    for clipped, lines in pasted_sections(log.text, notes, cancelled):
        yield from _parse_text(TextLog(log.name, "", clipped or log.clipped), secret, source_lines=lines)


def _priority(record: _Record) -> tuple[int, int]:
    message = record.message.casefold()
    if "could not open eon file" in message:
        importance = 0
    elif "couldn't find bone:" in message or "script error (" in message:
        importance = 1
    elif "could not open file" in message:
        importance = 2
    else:
        importance = 3
    return LEVELS[record.level], importance


@dataclass
class _Bucket:
    first: _Record
    last: _Record
    count: int = 1


def _rank_records(records, notes, *, game_file=False):
    """Hold a bounded number of samples; reserve room for late, higher-priority faults."""
    clusters = {}
    samples = {}
    counts = Counter()
    overflow = 0
    worst = None
    for row in records:
        if LEVELS[row.level] > LEVELS["WARNING"]:
            if len(samples) < MAX_GROUPS or not game_file:
                key = row.fingerprint
                if key in samples:
                    samples[key].last = row
                    samples[key].count += 1
                else:
                    samples[key] = _Bucket(row, row)
            continue
        counts[row.level] += 1
        if "could not open eon file" in row.message.casefold():
            counts["EON"] += 1
        key = row.fingerprint
        if key in clusters:
            clusters[key].last = row
            clusters[key].count += 1
            continue
        if len(clusters) == MAX_CLUSTERS:
            if worst is None:
                worst = max(reversed(clusters), key=lambda k: _priority(clusters[k].first))
            if _priority(row) >= _priority(clusters[worst].first):
                overflow += 1
                continue
            overflow += clusters.pop(worst).count
            worst = None
        clusters[key] = _Bucket(row, row)
    if game_file:
        notes.append(
            f"日志记录：致命 {counts['FATAL']} · 错误 {counts['ERROR']} "
            f"（其中 EON 打开失败 {counts['EON']}）· 警告 {counts['WARNING']}。重复行不等于独立故障。"
        )
    if overflow:
        notes.append(f"分组达到上限，另有 {overflow} 条记录只计入总数。")
    if not clusters:
        if not samples:
            notes.append("读取范围内没有可用的日志记录。")
        else:
            notes.append("读取范围内未识别出明确的错误或警告，已保留代表记录。")
    return sorted((clusters or samples).values(), key=lambda bucket: _priority(bucket.first))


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
        self.matches = {}
        self.checked = False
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
        by_filename = not keys and not record.resources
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
        for key in record.resources[:3]:
            if key in self.resources:
                continue
            resource = _safe(key, self.secret)
            matches = self.matches.get(key, ())
            if not matches:
                yield DiagnosticEvidence(
                    "", "日志中的资源路径", self.scope, "unverified",
                    "已扫描的 Mod 中未找到同路径文件；也可能来自原版或 DLC。" if self.checked
                    else "当前报告未提供这份资源的归属证据。",
                    record.operation_id, record.trace_id, resource=resource,
                )
                continue
            for match in sorted(matches, key=lambda item: item.mod.key not in self.installed)[:5]:
                mod, size = match.mod, match.size
                links = self.installed.get(mod.key)
                state = "计划内" if links else "已安装，未启用"
                if not links:
                    links = (("library:" + mod.key, _safe(mod.name, self.secret)[:110] + "（未启用）"),)
                if not match.exact:
                    yield DiagnosticEvidence(
                        "", "本机同名文件 · 目录不同", self.scope, "candidate",
                        f"{state} · 实际目录与日志不一致：{_safe(match.relative, self.secret)}",
                        record.operation_id, record.trace_id, tuple(links[:5]), resource,
                        "比对作者提供的目录和资源引用。仅同名，不代表游戏能加载这份文件。",
                    )
                    continue
                yield DiagnosticEvidence(
                    "", "本机同路径文件", self.scope, "confirmed",
                    f"{state} · " + (f"{size:,} 字节" if size else "空文件（0 字节）"),
                    record.operation_id, record.trace_id, tuple(links[:5]), resource,
                    "核对作者说明与当时的加载顺序。空文件可能是占位，请勿直接删除。" if not size
                    else "核对当时是否启用对应 Mod、所需前置和加载顺序。",
                )


def collect_diagnostics(
    operations: OperationLog, *, external: TextLog | Path | None = None,
    rows: tuple[ResolvedEntry, ...] = (), conflicts: ConflictReport | None = None,
    profile_name: str = "", secret: str = "",
    installed: tuple[Mod, ...] = (), cancelled=lambda: False,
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
    elif isinstance(external, Path):
        records = _file_records(external, notes, secret, cancelled)
    elif external.extended:
        records = _paste_records(external, notes, secret, cancelled)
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
    ranked = _rank_records(
        records, notes, game_file=isinstance(external, Path) or (isinstance(external, TextLog) and external.extended),
    )
    if plan and installed and external is not None:
        wanted = {
            key for bucket in ranked[:MAX_GROUPS]
            for key in bucket.first.resources[:3] if key not in plan.resources
        }
        plan.matches = locate_resources(wanted, installed, notes, cancelled)
        plan.checked = True
        notes.append("本机匹配只说明现在的文件归属，不能证明当时已启用或导致故障。")
    groups, next_id = [], 1
    for bucket in ranked[:MAX_GROUPS]:
        first, last = bucket.first, bucket.last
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
        groups.append(DiagnosticGroup(first.level, bucket.count, first.location, last.location, numbered))
    return DiagnosticReport(tuple(groups), tuple(notes), max(0, len(ranked) - len(groups)))


def render_preview(report: DiagnosticReport) -> tuple[str, list[int]]:
    """Return the single exportable text and the block offset of each *visible* group."""
    text = f"DarkSort 脱敏诊断报告 · 格式 v{REPORT_VERSION} · 应用 {__version__}\n"
    text += "\n".join(f"- {note}" for note in report.notes) + "\n"
    starts = []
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
        starts.append(text.count("\n") + 1)
        text += section
    if omitted:
        text += f"\n还有 {omitted} 组未展示，可缩小日志范围后重新生成。\n"
    return text, starts


def render_diagnostics(report: DiagnosticReport) -> str:
    return render_preview(report)[0]


def write_diagnostics(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
