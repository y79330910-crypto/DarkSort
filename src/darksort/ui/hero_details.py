from __future__ import annotations

import re
from html import escape

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from darksort.hero_details import value
from darksort.ui.conflict_dialog import plain_label
from darksort.ui.spine_preview import combo, portrait_image
from darksort.ui.workspace_dock import data_table, fill_table

SKILL_KIND = {"combat_skill": "战斗", "combat_move_skill": "移动", "camping_skill": "扎营"}
SKILL_FIELDS = (
    ("type", "类型"),
    ("atk", "命中"),
    ("dmg", "伤害修正"),
    ("crit", "暴击修正"),
    ("heal", "治疗"),
    ("move", "移动"),
    ("cost", "消耗"),
    ("use_limit", "使用次数"),
    ("per_battle_limit", "每场次数"),
    ("valid_modes", "姿态"),
)
RANK_CODE = re.compile(r"([@~?]*)([1-4]*)")


def tooltip(text: str) -> str:
    return "<qt>" + escape(text).replace("\n", "<br>") + "</qt>"


def fact_text(facts) -> str:
    return " · ".join(f"{label} {text}" for label, text in facts)


def effect_text(effect) -> str:
    return "\n".join(filter(None, (effect.name, fact_text(effect.facts), *effect.modifiers)))


def detail_text() -> QPlainTextEdit:
    detail = QPlainTextEdit(readOnly=True)
    detail.setMinimumHeight(95)
    detail.setTabChangesFocus(True)
    return detail


def list_and_detail(parent, table, detail):
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    split = QSplitter(Qt.Orientation.Vertical)
    split.setChildrenCollapsible(False)
    split.addWidget(table)
    split.addWidget(detail)
    split.setStretchFactor(1, 1)
    split.setSizes([170, 340])
    layout.addWidget(split)


class RankRow(QWidget):
    def __init__(self, title):
        super().__init__()
        self.title = title
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(4)
        line.addWidget(QLabel(title, minimumWidth=28))
        self.cells = []
        for _ in range(4):
            cell = QLabel(alignment=Qt.AlignmentFlag.AlignCenter, minimumWidth=22)
            self.cells.append(cell)
            line.addWidget(cell)
        self.caption = plain_label("", "muted")
        self.caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        line.addWidget(self.caption, 1)

    def show_ranks(self, code: str, *, target=False, allows_self=False):
        clean = code.replace(" ", "")
        match = RANK_CODE.fullmatch(clean)
        flags, ranks = match.groups() if match else ("", "")
        sequence = "4321" if not target or "@" in flags else "1234"
        for cell, rank in zip(self.cells, sequence, strict=True):
            enabled = rank in ranks
            style = "badge" if enabled else "muted"
            if cell.objectName() != style:
                cell.setObjectName(style)
                cell.style().unpolish(cell)
                cell.style().polish(cell)
            cell.setText(rank if enabled else "·")
            cell.setToolTip(f"{rank} 号位")
            cell.setVisible(bool(ranks))
        if not match:
            caption = f"配置 {code}"
        elif target and ranks:
            mode = "随机" if "?" in flags else ("多目标" if "~" in flags else "单体")
            caption = f"{'友方' if '@' in flags else '敌方'} · {mode}"
        elif target and "@" in flags:
            caption = "友方"
        else:
            caption = "" if ranks else "无指定站位"
        if target and allows_self:
            caption = " · ".join(filter(None, (caption, "可选自身")))
        self.caption.setText(caption)
        self.setAccessibleName(f"{self.title} {ranks} {caption}")


def level_label(level, skill_kind):
    number = value(level.fields, "level")
    label = (
        f"{int(number) + 1} 级"
        if number.isascii() and number.isdecimal() and len(number) <= 3
        else (number or "默认")
    )
    if skill_kind == "camping_skill" and not number:
        return "扎营"
    modes = value(level.fields, "valid_modes")
    return f"{label} · {modes}" if modes else label


