"""Small, reviewable set of DD1 author instructions, not a general dependency solver.

Only native Workshop IDs and project.xml PublishedFileId values participate.
Rules are advice, never persisted or used to force activation.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from darksort.models import Profile, ResolvedEntry
from darksort.rule_targets import distinct_targets, dynamic_target, target_positions


@dataclass(frozen=True)
class Companion:
    source: str
    target: str
    name: str
    evidence: str

    @property
    def details(self):
        return (
            f"{self.evidence}\n作者说明：https://steamcommunity.com/sharedfiles/filedetails/?id={self.source}\n"
            f"前置：https://steamcommunity.com/sharedfiles/filedetails/?id={self.target}"
        )


PAIRS = (
    *(Companion(
        item, "2200558948", "Lilith class",
        "作者要求幻术师在 Lilith 上方。幻术师修改 deovolente 数值，Lilith 提供职业外观。",
    ) for item in ("3025352993", "3025596654")),
    Companion(
        "2519188875", "2508871194", "谢肉祭游荡 Boss · Carnival Bosses",
        "作者要求先安装谢肉祭本体，再把降低出现率补丁排在本体上方。",
    ),
    Companion(
        "3632659144", "3604209591", "「ZIMIK」SHU Class Mod",
        "作者要求黍 TE 强化补丁在工坊原版上方。已集成强化包的副本不应再叠加补丁。",
    ),
    Companion(
        "3787794002", "2416133187", "「贴吧怪癖」The Tieba Quirks",
        "红沟更新补丁的优先级应高于贴吧怪癖本体。",
    ),
    *(Companion(
        "2430609285", item, title,
        "汉化只包含翻译，工坊列出四个所需章节。汉化应在各章本体上方。",
    ) for item, title in (
        ("901109970", "Army of Bones · 遗迹篇"),
        ("901942805", "House Full of Piggies · 兽窟篇"),
        ("1087665130", "Unleashing of the Kraken · 海湾篇"),
        ("2415700604", "Web of Malice · 荒野篇"),
    )),
)


def companion_order_hint(winner, other):
    """An intended override is still a real override; explain it without hiding the card."""
    for pair in PAIRS:
        if (winner.workshop_id, other.workshop_id) == (pair.source, pair.target):
            return "当前顺序符合作者说明，无需为了消除黄标而对调。" + pair.evidence
        if (winner.workshop_id, other.workshop_id) == (pair.target, pair.source):
            return "当前顺序与作者说明相反，请核对配套顺序提醒。" + pair.evidence
    return ""


def active_pairs(resolved):
    by_id = defaultdict(list)
    for i, row in enumerate(resolved):
        if row.mod and row.mod.workshop_id:
            by_id[row.mod.workshop_id].append(i)
    for pair in PAIRS:
        if by_id[pair.source]:
            yield pair, by_id[pair.source], by_id[pair.target]


def author_problems(profile, resolved, installed, excluded=()):
    from darksort.diagnostics import PlanProblem

    for pair, sources, targets in active_pairs(resolved):
        if len(sources) > 1 or len(targets) > 1:
            yield PlanProblem(
                "warning", "配套 Mod 有多份启用副本", f"与「{pair.name}」有关的安装无法唯一确定。",
                "请核对本地与工坊来源，手动保留所需副本。",
                tuple((resolved[i].entry.id, "核对安装") for i in sources + targets), pair.details,
            )
            continue
        source = resolved[sources[0]].entry
        if not targets:
            if any(not row.mod and row.entry.workshop_id == pair.target for row in resolved):
                # The installation error already offers matching; do not append a duplicate.
                continue
            options = [m for m in installed if m.workshop_id == pair.target and m.key not in excluded]
            refs = {m.reference for m in options} | {f"workshop:{pair.target}"}
            if any(rule.enabled and rule.kind == "requires" and rule.first == source.reference
                   and rule.second in refs for rule in profile.rules):
                continue
            if len(options) > 1:
                advice = f"本机找到 {len(options)} 份安装，选定目录后可预览。"
            elif options:
                advice = "本机已安装。可预览加入位置，不会直接修改存档。"
            else:
                advice = "未在可用列表找到前置。可打开工坊核对，安装后按 F5 扫描。"
            yield PlanProblem(
                "error", "缺少已知前置" if not options else "前置尚未启用",
                f"「{source.name}」需要「{pair.name}」，并应排在它上方。", advice,
                ((source.id, "需要前置"),), pair.details,
                companion=("add" if options else "workshop", pair.target),
            )
        elif sources[0] > targets[0]:
            target = resolved[targets[0]].entry
            reverse = any(
                rule.enabled and rule.kind == "above" and rule.first == target.reference
                and rule.second == source.reference for rule in profile.rules
            )
            locked = any({source.id, target.id}.issubset(lock.members) for lock in profile.locks)
            advice = "当前用户规则方向相反，请先核对规则。" if reverse else (
                "两项在同一联锁中，请先核对联锁顺序。" if locked else "两项均已启用，只需调整先后顺序。"
            )
            yield PlanProblem(
                "warning", "配套顺序与作者说明不符", f"「{source.name}」应在「{target.name}」上方。",
                advice, ((source.id, "应在上方"), (target.id, "应在下方")), pair.details,
                companion=None if reverse or locked else ("move", pair.target),
            )


def violated_order_rules(profile: Profile, rows: list[ResolvedEntry], marks: dict) -> set[int]:
    """Identify newly introduced inversions, including dynamic tag, group and color rules."""
    positions, _ = target_positions(profile, rows, **marks)
    result = set()
    for index, rule in enumerate(profile.rules):
        if not rule.enabled or rule.kind != "above":
            continue
        a, b, _ = distinct_targets(
            positions[rule.first], positions[rule.second],
            dynamic_target(rule.first), dynamic_target(rule.second),
        )
        if a and b and max(a) >= min(b):
            result.add(index)
    return result
