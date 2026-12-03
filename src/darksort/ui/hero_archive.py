from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from darksort.hero_archive import Catalog, Hero, Origin, build_catalog
from darksort.search import search_text
from darksort.ui.conflict_dialog import plain_label
from darksort.ui.hero_details import SkillPanel, TrinketPanel, tooltip
from darksort.ui.spine_preview import SpinePreview, combo, portrait_image
from darksort.ui.worker import LatestRead
from darksort.ui.workspace_dock import data_table, fill_table

ROLE = Qt.ItemDataRole.UserRole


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
        self.mod_key = ""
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
        self.mod_filter = QWidget()
        self.mod_caption = plain_label("", "muted")
        self.mod_caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        clear_mod = QPushButton("×", clicked=self.clear_mod_filter)
        clear_mod.setAccessibleName("清除 Mod 筛选")
        clear_mod.setToolTip("查看全部职业")
        clear_mod.setFixedWidth(30)
        mod_row = QHBoxLayout(self.mod_filter)
        mod_row.setContentsMargins(0, 0, 0, 0)
        mod_row.addWidget(self.mod_caption, 1)
        mod_row.addWidget(clear_mod)
        self.mod_filter.hide()

        rail = QFrame(objectName="panel")
        left = QVBoxLayout(rail)
        left.addWidget(self.search)
        filters = QHBoxLayout()
        filters.addWidget(self.origin, 1)
        filters.addWidget(self.state, 1)
        left.addLayout(filters)
        left.addWidget(self.mod_filter)
        left.addWidget(self.list, 1)
        left.addWidget(self.count)
        rail.setMinimumWidth(225)

        self.preview = SpinePreview()
        self.preview.appearance_changed.connect(self.refresh_avatar)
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

        self.stats = data_table(("属性", "数值"), (0, 84))
        equipment = QWidget()
        growth = QVBoxLayout(equipment)
        growth.setContentsMargins(5, 5, 5, 5)
        levels = QHBoxLayout()
        self.weapon_level = combo("武器等级")
        self.armour_level = combo("护甲等级")
        for label, choice in (("武器", self.weapon_level), ("护甲", self.armour_level)):
            choice.setMinimumContentsLength(4)
            choice.currentIndexChanged.connect(self.fill_stats)
            levels.addWidget(QLabel(label))
            levels.addWidget(choice, 1)
        growth.addLayout(levels)
        growth.addWidget(self.stats, 1)
        self.skills = SkillPanel()
        self.skills.play_requested.connect(self.play_skill)
        self.trinkets = TrinketPanel()
        self.mods = data_table(("Mod", "贡献", "方案"), (0, 58, 66))
        self.resources = data_table(("资源", "文件", "来源"), (48, 0, 0))
        self.resource_path = plain_label("", "muted")
        self.resource_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.resource_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.resource_records = ()
        self.resources.currentCellChanged.connect(self.show_resource_path)
        self.preview.resources_changed.connect(self.show_resources)
        sources = QWidget()
        source_layout = QVBoxLayout(sources)
        source_layout.setContentsMargins(5, 5, 5, 5)
        source_layout.addWidget(self.resources, 1)
        source_layout.addWidget(self.resource_path)
        self.tabs = QTabWidget()
        self.tabs.addTab(equipment, "属性")
        self.tabs.setTabToolTip(0, "基础属性与装备等级")
        self.tabs.addTab(self.skills, "技能")
        self.tabs.addTab(self.trinkets, "饰品")
        self.tabs.setTabToolTip(2, "职业限定饰品")
        self.tabs.addTab(self.mods, "关联")
        self.tabs.addTab(sources, "资源")
        self.tabs.setTabToolTip(4, "当前外观与动作的本地文件来源")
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

    def filter_mod(self, key: str, title: str):
        self.mod_key = key
        self.mod_caption.setText(f"Mod · {title}")
        self.mod_caption.setToolTip(tooltip(title))
        self.mod_filter.show()
        with QSignalBlocker(self.search), QSignalBlocker(self.origin), QSignalBlocker(self.state):
            self.search.clear()
            self.origin.setCurrentIndex(0)
            self.state.setCurrentIndex(0)
        self.refill()

    def clear_mod_filter(self):
        if self.mod_key:
            self.mod_key = ""
            self.mod_filter.hide()
            self.refill()

    def refill(self):
        selected = self.hero.id if self.hero else None
        origin = self.origin.currentData()
        state = self.state.currentData()
        query = search_text(self.search.text())
        match = None
        with QSignalBlocker(self.list):
            self.list.clear()
            for hero in self.catalog.heroes:
                if self.mod_key and not any(mod.key == self.mod_key for mod in hero.mods):
                    continue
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
            if match is None and self.mod_key and self.list.count() == 1:
                match = self.list.item(0)
                self.list.setCurrentItem(match)
        self.count.setText(f"{self.list.count()} / {len(self.catalog.heroes)} 个职业")
        if not self.catalog.heroes:
            self.empty.setText("没有找到职业。可在 DarkSort 的「扫描路径」检查 DD1 安装位置。")
        elif not self.list.count():
            self.empty.setText(
                "该 Mod 在当前筛选中没有关联职业。"
                if self.mod_key
                else "没有符合搜索或筛选条件的职业。"
            )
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
        same_hero = bool(old and old.id == hero.id)
        for selector, levels in (
            (self.weapon_level, hero.weapons),
            (self.armour_level, hero.armours),
        ):
            previous = selector.currentData() if same_hero else None
            with QSignalBlocker(selector):
                selector.clear()
                for level in levels:
                    selector.addItem(f"{level.tier + 1} 级", level.tier)
                selector.setCurrentIndex(max(0, selector.findData(previous)))
            selector.setEnabled(len(levels) > 1)
        self.fill_stats()
        self.skills.set_skills(hero.skills, keep=same_hero)
        self.trinkets.set_items(hero.trinkets)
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
        self.tabs.setTabToolTip(3, f"关联 Mod · {len(hero.mods)} 项")
        label = {Origin.BASE: "原版", Origin.DLC: "DLC 原始外观", Origin.MOD: "职业包外观"}[
            hero.origin
        ]
        self.preview.set_looks(
            hero.appearances,
            keep_choice=same_hero,
            baseline=hero.original_appearances,
            baseline_label=label,
        )
        self.deck.setCurrentIndex(1)

    def fill_stats(self):
        if self.hero:
            fill_table(
                self.stats,
                self.hero.stats_at(
                    max(0, self.weapon_level.currentIndex()),
                    max(0, self.armour_level.currentIndex()),
                ),
            )

    def play_skill(self, skill):
        name = self.preview.play_actions(skill.actions)
        self.skills.show_playback(name, skill.actions)

    def show_resources(self, records):
        order = {"骨骼": 0, "图集": 1, "纹理": 2, "头像": 3}
        self.resource_records = tuple(sorted(records, key=lambda record: order[record.kind]))
        with QSignalBlocker(self.resources):
            fill_table(
                self.resources,
                ((record.kind, record.name, record.source) for record in self.resource_records),
            )
            for row, record in enumerate(self.resource_records):
                if record.asset:
                    self.resources.item(row, 1).setToolTip(
                        tooltip(str(record.asset.root / record.asset.relative))
                    )
            if self.resource_records:
                self.resources.setCurrentCell(0, 1)
        self.show_resource_path(self.resources.currentRow())

    def show_resource_path(self, row, *_):
        if 0 <= row < len(self.resource_records):
            record = self.resource_records[row]
            path = (
                str(record.asset.root / record.asset.relative)
                if record.asset
                else f"未匹配 · {record.name}"
            )
        else:
            path = "动作加载后在此查看本地文件。"
        self.resource_path.setText(path)
        self.resource_path.setToolTip(tooltip(path))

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
