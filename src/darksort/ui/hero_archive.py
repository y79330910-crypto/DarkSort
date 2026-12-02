from __future__ import annotations

from html import escape

from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtGui import QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from darksort.hero_archive import Catalog, Hero, Origin, build_catalog, value
from darksort.search import search_text
from darksort.ui.conflict_dialog import plain_label
from darksort.ui.spine_preview import SpinePreview, portrait_image
from darksort.ui.worker import LatestRead
from darksort.ui.workspace_dock import data_table, fill_table

ROLE = Qt.ItemDataRole.UserRole
SKILL_KIND = {"combat_skill": "战斗", "combat_move_skill": "移动", "camping_skill": "扎营"}
SKILL_FIELDS = (
    ("atk", "命中"),
    ("dmg", "伤害修正"),
    ("crit", "暴击修正"),
    ("heal", "治疗"),
    ("launch", "施放位置"),
    ("target", "目标位置"),
    ("move", "移动"),
    ("cost", "消耗"),
    ("use_limit", "使用次数"),
    ("per_battle_limit", "每场次数"),
    ("valid_modes", "姿态"),
    ("effect", "效果"),
)


def tooltip(text: str) -> str:
    return "<qt>" + escape(text).replace("\n", "<br>") + "</qt>"


def summarize_skill(fields) -> str:
    return " · ".join(
        f"{label} {text}" for key, label in SKILL_FIELDS if (text := value(fields, key))
    )


class HeroArchiveWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("英雄档案馆")
        self.resize(1140, 730)
        self.catalog = Catalog()
        self.hero: Hero | None = None
        self.source_key = None
        self.read = LatestRead(self)
        self.read.completed.connect(self.show_catalog)
        self.read.failed.connect(self.catalog_failed)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索职业名、职业 ID 或 Mod")
        self.search.setAccessibleName("搜索职业")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refill)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self.search.setFocus)
        self.origin = QComboBox()
        self.origin.setAccessibleName("职业来源")
        self.origin.addItem("全部来源")
        for origin in Origin:
            self.origin.addItem(origin.value, origin)
        self.origin.currentIndexChanged.connect(self.refill)
        self.state = QComboBox()
        self.state.setAccessibleName("职业启用状态")
        self.state.addItem("全部状态")
        self.state.addItem("方案已启用", True)
        self.state.addItem("方案未启用", False)
        self.state.currentIndexChanged.connect(self.refill)
        self.list = QListWidget()
        self.list.setAccessibleName("职业列表")
        self.list.setAlternatingRowColors(True)
        self.list.currentItemChanged.connect(self.select)
        self.count = plain_label("", "muted")

        rail = QFrame(objectName="panel")
        left = QVBoxLayout(rail)
        left.addWidget(self.search)
        filters = QHBoxLayout()
        filters.addWidget(self.origin, 1)
        filters.addWidget(self.state, 1)
        left.addLayout(filters)
        left.addWidget(self.list, 1)
        left.addWidget(self.count)
        rail.setMinimumWidth(225)

        self.preview = SpinePreview()
        self.preview.look.currentIndexChanged.connect(self.refresh_avatar)
        self.title = plain_label("", "detailTitle")
        self.subtitle = plain_label("", "muted")
        self.source = plain_label("", "muted")
        self.avatar = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.avatar.setAccessibleName("职业头像")
        self.avatar.setFixedSize(66, 66)
        header = QHBoxLayout()
        header.addWidget(self.avatar)
        identity = QVBoxLayout()
        for label in (self.title, self.subtitle, self.source):
            identity.addWidget(label)
        header.addLayout(identity, 1)

        self.stats = data_table(("属性", "基础值"), (0, 84))
        self.skills = data_table(("技能", "类别", "数据"), (0, 49, 0))
        self.skills.setIconSize(QSize(20, 20))
        self.skills.verticalHeader().setDefaultSectionSize(28)
        self.mods = data_table(("Mod", "贡献", "方案"), (0, 58, 66))
        self.tabs = QTabWidget()
        self.tabs.addTab(self.stats, "基础属性")
        self.tabs.addTab(self.skills, "技能")
        self.tabs.addTab(self.mods, "关联 Mod")
        self.tabs.setMinimumWidth(294)

        details = QWidget()
        detail_layout = QVBoxLayout(details)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        detail_layout.addLayout(header)
        body = QSplitter(Qt.Orientation.Horizontal)
        body.setChildrenCollapsible(False)
        body.addWidget(self.preview)
        body.addWidget(self.tabs)
        body.setStretchFactor(0, 3)
        body.setStretchFactor(1, 2)
        body.setSizes([470, 355])
        detail_layout.addWidget(body, 1)

        self.empty = plain_label("从左侧选择职业查看档案。", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.deck = QStackedWidget()
        self.deck.addWidget(self.empty)
        self.deck.addWidget(details)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(rail)
        split.addWidget(self.deck)
        split.setStretchFactor(1, 1)
        split.setSizes([250, 870])
        self.status = plain_label("", "muted")
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(self)
        layout.addWidget(split, 1)
        layout.addWidget(self.status)
        self.setMinimumSize(910, 590)
        self.search.setFocus()

    def set_sources(self, game, mods, resolved, names, profile, scan_revision):
        scheme = tuple(row.mod.key for row in resolved if row.mod)
        key = game, mods, scheme, tuple(names.items()), scan_revision
        self.profile_name = profile
        if key == self.source_key:
            if self.read.active is None:
                self.update_status()
            return
        self.source_key = key
        self.status.setText(f"当前方案 · {profile}    正在读取职业档案…")
        self.read.submit(
            lambda cancelled: build_catalog(
                game, mods, resolved, display_name=lambda mod: names[mod.key], cancelled=cancelled
            )
        )

    def waiting_for_scan(self, *, finished=False):
        self.status.setText(
            "请在 DarkSort 主窗口扫描本地游戏与 Mod。"
            if finished
            else "正在等待 DarkSort 完成本地扫描…"
        )

    def show_catalog(self, catalog: Catalog):
        self.catalog = catalog
        self.refill()
        self.update_status()

    def update_status(self):
        message = f"当前方案 · {self.profile_name}"
        if self.catalog.issues:
            message += f"    读取提示 {len(self.catalog.issues)} 条"
        self.status.setText(message)
        self.status.setToolTip(
            tooltip("\n".join(self.catalog.issues[:60])) if self.catalog.issues else ""
        )

    def catalog_failed(self, error: str):
        self.status.setText(f"职业档案读取失败 · {error}")
        self.status.setToolTip(tooltip(error))

    def refill(self):
        selected = self.hero.id if self.hero else None
        origin = self.origin.currentData()
        state = self.state.currentData()
        query = search_text(self.search.text())
        match = None
        with QSignalBlocker(self.list):
            self.list.clear()
            for hero in self.catalog.heroes:
                if origin is not None and hero.origin != origin:
                    continue
                if state is not None and (hero.origin != Origin.MOD or hero.active != state):
                    continue
                if not hero.matches(query):
                    continue
                item = QListWidgetItem(f"{hero.name}\n{hero.status}")
                item.setData(ROLE, hero)
                item.setSizeHint(QSize(0, 40))
                item.setToolTip(tooltip(f"{hero.name} · {hero.id}\n{hero.status}"))
                self.list.addItem(item)
                if hero.id == selected:
                    self.list.setCurrentItem(item)
                    match = item
        self.count.setText(f"{self.list.count()} / {len(self.catalog.heroes)} 个职业")
        if not self.catalog.heroes:
            self.empty.setText("没有找到职业。可在 DarkSort 的「扫描路径」检查 DD1 安装位置。")
        elif not self.list.count():
            self.empty.setText("没有符合搜索或筛选条件的职业。")
        else:
            self.empty.setText("从左侧选择职业查看档案。")
        self.select(match)

    def select(self, item, _previous=None):
        hero = item.data(ROLE) if item else None
        if hero is self.hero:
            return
        old = self.hero
        self.hero = hero
        if not hero:
            self.preview.set_looks(())
            self.avatar.clear()
            self.deck.setCurrentIndex(0)
            return
        self.title.setText(hero.name)
        self.subtitle.setText(
            " · ".join(
                dict.fromkeys(
                    filter(
                        None,
                        (hero.english if hero.english != hero.name else "", hero.id, hero.status),
                    )
                )
            )
        )
        self.source.setText(f"职业定义 · {hero.source}")
        self.source.setToolTip(tooltip("\n".join(hero.notes)) if hero.notes else "")
        fill_table(self.stats, hero.stats)
        self.fill_skills(hero)
        fill_table(
            self.mods,
            (
                (
                    mod.title,
                    "职业" if mod.definition else "资源",
                    "已启用" if mod.active else "未启用",
                )
                for mod in hero.mods
            ),
        )
        for row, mod in enumerate(hero.mods):
            item = self.mods.item(row, 0)
            item.setToolTip(tooltip(" · ".join(filter(None, (mod.title, mod.workshop_id)))))
        self.tabs.setTabText(2, f"关联 Mod ({len(hero.mods)})")
        self.preview.set_looks(hero.appearances, keep_choice=bool(old and old.id == hero.id))
        self.refresh_avatar()
        self.deck.setCurrentIndex(1)

    def fill_skills(self, hero):
        fill_table(
            self.skills,
            (
                (skill.name, SKILL_KIND[skill.kind], summarize_skill(skill.levels[0]))
                for skill in hero.skills
            ),
        )
        for row, skill in enumerate(hero.skills):
            names = [f"{skill.name} · {skill.id}"]
            if skill.action:
                names.append(f"动作 {skill.action}")
            item = self.skills.item(row, 0)
            item.setToolTip(tooltip("\n".join(names)))
            if skill.icon:
                try:
                    image = portrait_image(skill.icon)
                    item.setIcon(QIcon(QPixmap.fromImage(image)))
                except (OSError, ValueError):
                    pass
            levels = [
                f"等级 {value(fields, 'level', '0')}   {summarize_skill(fields)}"
                for fields in skill.levels
            ]
            self.skills.item(row, 2).setToolTip(tooltip("\n".join(levels)))

    def refresh_avatar(self):
        look = self.preview.look.currentData()
        if look:
            try:
                image = portrait_image(look.portrait())
            except (OSError, ValueError):
                image = None
            if image is not None and not image.isNull():
                self.avatar.setPixmap(
                    QPixmap.fromImage(image).scaled(
                        self.avatar.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                return
        self.avatar.clear()

    def done(self, result):
        self.read.cancel()
        self.preview.clear(close=True)
        super().done(result)