class SkillPanel(QWidget):
    play_requested = Signal(object)

    def __init__(self):
        super().__init__()
        self.records = ()
        self.table = data_table(("技能", "类别"), (0, 55))
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setIconSize(QSize(20, 20))
        self.table.verticalHeader().setDefaultSectionSize(27)
        self.table.currentCellChanged.connect(self.select_skill)
        self.table.cellClicked.connect(self.play_skill)
        self.table.cellActivated.connect(self.play_skill)
        self.level = combo("技能等级")
        self.level.currentIndexChanged.connect(self.show_level)
        self.title = plain_label("", "section")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.launch = RankRow("施放")
        self.target = RankRow("目标")
        self.action = plain_label("", "muted")
        self.action.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail = detail_text()

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(8, 4, 8, 6)
        header = QHBoxLayout()
        header.addWidget(self.title, 1)
        header.addWidget(self.level)
        layout.addLayout(header)
        layout.addWidget(self.launch)
        layout.addWidget(self.target)
        layout.addWidget(self.action)
        layout.addWidget(self.detail, 1)
        list_and_detail(self, self.table, body)

    def set_skills(self, skills, *, keep=False):
        old = self.current()
        level = self.level.currentIndex()
        self.records = skills
        with QSignalBlocker(self.table):
            fill_table(self.table, ((skill.name, SKILL_KIND[skill.kind]) for skill in skills))
            for row, skill in enumerate(skills):
                item = self.table.item(row, 0)
                item.setToolTip(tooltip(f"{skill.name} · {skill.id}"))
                if skill.icon:
                    try:
                        item.setIcon(QIcon(QPixmap.fromImage(portrait_image(skill.icon))))
                    except (OSError, ValueError):
                        pass
            index = next(
                (
                    i
                    for i, skill in enumerate(skills)
                    if old and keep and skill.id == old.id and skill.kind == old.kind
                ),
                0,
            )
            if skills:
                self.table.setCurrentCell(index, 0)
        self.select_skill(self.table.currentRow())
        if keep and level < self.level.count():
            self.level.setCurrentIndex(max(0, level))

    def current(self):
        row = self.table.currentRow()
        return self.records[row] if 0 <= row < len(self.records) else None

    def select_skill(self, row, *_):
        skill = self.records[row] if 0 <= row < len(self.records) else None
        self.title.setText(skill.name if skill else "没有技能记录")
        self.title.setToolTip(tooltip(skill.name) if skill else "")
        self.action.setText(
            "动作 · " + " / ".join(skill.actions) if skill and skill.actions else ""
        )
        self.action.setVisible(bool(skill and skill.actions))
        with QSignalBlocker(self.level):
            self.level.clear()
            if skill:
                for level in skill.levels:
                    self.level.addItem(level_label(level, skill.kind), level)
        self.level.setVisible(bool(skill and len(skill.levels) > 1))
        self.show_level()

    def show_level(self):
        skill, level = self.current(), self.level.currentData()
        show_ranks = bool(skill and level and skill.kind != "camping_skill")
        self.launch.setVisible(show_ranks)
        self.target.setVisible(show_ranks)
        if not skill or not level:
            self.detail.clear()
            return
        if show_ranks:
            self.launch.show_ranks(value(level.fields, "launch"))
            self.target.show_ranks(
                value(level.fields, "target"),
                target=True,
                allows_self=value(level.fields, "self_target_valid").casefold() == "true",
            )
        facts = fact_text(
            (label, text) for key, label in SKILL_FIELDS if (text := value(level.fields, key))
        )
        blocks = [facts] if facts else []
        blocks.extend(effect_text(effect) for effect in level.effects)
        self.detail.setPlainText("\n\n".join(blocks))

    def play_skill(self, row, _column):
        if 0 <= row < len(self.records):
            skill = self.records[row]
            if skill.actions:
                self.play_requested.emit(skill)

    def show_playback(self, name: str, configured: tuple[str, ...]):
        self.action.setText(
            f"动作 · {name}" if name else "此外观没有对应动作 · " + " / ".join(configured)
        )


class TrinketPanel(QWidget):
    def __init__(self):
        super().__init__()
        self.records = ()
        self.table = data_table(("饰品", "稀有度"), (0, 76))
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.currentCellChanged.connect(self.select)
        self.detail = detail_text()
        self.title = plain_label("", "section")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.image = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.image.setFixedSize(42, 42)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(8, 4, 8, 6)
        header = QHBoxLayout()
        header.addWidget(self.image)
        header.addWidget(self.title, 1)
        layout.addLayout(header)
        layout.addWidget(self.detail, 1)
        list_and_detail(self, self.table, body)

    def set_items(self, items):
        self.records = items
        with QSignalBlocker(self.table):
            fill_table(self.table, ((trinket.name, trinket.rarity) for trinket in items))
            if items:
                self.table.setCurrentCell(0, 0)
        self.select(self.table.currentRow())

    def select(self, row, *_):
        trinket = self.records[row] if 0 <= row < len(self.records) else None
        self.title.setText(trinket.name if trinket else "没有职业限定饰品")
        self.image.clear()
        self.image.hide()
        if trinket is None:
            self.detail.clear()
            return
        self.title.setToolTip(tooltip(trinket.name))
        facts = (("来源", trinket.source), ("适用职业", "、".join(trinket.classes)), *trinket.facts)
        if trinket.rarity:
            facts = (("稀有度", trinket.rarity), *facts)
        details = [fact_text(facts), "\n".join(trinket.modifiers), trinket.id]
        details[2:2] = (
            f"{when} · {effect_text(effect)}" for when, effect in trinket.triggered_effects
        )
        self.detail.setPlainText("\n\n".join(filter(None, details)))
        self.detail.setToolTip(tooltip(trinket.asset.relative))
        if trinket.icon:
            try:
                image = portrait_image(trinket.icon)
                if not image.isNull():
                    self.image.setPixmap(
                        QPixmap.fromImage(image).scaled(
                            self.image.size(),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                    self.image.show()
            except (OSError, ValueError):
                pass
