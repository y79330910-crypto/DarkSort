"""Compare declared DD1 skills. This is not a game data interpreter.

Only plain identifiers and a few numeric fields are retained. Duplicate
(id, level) variants deliberately do not produce a made-up effective value.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from darksort.conflicts import Provider
from darksort.mod_files import read_mod_text
from darksort.redaction import redact_diagnostic_text

ROW = re.compile(r"^\s*(combat_skill|riposte_skill)\s*:")
TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[^\s"]+')
IDENTIFIER = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.:-]{0,79}")
NUMERIC = re.compile(r"[-+]?[0-9]{1,4}(?:\.[0-9]{1,4})?%?")
FIELDS = ("atk", "dmg", "crit")


@dataclass
class SkillFile:
    clipped: bool
    combat: int = 0
    riposte: int = 0
    skills: Counter = field(default_factory=Counter)
    counters: dict[str, int] = field(default_factory=dict)
    levels: dict[tuple[str, int], tuple[int, dict] | None] = field(default_factory=dict)
    unidentified: bool = False

    def data(self, secret):
        info = {"combat_skill": self.combat, "riposte_skill": self.riposte, "clipped": self.clipped}
        if not self.unidentified:
            info["unique_combat_ids"] = len(self.skills)
            info["riposte_ids"] = [redact_diagnostic_text(name, secret) for name in list(self.counters)[:4]]
        else:
            info["unidentified_ids"] = True
        return info

    def label(self, secret):
        text = ("只读前段 · " if self.clipped else "") + f"技能声明 {self.combat}，反击声明 {self.riposte}"
        if self.unidentified:
            return text + " · 有 ID 未识别"
        text += f" · 战斗技能 ID {len(self.skills)} 个"
        if self.counters:
            text += " · 反击 " + "、".join(f"{k}（第 {n} 行）" for k, n in list(self.counters.items())[:4])
        return redact_diagnostic_text(text, secret)


def _fields(text):
    tokens = []
    for match in TOKEN.finditer(text):
        if match[0].startswith("//"):
            break
        tokens.append(match[0])
    values = {}
    for index, tag in enumerate(tokens[:-1]):
        if tag in (".id", ".level", ".atk", ".dmg", ".crit"):
            name = tag[1:]
            raw = tokens[index+1]
            value = raw[1:-1] if raw.startswith('"') and raw.endswith('"') else raw
            # Repeated attributes are ambiguous too.
            values[name] = value if name not in values else ""
    return values


def read_declarations(provider: Provider) -> SkillFile | None:
    # Paths must come from the conflict engine, not a model, clipboard, or question.
    try:
        text, clipped = read_mod_text(Path(provider.mod.path), provider.relative)
    except (OSError, ValueError):
        return None
    result = SkillFile(clipped)
    for n, line in enumerate(text.splitlines(), 1):
        if not (match := ROW.match(line)):
            continue
        combat = match[1] == "combat_skill"
        if combat:
            result.combat += 1
        else:
            result.riposte += 1
        fields = _fields(line[match.end():])
        ident = fields.get("id", "")
        if not IDENTIFIER.fullmatch(ident):
            result.unidentified = True
            continue
        if not combat:
            result.counters.setdefault(ident, n)
            continue
        result.skills[ident] += 1
        if re.fullmatch(r"[0-9]{1,3}", fields.get("level", "")):
            key = (ident, int(fields["level"]))
            values = {k: fields[k] for k in FIELDS if NUMERIC.fullmatch(fields.get(k, ""))}
            result.levels[key] = None if key in result.levels else (n, values)
    return result


def skill_differences(first: SkillFile, second: SkillFile, a: int, b: int, secret="") -> list[str]:
    if first.clipped or second.clipped or first.unidentified or second.unidentified:
        return []
    count_changes, extra, lost, examples = [], [], [], []
    for key in dict.fromkeys((*first.skills, *second.skills)):
        before, after = first.skills[key], second.skills[key]
        if not before:
            extra.append(key)
        elif not after:
            lost.append(key)
        elif before != after:
            count_changes.append(f"{key} {before}→{after}")
    lines = []
    if extra:
        lines.append(f"仅 #{b:02d} 的战斗技能 ID（{len(extra)}）：" + "、".join(extra[:8]))
    if lost:
        lines.append(f"仅 #{a:02d} 的战斗技能 ID（{len(lost)}）：" + "、".join(lost[:8]))
    if count_changes:
        if not extra and not lost:
            lines.append(f"两份的 {len(first.skills)} 个战斗技能 ID 相同，声明行数不同不代表新增技能。")
        lines.append("同 ID 声明行数：" + "；".join(count_changes[:6]))
    for (ident, level), before in first.levels.items():
        after = second.levels.get((ident, level))
        if not before or not after or level != 0:
            continue
        changes = [
            f".{k} {before[1][k]}→{after[1][k]}" for k in FIELDS
            if k in before[1] and k in after[1] and before[1][k] != after[1][k]
        ]
        if changes:
            examples.append(f"{ident}（第 {before[0]}→{after[0]} 行）：" + "，".join(changes))
    if examples:
        lines.append("同 ID、.level 0 的唯一声明示例（多条同级定义不推断最终值）：")
        lines.extend(examples[:3])
    if not lines:
        return []
    return [f"数值对照 · #{a:02d} → #{b:02d}（仅比较，不改变顺序）"] + [
        redact_diagnostic_text(text, secret) for text in lines
    ]
