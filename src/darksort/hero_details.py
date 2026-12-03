"""Equipment, skill, effect, and trinket data from local DD1 definitions."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from math import isfinite

from darksort.actor_assets import LocalAsset
from darksort.hero_localization import resource_bytes

MAX_GAME_DATA = 8 * 1024 * 1024
TOKENS = re.compile(r'//[^\r\n]*|#[^\r\n]*|"((?:[^"\\]|\\.)*)"|([^\s"]+)')
# Compiled strings store six encoded bytes after the open color tag.
DESCRIPTION_COLOR = re.compile(r"<c>[\x01-\x7f]{6}|</c>|\{colour_(?:start\|[^}\r\n]*|end)\}")
DESCRIPTION_FORMAT = re.compile(r"%(?:\d+\$)?[-+#0]*\d*(?:\.\d+)?[diouxXeEfFgGsc](?![A-Za-z])")
type Fields = dict[str, tuple[str, ...]]
type Record = tuple[str, Fields]
type Facts = tuple[tuple[str, str], ...]

RESISTANCES = {
    "stun": "眩晕抗性",
    "poison": "腐蚀抗性",
    "bleed": "流血抗性",
    "disease": "疾病抗性",
    "move": "位移抗性",
    "debuff": "减益抗性",
    "death_blow": "死亡抗性",
    "trap": "陷阱解除",
}
EFFECT_TARGETS = {
    "performer": "施放者",
    "target": "技能目标",
    "performer_group": "施放者全队",
    "performer_group_other": "施放者的其他队友",
    "target_group": "目标全队",
    "target_group_other": "目标的其他队友",
    "individual": "单名队友",
    "self": "自身",
    "party": "全队",
    "party_other": "其他队友",
    "all": "全队",
    "all_other": "其他队友",
}
STATS = {
    "max_hp": "最大生命",
    "damage_low": "最小伤害",
    "damage_high": "最大伤害",
    "attack_rating": "命中",
    "defense_rating": "闪避",
    "protection_rating": "防护",
    "speed_rating": "速度",
    "crit_chance": "暴击",
}
PERCENT_BUFFS = {
    "hp_heal_percent": "治疗量",
    "hp_heal_received_percent": "受到治疗量",
    "stress_dmg_percent": "施加压力",
    "stress_dmg_received_percent": "受到压力",
    "stress_heal_percent": "压力治疗量",
    "stress_heal_received_percent": "受到压力治疗量",
    "damage_received_percent": "受到伤害",
    "poison_chance": "腐蚀技能概率",
    "bleed_chance": "流血技能概率",
    "stun_chance": "眩晕技能概率",
    "debuff_chance": "减益技能概率",
    "move_chance": "位移技能概率",
    "resolve_check_percent": "美德概率",
    "scouting_chance": "侦察概率",
    "party_surprise_chance": "己方被突袭概率",
    "monsters_surprise_chance": "敌方被突袭概率",
    "food_consumption_percent": "食物消耗",
    "resolve_xp_bonus_percent": "阅历获得",
    "damage_reflect_percent": "反伤",
}
EFFECT_FIELDS = {
    "dotbleed": "流血伤害",
    "dotpoison": "腐蚀伤害",
    "heal": "恢复生命",
    "heal_percent": "恢复生命比例",
    "healstress": "减轻压力",
    "stress": "施加压力",
    "health_damage": "生命伤害",
    "push": "击退",
    "pull": "拉近",
    "light": "火把",
    "torch_increase": "火把提高",
    "torch_decrease": "火把降低",
    "initiative_change": "行动顺序",
    "set_mode": "切换姿态",
    "monstertype": "对目标种族",
    "keyStatus": "目标状态要求",
    "damage_low_multiply": "最小伤害修正",
    "damage_high_multiply": "最大伤害修正",
    "damage_low_add": "最小伤害",
    "damage_high_add": "最大伤害",
    "attack_rating_add": "命中",
    "defense_rating_add": "闪避",
    "speed_rating_add": "速度",
    "crit_chance_add": "暴击",
    "protection_rating_add": "防护",
}
CAMP_EFFECTS = {
    "health_heal_max_health_percent": ("恢复最大生命", True),
    "health_damage_max_health_percent": ("扣除最大生命", True),
    "stress_heal_amount": ("减轻压力", False),
    "stress_damage_amount": ("施加压力", False),
    "remove_disease": ("移除疾病", None),
    "remove_bleeding": ("移除流血", None),
    "remove_poison": ("移除腐蚀", None),
    "remove_deaths_door_recovery_buffs": ("移除濒死恢复减益", None),
    "reduce_ambush_chance": ("降低夜袭概率", True),
    "reduce_torch": ("降低火把", False),
    "loot": ("获得物品", False),
}
MODE_NAMES = {"human": "人形", "beast": "兽形"}
MONSTER_TYPES = {"beast": "野兽", "human": "人类", "eldritch": "异魔", "unholy": "邪秽"}
BUFF_CONDITIONS = {
    "meleeonly": "近战技能",
    "rangedonly": "远程技能",
    "firstroundonly": "首回合",
    "lightbelow": "火把低于",
    "lightabove": "火把高于",
    "skill": "使用技能",
    "monsterType": "对目标种族",
    "has_item_id": "携带物品",
}
CONDITION_STATES = {
    "bleeding": "流血",
    "poisoned": "腐蚀",
    "stunned": "眩晕",
    "tagged": "被标记",
}
KNOWN_DURATIONS = {
    "combat_end": "战斗结束时结算",
    "quest_end": "任务结束时移除",
    "quest_complete": "完成任务时移除",
    "activity_end": "活动结束时移除",
}
TRINKET_TRIGGERS = {
    "attack_skill_additional_effects": "攻击时追加",
    "riposte_skill_additional_effects": "反击时追加",
    "heal_skill_additional_effects": "治疗时追加",
}


@dataclass(frozen=True, slots=True)
class EquipmentLevel:
    tier: int
    fields: Fields


@dataclass(frozen=True, slots=True)
class Modifier:
    label: str = ""
    change: str = ""
    condition: str = ""
    duration: str = ""
    description: str = ""
    details: str = ""
    visible: bool = True
    tooltip_only: bool = False


@dataclass(frozen=True, slots=True)
class Effect:
    name: str
    facts: Facts = ()
    buffs: tuple[str, ...] = ()
    modifiers: tuple[Modifier, ...] = ()
    amount: str = ""
    visible: bool = True
    camp_text: str = ""


@dataclass(frozen=True, slots=True)
class SkillLevel:
    fields: Fields
    effects: tuple[Effect, ...] = ()
    modes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Skill:
    id: str
    kind: str
    levels: tuple[SkillLevel, ...]
    name: str = ""
    actions: tuple[str, ...] = ()
    icon: LocalAsset | None = None


@dataclass(frozen=True, slots=True)
class Trinket:
    id: str
    classes: tuple[str, ...]
    rarity: str
    facts: Facts
    buff_ids: tuple[str, ...]
    source: str
    asset: LocalAsset
    triggers: tuple[tuple[str, tuple[str, ...]], ...] = ()
    name: str = ""
    modifiers: tuple[Modifier, ...] = ()
    triggered_effects: tuple[tuple[str, Effect], ...] = ()
    icon: LocalAsset | None = None


def darkest_records(data: bytes) -> list[Record]:
    text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    records = []
    current = None
    field_name = None
    for match in TOKENS.finditer(text.split("\0", 1)[0]):
        quoted, token = match.groups()
        if quoted is None and token is None:
            continue
        if token and token.endswith(":") and token[:-1].isidentifier():
            current = {}
            records.append((token[:-1].casefold(), current))
            field_name = None
        elif current is not None:
            if token and token.startswith(".") and token[1:].isidentifier():
                field_name = token[1:].casefold()
                current[field_name] = []
            elif field_name is not None:
                text = re.sub(r'\\(["\\])', r"\1", quoted) if quoted is not None else token
                current[field_name].append(text)
    return [
        (kind, {key: tuple(values) for key, values in fields.items()}) for kind, fields in records
    ]


def read_records(asset: LocalAsset | None, issues: list[str]) -> list[Record]:
    if asset:
        try:
            return darkest_records(resource_bytes(asset, MAX_GAME_DATA))
        except (OSError, ValueError) as exc:
            issues.append(f"{asset.relative} · {exc}")
    return []


def value(fields: Fields, key: str, default="") -> str:
    return " ".join(fields.get(key, ())) or default


def attr(row: dict, key: str) -> str:
    value = row.get(key)
    if isinstance(value, str):
        return value
    if type(value) is int or type(value) is float and isfinite(value):
        return str(value)
    return ""


def strings(value) -> tuple[str, ...]:
    return (
        tuple(item for item in value if isinstance(item, str) and item)
        if isinstance(value, list)
        else ()
    )


def json_rows(assets: list[LocalAsset], key: str, issues: list[str], cancelled):
    for asset in assets:
        if cancelled():
            return
        try:
            data = json.loads(resource_bytes(asset, MAX_GAME_DATA))
            rows = data.get(key, []) if isinstance(data, dict) else []
            if not isinstance(rows, list):
                raise ValueError(f"{key} 不是列表")
        except (OSError, ValueError, RecursionError) as exc:
            issues.append(f"{asset.root.name} / {asset.relative} · {exc}")
            continue
        for row in rows:
            if isinstance(row, dict):
                yield asset, row


def equipment(records: list[Record], kinds: tuple[str, ...]) -> tuple[EquipmentLevel, ...]:
    levels = {}
    for kind, fields in records:
        if kind not in kinds:
            continue
        number = value(fields, "name").rpartition("_")[2]
        if not number.isascii() or not number.isdecimal() or len(number) > 3:
            number = value(fields, "level")
        tier = (
            int(number)
            if len(number) <= 3 and number.isascii() and number.isdecimal()
            else len(levels)
        )
        levels.setdefault(tier, EquipmentLevel(tier, fields))
    return tuple(levels[number] for number in sorted(levels))


def equipment_stats(weapon: Fields, armour: Fields) -> Facts:
    weapon_speed, armour_speed = value(weapon, "spd"), value(armour, "spd")
    try:
        speed = (
            str(int(weapon_speed or "0") + int(armour_speed or "0"))
            if weapon_speed or armour_speed
            else ""
        )
    except ValueError:
        speed = " + ".join(filter(None, (weapon_speed, armour_speed)))
    pairs = (
        ("生命", value(armour, "hp")),
        ("伤害", "–".join(weapon.get("dmg", ()))),
        ("闪避", value(armour, "def")),
        ("防护", value(armour, "prot")),
        ("暴击", value(weapon, "crit")),
        ("速度", speed),
        ("武器命中修正", value(weapon, "atk")),
    )
    return tuple((label, text) for label, text in pairs if text)


def combat_skills(
    info: list[Record], art: list[Record], files: dict[str, LocalAsset]
) -> list[Skill]:
    arts, groups = defaultdict(list), defaultdict(list)
    for kind, fields in art:
        if name := value(fields, "id"):
            arts[kind, name].append(fields)
    for kind, fields in info:
        if kind in ("combat_skill", "combat_move_skill") and (name := value(fields, "id")):
            groups[kind, name].append(SkillLevel(fields))
    skills = []
    for (kind, key), levels in groups.items():
        metadata = arts[kind, key]
        actions = tuple(dict.fromkeys(action for row in metadata for action in row.get("anim", ())))
        icon_names = {value(row, "icon").casefold() for row in metadata if value(row, "icon")}
        icon = next(
            (
                asset
                for path, asset in files.items()
                if ".ability." in path
                and path.removesuffix(".png").rpartition(".ability.")[2] in icon_names
                and path.endswith(".png")
            ),
            None,
        )
        skills.append(Skill(key, kind, tuple(levels), actions=actions, icon=icon))
    return skills


def percent(text: str, *, signed=False) -> str:
    try:
        amount = float(text) * 100
    except ValueError:
        return text
    if not isfinite(amount):
        return text
    return f"{amount:+.5g}%" if signed else f"{amount:.5g}%"


def camping_effect(row: dict) -> Effect:
    kind, subtype, amount = (attr(row, key) for key in ("type", "sub_type", "amount"))
    label, fractional = CAMP_EFFECTS.get(kind, (kind or "未命名效果", False))
    if kind == "buff":
        label = subtype or "增益或减益"
    if fractional is None:
        shown = ""
    else:
        shown = percent(amount) if fractional else amount
    facts = []
    if selection := attr(row, "selection"):
        facts.append(("目标", EFFECT_TARGETS.get(selection, selection)))
    chance = row.get("chance")
    if isinstance(chance, dict) and (amount_chance := attr(chance, "amount")):
        facts.append(("配置概率", percent(amount_chance)))
    requirements = row.get("requirements")
    if isinstance(requirements, list):
        conditions = []
        for condition in requirements:
            if isinstance(condition, dict):
                conditions.append(" ".join(attr(condition, key) for key in condition).strip())
            elif isinstance(condition, str):
                conditions.append(condition)
        if conditions := [condition for condition in conditions if condition]:
            facts.append(("条件", "、".join(conditions)))
    camp_text = ""
    if kind in CAMP_EFFECTS:
        if kind == "health_heal_max_health_percent":
            camp_text = f"恢复最大生命值的 {shown}" if shown else ""
        elif kind == "health_damage_max_health_percent":
            camp_text = f"扣除最大生命值的 {shown}" if shown else ""
        elif kind == "loot":
            camp_text = label
        else:
            camp_text = " ".join(filter(None, (label, shown)))
    return Effect(
        " ".join(filter(None, (label, shown))) if kind != "buff" else label,
        tuple(facts),
        (subtype,) if kind == "buff" and subtype else (),
        amount=amount if kind == "buff" else "",
        camp_text=camp_text,
    )


def camping_skills(assets: list[LocalAsset], hero_ids: set[str], issues: list[str], cancelled):
    by_hero = defaultdict(lambda: defaultdict(list))
    for _, row in json_rows(assets, "skills", issues, cancelled):
        if not (name := attr(row, "id")):
            continue
        fields = {
            key: (text,) for key in ("level", "cost", "use_limit") if (text := attr(row, key))
        }
        effects = row.get("effects")
        entries = (
            tuple(camping_effect(item) for item in effects if isinstance(item, dict))
            if isinstance(effects, list)
            else ()
        )
        for hero in strings(row.get("hero_classes")):
            if hero in hero_ids:
                by_hero[hero][name].append(SkillLevel(fields, entries))
    return {
        hero: [Skill(name, "camping_skill", tuple(levels)) for name, levels in groups.items()]
        for hero, groups in by_hero.items()
    }


def combat_effect(fields: Fields) -> Effect:
    name = value(fields, "name")
    facts = []
    for key, label in EFFECT_FIELDS.items():
        if field := " ".join(fields.get(key, ())):
            if key == "monstertype":
                field = MONSTER_TYPES.get(field, field)
            facts.append((label, field))
    switches = {
        "stun": "眩晕",
        "shuffletarget": "打乱站位",
        "clear_dotbleed": "清除流血",
        "clear_dotpoison": "清除腐蚀",
        "riposte": "反击",
        "mark": "标记",
        "tag": "标记",
        "guard": "守护",
        "unstealth": "破除潜行",
        "clear_riposte": "解除反击",
        "clear_debuff": "清除减益",
    }
    for key, label in switches.items():
        if value(fields, key).casefold() not in ("", "0", "false"):
            facts.append((label, "是"))
    buffs = fields.get("buff_ids", ())
    handled = {
        "name",
        "target",
        "chance",
        "duration",
        "buff_duration_type",
        "buff_ids",
        "on_hit",
        "on_miss",
        "queue",
        "apply_once",
        "curio_result_type",
        "has_description",
        "can_apply_on_death",
        "combat_stat_buff",
        *EFFECT_FIELDS,
        *switches,
    }
    facts.extend(
        (key, text) for key in fields if key not in handled and (text := value(fields, key))
    )
    if target := value(fields, "target"):
        facts.append(("目标", EFFECT_TARGETS.get(target, target)))
    for key, label in (
        ("chance", "配置概率"),
        ("duration", "持续"),
        ("buff_duration_type", "持续类型"),
    ):
        if field := value(fields, key):
            facts.append((label, field))
    hit, miss = value(fields, "on_hit").casefold(), value(fields, "on_miss").casefold()
    if hit == "true" and miss == "false":
        facts.append(("触发", "命中时"))
    elif hit == "false" and miss == "true":
        facts.append(("触发", "未命中时"))
    return Effect(
        name, tuple(facts), buffs, visible=value(fields, "has_description").casefold() != "false"
    )


def effect_library(assets: list[LocalAsset], needed: set[str], issues: list[str], cancelled):
    result = {}
    for asset in assets:
        if cancelled() or len(result) == len(needed):
            break
        for kind, fields in read_records(asset, issues):
            if (
                kind == "effect"
                and (name := value(fields, "name")) in needed
                and name not in result
            ):
                result[name] = combat_effect(fields)
    return result


def buff_library(assets: list[LocalAsset], needed: set[str], issues: list[str], cancelled):
    result = {}
    if needed:
        for _, row in json_rows(assets, "buffs", issues, cancelled):
            if (key := attr(row, "id")) in needed:
                result.setdefault(key, row)
    return result


def duration_text(amount: str, kind: str) -> str:
    if kind == "combat_end" and amount.isascii() and amount.isdecimal() and amount.strip("0"):
        return f"持续 {amount} 场战斗"
    if kind in KNOWN_DURATIONS:
        return KNOWN_DURATIONS[kind]
    if kind in ("", "after_round") and amount.isascii() and amount.isdecimal():
        return f"持续 {amount} 回合" if amount.strip("0") else ""
    return "持续时间见详细数据" if amount or kind else ""


def condition_text(rule: str, condition: str, inverted: bool) -> str:
    if rule == "firstroundonly":
        return "首回合后" if inverted else "仅首回合"
    if rule in ("meleeonly", "rangedonly"):
        name = BUFF_CONDITIONS[rule]
        return f"使用{name}以外的技能时" if inverted else f"使用{name}时"
    if rule in ("lightbelow", "lightabove") and condition:
        operators = ("低于", "及以上") if rule == "lightbelow" else ("高于", "及以下")
        return f"火把 {condition} {operators[1]}" if inverted else f"火把{operators[0]} {condition}"
    if rule == "actorStatus" and condition in CONDITION_STATES:
        marker = CONDITION_STATES[condition]
        if condition == "tagged":
            return f"面对{'未' if inverted else ''}{marker}的敌人时"
        return f"面对{'未' if inverted else ''}处于{marker}状态的敌人时"
    if rule == "monsterType" and condition in MONSTER_TYPES.values():
        return f"面对{'非' if inverted else ''}{condition}敌人时"
    if rule == "riposte":
        return "未开启反击时" if inverted else "开启反击时"
    if rule == "is_guarded":
        return "未受到守护时" if inverted else "受到守护时"
    if rule == "is_guarding":
        return "未守护队友时" if inverted else "守护队友时"
    if rule == "at_deaths_door":
        return "未处于濒死状态时" if inverted else "濒死时"
    return "满足特定条件时"


def description_keys(row: dict) -> tuple[str, ...]:
    kind, subtype = attr(row, "stat_type"), attr(row, "stat_sub_type")
    keys = [f"buff_description_{attr(row, 'id')}"]
    if kind:
        keys.insert(0, f"buff_stat_tooltip_{kind}" + (f"_{subtype}" if subtype else ""))
    return tuple(keys)


def clean_description(text: str) -> str:
    text = DESCRIPTION_COLOR.sub("", text).replace("%%", "\0")
    if DESCRIPTION_FORMAT.search(text):
        return ""
    text = text.replace("\0", "%")
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def describe_buff(row: dict, amount: str = "") -> Modifier:
    kind, subtype = attr(row, "stat_type"), attr(row, "stat_sub_type")
    amount = amount or attr(row, "amount")
    if kind == "resistance":
        label = RESISTANCES.get(subtype, "")
        raw_label = label or subtype
        shown = percent(amount, signed=True)
    elif kind in ("combat_stat_add", "combat_stat_multiply"):
        label = STATS.get(subtype, "")
        raw_label = label or subtype
        if kind == "combat_stat_multiply" or subtype in (
            "attack_rating",
            "defense_rating",
            "protection_rating",
            "crit_chance",
        ):
            shown = percent(amount, signed=True)
        else:
            shown = signed_number(amount)
    else:
        label = PERCENT_BUFFS.get(kind, "治疗量" if kind == "hp_heal_amount" else "")
        raw_label = label or " / ".join(filter(None, (kind, subtype)))
        shown = percent(amount, signed=True) if kind in PERCENT_BUFFS else signed_number(amount)
    details = [" ".join(filter(None, (raw_label or attr(row, "id"), shown)))]
    condition = ""
    rule = attr(row, "rule_type")
    if rule and rule != "always":
        data = row.get("rule_data")
        condition = attr(data, "string") if isinstance(data, dict) else ""
        if (
            not condition
            and isinstance(data, dict)
            and rule not in ("meleeonly", "rangedonly", "firstroundonly")
        ):
            condition = attr(data, "float")
        if rule == "monsterType":
            condition = MONSTER_TYPES.get(condition, condition)
        inverted = row.get("is_false_rule") is True
        prefix = "条件取反" if inverted else "条件"
        details.append(" ".join(filter(None, (prefix, BUFF_CONDITIONS.get(rule, rule), condition))))
        condition = condition_text(rule, condition, inverted)
    duration, duration_kind = attr(row, "duration"), attr(row, "duration_type")
    if duration or duration_kind:
        details.append(" ".join(filter(None, ("持续", duration, duration_kind))))
    if key := attr(row, "id"):
        details.append(key)
    return Modifier(
        label=label,
        change=shown,
        condition=condition,
        duration=duration_text(duration, duration_kind),
        details=" · ".join(details),
        visible=row.get("has_description") is not False,
    )


def signed_number(text: str) -> str:
    try:
        number = float(text)
    except ValueError:
        return text
    return f"{number:+.5g}" if isfinite(number) else text


def trinket_library(assets: list[LocalAsset], labels: dict, issues: list[str], cancelled):
    result = {}
    for asset, row in json_rows(assets, "entries", issues, cancelled):
        if not (name := attr(row, "id")) or name in result:
            continue
        facts = tuple(
            (label, text)
            for key, label in (
                ("origin_dungeon", "区域"),
                ("price", "价格"),
                ("limit", "持有上限"),
                ("set_id", "套装"),
            )
            if (text := attr(row, key)) and (key != "limit" or text != "0")
        )
        triggers = tuple(
            (TRINKET_TRIGGERS.get(key, key), names)
            for key, value in row.items()
            if key.endswith("_additional_effects") and (names := strings(value))
        )
        result[name] = Trinket(
            name,
            strings(row.get("hero_class_requirements")),
            attr(row, "rarity"),
            facts,
            strings(row.get("buffs")),
            labels[asset.root],
            asset,
            triggers,
        )
    return result


def effect_by_name(name: str, effects: dict[str, Effect]) -> Effect:
    return effects.get(name) or Effect(name, (("状态", "未找到效果定义"),))


def resolve_modifier(key: str, buffs: dict[str, dict], local_description, amount="") -> Modifier:
    if row := buffs.get(key):
        modifier = describe_buff(row, amount)
        if modifier.label:
            return modifier
        description = local_description(description_keys(row))
        return replace(
            modifier,
            description=description,
            tooltip_only=bool(description and attr(row, "stat_type") == "upgrade_discount"),
        )
    description = local_description((f"buff_description_{key}",))
    details = " ".join(filter(None, (key, amount)))
    return Modifier(description=description, details=details)


def resolve_effect(effect: Effect, buffs: dict[str, dict], local_description) -> Effect:
    modifiers = tuple(
        resolve_modifier(key, buffs, local_description, effect.amount) for key in effect.buffs
    )
    return replace(effect, modifiers=modifiers)


def effects_for_skill(
    skill: Skill, effects: dict[str, Effect], buffs: dict[str, dict], local_description
) -> Skill:
    levels = []
    for level in skill.levels:
        entries = level.effects or tuple(
            effect_by_name(name, effects) for name in level.fields.get("effect", ())
        )
        resolved = [resolve_effect(effect, buffs, local_description) for effect in entries]
        modes = tuple(
            MODE_NAMES.get(mode)
            or local_description((f"str_skill_mode_info_{mode}",)).strip("<>：: ")
            for mode in level.fields.get("valid_modes", ())
        )
        levels.append(replace(level, effects=tuple(resolved), modes=modes))
    return replace(skill, levels=tuple(levels))
