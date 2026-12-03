"""Plain-language descriptions of the data shown in hero archive details."""

from __future__ import annotations

from itertools import groupby
from math import isfinite
from operator import itemgetter

from darksort.hero_details import (
    CONDITION_STATES,
    EFFECT_TARGETS,
    MODE_NAMES,
    MONSTER_TYPES,
    Effect,
    Modifier,
    SkillLevel,
    Trinket,
    duration_text,
    percent,
    value,
)

type Line = tuple[str, str]
type Section = tuple[str, tuple[Line, ...]]

SKILL_TYPES = {"melee": "近战", "ranged": "远程"}
EFFECT_STATUSES = {
    "眩晕": "使目标眩晕",
    "打乱站位": "打乱目标站位",
    "清除流血": "清除流血",
    "清除腐蚀": "清除腐蚀",
    "反击": "开启反击",
    "破除潜行": "破除潜行",
    "解除反击": "解除反击",
    "清除减益": "清除减益",
}
EFFECT_AMOUNTS = {
    "流血伤害": "施加流血，每回合 {n} 点伤害",
    "腐蚀伤害": "施加腐蚀，每回合 {n} 点伤害",
    "恢复生命": "恢复 {n} 点生命",
    "恢复生命比例": "恢复最大生命值的 {n}",
    "减轻压力": "减轻 {n} 点压力",
    "施加压力": "施加 {n} 点压力",
    "生命伤害": "造成 {n} 点生命伤害",
    "击退": "击退 {n} 格",
    "拉近": "拉近 {n} 格",
    "火把提高": "火把亮度增加 {n}",
    "火把降低": "火把亮度降低 {n}",
}
EFFECT_STATS = ("火把", "行动顺序", "命中", "闪避", "速度", "暴击", "防护")
EFFECT_RECIPIENTS = {
    "施放者": "自身",
    "技能目标": "",
    "施放者全队": "己方全队",
    "施放者的其他队友": "其他队友",
    "目标全队": "目标所在队伍",
    "目标的其他队友": "目标的同队单位",
    "global": "",
}
DAMAGE_LIMITS = {"最小伤害": "最大伤害", "最大伤害": "最小伤害"}


def together(items) -> str:
    return " · ".join(filter(None, dict.fromkeys(items)))


def number_range(text: str) -> str:
    entries = text.split()
    if len(entries) == 2:
        return entries[0] if entries[0] == entries[1] else "–".join(entries)
    return text


def nonzero(text: str) -> bool:
    if not text:
        return False
    try:
        amount = float(text.rstrip("%"))
    except ValueError:
        return True
    return isfinite(amount) and amount != 0


def signed(text: str) -> str:
    if text.startswith(("+", "-", "−")):
        return text
    return f"+{text}" if nonzero(text) else text


def modifier_lines(
    modifiers: tuple[Modifier, ...], context: tuple[str, ...] = ()
) -> tuple[Line, ...]:
    lines = []
    paired = set()
    for index, modifier in enumerate(modifiers):
        if index in paired or not modifier.visible:
            continue
        label = modifier.label
        other = DAMAGE_LIMITS.get(label)
        if (
            other
            and not modifier.description
            and modifier.condition != "满足特定条件时"
            and modifier.duration != "持续时间见详细数据"
        ):
            for later, candidate in enumerate(modifiers[index + 1 :], start=index + 1):
                if (
                    later not in paired
                    and candidate.visible
                    and not candidate.description
                    and candidate.label == other
                    and candidate.change == modifier.change
                    and candidate.condition == modifier.condition
                    and candidate.duration == modifier.duration
                ):
                    label = "伤害"
                    paired.add(later)
                    break
        text = modifier.description or (
            f"{label} {modifier.change}" if label and nonzero(modifier.change) else ""
        )
        if text:
            scope = () if modifier.tooltip_only else context
            lines.append((text, together((*scope, modifier.condition, modifier.duration))))
    return tuple(lines)


