from dataclasses import dataclass, replace

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from darksort.models import ModGroup, ProfileEntry
from darksort.search import ModLocation, search_text
from darksort.settings import MARK_COLORS
from darksort.ui.mod_list import MIME, ROLE, GroupDragHandle, GroupMemberTree, ModList, drag_payload
from darksort.ui.mod_menu import MenuCommand
from darksort.ui.theme import current_theme, icon, problem_color


@dataclass(frozen=True)
class GroupMemberRow:
    entry: ProfileEntry
    name: str
    target: ModLocation
    status: str
    tags: tuple[str, ...] = ()


def icon_control(glyph, title, action, widget=None):
    button = widget if widget is not None else QToolButton()
    button.setObjectName("groupControl")
    button.setIcon(icon(glyph))
    button.setIconSize(QSize(15, 15))
    button.setFixedWidth(23)
    button.setToolTip(title)
    button.setAccessibleName(title)
    if action is not None:
        button.clicked.connect(action)
    return button


class NewGroupButton(QPushButton):
    mods_dropped = Signal(object)

    def show_drop_target(self, active):
        if self.property("ruleDropTarget") == active:
            return
        self.setProperty("ruleDropTarget", active)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def dragEnterEvent(self, event):
        if isinstance(event.source(), ModList) and event.mimeData().hasFormat(MIME):
            self.show_drop_target(True)
            event.acceptProposedAction()
        else:
            self.show_drop_target(False)
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        self.show_drop_target(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.show_drop_target(False)
        payload = drag_payload(event)
        if payload and isinstance(event.source(), ModList):
            QTimer.singleShot(0, self, lambda: self.mods_dropped.emit(payload))
            event.acceptProposedAction()
        else:
            event.ignore()


class GroupShelf(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.data = None
        self.collapsed = set()
        self.search_collapsed = set()
        self.headers = {}
        self.drag_active = False
        self.pending_render = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.search = QLineEdit(placeholderText="搜索分组或 Mod")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("搜索分组或组内 Mod")
        self.search.textChanged.connect(self.filter_groups)
        layout.addWidget(self.search)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        toolbar.addWidget(icon_control("expand", "展开全部分组", lambda: self.expand_all(True)))
        toolbar.addWidget(icon_control("collapse", "折叠全部分组", lambda: self.expand_all(False)))
        toolbar.addStretch()
        templates = QPushButton("载入模板", objectName="quiet")
        templates.setToolTip("从文件载入一个分组模板")
        templates.clicked.connect(window.import_group_template)
        toolbar.addWidget(templates)
        create = NewGroupButton("新建分组", objectName="quiet")
        create.setIcon(icon("plus"))
        create.setAcceptDrops(True)
        create.setToolTip("新建分组，也可以把计划或可用 Mod 拖到这里")
        create.clicked.connect(lambda: window.edit_mod_group())
        create.mods_dropped.connect(lambda payload: window.drop_mods_into_group(payload, ""))
        toolbar.addWidget(create)
        layout.addLayout(toolbar)
        self.empty = QLabel(objectName="muted")
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty)
        self.tree = GroupMemberTree()
        self.tree.setAccessibleName("Mod 分组")
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(8)
        self.tree.setRootIsDecorated(False)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.member_moved.connect(window.move_group_member)
        self.tree.group_moved.connect(window.move_mod_group)
        self.tree.members_dropped.connect(window.drop_mods_into_group)
        self.tree.drag_state_changed.connect(self.set_drag_active)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.member_menu)
        self.tree.itemClicked.connect(self.show_member)
        self.tree.itemActivated.connect(self.show_member)
        self.tree.itemExpanded.connect(lambda item: self.remember_expansion(item, True))
        self.tree.itemCollapsed.connect(lambda item: self.remember_expansion(item, False))
        layout.addWidget(self.tree, 1)

    def set_groups(self, profile_id, groups):
        data = (profile_id, tuple(groups), current_theme())
        if self.data == data:
            return
        if self.data is None or self.data[0] != profile_id:
            self.collapsed = {group.id for group, _ in data[1][1:]}
            self.search_collapsed.clear()
            with QSignalBlocker(self.search):
                self.search.clear()
        self.data = data
        self.tree.profile_id = profile_id
        self.render()

    def expand_all(self, expanded):
        if self.data is None:
            return
        collapsed = self.collapse_state()
        collapsed.clear()
        if not expanded:
            collapsed.update(group.id for group, _ in self.data[1])
        if self.drag_active:
            self.pending_render = True
            return
        self.tree.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self.tree):
                for index in range(self.tree.topLevelItemCount()):
                    item = self.tree.topLevelItem(index)
                    item.setExpanded(expanded)
                    self.update_expansion_control(item.data(0, ROLE), expanded)
        finally:
            self.tree.setUpdatesEnabled(True)

    def filter_groups(self):
        self.search_collapsed.clear()
        self.render()

    def collapse_state(self):
        return self.search_collapsed if self.search.text().strip() else self.collapsed

    def set_drag_active(self, active):
        self.drag_active = active
        if self.pending_render and not active:
            QTimer.singleShot(0, self, self.render)

    def remember_expansion(self, item, expanded):
        data = item.data(0, ROLE)
        if not isinstance(data, str):
            return
        collapsed = self.collapse_state()
        if expanded:
            collapsed.discard(data)
        else:
            collapsed.add(data)
        self.update_expansion_control(data, expanded)

    def update_expansion_control(self, identity, expanded):
        control = self.headers.get(identity)
        if control:
            text = "折叠分组" if expanded else "展开分组"
            if control.accessibleName() == text:
                return
            control.setIcon(icon("down" if expanded else "next"))
            control.setToolTip(text)
            control.setAccessibleName(text)

    def render(self, *_):
        if self.data is None:
            return
        if self.drag_active:
            self.pending_render = True
            return
        self.pending_render = False
        profile_id, groups, _ = self.data
        query = search_text(self.search.text())
        scroll = self.tree.verticalScrollBar()
        position = scroll.value()
        with QSignalBlocker(self.tree):
            self.headers.clear()
            self.tree.clear()
            for group, rows in groups:
                indexed = list(enumerate(rows, 1))
                if query and query not in search_text(group.title):
                    indexed = [
                        (number, row) for number, row in indexed if all(token in search_text(
                            f"{row.name} {row.entry.name} {row.entry.workshop_id or ''} {' '.join(row.tags)}"
                        ) for token in query.split())
                    ]
                    if not indexed:
                        continue
                item = QTreeWidgetItem(self.tree, [group.title])
                item.setData(0, ROLE, group.id)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                item.setSizeHint(0, QSize(0, 32))
                open_group = group.id not in self.collapse_state()
                header = self.make_header(profile_id, group, rows, item, open_group)
                self.tree.setItemWidget(item, 0, header)
                for number, row in indexed:
                    self.add_member(item, number, row)
                item.setExpanded(open_group)
            self.tree.doItemsLayout()
            scroll.setValue(position)
        shown = self.tree.topLevelItemCount()
        self.empty.setVisible(not shown)
        self.empty.setText(
            "没有找到匹配的分组或组员。" if query
            else "将计划或可用 Mod 拖到下方列表或「新建分组」。"
        )

    def make_header(self, profile_id, group, rows, item, expanded):
        theme = current_theme()
        card = QFrame(objectName="modGroupHeader")
        card.setStyleSheet(
            f"QFrame#modGroupHeader {{ background: {theme.tint(group.color, 0.16).name()};"
            f" border: 1px solid {theme.tint(group.color, 0.42).name()};"
            f" border-left: 3px solid {group.color}; border-radius: 6px; }}"
        )
        header = QHBoxLayout(card)
        header.setContentsMargins(3, 2, 3, 2)
        header.setSpacing(2)
        grip = GroupDragHandle(profile_id, group.id, group.title, len(rows), self.tree.drag_return, card)
        icon_control("grip", grip.toolTip(), None, grip)
        grip.setAccessibleName(f"拖动分组 {group.title}")
        grip.drag_state_changed.connect(self.set_drag_active)
        header.addWidget(grip)
        toggle = icon_control("down" if expanded else "next", "折叠分组" if expanded else "展开分组",
                              lambda: item.setExpanded(not item.isExpanded()))
        toggle.setEnabled(bool(rows))
        self.headers[group.id] = toggle
        header.addWidget(toggle)
        name = QLabel(group.title, objectName="section")
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name.setToolTip(group.title)
        header.addWidget(name, 1)
        active = sum(bool(row.target and row.target.side == "profile") for row in rows)
        ready = sum(row.target.side == "library" for row in rows)
        count = QLabel(f"{active}/{len(rows)}", objectName="smallCaps")
        count.setToolTip(f"{active} 项已加入计划，组内共有 {len(rows)} 项")
        header.addWidget(count)
        removing = bool(active and not ready)
        direction = "library" if removing else "profile"
        activate = icon_control(
            "minus" if removing else "plus", "整组移出计划" if removing else "整组加入计划",
            lambda: self.window.apply_mod_group(group.id, direction),
        )
        activate.setEnabled(bool(active or ready))
        header.addWidget(activate)
        more = icon_control("more", f"管理分组 {group.title}", None)
        menu = QMenu(more)
        menu.addAction("整组加入计划", lambda: self.window.apply_mod_group(group.id, "profile")).setEnabled(bool(active or ready))
        menu.addAction("整组移出计划", lambda: self.window.apply_mod_group(group.id, "library")).setEnabled(bool(active))
        menu.addSeparator()
        menu.addAction("编辑名称、颜色和组员顺序…", lambda: self.window.edit_mod_group(group.id))
        if group.locked:
            menu.addAction("取消整组联锁", lambda: self.window.save_mod_group(replace(group, locked=False)))
        menu.addAction("保存为分组模板…", lambda: self.window.export_group_template(group.id))
        menu.addAction("删除分组…", lambda: self.window.delete_mod_group(group.id))
        more.setMenu(menu)
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        header.addWidget(more)
        return card

    @staticmethod
    def add_member(item, number, row):
        child = QTreeWidgetItem(item, [f"{number:02d}  {row.name}"])
        child.setData(0, ROLE, row)
        title = f"{row.name}\n{row.entry.name}" if row.name != row.entry.name else row.name
        child.setToolTip(0, f"{title}\n{row.status}\n单项可拖动调序，Ctrl 或 Shift 多选后可一起拖入计划。")
        child.setFlags(child.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
        theme = current_theme()
        color = {"profile": theme.accent, "library": theme.dim}.get(row.target.side, problem_color("error", theme))
        child.setIcon(0, icon("dot", color, 13))

    def show_member(self, item, _column):
        row = item.data(0, ROLE)
        if isinstance(row, GroupMemberRow):
            self.window.navigate(row.target, focus=False)

    def member_menu(self, point):
        item = self.tree.itemAt(point)
        if not item or not item.parent():
            return
        row, identity = item.data(0, ROLE), item.parent().data(0, ROLE)
        members = [child for child in self.tree.selectedItems() if child.parent()] if item.isSelected() else [item]
        pairs = [(child.parent().data(0, ROLE), child.data(0, ROLE).entry.id) for child in members]
        commands = {"remove_member": MenuCommand(
            lambda: self.window.remove_group_members(pairs),
            title=f"移出所选 {len(pairs)} 项" if len(pairs) > 1 else "",
        )}
        if row.target.side == "group":
            commands["match_member"] = MenuCommand(lambda: self.window.relink_group_member(identity, row.entry.id))
        else:
            commands["locate"] = MenuCommand(lambda: self.window.navigate(row.target))
        selected = [child.data(0, ROLE).target for child in members if child.parent() == item.parent()]
        self.window.show_mod_context_menu(
            self.tree, self.tree.viewport().mapToGlobal(point), "group", row.target, selected, extra=commands,
        )

    def reveal_member(self, group_id, member_id, *, focus):
        for index in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(index)
            if group.data(0, ROLE) != group_id:
                continue
            for child_index in range(group.childCount()):
                child = group.child(child_index)
                if child.data(0, ROLE).entry.id == member_id:
                    group.setExpanded(True)
                    self.tree.setCurrentItem(child)
                    self.tree.scrollToItem(child)
                    if focus:
                        self.tree.setFocus()
                    return
        if self.search.text():
            self.search.clear()
            self.reveal_member(group_id, member_id, focus=focus)


class ModGroupDialog(QDialog):
    def __init__(self, group: ModGroup, title_for, parent=None):
        super().__init__(parent)
        self.group = group
        self.setWindowTitle("编辑 Mod 分组")
        self.resize(490, 450)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.title = QLineEdit(group.title, maxLength=120)
        self.title.setPlaceholderText("例如 机器人系列")
        self.colors = QComboBox()
        for title, color in MARK_COLORS:
            self.colors.addItem(icon("dot", color), title, color)
        if self.colors.findData(group.color) == -1:
            self.colors.addItem(icon("dot", group.color), group.color, group.color)
        self.colors.setCurrentIndex(self.colors.findData(group.color))
        form.addRow("分组名称", self.title)
        form.addRow("分组颜色", self.colors)
        layout.addLayout(form)
        layout.addWidget(QLabel("拖动组员调整整组加入计划的顺序。"))
        self.members = QListWidget()
        self.members.setAccessibleName("分组成员顺序")
        self.members.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.members.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.members.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        for member in group.members:
            item = QListWidgetItem(title_for(member.reference, member.name))
            item.setToolTip(member.name)
            item.setData(ROLE, member)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
            self.members.addItem(item)
        layout.addWidget(self.members, 1)
        remove = QPushButton("移出所选组员", objectName="quiet")
        remove.setEnabled(False)
        self.members.itemSelectionChanged.connect(lambda: remove.setEnabled(bool(self.members.selectedItems())))
        remove.clicked.connect(self.remove_selected)
        layout.addWidget(remove, 0, Qt.AlignmentFlag.AlignLeft)
        buttons = QDialogButtonBox()
        save = buttons.addButton("保留分组", QDialogButtonBox.ButtonRole.AcceptRole)
        save.setObjectName("primary")
        save.setEnabled(bool(group.title))
        self.title.textChanged.connect(lambda text: save.setEnabled(bool(text.strip())))
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def remove_selected(self):
        for item in self.members.selectedItems():
            self.members.takeItem(self.members.row(item))

    def result_group(self):
        members = tuple(self.members.item(i).data(ROLE) for i in range(self.members.count()))
        return replace(self.group, title=self.title.text().strip(), color=self.colors.currentData(),
                       members=members, locked=self.group.locked and len(members) >= 2)
