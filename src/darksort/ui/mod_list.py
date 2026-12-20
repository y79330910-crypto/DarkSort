from __future__ import annotations

import json
from bisect import bisect_left, bisect_right

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QDrag, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QListWidget,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QToolTip,
    QTreeWidget,
    QWidget,
)

from darksort.locks import expand_selection, snap_boundary
from darksort.ui import dungeon, tianyi
from darksort.ui.appearance import read_artwork
from darksort.ui.drag_feedback import (
    DragReturn,
    DropCue,
    DropLanding,
    floating_row,
    row_image,
)
from darksort.ui.drag_reflow import DragReflow
from darksort.ui.theme import current_theme, paint_icon, problem_color

MIME = "application/x-darksort-mod-selection"
ROLE = Qt.ItemDataRole.UserRole
ROW_HEIGHT = 29
RELATION_GUTTER = 23
EDGE_COLORS = {
    "above": ("#7cb9f0", "#286aa4"),
    "requires": ("#75caaa", "#257755"),
}
GROUP_COLORS = ("#83b7ec", "#b7a3e9", "#e6b77c", "#7bcfac")
KIND_COLORS = {
    "font": "#77bad9",
    "translation": "#aca6ea",
    "patch": "#dca264",
    "expansion": "#68c89a",
    "region": "#e08982",
    "hero": "#77a9e3",
    "skin": "#d893c1",
    "texture": "#a6bc78",
}


def column_rects(rect: QRect, active: bool) -> dict[str, QRect]:
    left = rect.left() + 8 + (RELATION_GUTTER if active else 0)
    right = rect.right() - 6
    row = {}
    widths = (
        (
            ("status", 26),
            ("version", 64 if rect.width() >= 510 else 0),
            ("category", 91 if rect.width() >= 386 else 0),
        )
        if active
        else (("status", 20),)
    )
    for name, width in widths:
        row[name] = QRect(right - width + 1, rect.top(), width, rect.height())
        right -= width
    if active:
        row["rank"] = QRect(left, rect.top(), 37, rect.height())
        left += 37
    row["art"] = QRect(left, rect.top(), 21, rect.height())
    left += 25
    row["source"] = QRect(left, rect.top(), 22, rect.height())
    left += 23
    row["name"] = QRect(left, rect.top(), max(0, right - left + 1), rect.height())
    return row


def draw_label(painter, rect, text, *, align=Qt.AlignmentFlag.AlignLeft):
    if rect.width() > 0:
        elided = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, align | Qt.AlignmentFlag.AlignVCenter, elided)


class ColumnHeader(QWidget):
    def __init__(self, list_widget):
        super().__init__()
        self.list = list_widget
        self.setFixedHeight(23)
        self.setAccessibleName("计划顺序列" if list_widget.side == "profile" else "可用 Mod 列")
        if list_widget.side == "profile":
            self.setToolTip("蓝线表示上下顺序，绿线表示启用依赖，紧贴行的紫色链扣表示联锁。")
        list_widget.verticalScrollBar().rangeChanged.connect(lambda *_: self.update())

    def paintEvent(self, _event):
        painter = QPainter(self)
        theme = current_theme()
        painter.fillRect(self.rect(), QColor(theme.inset))
        painter.setPen(QColor(theme.border))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        active = self.list.side == "profile"
        columns = column_rects(QRect(0, 0, self.list.viewport().width(), self.height()), active)
        font = self.font()
        font.setPixelSize(10)
        painter.setFont(font)
        painter.setPen(QColor(theme.dim))
        if active:
            paint_icon(painter, QRect(6, 5, 12, 12), "link", QColor(theme.dim))
            draw_label(painter, columns["rank"], "#", align=Qt.AlignmentFlag.AlignHCenter)
            draw_label(painter, columns["category"].adjusted(3, 0, -4, 0), "分类")
            draw_label(painter, columns["version"], "版本")
        draw_label(painter, columns["source"], "来源")
        draw_label(painter, columns["name"], "MOD 名称")
        painter.end()


class ModDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.thumbnails = {}

    def sizeHint(self, option, index):
        return QSize(0, 27 if "group" in (index.data(ROLE) or {}) else ROW_HEIGHT)

    def paint(self, painter: QPainter, option, index):
        data = index.data(ROLE) or {}
        painter.save()
        rect = option.rect
        theme = current_theme()
        if "group" in data:
            self.paint_group(painter, rect, data, option.font,
                             bool(option.state & QStyle.StateFlag.State_MouseOver))
            painter.restore()
            return
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovering = bool(option.state & QStyle.StateFlag.State_MouseOver)
        locked_selection = data.get("value") in self.view.lock_selection
        lock = data.get("lock")
        matched = data.get("value") in self.view.search_marks
        current_match = data.get("value") == self.view.current_match
        linked = data.get("value") in self.view.relation_marks
        pointed = data.get("value") == self.view.detail_mark
        temporary = data.get("temporary")
        relation_color = "#79ceea" if theme.dark else "#206d86"
        search_color = "#efbd79" if theme.dark else "#8c5019"
        lock_color = "#baaaed" if theme.dark else "#604694"
        lock_selected = lock and (selected or locked_selection)
        pulse = self.view.lock_strength if lock and lock.members[0] == self.view.pulsing_lock else 0
        mark = data.get("mark_color")
        inset = RELATION_GUTTER if self.view.side == "profile" else 0
        content = rect.adjusted(inset, 0, 0, 0)
        engraved = dungeon.is_dungeon()
        if not engraved:
            painter.fillRect(rect, QColor(theme.surface))
        angular = engraved or tianyi.is_tianyi()
        paint_plate = dungeon.paint_plate if engraved else tianyi.paint_plate
        stripe = QColor(theme.stripe)
        if engraved:
            stripe.setAlphaF(.45)
        if angular:
            painter.fillRect(QRect(content.left() + 5, rect.bottom(), content.width() - 10, 1),
                             stripe)
        if selected or hovering or linked or matched or pointed or temporary or lock or mark or index.row() % 2 == 0:
            fill = stripe
            if lock_selected or pulse:
                fill = theme.tint(lock_color, 0.23 + pulse * 0.19)
            elif selected:
                fill = QColor(theme.selection)
            elif hovering:
                fill = QColor(theme.raised)
            elif current_match or matched or temporary:
                fill = theme.tint(search_color, 0.11)
            elif linked or pointed:
                fill = theme.tint(relation_color, 0.11)
            elif mark:
                fill = theme.tint(mark, 0.12)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            outline = search_color if current_match or temporary else relation_color if pointed else None
            if outline:
                painter.setPen(QPen(QColor(outline), 1))
            elif lock_selected or pulse:
                painter.setPen(QPen(theme.tint(lock_color, 0.55 + pulse * 0.25), 1))
            elif selected:
                edge = QColor(dungeon.VERMILION) if engraved else theme.tint(theme.accent, 0.45)
                painter.setPen(QPen(edge, 1))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            plate = content.adjusted(4, 1, -4, -1)
            if angular:
                if fill == stripe:
                    painter.fillRect(plate, fill)
                else:
                    paint_plate(painter, plate, 5 if engraved else 6)
            else:
                painter.drawRoundedRect(plate, 6, 6)
        if lock and self.view.side == "profile":
            self.paint_lock(painter, content, index, lock, QColor(lock_color), pulse)
        elif selected:
            if engraved:
                dungeon.paint_notch(painter, content.x() + 7, rect.center().y(), 2.7, QColor(dungeon.VERMILION))
            elif angular:
                tianyi.paint_jade(painter, content.x() + 6, rect.center().y(), 2.8, QColor(theme.accent))
            else:
                painter.fillRect(QRect(content.x() + 4, rect.y() + 5, 2, rect.height() - 10), QColor(theme.accent))
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(theme.accent), 1, Qt.PenStyle.DashLine))
            focus = content.adjusted(3, 1, -3, -1)
            if angular:
                paint_plate(painter, focus, 5 if engraved else 6)
            else:
                painter.drawRoundedRect(focus, 6, 6)
        group_colors = data.get("group_colors", ())
        top, height = rect.y() + 5, rect.height() - 10
        count = min(len(group_colors), height)
        for index_color, color in enumerate(group_colors[:count]):
            start, end = (index_color * height // count), ((index_color + 1) * height // count)
            painter.fillRect(QRect(rect.right() - 4, top + start, 3, end - start), QColor(color))
        if mark:
            x = rect.right() - (8 if group_colors else 4)
            painter.fillRect(QRect(x, top, 2, height), QColor(mark))
        columns = column_rects(rect, data.get("number") is not None)
        mono = QFont("Consolas")
        mono.setPixelSize(11)
        painter.setFont(mono)
        painter.setPen(QColor(theme.dim))
        if "rank" in columns:
            if matched:
                painter.setPen(QColor(search_color))
            draw_label(
                painter, columns["rank"], str(data["number"]), align=Qt.AlignmentFlag.AlignHCenter
            )
            painter.setPen(QColor(theme.dim))
            version = data.get("version", "")
            draw_label(painter, columns["version"], version if version != "未知" else "·")

        source = "workshop" if data.get("source") == "workshop" else "folder"
        hue = "#78b0e5" if source == "workshop" else "#6dc99d"
        if not theme.dark:
            hue = QColor(hue).darker(152).name()
        artwork = QRect(columns["art"].x(), rect.center().y() - 9, 20, 20)
        self.paint_thumbnail(painter, artwork, data.get("preview"))
        src = QRect(columns["source"].x() + 1, rect.center().y() - 6, 13, 13)
        paint_icon(painter, src, source, QColor(hue))

        painter.setFont(option.font)
        painter.setPen(QColor(search_color if matched or temporary or data.get("missing") else theme.text))
        name = f"临时 · {data['name']}" if temporary else data.get("name", "")
        draw_label(painter, columns["name"].adjusted(0, 0, -5, 0), name)
        if "category" in columns:
            self.paint_category(painter, columns["category"], data)
        point = columns["status"].center()
        problem = data.get("problem")
        if problem:
            color = problem_color(problem, theme)
            badge = QRect(point.x() - 10, point.y() - 9, 20, 19)
            painter.setPen(QPen(theme.tint(color, 0.44)))
            painter.setBrush(theme.tint(color, 0.15))
            painter.drawRoundedRect(badge, 5, 5)
            glyph = "alert" if problem == "error" else "warning"
            paint_icon(painter, badge.adjusted(3, 2, -3, -2), glyph, QColor(color))
        elif data.get("warning"):
            paint_icon(painter, QRect(point.x() - 6, point.y() - 6, 12, 12), "warning",
                       QColor(problem_color("warning", theme)))
        elif data.get("available_locked"):
            paint_icon(painter, QRect(point.x() - 7, point.y() - 7, 14, 13), "link", QColor(lock_color))
        elif linked:
            paint_icon(painter, QRect(point.x() - 7, point.y() - 7, 14, 14), "link", QColor(relation_color))
        painter.restore()

    @staticmethod
    def paint_lock(painter, rect, index, lock, color, pulse):
        y = rect.center().y()
        x = rect.left() + 8
        previous = index.siblingAtRow(index.row() - 1).data(ROLE) or {}
        following = index.siblingAtRow(index.row() + 1).data(ROLE) or {}
        start = rect.top() if previous.get("lock") == lock else y
        stop = rect.bottom() + 1 if following.get("lock") == lock else y
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if pulse:
            glow = QColor(color)
            glow.setAlphaF(pulse * 0.32)
            painter.setPen(QPen(glow, 6))
            painter.drawLine(x, start, x, stop)
        painter.setPen(QPen(color, 1.6))
        painter.drawLine(x, start, x, stop)
        glyph = QRect(x - 7, y - 6, 14, 13)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(current_theme().tint(color.name(), 0.15))
        painter.drawRoundedRect(glyph, 3, 3)
        paint_icon(painter, glyph, "link", color)

    def paint_thumbnail(self, painter, rect, path):
        theme = current_theme()
        if path and path not in self.thumbnails:
            if len(self.thumbnails) >= 128:
                self.thumbnails.pop(next(iter(self.thumbnails)))
            self.thumbnails[path] = read_artwork(path, QSize(40, 40))
        image = self.thumbnails.get(path)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(theme.border))
        painter.setBrush(QColor(theme.inset))
        painter.drawRoundedRect(rect, 4, 4)
        if image and not image.isNull():
            painter.save()
            mask = QPainterPath()
            mask.addRoundedRect(rect.x() + 1, rect.y() + 1, rect.width() - 2, rect.height() - 2, 3, 3)
            painter.setClipPath(mask)
            fit = image.scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(rect.center().x() - fit.width() // 2, rect.center().y() - fit.height() // 2, fit)
            painter.restore()
        else:
            paint_icon(painter, rect.adjusted(5, 5, -5, -5), "brand", QColor(theme.dim))

    def paint_group(self, painter, rect, data, font, hovering):
        theme = current_theme()
        color = QColor(GROUP_COLORS[data.get("group_color", 0)])
        if not theme.dark:
            color = color.darker(165)
        painter.fillRect(rect, QColor(theme.surface))
        rect = rect.adjusted(RELATION_GUTTER, 0, 0, 0)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(theme.tint(color.name(), 0.42 if hovering else 0.27), 1))
        painter.setBrush(theme.tint(color.name(), 0.22 if hovering else 0.16))
        title_plate = rect.adjusted(4, 2, -4, -1)
        if dungeon.is_dungeon():
            dungeon.paint_plate(painter, title_plate, 4)
        elif tianyi.is_tianyi():
            tianyi.paint_plate(painter, title_plate)
        else:
            painter.drawRoundedRect(title_plate, 5, 5)
        x, y = rect.left() + 14, rect.center().y()
        painter.setPen(QPen(color, 1.2))
        if data["collapsed"]:
            painter.drawLine(x - 2, y - 4, x + 2, y)
            painter.drawLine(x + 2, y, x - 2, y + 4)
        else:
            painter.drawLine(x - 4, y - 2, x, y + 2)
            painter.drawLine(x, y + 2, x + 4, y - 2)
        font = QFont(font)
        font.setBold(True)
        painter.setFont(font)
        draw_label(painter, rect.adjusted(24, 0, -10, 0), data["name"])

    def paint_category(self, painter, rect, data):
        label = data.get("classification", "")
        if not label or not rect.width():
            return
        theme = current_theme()
        key = data.get("category", "")
        if key not in KIND_COLORS:
            painter.setPen(QColor(theme.dim))
            draw_label(painter, rect.adjusted(3, 0, -5, 0), label)
            return
        hue = QColor(KIND_COLORS[key])
        if not theme.dark:
            hue = hue.darker(155)
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        width = min(rect.width() - 8, painter.fontMetrics().horizontalAdvance(label) + 12)
        chip = QRect(rect.left() + 2, rect.center().y() - 7, width, 15)
        painter.setPen(QPen(theme.tint(hue.name(), 0.40), 1))
        painter.setBrush(theme.tint(hue.name(), 0.13))
        painter.drawRoundedRect(chip, 4, 4)
        painter.setPen(hue)
        draw_label(painter, chip.adjusted(3, 0, -3, 0), label, align=Qt.AlignmentFlag.AlignHCenter)


