"""Local evidence from installed project descriptions, not dependency rules.

Only narrowly stated top/bottom preferences get a direction. Neither category
classification nor the order checker is allowed to turn author prose into rules.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from darksort.redaction import redact_diagnostic_text

TAGS = re.compile(r"\[/?(?:b|u|i|h[1-6]|list|\*|quote|spoiler|url|table|tr|td|th)(?:=[^\]]{0,600})?\]", re.I)
LINK = re.compile(r"\[img\][^\r\n]{0,600}?\[/img\]|https?://[^\s\[\]]+", re.I)
ORDER_SECTION = re.compile(
    r"^(?:mod\s*)?(?:load(?:ing)?\s*order|加载顺序|排序(?:说明|建议)?|优先级|前置(?:需求|说明)?|requirements?|dependencies)\s*[:：]?$",
    re.I,
)
ORDER_CLUE = re.compile(
    r"排序|加载顺序|加载优先|置[顶底]|排(?:到|在|至)|放(?:到|在|至).{0,26}(?:上|下|前|后)|"
    r"置于.{0,26}(?:上|下|前|后)|前置|依赖|需要.{0,40}(?:mod|dlc)|"
    r"\bload(?:ing)?\s*order\b|\b(?:requires?|depends? on)\b.{0,55}\b(?:mod|dlc)\b|"
    r"\b(?:above|below)\b.{0,45}\b(?:mod|patch|class|skin)\b|"
    r"\b(?:load(?:ed)?|place[ds]?|put|move[ds]?)\b.{0,70}\b(?:above|below|first|last|before|after)\b",
    re.I,
)
SPECIFIC = re.compile(
    r"\b(?:put|place|move|load|keep|want)\s+(?:(?:this|the|my)\s+(?:one|mod|patch)\b|this\b|it\b)"
    r"\s+(?:at|on|to)\s+the\s+(?:very\s+)?(top|bottom)\s+of\s+(?:the|your)\s+load(?:ing)?\s*order\b|"
    r"(?:将|把)?(?:该|此|本)\s*(?:mod|模组|补丁)\s*(?:请|应|必须|需要|建议|务必)?"
    r"\s*(?:放在|放到|移到|置于|排在|排到)?\s*(?:加载顺序|列表)?\s*(置顶|置底|最上方|最下方|最前面|最后面)",
    re.I,
)
HEDGE = re.compile(
    r"\b(?:not|don't|never|unless|except|if|instead|avoid|optionally|other\s+mods?\s+(?:at|on))\b|"
    r"不|无需|除非|如果|不要|可选|仅在|假如|没必要|[?？]", re.I,
)


@dataclass(frozen=True)
class AuthorClue:
    line: int
    text: str
    direction: str = ""


def author_clues(description: str, secret: str = "") -> tuple[AuthorClue, ...]:
    cleaned = redact_diagnostic_text(description[:24_000], secret)
    clues, section, seen = [], 0, set()
    for n, line in enumerate(cleaned.splitlines(), 1):
        line = " ".join(TAGS.sub("", LINK.sub("", line)).split())
        if not line or line.strip(".…:： -*") == "":
            continue
        if ORDER_SECTION.fullmatch(line):
            section = n
            continue
        match = ORDER_CLUE.search(line)
        explicit = SPECIFIC.search(line)
        if not (match or explicit or (section and n - section <= 6)):
            section = 0
            continue
        section = 0
        if line in seen:
            continue
        seen.add(line)
        direction = ""
        if explicit and not HEDGE.search(line):
            location = (explicit[1] or explicit[2]).casefold()
            direction = "偏上" if location in {"top", "置顶", "最上方", "最前面"} else "偏下"
        start = max(0, (explicit or match).start() - 55) if match or explicit else 0
        quote = ("…" if start else "") + line[start:start+210] + ("…" if len(line) > start+210 else "")
        clues.append(AuthorClue(n, quote, direction))
        if len(clues) >= 10:
            break
    return tuple(sorted(clues, key=lambda c: not c.direction)[:3])