def effect_lines(effect: Effect) -> tuple[Line, ...]:
    if not effect.visible:
        return ()
    fields = dict(effect.facts)
    raw_target = fields.get("目标", "")
    target = EFFECT_RECIPIENTS.get(raw_target, raw_target)
    if (
        raw_target
        and raw_target not in EFFECT_RECIPIENTS
        and raw_target not in EFFECT_TARGETS.values()
    ):
        target = "目标见详细数据"
    phrases = []
    if effect.camp_text:
        phrases.append(effect.camp_text)
    for label, pattern in EFFECT_AMOUNTS.items():
        if (amount := fields.get(label)) and nonzero(amount):
            formatted = (
                percent(amount)
                if label == "恢复生命比例" and not amount.endswith("%")
                else number_range(amount)
            )
            phrases.append(pattern.format(n=formatted))
    for label, name in EFFECT_STATUSES.items():
        if fields.get(label) == "是":
            phrases.append(name)
    if fields.get("标记") == "是":
        phrases.append("标记自身" if target == "自身" else "施加标记")
    if fields.get("守护") == "是":
        swapped = fields.get("swap_source_and_target", "").casefold() == "true"
        phrases.append("由目标守护自身" if swapped else "守护目标")
    for label in EFFECT_STATS:
        if nonzero(amount := fields.get(label, "")):
            phrases.append(f"{label} {signed(amount)}")
    damage = []
    for suffix in ("修正", ""):
        low = fields.get(f"最小伤害{suffix}", "")
        high = fields.get(f"最大伤害{suffix}", "")
        if low == high and nonzero(low):
            damage.append(f"伤害 {signed(low)}")
        else:
            if nonzero(low):
                damage.append(f"最小伤害 {signed(low)}")
            if nonzero(high):
                damage.append(f"最大伤害 {signed(high)}")
    species = fields.get("对目标种族", "")
    if damage and species in MONSTER_TYPES.values():
        phrases.extend(f"对{species}敌人{change}" for change in damage)
    else:
        phrases.extend(damage)
    if switched := fields.get("切换姿态"):
        mode = MODE_NAMES.get(switched)
        phrases.append(f"切换为{mode}" if mode else "切换姿态")
    condition = ""
    status = fields.get("目标状态要求", "")
    if status in CONDITION_STATES:
        state = CONDITION_STATES[status]
        condition = f"目标{state}时" if status == "tagged" else f"目标处于{state}状态时"
    elif status or fields.get("条件") or (species and species not in MONSTER_TYPES.values()):
        condition = "有额外生效条件"
    chance = f"基础概率 {fields['配置概率']}" if fields.get("配置概率") else ""
    context = (
        "" if (damage and species in MONSTER_TYPES.values()) or phrases == ["标记自身"] else target,
        fields.get("触发", ""),
        condition,
        chance,
        duration_text(fields.get("持续", ""), fields.get("持续类型", "")),
    )
    lines = [(name, together(context)) for name in phrases]
    lines.extend(modifier_lines(effect.modifiers, context))
    return tuple(
        ("\n".join(name for name, _ in entries), note)
        for note, entries in groupby(lines, key=itemgetter(1))
    )


def skill_overview(level: SkillLevel) -> tuple[Section, ...]:
    fields = level.fields
    basics = []
    mode = SKILL_TYPES.get(value(fields, "type"), "")
    accuracy = value(fields, "atk")
    if note := together((mode, f"基础命中 {accuracy}" if nonzero(accuracy) else "")):
        basics.append(note)
    if nonzero(damage := value(fields, "dmg")):
        basics.append(f"武器伤害 {signed(damage)}")
    elif damage and nonzero(accuracy) and fields.get("target"):
        basics.append("按武器基础伤害计算")
    if nonzero(critical := value(fields, "crit")):
        basics.append(f"暴击率 {signed(critical)}")
    if len(movement := fields.get("move", ())) == 2:
        directions = ("后退", "前进")
        basics.extend(
            f"自身{direction} {spaces} 格"
            for direction, spaces in zip(directions, movement, strict=True)
            if nonzero(spaces)
        )
    if cost := value(fields, "cost"):
        basics.append(f"消耗 {cost} 点扎营时间")
    if nonzero(limit := value(fields, "per_battle_limit")):
        basics.append(f"每场战斗限用 {limit} 次")
    if nonzero(limit := value(fields, "use_limit")):
        basics.append(f"使用上限 {limit} 次")
    if fields.get("valid_modes"):
        names = "、".join(dict.fromkeys(filter(None, level.modes)))
        basics.append(f"姿态限制 · {names}" if names else "限指定姿态使用")
    groups = [effect_lines(effect) for effect in level.effects]
    effects = [line for group in groups for line in group]
    if nonzero(heal := value(fields, "heal")):
        effects.insert(0, (f"恢复 {number_range(heal)} 点生命", ""))
    sections = []
    if effects:
        sections.append(("技能效果", tuple(effects)))
    if basics:
        sections.append(("技能数值", tuple((text, "") for text in basics)))
    if any(
        effect.visible and not group for effect, group in zip(level.effects, groups, strict=True)
    ):
        hint = "部分效果需查看详细数据" if effects else "效果配置可在详细数据中查看"
        sections.append(("", ((hint, ""),)))
    return tuple(sections)


def trinket_overview(item: Trinket) -> tuple[Section, ...]:
    sections = []
    if modifiers := modifier_lines(item.modifiers):
        sections.append(("装备效果", modifiers))
    triggers = {}
    for when, effect in item.triggered_effects:
        lines = effect_lines(effect)
        if lines:
            triggers.setdefault(when, []).extend(lines)
    sections.extend((when, tuple(lines)) for when, lines in triggers.items())
    if not sections and (item.modifiers or item.triggered_effects):
        sections.append(("", (("效果配置可在详细数据中查看", ""),)))
    elif any(
        modifier.visible and not (modifier.label or modifier.description)
        for modifier in item.modifiers
    ):
        sections.append(("", (("部分效果需查看详细数据", ""),)))
    return tuple(sections)
