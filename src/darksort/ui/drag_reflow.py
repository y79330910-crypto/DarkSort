from bisect import bisect_left, bisect_right
from collections import OrderedDict

from PySide6.QtCore import QEasingCurve, QPoint, QRect, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from darksort.ui import dungeon, tianyi
from darksort.ui.drag_feedback import motion_enabled
from darksort.ui.theme import current_theme, paint_icon

REFLOW_MS = 145


class DragReflow(QWidget):
    """Project a temporary order onto the viewport while leaving the item model intact."""

    def __init__(self, view, *, portrait_pane: str | None = None):
        super().__init__(view.viewport())
        self.view = view
        self.portrait_pane = portrait_pane
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.rows = []
        self.rects = []
        self.indices = {}
        self.kept = []
        self.tops = []
        self.end = 0
        self.gap = self.slot = 0
        self.destination = None
        self.last_scroll = 0
        self.initial = {}
        self.progress = 1
        self.images = OrderedDict()
        self.animation = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=REFLOW_MS)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self.advance)
        self.animation.finished.connect(lambda: self.initial.clear())
        self.hide()

    @property
    def scroll(self):
        return self.view.verticalScrollBar().value()

    def begin(self, rows, removed, gap):
        self.clear()
        self.rows = rows
        self.indices = {id(item): index for index, item in enumerate(rows)}
        scroll = self.scroll
        self.rects = [self.view.visualItemRect(item).translated(0, scroll) for item in rows]
        self.last_scroll = scroll
        removed = set(removed)
        skipped = 0
        for index, rect in enumerate(self.rects):
            if index in removed:
                skipped += rect.height()
            else:
                self.kept.append(index)
                self.tops.append(rect.top() - skipped)
        self.end = self.rects[-1].bottom() + 1 - skipped if self.rects else 3
        self.gap = skipped or gap
        self.setGeometry(self.view.viewport().rect())

    def nearby(self, top, bottom):
        first = max(0, bisect_right(self.tops, top - self.gap) - 1)
        last = bisect_right(self.tops, bottom + self.gap)
        return range(first, last)

    def move_gap(self, boundary, destination):
        slot = bisect_left(self.kept, boundary)
        self.destination = destination
        self.setGeometry(self.view.viewport().rect())
        scroll = self.scroll
        if self.isVisible() and slot == self.slot:
            if scroll != self.last_scroll:
                self.update()
            self.last_scroll = scroll
            return
        self.last_scroll = scroll
        starting = self.isHidden()
        animated = motion_enabled(self.view)
        before = {}
        if animated:
            for row in self.nearby(scroll, scroll + self.height()):
                before[row] = self.rects[self.kept[row]].top() if starting else self.position(row)
        self.animation.stop()
        self.slot = slot
        self.initial = before
        self.progress = 0 if before else 1
        if starting:
            self.raise_()
            self.show()
        self.update()
        if before:
            self.animation.start()

    def gap_top(self):
        return self.tops[self.slot] if self.slot < len(self.tops) else self.end

    def position(self, row):
        target = self.tops[row] + (self.gap if row >= self.slot else 0)
        return round(target + (self.initial.get(row, target) - target) * (1 - self.progress))

    def hit(self, y):
        point = y + self.scroll
        top = self.gap_top()
        if top <= point < top + self.gap:
            return None, False, True
        if point >= top + self.gap:
            point -= self.gap
        row = bisect_right(self.tops, point) - 1
        if row >= 0:
            index = self.kept[row]
            length = self.rects[index].height()
            offset = point - self.tops[row]
            if offset < length:
                return self.rows[index], offset > (length - 1) // 2, False
        return None, False, False

    def anchor(self):
        scroll = self.scroll
        for row in self.nearby(scroll, scroll + self.height()):
            index = self.kept[row]
            top = self.tops[row] + (self.gap if row >= self.slot else 0) - scroll
            if top + self.rects[index].height() > 0 and top < self.height():
                return self.rows[index], top
        return None, 0

    def advance(self, value):
        self.progress = value
        self.update()

    def clear(self):
        self.animation.stop()
        self.hide()
        self.rows = []
        self.rects = []
        self.indices.clear()
        self.kept = []
        self.tops = []
        self.gap = 0
        self.initial.clear()
        self.images.clear()
        self.destination = None

    def paintEvent(self, event):
        painter = QPainter(self)
        theme = current_theme()
        painter.fillRect(event.rect(), QColor(theme.surface))
        scroll = self.scroll
        gap = QRect(6, self.gap_top() - scroll + 1, self.width() - 12, self.gap - 2)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        engraved = dungeon.is_dungeon()
        if engraved and self.portrait_pane is not None:
            painter.setClipRegion(event.region())
            dungeon.paint_watermark(painter, QRectF(self.rect()), self.portrait_pane,
                                    content_bottom=self.end + self.gap - scroll)
        accent = dungeon.VERMILION if engraved else theme.accent
        painter.setPen(QPen(theme.tint(accent, 0.75), 1, Qt.PenStyle.DashLine))
        painter.setBrush(theme.tint(accent, 0.08))
        if engraved or tianyi.is_tianyi():
            plate = dungeon.paint_plate if engraved else tianyi.paint_plate
            plate(painter, gap)
            if gap.width() >= 120 and gap.height() >= 18:
                text_width = painter.fontMetrics().horizontalAdvance("放在这里")
                paint_icon(painter, QRect(gap.center().x() - text_width // 2 - 19,
                                          gap.center().y() - 7, 14, 14),
                           "dungeonBrand" if engraved else "note", QColor(accent))
        else:
            painter.drawRoundedRect(gap, 6, 6)
        painter.setPen(QColor(theme.text))
        painter.drawText(gap, Qt.AlignmentFlag.AlignCenter, "放在这里")
        for row in self.nearby(scroll + event.rect().top(), scroll + event.rect().bottom()):
            index = self.kept[row]
            base = self.rects[index]
            top = self.position(row) - scroll
            area = QRect(base.x(), top, base.width(), base.height())
            if not area.intersects(event.rect()):
                continue
            if index not in self.images:
                self.images[index] = self.view.drag_row_image(self.rows[index])
                if len(self.images) > 96:
                    self.images.popitem(last=False)
            else:
                self.images.move_to_end(index)
            painter.drawPixmap(QPoint(area.x(), area.y()), self.images[index])
        painter.end()
