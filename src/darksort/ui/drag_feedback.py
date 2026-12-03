import ctypes
import sys
from math import ceil

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRect, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem, QWidget

from darksort.ui import dungeon, tianyi
from darksort.ui.theme import current_theme, paint_icon

DRAG_HOTSPOT = QPoint(-8, -10)
RETURN_MS = 130
LAND_MS = 190
ROW_CARD_INSET = QPoint(4, 2)


def motion_enabled(widget):
    if widget.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration) <= 0:
        return False
    if sys.platform != "win32" or not (tianyi.is_tianyi() or dungeon.is_dungeon()):
        return True
    # Fusion's animation duration can stay positive when Windows animations are off.
    enabled = ctypes.c_int()
    spi_get_client_area_animation = 0x1042
    checked = ctypes.windll.user32.SystemParametersInfoW(
        spi_get_client_area_animation, 0, ctypes.byref(enabled), 0
    )
    return not checked or bool(enabled.value)


def drag_card(widget, title, count, glyph):
    width, height = 248, 38
    ratio = widget.devicePixelRatioF()
    pixmap = QPixmap(ceil(width * ratio), ceil(height * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    theme = current_theme()
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 24 if theme.dark else 18))
    painter.drawRoundedRect(QRect(2, 4, width - 4, height - 5), 7, 7)
    body = QRect(3, 1, width - 6, height - 8)
    painter.setPen(QPen(QColor(theme.strong), 1))
    painter.setBrush(QColor(theme.raised))
    painter.drawRoundedRect(body, 6, 6)
    paint_icon(painter, QRect(12, 8, 16, 16), glyph, QColor(theme.accent))
    painter.setFont(widget.font())
    metrics = painter.fontMetrics()
    badge = f"{count} 项" if count > 1 else ""
    badge_width = metrics.horizontalAdvance(badge) + 12 if badge else 0
    text_rect = body.adjusted(32, 0, -9 - badge_width - (6 if badge else 0), 0)
    painter.setPen(QColor(theme.text))
    painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter,
                     metrics.elidedText(title, Qt.TextElideMode.ElideRight, text_rect.width()))
    if badge:
        badge_rect = QRect(body.right() - badge_width - 7, 6, badge_width, 20)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.tint(theme.accent, 0.20))
        painter.drawRoundedRect(badge_rect, 4, 4)
        painter.setPen(QColor(theme.text))
        painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge)
    painter.end()
    return pixmap


def row_image(view, item, index):
    widget = view.indexWidget(index)
    if widget is not None:
        return widget.grab()
    size = view.visualItemRect(item).size()
    if size.isEmpty():
        return QPixmap()
    ratio = view.devicePixelRatioF()
    image = QPixmap(ceil(size.width() * ratio), ceil(size.height() * ratio))
    image.setDevicePixelRatio(ratio)
    image.fill(QColor(current_theme().surface))
    option = QStyleOptionViewItem()
    view.initViewItemOption(option)
    option.rect = QRect(QPoint(), size)
    option.state &= ~(QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus)
    if view.selectionModel().isSelected(index):
        option.state |= QStyle.StateFlag.State_Selected
    painter = QPainter(image)
    if painter.isActive():
        view.itemDelegateForIndex(index).paint(painter, option, index)
        painter.end()
    return image