class GroupDragHandle(QToolButton):
    drag_state_changed = Signal(bool)

    def __init__(self, profile_id, group_id, title, count, feedback, parent=None):
        super().__init__(parent)
        self.payload = {"side": "group", "profile_id": profile_id, "group_id": group_id}
        self.origin = None
        self.result = None
        self.count = count
        self.feedback = feedback
        self.setAccessibleName(f"拖动分组 {title}")
        self.setToolTip("在工作区拖动整组换位，拖进计划启用，拖回可用停用")
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.origin = None
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        if (self.origin is None or not event.buttons() & Qt.MouseButton.LeftButton
                or (event.position().toPoint() - self.origin).manhattanLength() < QApplication.startDragDistance()):
            super().mouseMoveEvent(event)
            return
        pointer = self.mapToParent(self.origin)
        self.origin = self.result = None
        self.setDown(False)
        mime = QMimeData()
        mime.setData(MIME, json.dumps(self.payload).encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        card, hotspot = floating_row(self, self.parentWidget().grab(), self.count, pointer)
        drag.setPixmap(card)
        drag.setHotSpot(hotspot)
        self.feedback.stop()
        self.drag_state_changed.emit(True)
        try:
            action = drag.exec(Qt.DropAction.MoveAction)
            if action == Qt.DropAction.IgnoreAction:
                header = self.parentWidget()
                viewport = self.feedback.parentWidget()
                self.feedback.play(card, QRect(header.mapTo(viewport, QPoint()), header.size()), hotspot)
        finally:
            self.drag_state_changed.emit(False)
        if self.result:
            view, finish = self.result
            QTimer.singleShot(0, view, finish)


def drag_payload(event):
    if not event.mimeData().hasFormat(MIME):
        return {}
    try:
        data = json.loads(bytes(event.mimeData().data(MIME)))
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


class DragScroll:
    def __init__(self, view, refresh):
        self.view = view
        self.refresh = refresh
        self.point = QPoint()
        self.step = 0
        self.timer = QTimer(view, interval=25)
        self.timer.timeout.connect(self.tick)
        view.setAutoScroll(False)

    def follow(self, point):
        self.point = point
        height = self.view.viewport().height()
        margin = min(40, height // 4)
        distance = point.y() - margin if point.y() < margin else max(0, point.y() - height + margin)
        self.step = (1 if distance > 0 else -1) * (2 + abs(distance) // 3) if distance else 0
        if self.step:
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.stop()

    def tick(self):
        bar = self.view.verticalScrollBar()
        previous = bar.value()
        bar.setValue(previous + self.step)
        if bar.value() != previous:
            self.refresh(self.point)

    def stop(self):
        self.timer.stop()


class GroupMemberTree(QTreeWidget):
    member_moved = Signal(str, str, str, bool)
    group_moved = Signal(str, str, bool)
    members_dropped = Signal(object, str)
    drag_state_changed = Signal(bool)

    def __init__(self):
        super().__init__(objectName="groupShelf")
        self.profile_id = ""
        self.dragged = None
        self.press_point = None
        self.drop_source = None
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDropIndicatorShown(False)
        self.drop_cue = DropCue(self.viewport())
        self.drag_return = DragReturn(self.viewport())
        self.reflow = DragReflow(self)
        self.drop_landing = DropLanding(self.viewport())
        self.drag_scroll = DragScroll(self, self.update_drop_feedback)
        self.model().modelAboutToBeReset.connect(self.clear_drop)
        self.model().modelAboutToBeReset.connect(self.drop_landing.stop)
        self.verticalScrollBar().valueChanged.connect(self.drop_landing.stop)

    def drag_row_image(self, item):
        return row_image(self, item, self.indexFromItem(item))

    def mousePressEvent(self, event):
        self.drop_landing.stop()
        if event.button() == Qt.MouseButton.RightButton:
            item = self.itemAt(event.position().toPoint())
            if item and item.parent() and not item.isSelected():
                self.setCurrentItem(item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.press_point = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.press_point = None
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def startDrag(self, _actions):
        item = self.currentItem()
        if not item or not item.parent():
            return
        selected = [row for row in self.selectedItems() if row.parent() and row.parent().isExpanded()]
        if item not in selected:
            selected = [item]
        selected.sort(key=lambda row: (self.indexOfTopLevelItem(row.parent()), row.parent().indexOfChild(row)))
        entries = [row.data(0, ROLE).entry for row in selected]
        members = [(row.parent().data(0, ROLE), entry.id) for row, entry in zip(selected, entries, strict=True)]
        self.dragged = members[0] if len(members) == 1 else None
        payload = {
            "side": "group-member", "profile_id": self.profile_id, "members": members,
            "references": list(dict.fromkeys(entry.reference for entry in entries)),
        }
        mime = QMimeData()
        mime.setData(MIME, json.dumps(payload).encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        rect = self.visualItemRect(item)
        point = self.press_point - rect.topLeft() if self.press_point is not None else None
        card, hotspot = floating_row(
            self, self.drag_row_image(item), len(members), point, title=item.data(0, ROLE).name,
        )
        drag.setPixmap(card)
        drag.setHotSpot(hotspot)
        self.drag_return.stop()
        self.press_point = None
        origin = QPersistentModelIndex(self.indexFromItem(item))
        self.drag_state_changed.emit(True)
        try:
            action = drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.CopyAction,
                               Qt.DropAction.MoveAction)
            if action == Qt.DropAction.IgnoreAction and origin.isValid():
                self.drag_return.play(card, self.visualRect(QModelIndex(origin)), hotspot)
        finally:
            self.dragged = None
            self.clear_drop()
            self.drag_state_changed.emit(False)

    def accepts_drag(self, source, payload):
        return bool(payload) and (
            (source is self and self.dragged is not None)
            or (isinstance(source, GroupDragHandle) and payload.get("profile_id") == self.profile_id
                and isinstance(payload.get("group_id"), str))
            or (isinstance(source, ModList) and payload.get("side") == source.side)
        )

    def dragEnterEvent(self, event):
        source, payload = event.source(), drag_payload(event)
        if self.accepts_drag(source, payload):
            self.drop_source = source
            self.drop_landing.stop()
            if source is self or isinstance(source, GroupDragHandle):
                self.begin_reflow(source, payload)
            self.update_drop_feedback(event.position().toPoint())
            event.acceptProposedAction()
        else:
            self.clear_drop()
            event.ignore()

    def begin_reflow(self, source, payload):
        rows = []
        item = self.topLevelItem(0)
        while item is not None:
            rows.append(item)
            item = self.itemBelow(item)
        removed = []
        for index, item in enumerate(rows):
            parent = item.parent()
            if source is self:
                if (parent and parent.data(0, ROLE) == self.dragged[0]
                        and item.data(0, ROLE).entry.id == self.dragged[1]):
                    removed.append(index)
            elif (parent or item).data(0, ROLE) == payload["group_id"]:
                removed.append(index)
        height = sum(self.visualItemRect(rows[index]).height() for index in removed)
        if 0 < height <= self.viewport().height() * 0.6:
            self.reflow.begin(rows, removed, ROW_HEIGHT)

    def drop_target(self, point):
        if not self.reflow.isHidden():
            item, below, inside_gap = self.reflow.hit(point.y())
            if inside_gap:
                return self.reflow.destination
        else:
            item = self.itemAt(point)
            below = item is not None and point.y() > self.visualItemRect(item).center().y()
        if not item:
            return None
        if self.drop_source is self:
            if self.dragged and item.parent() and item.parent().data(0, ROLE) == self.dragged[0]:
                return item, below
            return None
        child = item.parent()
        group = child or item
        return group, bool(child) or below

    def update_drop_feedback(self, point):
        target = self.drop_target(point)
        if isinstance(self.drop_source, ModList):
            if target:
                rect = self.visualItemRect(target[0])
                if rect.intersected(self.viewport().rect()).height() < 20:
                    rect = self.visualItemRect(self.itemAt(point))
                self.drop_cue.target(rect, "加入此组")
            else:
                y = min(point.y(), max(0, self.viewport().height() - 30))
                self.drop_cue.target(QRect(0, y, self.viewport().width(), 30), "新建分组")
            return True
        if target:
            item, below = target
            if (below and isinstance(self.drop_source, GroupDragHandle)
                    and item.isExpanded() and item.childCount()):
                item = item.child(item.childCount() - 1)
            if self.reflow.gap and id(item) in self.reflow.indices:
                self.drop_cue.hide()
                self.reflow.move_gap(self.reflow.indices[id(item)] + int(below), target)
                return True
            rect = self.visualItemRect(item)
            self.drop_cue.insertion(rect.bottom() + 1 if below else rect.top())
            return True
        item = self.itemAt(point)
        self.reflow.hide()
        if self.drop_source is self and item is not None:
            self.drop_cue.target(self.visualItemRect(item), "仅可在组内调序", rejected=True)
        else:
            self.drop_cue.hide()
        return False

    def dragMoveEvent(self, event):
        point = event.position().toPoint()
        if self.drop_source is not None and self.update_drop_feedback(point):
            self.drag_scroll.follow(point)
            event.acceptProposedAction()
        else:
            self.drag_scroll.stop()
            event.ignore()

    def dragLeaveEvent(self, event):
        self.clear_drop()
        super().dragLeaveEvent(event)

    def clear_drop(self):
        self.drag_scroll.stop()
        self.drop_source = None
        self.reflow.clear()
        self.drop_cue.hide()

    def land_on(self, group_id, member_id=None):
        for index in range(self.topLevelItemCount()):
            group = self.topLevelItem(index)
            if group.data(0, ROLE) != group_id:
                continue
            item = group
            if member_id is not None and group.isExpanded():
                item = next((group.child(row) for row in range(group.childCount())
                             if group.child(row).data(0, ROLE).entry.id == member_id), group)
            rect = self.visualItemRect(item)
            if rect.intersects(self.viewport().rect()):
                self.drop_landing.play(rect, self.drag_row_image(item))
            return

    def dropEvent(self, event):
        source, payload = event.source(), drag_payload(event)
        if not self.accepts_drag(source, payload):
            self.clear_drop()
            event.ignore()
            return
        self.drop_source = source
        target = self.drop_target(event.position().toPoint())
        self.clear_drop()
        if isinstance(source, ModList):
            identity = target[0].data(0, ROLE) if target else ""
            QTimer.singleShot(0, self, lambda: self.members_dropped.emit(payload, identity))
        elif target and isinstance(source, GroupDragHandle):
            item, below = target
            identity = item.data(0, ROLE)
            source.result = self, lambda: self.group_moved.emit(payload["group_id"], identity, below)
        elif target and source is self:
            item, below = target
            group_id, member_id = self.dragged
            target_id = item.data(0, ROLE).entry.id
            QTimer.singleShot(0, self, lambda: self.member_moved.emit(group_id, member_id, target_id, below))
        else:
            event.ignore()
            return
        event.acceptProposedAction()

class ModList(QListWidget):
    dropped = Signal(str, object, int)
    relationship_selected = Signal(str)
    problem_selected = Signal(str)
    menu_requested = Signal(str, object, QPoint)

    def __init__(self, side: str, parent=None):
        super().__init__(parent)
        self.side = side
        self.portrait_pane = "library" if side == "library" else "plan"
        self.profile_id = ""
        self.total_entries = 0
        self.drop_anchor = None
        self.drag_values = ()
        self.press_point = None
        self.reorder_blocked = False
        self.manual_order = False
        self.search_marks = set()
        self.current_match = None
        self.detail_mark = None
        self.relation_marks = set()
        self.relationship_anchor: str | None = None
        self.relationships: list[tuple[str, int, str]] = []
        self.relationship_rows: dict[str, int] = {}
        self.relationship_hits: list[tuple[QRect, str, str]] = []
        self.pressed_relationship: str | None = None
        self.pressed_problem: str | None = None
        self.toggled_lock = False
        self.lock_selection = set()
        self.pulsing_lock = None
        self.lock_strength = 0.0
        self.lock_animation = QVariantAnimation(self)
        self.lock_animation.setStartValue(1.0)
        self.lock_animation.setEndValue(0.0)
        self.lock_animation.setDuration(520)
        self.lock_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.lock_animation.valueChanged.connect(self.update_lock_pulse)
        self.units = []
        self.setObjectName(f"{side}List")
        self.setAccessibleName("可用 Mod" if side == "library" else "计划顺序")
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(False)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setUniformItemSizes(side == "library")
        self.setItemDelegate(ModDelegate(self))
        self.drop_cue = DropCue(self.viewport())
        self.drag_return = DragReturn(self.viewport())
        self.reflow = DragReflow(self, portrait_pane=self.portrait_pane)
        self.drop_landing = DropLanding(self.viewport())
        self.verticalScrollBar().valueChanged.connect(self.drop_landing.stop)
        self.model().modelAboutToBeReset.connect(self.drop_landing.stop)
        self.drag_scroll = DragScroll(self, self.update_drop_position)
        self.model().modelAboutToBeReset.connect(self.clear_drop_line)

    def resizeEvent(self, event):
        # Switching between summary and details can move the selected row just
        # outside the viewport. Do not scroll back to a selection left offscreen.
        item = self.currentItem()
        keep = False
        if item and item.isSelected() and event.oldSize().height() > event.size().height() > 0:
            rect = self.visualItemRect(item)
            keep = rect.isValid() and 0 <= rect.center().y() < event.oldSize().height()
        super().resizeEvent(event)
        if keep:
            self.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)

    def drag_row_image(self, item):
        return row_image(self, item, self.indexFromItem(item))

    @staticmethod
    def row_identity(item):
        row = item.data(ROLE)
        return row.get("entry_id") or row.get("group") or row["value"]

    def scroll_anchor(self):
        if self.drop_anchor is not None:
            return self.drop_anchor
        item = self.itemAt(QPoint(3, 1))
        return (self.row_identity(item), self.visualItemRect(item).top()) if item else None

    def restore_scroll(self, value, anchor):
        self.doItemsLayout()
        bar = self.verticalScrollBar()
        bar.setValue(value)
        if anchor:
            identity, offset = anchor
            for index in range(self.count()):
                item = self.item(index)
                if self.row_identity(item) == identity:
                    bar.setValue(bar.value() + self.visualItemRect(item).top() - offset)
                    break

    def flash_lock(self, identity):
        self.pulsing_lock = identity
        if self.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration) > 0:
            self.lock_animation.stop()
            self.lock_animation.start()

    def update_lock_pulse(self, value):
        self.lock_strength = float(value)
        self.viewport().update()

    def startDrag(self, _supported_actions):
        self.drop_landing.stop()
        items = sorted(self.selectedItems(), key=self.row)
        if not items:
            return
        lead = self.currentItem()
        if lead not in items:
            lead = items[0]
        origin = QPersistentModelIndex(self.indexFromItem(lead))
        rows = [item.data(ROLE) for item in items]
        payload = {
            "side": self.side,
            "profile_id": self.profile_id,
            "values": [row["value"] for row in rows],
            "references": [row["reference"] for row in rows if "reference" in row],
        }
        if self.side == "profile":
            payload["entry_ids"] = [row["entry_id"] for row in rows if "entry_id" in row]
        mime = QMimeData()
        mime.setData(MIME, json.dumps(payload).encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        rect = self.visualItemRect(lead)
        content = self.drag_row_image(lead)
        point = self.press_point - rect.topLeft() if self.press_point is not None else None
        count = len(set(payload["values"]) | self.lock_selection) if self.side == "library" else len(rows)
        card, hotspot = floating_row(self, content, count, point, title=lead.data(ROLE)["name"])
        drag.setPixmap(card)
        drag.setHotSpot(hotspot)
        self.drag_return.stop()
        self.drag_values = tuple(self.item_position(item) for item in items)
        self.press_point = None
        try:
            action = drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.CopyAction,
                               Qt.DropAction.MoveAction)
        finally:
            self.clear_drop_line()
            self.drag_values = ()
        if action == Qt.DropAction.IgnoreAction and origin.isValid():
            self.drag_return.play(card, self.visualRect(QModelIndex(origin)), hotspot)

    def dragEnterEvent(self, event):
        self.drop_landing.stop()
        if self.accepts_drag(event):
            if self.side == "profile" or self.manual_order:
                self.begin_reflow(event.source())
            self.update_drop_position(event.position().toPoint())
            event.acceptProposedAction()
        else:
            self.clear_drop_line()
            event.ignore()

    def dragMoveEvent(self, event):
        if not self.accepts_drag(event):
            self.clear_drop_line()
            event.ignore()
            return
        point = event.position().toPoint()
        if self.side == "profile" or self.manual_order:
            self.drag_scroll.follow(point)
        self.update_drop_position(point)
        event.acceptProposedAction()

    def begin_reflow(self, source):
        selected, gap = set(), ROW_HEIGHT
        if source is self or (self.manual_order and isinstance(source, ModList)):
            if not source.drag_values:
                return
            positions = expand_selection(source.units, source.drag_values) if source.units else source.drag_values
            selected = set(positions) if source is self else set()
            height = len(positions) * ROW_HEIGHT
            if height > self.viewport().height() * 0.6:
                return
            if self.manual_order:
                gap = height
        rows = [self.item(index) for index in range(self.count())]
        removed = []
        for value in selected:
            index = self.row_for_boundary(value)
            while index < len(rows) and self.item_position(rows[index]) == value:
                removed.append(index)
                index += 1
        self.reflow.begin(rows, removed, gap)

    def drop_position(self, point):
        if self.reflow and not self.reflow.isHidden():
            item, below, inside_gap = self.reflow.hit(point.y())
            if inside_gap:
                return None, self.reflow.destination, None
        else:
            item = self.itemAt(point)
            below = item is not None and point.y() > self.visualItemRect(item).center().y()
        if item is None:
            boundary = self.item_position(self.item(self.count() - 1)) + 1 if self.manual_order and self.count() else (
                self.total_entries
            )
            boundary = self.snapped_boundary(boundary)
            return None, boundary, self.line_for_boundary(boundary)
        rect = self.visualItemRect(item)
        raw = self.boundary_at(item, below)
        boundary = self.snapped_boundary(raw)
        if raw != boundary:
            return item, boundary, self.line_for_boundary(boundary)
        return item, boundary, rect.bottom() + 1 if below else rect.top()

    def snapped_boundary(self, boundary):
        # Move units are sorted and disjoint. Only the preceding unit can contain this boundary.
        next_unit = bisect_right(self.units, boundary, key=lambda unit: unit.start)
        return snap_boundary(self.units[max(0, next_unit - 1):next_unit], boundary)

    def update_drop_position(self, point):
        if self.side == "profile" or self.manual_order:
            _, boundary, line = self.drop_position(point)
            if self.reflow.gap:
                self.drop_cue.hide()
                self.reflow.move_gap(self.row_for_boundary(boundary), boundary)
            elif line is not None:
                self.drop_cue.insertion(line)
            else:
                title = "放在这里" if self.manual_order else "加入计划"
                self.drop_cue.target(QRect(0, 2, self.viewport().width(), 30), title)
        else:
            self.drop_cue.target(QRect(0, 2, self.viewport().width(), 30), "移出计划")

    def accepts_drag(self, event):
        source = event.source()
        return (not self.reorder_blocked and event.mimeData().hasFormat(MIME)
                and isinstance(source, (ModList, GroupDragHandle, GroupMemberTree))
                and (self.side != "library" or source is not self or self.manual_order))

    def clear_drop_line(self):
        self.drag_scroll.stop()
        self.reflow.clear()
        self.drop_cue.hide()

    def land_at(self, position):
        index = self.row_for_boundary(position)
        item = self.item(index)
        if item is not None and "group" in item.data(ROLE):
            item = self.item(index + 1)
        if item is not None and self.item_position(item) == position:
            self.land_item(item)

    def land_item(self, item):
        if item is not None and self.visualItemRect(item).intersects(self.viewport().rect()):
            self.drop_landing.play(self.visualItemRect(item), self.drag_row_image(item))

    def dragLeaveEvent(self, event):
        self.clear_drop_line()
        super().dragLeaveEvent(event)

    def paintEvent(self, event):
        if dungeon.is_dungeon():
            dungeon.paint_list_background(self, event, self.portrait_pane)
        super().paintEvent(event)
        if self.side == "profile":
            self.paint_relationships()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if dungeon.is_dungeon():
            dungeon.refresh_scrolled_background(self.viewport(), self.portrait_pane, dx, dy)

    def set_relationships(self, anchor, edges):
        self.relationship_anchor = anchor
        self.relationships = sorted(edges, key=lambda edge: (edge[1], edge[2])) if anchor else []
        self.relationship_rows = {}
        self.relationship_hits.clear()
        if self.relationships:
            entry_ids = {anchor, *(target for target, _, _ in self.relationships)}
            for row in range(self.count()):
                identity = self.item(row).data(ROLE).get("entry_id")
                if identity in entry_ids:
                    self.relationship_rows[identity] = row
        self.viewport().update()

    def paint_relationships(self):
        self.relationship_hits.clear()
        painter = QPainter(self.viewport())
        theme = current_theme()
        height = self.viewport().height()
        painter.fillRect(QRect(0, 0, RELATION_GUTTER, height), QColor(theme.inset))
        anchor_row = self.relationship_rows.get(self.relationship_anchor)
        if anchor_row is None or height <= 26:
            painter.end()
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        anchor_y = self.visualItemRect(self.item(anchor_row)).center().y()
        start = max(0, min(height - 1, anchor_y))
        endpoints = {}
        beyond = {"top": {}, "bottom": {}}
        for target, _, kind in self.relationships:
            row = self.relationship_rows.get(target)
            if row is None:
                continue
            rect = self.visualItemRect(self.item(row))
            y = rect.center().y()
            if 0 <= y < height:
                endpoints[target] = (y, self.item(row).data(ROLE)["name"])
                self.draw_relationship(painter, start, y, kind)
            else:
                farther = "top" if y < 0 else "bottom"
                beyond[farther].setdefault(target, (y, set()))[1].add(kind)

        point_x = RELATION_GUTTER - 4
        for target, (y, name) in endpoints.items():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.text))
            painter.drawEllipse(QPoint(point_x, y), 2, 2)
            self.relationship_hits.append((QRect(0, y - 6, RELATION_GUTTER, 13), target, f"定位 · {name}"))
        if 0 <= anchor_y < height:
            painter.setBrush(QColor(theme.inset))
            painter.setPen(QPen(QColor(theme.accent), 1.5))
            painter.drawEllipse(QPoint(point_x, anchor_y), 3, 3)

        for edge, choices in beyond.items():
            if not choices:
                continue
            top = edge == "top"
            y = 8 if top else height - 9
            target = max(choices, key=lambda identity: choices[identity][0]) if top else min(
                choices, key=lambda identity: choices[identity][0]
            )
            for kind in {kind for _, kinds in choices.values() for kind in kinds}:
                self.draw_relationship(painter, start, y, kind)
            pill = QRect(1, y - 7, RELATION_GUTTER - 2, 15)
            painter.setPen(QColor(theme.accent))
            painter.setBrush(QColor(theme.raised))
            painter.drawRoundedRect(pill, 4, 4)
            font = painter.font()
            font.setPixelSize(10)
            painter.setFont(font)
            count = str(len(choices)) if len(choices) <= 99 else "+"
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, f"{'↑' if top else '↓'}{count}")
            where = "上方" if top else "下方"
            hit = (pill, target, f"{where}有 {len(choices)} 项关联 · 点击定位最近一项")
            self.relationship_hits.insert(0, hit)
        painter.end()

    @staticmethod
    def draw_relationship(painter, start, end, kind):
        if start == end:
            return
        theme = current_theme()
        hue = QColor(EDGE_COLORS[kind][0 if theme.dark else 1])
        lane = 6 if kind == "above" else 12
        tip = RELATION_GUTTER - 4
        turn = min(4, abs(end - start) // 2)
        direction = 1 if end > start else -1
        curve = QPainterPath()
        curve.moveTo(tip, start)
        curve.lineTo(lane + turn, start)
        curve.quadTo(lane, start, lane, start + turn * direction)
        curve.lineTo(lane, end - turn * direction)
        curve.quadTo(lane, end, lane + turn, end)
        curve.lineTo(tip, end)
        painter.setPen(QPen(hue, 1.25))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(curve)

    def relationship_at(self, point):
        return next(((target, tooltip) for rect, target, tooltip in self.relationship_hits if rect.contains(point)), None)

    def problem_at(self, point):
        item = self.itemAt(point)
        data = item.data(ROLE) if item else {}
        if data.get("problem") and column_rects(self.visualItemRect(item), True)["status"].contains(point):
            return data["entry_id"], data["problem"]
        return None

    def contextMenuEvent(self, event):
        keyboard = event.reason() == event.Reason.Keyboard
        item = self.currentItem() if keyboard else self.itemAt(event.pos())
        if item is None:
            event.ignore()
            return
        data = item.data(ROLE)
        point = self.viewport().mapToGlobal(self.visualItemRect(item).center()) if keyboard else event.globalPos()
        if "group" not in data:
            flags = QItemSelectionModel.SelectionFlag
            command = flags.NoUpdate if item.isSelected() or data["value"] in self.lock_selection else flags.ClearAndSelect
            self.setCurrentItem(item, command)
        self.menu_requested.emit(self.side, data, point)
        event.accept()

    def mousePressEvent(self, event):
        self.drop_landing.stop()
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        point = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton:
            self.press_point = point
            if hit := self.problem_at(point):
                self.pressed_problem = hit[0]
            elif hit := self.relationship_at(point):
                self.pressed_relationship = hit[0]
            elif event.modifiers() == Qt.KeyboardModifier.ControlModifier:
                item = self.itemAt(point)
                if item and (lock := item.data(ROLE).get("lock")):
                    selected = [other for other in self.selectedItems() if other.data(ROLE).get("lock") == lock]
                    if selected:
                        with QSignalBlocker(self):
                            for other in selected:
                                other.setSelected(False)
                        self.itemSelectionChanged.emit()
                        self.toggled_lock = True
            if self.pressed_problem or self.pressed_relationship or self.toggled_lock:
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.press_point = None
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.toggled_lock:
            self.toggled_lock = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.pressed_problem:
            pressed, self.pressed_problem = self.pressed_problem, None
            if (hit := self.problem_at(event.position().toPoint())) and hit[0] == pressed:
                self.problem_selected.emit(pressed)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self.pressed_relationship:
            pressed = self.pressed_relationship
            self.pressed_relationship = None
            hit = self.relationship_at(event.position().toPoint())
            if hit and hit[0] == pressed:
                self.relationship_selected.emit(pressed)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        item = self.itemAt(point)
        interactive = self.problem_at(point) or (item and "group" in item.data(ROLE)
                                                 and not self.reorder_blocked)
        cursor = Qt.CursorShape.PointingHandCursor if interactive else Qt.CursorShape.ArrowCursor
        self.viewport().setCursor(cursor)
        super().mouseMoveEvent(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.ToolTip and (hit := self.problem_at(event.pos())):
            name = "查看需要处理的问题" if hit[1] == "error" else "查看黄色警告"
            QToolTip.showText(event.globalPos(), name, self.viewport())
            return True
        if event.type() == QEvent.Type.ToolTip and (hit := self.relationship_at(event.pos())):
            QToolTip.showText(event.globalPos(), hit[1], self.viewport())
            return True
        return super().viewportEvent(event)

    def dropEvent(self, event):
        if not self.accepts_drag(event):
            self.clear_drop_line()
            event.ignore()
            return
        try:
            payload = drag_payload(event)
            if not payload:
                self.clear_drop_line()
                event.ignore()
                return
            boundary = 0
            anchor = None
            if self.side == "profile" or self.manual_order:
                item, boundary, _ = self.drop_position(event.position().toPoint())
                if not self.reflow.isHidden():
                    item, top = self.reflow.anchor()
                else:
                    top = self.visualItemRect(item).top() if item is not None else 0
                if item:
                    identity = self.row_identity(item)
                    if identity not in payload.get("entry_ids", ()) and identity not in payload.get("values", ()):
                        anchor = identity, top
            self.clear_drop_line()

            def finish():
                self.drop_anchor = anchor
                try:
                    self.dropped.emit(self.side, payload, boundary)
                finally:
                    self.drop_anchor = None

            source = event.source()
            if isinstance(source, GroupDragHandle):
                source.result = self, finish
            else:
                QTimer.singleShot(0, self, finish)
            event.acceptProposedAction()
        except (ValueError, KeyError, TypeError):
            self.clear_drop_line()
            event.ignore()

    @staticmethod
    def item_position(item):
        data = item.data(ROLE)
        return data.get("position", data["value"])

    @classmethod
    def boundary_at(cls, item, below):
        data = item.data(ROLE)
        if below and "group" in data:
            return data.get("collapsed_end", data["value"])
        return cls.item_position(item) + int(below)

    def line_for_boundary(self, boundary):
        count = self.count()
        index = self.row_for_boundary(boundary)
        if index < count:
            return self.visualItemRect(self.item(index)).top()
        if count:
            return self.visualItemRect(self.item(count - 1)).bottom() + 1
        return None

    def row_for_boundary(self, boundary):
        return bisect_left(range(self.count()), boundary, key=lambda row: self.item_position(self.item(row)))
