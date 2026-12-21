"""Offline, bounded facts behind the assistant. This module never asks a model to
decide whether something is missing, which file wins, or what can be edited.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from darksort.author_clues import author_clues
from darksort.companions import active_pairs
from darksort.conflicts import ConflictReport, FileStatus
from darksort.diagnostics import PlanProblem
from darksort.models import ResolvedEntry, ScanResult, Source
from darksort.plan_query import (
    FOLLOW_UP,
    HERO_ALIASES,
    HERO_NAMES,
    PLAN_NUMBER,
    PlanLookup,
    find_target,
    local_names,
    mod_name,
)
from darksort.redaction import redact_diagnostic_text
from darksort.search import search_text
from darksort.skill_evidence import read_declarations, skill_differences

if TYPE_CHECKING:
    from darksort.log_diagnosis import DiagnosticReport

MAX_BRIEF_BYTES = 32_000
MAX_DETAIL_READS = 12
UPDATE = re.compile(r"更新|过期|新版本|版本差异|版本落后|需要升级|outdated|updates?\b")
CHECK = re.compile(
    r"体检|排雷|进档前|开档前|能进档|检查.{0,10}(?:方案|顺序|排序|mod)|风险|红标|黄标|需处理|警告|报红|标红|"
    r"(?:方案|顺序|排序).{0,8}(?:有问题|合理|对不对|正常|检查)|先处理什么|先看什么|缺(?:失|了)?(?:什么|哪些|前置)"
)
AUTHOR_QUERY = re.compile(
    r"(?:作者|简介|工坊).{0,10}(?:要求|怎么说|写|排序|顺序|前置|建议|说明)|"
    r"置顶|置底|压底|加载顺序|谁放最|谁要放|load order|哪些.{0,8}(?:放前面|放后面|排序要求)"
)
COMPARE = re.compile(
    r"冲突|优先级|覆盖|谁.{0,5}(?:生效|优先|在上|在前)|生效的是|哪.{0,3}生效|被盖|"
    r"反击|前置|配套|依赖|排在|顺序.{0,4}(?:对|对调|正确|反了)|谁先|放[在到]?[前上]|"
    r"兼容|打架|对调|一起用|conflict|depends|overrid|放哪|怎么排|顺序怎么|排哪里"
)
HERO_PATH = re.compile(r"^heroes/([^/]+)/[^/]+\.(?:art|info)\.darkest$", re.I)


@dataclass(frozen=True)
class Brief:
    title: str
    text: str
    entry_ids: tuple[str, ...] = ()
    actions: tuple[PlanProblem, ...] = ()
    report: DiagnosticReport | None = None
    comparison: tuple[int, ...] = ()

    def lookup(self) -> PlanLookup:
        return PlanLookup(
            self.text, self.entry_ids, focus=self.entry_ids[0] if len(self.entry_ids) == 1 else "",
        )


@dataclass(frozen=True)
class PlanFacts:
    rows: tuple[ResolvedEntry, ...]
    problems: tuple[PlanProblem, ...]
    conflicts: ConflictReport | None
    scan: ScanResult
    aliases: dict = field(default_factory=dict)
    ignored: frozenset[str] = frozenset()
    secret: str = field(default="", repr=False)

    @property
    def ready(self):
        return bool(self.conflicts and not (self.conflicts.failed or self.conflicts.cancelled))

    def clean(self, text, limit=135):
        return " ".join(redact_diagnostic_text(text, self.secret).split())[:limit]

    def label(self, number):
        return f"#{number:02d} {self.clean(mod_name(self.rows[number - 1]), 85)}"


def bounded_lines(lines, limit=MAX_BRIEF_BYTES):
    result, size = [], 0
    for line in lines:
        size += len(line.encode("utf-8", errors="replace")) + 1
        if size > limit - 100:
            result.append("…资料已截取，请缩小范围继续核对。")
            break
        result.append(line)
    return "\n".join(result)


def _updates(data, *, include_inactive, numbers=()):
    positions = {r.mod.key: i for i, r in enumerate(data.rows, 1) if r.mod}
    scan = data.scan
    by_key = {mod.key: mod for mod in scan.mods if mod.source == Source.WORKSHOP}
    hits = []
    for update in scan.workshop_updates:
        n = positions.get(update.key)
        if update.key not in by_key or (numbers and n not in numbers) or (not include_inactive and not n):
            continue
        hits.append((n, by_key[update.key], update))
    scope = "指定项" if numbers else "全库" if include_inactive else "计划内"
    lines = [f"Steam 本机清单已核对 {scan.workshop_checked}/{len(by_key)} 个工坊项。"]
    if not scan.workshop_checked or scan.cancelled:
        lines.append("暂时没有可比较的版本记录，不能判断是否最新。请扫描 Steam 库。")
    else:
        lines.append(f"{scope}有较新记录：{len(hits)} 项。")
        for n, mod, update in hits[:30]:
            labels = data.label(n) if n else "未启用 · " + data.clean(mod.name)
            old, new = (datetime.fromtimestamp(t).date() for t in (update.installed_at, update.available_at))
            lines.append(f"{labels} · 已装 {old} → 清单 {new} · 工坊 {mod.workshop_id}")
        if numbers and not hits and any(
            not data.rows[n - 1].mod or data.rows[n - 1].mod.key not in by_key for n in numbers
        ):
            lines.append("指定范围包含本地或未定位条目，无法用工坊记录确认它们的版本。")
        if len(hits) > 30:
            lines.append("仅列前 30 项，完整结果见「工具 → 工坊更新」。")
        if hits:
            lines.append("在 Steam「下载」里确认更新，完成后按 F5 重新扫描。")
    lines.append("本机记录不代表实时工坊状态；本地副本和未核对项无法据此判断。")
    return Brief("工坊更新", "\n".join(lines), tuple(data.rows[n - 1].entry.id for n, _, _ in hits[:30] if n))


def _name_targets(data, query):
    names = {}
    for number, row in enumerate(data.rows, 1):
        wid = (row.mod.workshop_id if row.mod else "") or row.entry.workshop_id or ""
        if wid and re.search(rf"(?<!\d){re.escape(wid)}(?!\d)", query):
            names[number] = True
            continue
        terms = [mod_name(row), row.entry.name, *local_names(row, data.aliases)]
        for raw in terms:
            term = search_text(raw)
            if len(term) >= (4 if term.isascii() else 2) and term in query:
                names[number] = True
                break
    if data.ready:
        heroes = {
            hero for name, hero in ({v: k for k, v in HERO_NAMES.items()} | HERO_ALIASES).items()
            if name in query or hero in query
        }
        if heroes:
            for hit in data.conflicts.conflicts:
                m = HERO_PATH.fullmatch(hit.path)
                if m and m[1].casefold() in heroes and hit.status == FileStatus.OVERWRITE:
                    names.update((p.rank, True) for p in hit.providers if p.listed is not False)
    return tuple(sorted(names))


def _authors(data, numbers=(), *, summary=False):
    lines, ids, found = [], {}, []
    selected = numbers or range(1, len(data.rows)+1)
    for n in selected:
        row = data.rows[n-1]
        if not row.mod or not row.mod.description:
            continue
        clues = author_clues(row.mod.description, data.secret)
        relevant = [clue for clue in clues if not summary or clue.direction]
        if relevant:
            found.append((n, relevant))
    # Put unambiguous top/bottom instructions before incidental mentions of order.
    for n, relevant in sorted(found, key=lambda item: not item[1][0].direction):
        row = data.rows[n-1]
        if len(ids) >= (5 if summary else 24):
            lines.append("其余未展开。可按 #序号 单独核对。")
            break
        ids[row.entry.id] = None
        if not summary:
            lines.append("\n" + data.label(n))
        for clue in relevant:
            hint = " · " + clue.direction if clue.direction else ""
            if summary:
                lines.append(f"{data.label(n)}{hint} · 见简介第 {clue.line} 行")
            else:
                lines.append(f"简介第 {clue.line} 行{hint} · {clue.text}")
    if lines:
        if summary:
            lines.insert(0, "\n作者位置提示 · 点「作者说明」核对原文，不是硬规则。")
        else:
            lines.insert(0, "本机作者简介中的顺序与前置线索 · 不是硬规则，内容可能过时或有条件。")
            lines.append("仅提取相关句，未提取到不代表没有依赖。请与工坊说明、用户规则和实际覆盖一起核实。")
    return lines, tuple(ids)


def _numbers(data, query, selected, previous):
    numbers = []
    for match in re.finditer(r"#\s*([0-9]{1,6})(?!\d)(?:\s*[-~–—至]\s*#?\s*([0-9]{1,6})(?!\d))?", query):
        first = int(match[1])
        last = int(match[2] or first)
        if not 1 <= first <= last <= len(data.rows):
            return (-1,)
        numbers.extend(range(first, min(last, first+16)+1))
    if not numbers and (match := re.search(
        r"(?<![.0-9])([0-9]{1,4}(?:\s*(?:、|和|与|,)\s*[0-9]{1,4}){1,15})(?![.0-9])", query,
    )):
        numbers = [int(x) for x in re.findall("[0-9]+", match[1])]
    if not numbers:
        numbers = [int(x) for x in re.findall(r"第\s*([0-9]{1,4})\s*项", query)] if not previous else []
    if numbers:
        return tuple(dict.fromkeys(numbers))
    found = _name_targets(data, query)
    if found:
        return found
    if re.search(r"这些|那些|上面几|这几", query):
        if previous and previous.matches and len(previous.matches) <= 16:
            wanted = set(previous.matches)
            return tuple(i for i, row in enumerate(data.rows, 1) if row.entry.id in wanted) or (-1,)
        return ()
    if "选中" in query or FOLLOW_UP.search(query) or "第" in query:
        target = find_target(query, list(enumerate(data.rows, 1)), previous, selected)
        if target:
            return (next((i for i, row in enumerate(data.rows, 1) if row.entry.id == target), -1),)
    return ()


def _compare(data, hits, *, include_paths=True):
    lines, summary, reads = [], [], 0
    choices = {}
    winners = {}
    for hit in hits[:8]:
        label = "数值" if hit.path.casefold().endswith(".info.darkest") else "外观"
        hero = HERO_PATH.fullmatch(hit.path)[1]
        hero_name = HERO_NAMES.get(hero, hero)
        summary.append(f"{data.clean(hero_name)} · {label}预计用 #{hit.winner.rank:02d} 的文件。")
        lines.append(f"\n{label} · {data.clean(hit.path, 210)}" if include_paths else f"\n{label}文件")
        definitions = {}
        for provider in hit.providers[:10]:
            if provider.listed is False:
                lines.append(f"  #{provider.rank:02d} 未列入清单，不计入优先方")
                continue
            active = provider == hit.winner
            state = "预计生效" if active else "被覆盖"
            if provider.listed:
                choices[provider.rank] = None
            if reads >= MAX_DETAIL_READS:
                declaration = "达到本轮读取上限"
            elif stats := read_declarations(provider):
                declaration = stats.label(data.secret)
                definitions[provider.rank] = stats
                if active and not stats.clipped:
                    winners.setdefault(hero, {})[label] = (provider.rank, stats)
            else:
                declaration = "定义文件无法读取，请重新检查"
            reads += 1
            lines.append(f"  {data.label(provider.rank)} · {state} · {declaration}")
        if len(hit.providers) > 10:
            lines.append("  仅列前 10 个来源。")
        if label == "数值" and (preferred := definitions.pop(hit.winner.rank, None)):
            for n, other in list(definitions.items())[:3]:
                notes = skill_differences(preferred, other, hit.winner.rank, n, data.secret)
                if notes:
                    lines.extend(["", *notes])
    if len(hits) > 8:
        lines.append("仅展示前 8 份冲突文件。")
    for hero, parts in winners.items():
        if "外观" not in parts or "数值" not in parts:
            continue
        (look, art), (stats, info) = parts["外观"], parts["数值"]
        if bool(art.riposte) != bool(info.riposte):
            summary.append(
                f"反击声明不一致：外观 #{look:02d} 有 {art.riposte} 条，数值 #{stats:02d} 有 {info.riposte} 条。"
                "不能据此确认反击能正常播放。先在副本中核对对应动作与数值。"
            )
        elif not (art.unidentified or info.unidentified) and set(art.counters) != set(info.counters):
            summary.append(
                f"反击 ID 不同：外观 #{look:02d} 和数值 #{stats:02d} 的声明对不上。"
                "需要在测试方案确认对应动作，不能只看声明条数。"
            )
    lines.append("统计 combat_skill 和 riposte_skill 声明行，不等于可用技能数。文件优先级不是游戏内实测。")
    return summary + lines, tuple(sorted(choices))


def plan_brief(
    data: PlanFacts, question="", *, kind="", selected="", previous=None, problem: PlanProblem | None = None,
) -> Brief | None:
    """Handle evidence questions only. Leave ordinary lookups and free conversation intact."""
    query = search_text(question)
    if not kind:
        if re.search(r"文件(?:里|中)|project\.xml|[.](?:info|art)\.darkest|搜.{0,7}文件", query) and not (
            len(PLAN_NUMBER.findall(query)) >= 2 or re.search(r"谁.{0,6}(?:生效|覆盖)", query)
        ):
            return None
        if AUTHOR_QUERY.search(query):
            kind = "authors"
        elif UPDATE.search(query) and not re.search(r"darksort|管理器|软件|游戏本体|如何更新|更新日志", query):
            kind = "updates"
        elif CHECK.search(query) or COMPARE.search(query) or len(PLAN_NUMBER.findall(query)) >= 2:
            kind = "check"
        else:
            return None
    rows = data.rows
    pos = {row.entry.id: n for n, row in enumerate(rows, 1)}
    if problem is not None:
        numbers = tuple(pos[k] for k, _ in problem.targets if k in pos)
    elif kind == "selection":
        if selected not in pos:
            return Brief("选中项", "请先在主窗口的「计划顺序」中选中一个 Mod。")
        numbers = (pos[selected],)
    else:
        numbers = _numbers(data, query, selected, previous) if query else ()
    if any(n < 1 or n > len(rows) for n in numbers):
        return Brief("核对序号", f"当前方案共 {len(rows)} 项，指定的序号不存在或已移出。请按列表重新选择。")
    if "选中" in query and not numbers:
        return Brief("选中项", "请先在主窗口的「计划顺序」中选中一个 Mod。")
    if not numbers and previous and len(previous.matches) > 1 and re.search(r"它的|它和|它能|这个mod", query):
        return Brief("确认范围", "上次列出了多个 Mod，请告诉我是第几个，或用 #计划序号 指定。")
    if kind == "updates":
        return _updates(
            data, include_inactive=not query or bool(re.search(r"全库|未启用|未开|全部安装", query)),
            numbers=numbers,
        )
    if not rows:
        return Brief("方案体检", "当前方案还没有加入 Mod，不能判断覆盖或缺失的前置。")
    if len(numbers) > 16:
        return Brief("核对范围", "单次最多指定 16 项，请拆开比较，或用「方案体检」查看全局摘要。")
    if kind == "authors" and not numbers:
        lines, ids = _authors(data)
        return Brief("作者说明", bounded_lines(lines) or "未在已启用 Mod 简介中找到明确线索，不能据此排除依赖。", ids)

    focus = {rows[n - 1].entry.id for n in numbers}
    relevant = tuple(
        p for p in data.problems
        if (p.key not in data.ignored and (not focus or any(k in focus for k, _ in p.targets)))
    )
    if problem is not None:
        relevant = (problem,)
    counts = Counter(p.level for p in relevant)
    pairs = [
        (pair, a, b) for pair, a, b in active_pairs(rows)
        if not focus or any(rows[i].entry.id in focus for i in a + b)
    ]
    correct = [(pair, a[0]+1, b[0]+1) for pair, a, b in pairs if len(a) == len(b) == 1 and a[0] < b[0]]
    by_order = {(a, b) for _, a, b in correct}
    expected, other = [], []
    for p in relevant:
        roles = {role: pos.get(identity) for identity, role in p.targets}
        documented = len(p.targets) == 2 and (roles.get("生效"), roles.get("被覆盖")) in by_order
        (expected if documented else other).append(p)
    ids = dict.fromkeys(rows[n-1].entry.id for n in numbers)
    lines = []
    if numbers:
        lines += [data.label(n) + (" · 已定位" if rows[n-1].mod else " · 未定位") for n in numbers]
    else:
        matched = sum(bool(r.mod) for r in rows)
        lines.append(f"当前计划 {len(rows)} 项，已定位 {matched} 项。")
    scope = "相关" if numbers else "全方案"
    lines.append(f"{scope} · 需处理 {counts['error']} 组，警告 {counts['warning']} 组，"
                 f"待核实 {counts['review']} 组。")
    if data.ignored and not problem:
        lines.append("已忽略的提醒未计入以上统计。")
    if not data.ready:
        lines.append("文件冲突检查尚未完成或失败，不能据此判断没有冲突。")
    elif data.conflicts.issues or data.conflicts.unavailable:
        lines.append("部分资源未能完整检查，请核对扫描提示。")
    if pairs:
        lines.append(f"已知作者配套 · {len(correct)}/{len(pairs)} 条已启用且顺序符合。仅核对已收录关系。")
        if numbers:
            for pair, a, b in correct:
                lines.append(f"{data.label(a)} 在 {data.label(b)} 上方。{pair.evidence}")
                ids.update(dict.fromkeys((rows[a-1].entry.id, rows[b-1].entry.id)))
    if expected:
        lines.append(f"其中 {len(expected)} 组覆盖符合作者说明，不必为了消除黄标而对调。")
    if not problem and numbers and (
        kind in ("selection", "authors") or re.search(r"需要|配套|兼容|上下|前置|依赖|顺序|排序|放|怎么排|作者", query)
    ):
        clues, related = _authors(data, numbers)
        if clues:
            lines.extend(["", *clues])
            ids.update(dict.fromkeys(related))
        elif kind == "authors":
            lines.append("本机简介中没有提取到明确的顺序或前置要求。请核对作者的最新说明。")
    comparison = ()
    compared_paths = set()
    if numbers and data.ready:
        hits = [
            h for h in data.conflicts.conflicts if h.status == FileStatus.OVERWRITE and h.winner
            and HERO_PATH.fullmatch(h.path) and any(p.rank in numbers for p in h.providers)
            and (not problem or h.path in problem.details.splitlines())
        ]
        if hits:
            details, comparison = _compare(data, hits, include_paths=problem is None)
            lines.append("\n英雄文件对比")
            lines.extend(details)
            for hit in hits[:8]:
                compared_paths.add(hit.path)
                for provider in hit.providers[:10]:
                    ids[rows[provider.rank - 1].entry.id] = None
        elif not relevant and not pairs:
            lines.append("没有找到这几项的直接证据；不能因此断言兼容或一定能进档。")
        if len(numbers) > 1 and not (
            any(sum(p.rank in numbers and p.listed is not False for p in h.providers) >= 2 for h in hits)
            or any(a in numbers and b in numbers for _, a, b in correct)
            or any(p.level != "review" and sum(k in focus for k, _ in p.targets) >= 2 for p in relevant)
        ):
            lines.append("没有找到指定项之间直接的优先级证据。各自有提醒不等于它们相互冲突。")
    if not numbers:
        updates = _updates(data, include_inactive=False)
        if counts["error"]:
            first = next(p for p in other if p.level == "error")
            lines.append("优先排查 · " + data.clean(first.message, 220))
        lines.append("")
        lines.extend(updates.text.splitlines()[:4])
        ids.update(dict.fromkeys(updates.entry_ids))
        directions, related = _authors(data, summary=True)
        lines.extend(directions)
        ids.update(dict.fromkeys(related))
    actions = []
    visible = [p for p in other if p.level != "review"] + expected
    if numbers and not compared_paths:
        visible += [p for p in other if p.level == "review" and (
            len(numbers) == 1 or sum(k in focus for k, _ in p.targets) > 1
        )][:3]
    elif counts["review"]:
        lines.append("\n待核实仅表示路径相同，不能直接判为故障。可按 #序号追问。")
    for p in visible[:24]:
        if (not problem and p.level == "warning" and not p.companion
                and p.details and set(p.details.splitlines()).issubset(compared_paths)):
            continue
        label = {"error": "需处理", "warning": "警告", "review": "待核实"}[p.level]
        if p in expected:
            label = "符合预期"
        targets = []
        for identity, role in p.targets[:8]:
            if n := pos.get(identity):
                targets.append(f"{data.clean(role, 20)} {data.label(n)}")
                ids[identity] = None
        lines.append(f"\n{label} · {data.clean(p.title)}")
        if targets:
            lines.append("；".join(targets))
        if not p.order_pair or numbers:
            lines.append(data.clean(p.message, 240))
        if p.details and not problem:
            lines.append(data.clean(p.details.splitlines()[0], 240))
        if p.level != "review" and (numbers or not p.order_pair or p.level == "error"):
            lines.append(data.clean(p.advice, 215))
        if p.companion and p.companion[0] in {"add", "move"}:
            actions.append(p)
    if len(visible) > 24:
        lines.append(f"\n另有 {len(visible) - 24} 组未展开，请缩小范围。")
    lines.append("\n仅依据本次本机快照。没有改动方案、存档、订阅或游戏文件。")
    title = "方案体检" if not numbers else "核对 " + "、".join(f"#{n:02d}" for n in numbers[:4])
    return Brief(title, bounded_lines(lines), tuple(ids), tuple(actions), comparison=comparison)


def diagnosis_brief(report: DiagnosticReport, rows, *, group=0, secret="") -> Brief:
    """Include the visible selection, not the raw file or an unrelated application log."""
    from darksort.log_diagnosis import STATUS_LABELS, DiagnosticReport

    if not 0 <= group <= len(report.groups):
        raise ValueError("请重新选择日志分组。")
    positions = {row.entry.id: n for n, row in enumerate(rows, 1)}
    groups = report.groups[group - 1:group] if group else report.groups
    notes = () if group else report.notes
    omitted = 0 if group else report.omitted_groups
    if group:
        notes = ("只选择了诊断报告中的一组。重复次数不是独立故障数。",) + tuple(
            note for note in report.notes if "末段行号" in note or "尾段" in note or "截取" in note
        )
    attachment = DiagnosticReport(groups, notes, omitted)
    title = f"日志 · 第 {group} 组" if group else f"日志诊断 · {len(groups)} 组"
    lines = [title, *notes]
    if not any("本机匹配" in note for note in notes):
        lines.append("本机匹配反映当前安装，不代表当时已启用或已确认原因。")
    ids = {}
    eon_refs = {}
    for item in groups:
        if any("could not open eon file" in e.summary.casefold() for e in item.evidence):
            for evidence in item.evidence:
                for identity, _ in evidence.related_mods:
                    if n := positions.get(identity):
                        eon_refs.setdefault(n, f"#{n:02d} [{evidence.evidence_id}]")
    if eon_refs:
        lines.append("EON 资源排查线索 · " + "、".join(eon_refs.values()) + "。先看候选证据，不能只凭行数归责。")
    if not groups:
        lines.append("没有提取到可用于排查的错误或警告，请核对所选日志与时间。")
    for item in groups:
        location = item.first if item.count == 1 else f"首例 {item.first} · 末例 {item.last}"
        lines.append(f"\n{item.level} · {item.count:,} 次 · {location}")
        for evidence in item.evidence:
            label = f"[{evidence.evidence_id}] {STATUS_LABELS[evidence.status]} · {evidence.source}"
            names = []
            for identity, name in evidence.related_mods:
                if n := positions.get(identity):
                    names.append(f"#{n:02d} {name}")
                    ids[identity] = None
                else:
                    names.append(name)
            lines.append(label + (" · " + "、".join(names) if names else ""))
            lines.append(evidence.summary[:650])
            if evidence.resource:
                lines.append("资源 · " + evidence.resource[:280])
            if evidence.advice:
                lines.append("建议 · " + evidence.advice[:220])
    if omitted:
        lines.append(f"另有 {omitted} 组因展示上限未展开。")
    text = bounded_lines([redact_diagnostic_text(line, secret) for line in lines], limit=48_000)
    return Brief(title, text, tuple(ids), report=attachment)