def floating_row(view, content, count, pointer=None, *, title="所选 Mod"):
    if content.isNull():
        return drag_card(view, title, count, "grip"), DRAG_HOTSPOT
    ratio = content.devicePixelRatio()
    size = content.deviceIndependentSize().toSize()
    card = QPixmap(ceil((size.width() + 8) * ratio), ceil((size.height() + 8) * ratio))
    card.setDevicePixelRatio(ratio)
    card.fill(Qt.GlobalColor.transparent)
    theme = current_theme()
    painter = QPainter(card)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = QRect(ROW_CARD_INSET, size)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 34 if theme.dark else 23))
    painter.drawRoundedRect(body.translated(0, 4).adjusted(-2, 0, 2, 1), 7, 7)
    path = QPainterPath()
    path.addRoundedRect(body, 6, 6)
    painter.save()
    painter.setClipPath(path)
    painter.drawPixmap(body.topLeft(), content)
    painter.restore()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(theme.accent), 1))
    painter.drawRoundedRect(body.adjusted(0, 0, -1, -1), 6, 6)
    if count > 1:
        label = f"{count} 项"
        painter.setFont(view.font())
        width = painter.fontMetrics().horizontalAdvance(label) + 12
        badge = QRect(body.right() - width - 6, body.center().y() - 9, width, 19)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.tint(theme.accent, 0.24))
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor(theme.text))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)
    painter.end()
    default = QPoint(min(size.width() // 2, 120), size.height() // 2)
    hotspot = pointer if pointer is not None and QRect(QPoint(), size).contains(pointer) else default
    return card, hotspot + ROW_CARD_INSET


class DropCue(QWidget):
    """A small, mouse-transparent overlay above rows and embedded group headers."""

    def __init__(self, viewport):
        super().__init__(viewport)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.label = ""
        self.rejected = False
        self.hide()

    def insertion(self, y):
        viewport = self.parentWidget()
        if 0 <= y <= viewport.height():
            top = max(0, min(y - 3, viewport.height() - 6))
            self.place(QRect(5, top, viewport.width() - 10, 6))
        else:
            self.hide()

    def target(self, rect, label, *, rejected=False):
        self.place(rect.adjusted(3, 1, -3, -1), label, rejected=rejected)

    def place(self, rect, label="", *, rejected=False):
        rect = rect.intersected(self.parentWidget().rect())
        if rect.isEmpty():
            self.hide()
            return
        if not self.isHidden() and (self.geometry(), self.label, self.rejected) == (rect, label, rejected):
            return
        self.label, self.rejected = label, rejected
        self.setGeometry(rect)
        self.raise_()
        self.show()
        self.update()

    def paintEvent(self, _event):
        theme = current_theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        themed = tianyi.is_tianyi()
        engraved = dungeon.is_dungeon()
        if not self.label:
            painter.fillRect(rect, QColor(theme.surface))
            painter.setPen(Qt.PenStyle.NoPen)
            ink = QColor(dungeon.VERMILION if engraved else theme.accent)
            painter.setBrush(ink)
            if engraved and rect.width() >= 18:
                painter.drawRect(QRect(5, 2, rect.width() - 10, 2))
                for x in (5, rect.width() - 6):
                    dungeon.paint_notch(painter, x, 3, 2.7, ink)
            elif themed and rect.width() >= 18:
                painter.drawRect(QRect(8, 2, rect.width() - 11, 2))
                tianyi.paint_jade(painter, 6, 3, 2.9, QColor(theme.accent))
            else:
                painter.drawRoundedRect(QRect(2, 2, rect.width() - 4, 2), 1, 1)
        else:
            accent = dungeon.VERMILION if engraved else theme.accent
            color = QColor(theme.muted if self.rejected else accent)
            painter.setPen(QPen(color, 1))
            bounds = rect.adjusted(1, 0, -2, -1)
            if engraved:
                dungeon.paint_plate(painter, bounds)
            elif themed:
                tianyi.paint_plate(painter, bounds)
            else:
                painter.drawRoundedRect(bounds, 5, 5)
            metrics = painter.fontMetrics()
            if rect.height() >= metrics.height() + 4 and rect.width() >= 40:
                width = min(rect.width() - 8, metrics.horizontalAdvance(self.label) + 12)
                badge = QRect(rect.right() - width - 3, 2, width, rect.height() - 4)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(theme.tint(color.name(), 0.18))
                painter.drawRoundedRect(badge, 4, 4)
                painter.setPen(QColor(theme.text))
                painter.drawText(badge, Qt.AlignmentFlag.AlignCenter,
                                 metrics.elidedText(self.label, Qt.TextElideMode.ElideRight, width - 10))
        painter.end()


class DropLanding(QWidget):
    """Briefly mark the committed destination row, above its regular selection state."""

    def __init__(self, viewport):
        super().__init__(viewport)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.animation = QVariantAnimation(self, startValue=1.0, endValue=0.0, duration=LAND_MS)
        self.animation.setEasingCurve(QEasingCurve.Type.InQuad)
        self.animation.valueChanged.connect(lambda _value: self.update())
        self.animation.finished.connect(self.stop)
        self.image = None
        self.hide()

    def play(self, rect, image):
        self.stop()
        viewport = self.parentWidget()
        area = rect.adjusted(3, 1, -3, -1).intersected(viewport.rect())
        if area.isEmpty() or not viewport.isVisible() or not motion_enabled(self):
            return
        duration = LAND_MS
        if dungeon.is_dungeon():
            duration = 165
        elif tianyi.is_tianyi():
            duration = 155
        self.animation.setDuration(duration)
        self.animation.setEasingCurve(
            QEasingCurve.Type.OutCubic if duration != LAND_MS else QEasingCurve.Type.InQuad
        )
        self.image = image
        self.image_offset = rect.topLeft() - area.topLeft()
        self.setGeometry(area)
        self.raise_()
        self.show()
        self.animation.start()

    def stop(self):
        self.animation.stop()
        self.hide()
        self.image = None

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange and not self.isHidden():
            self.stop()

    def paintEvent(self, _event):
        strength = self.animation.currentValue()
        theme = current_theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        themed = tianyi.is_tianyi()
        engraved = dungeon.is_dungeon()
        if self.image is not None:
            painter.fillRect(self.rect(), QColor(theme.surface))
            descent = 0 if themed or engraved else round(6 * strength ** 5)
            painter.drawPixmap(self.image_offset + QPoint(0, descent), self.image)
        accent = dungeon.VERMILION if engraved else theme.accent
        edge = QColor(accent)
        edge.setAlphaF(0.9 * strength)
        fill = QColor(accent)
        fill.setAlphaF(0.14 * strength)
        painter.setPen(QPen(edge, 1.5))
        painter.setBrush(fill)
        bounds = self.rect().adjusted(1, 1, -1, -1)
        if engraved:
            dungeon.paint_plate(painter, bounds)
        elif themed:
            tianyi.paint_plate(painter, bounds)
        else:
            painter.drawRoundedRect(bounds, 5, 5)
            painter.fillRect(QRect(2, 5, 3, self.height() - 10), edge)
        painter.end()


class DragReturn(QWidget):
    """Settle a cancelled drag inside the source viewport without taking input."""

    def __init__(self, viewport):
        super().__init__(viewport)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.card = QPixmap()
        self.origin = QPoint()
        self.destination = QPoint()
        self.alpha = 0.0
        self.animation = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=RETURN_MS)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self.advance)
        self.animation.finished.connect(self.stop)
        self.hide()

    def play(self, card, source_rect, hotspot=DRAG_HOTSPOT):
        viewport = self.parentWidget()
        if (not viewport.isVisible() or not source_rect.intersects(viewport.rect())
                or not motion_enabled(self)):
            return
        self.stop()
        size = card.deviceIndependentSize().toSize()
        x = min(max(source_rect.left() + 5, 0), max(0, viewport.width() - size.width()))
        y = min(max(source_rect.center().y() - size.height() // 2, 0),
                max(0, viewport.height() - size.height()))
        self.destination = QPoint(x, y)
        cursor = viewport.mapFromGlobal(QCursor.pos())
        start = cursor - hotspot
        self.origin = (start if viewport.rect().contains(cursor)
                       and (start - self.destination).manhattanLength() <= 110
                       else self.destination + QPoint(0, -6))
        self.card = card
        self.resize(size)
        self.advance(0.0)
        self.raise_()
        self.show()
        viewport.installEventFilter(self)
        viewport.parentWidget().installEventFilter(self)
        self.animation.start()

    def stop(self):
        self.animation.stop()
        viewport = self.parentWidget()
        viewport.removeEventFilter(self)
        viewport.parentWidget().removeEventFilter(self)
        self.hide()
        self.card = QPixmap()

    def advance(self, progress):
        self.move(self.origin + (self.destination - self.origin) * progress)
        self.alpha = (1.0 - progress) * 0.78
        self.update()

    def eventFilter(self, _watched, event):
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress, QEvent.Type.Wheel,
                            QEvent.Type.DragEnter, QEvent.Type.Hide, QEvent.Type.StyleChange,
                            QEvent.Type.Resize):
            self.stop()
        return False

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setOpacity(self.alpha)
        painter.drawPixmap(QPoint(), self.card)
        painter.end()
