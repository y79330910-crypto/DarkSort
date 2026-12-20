from datetime import date
from pathlib import Path
from random import Random
from string import Template

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPixmapCache,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QSizePolicy,
    QWidget,
)

KEY = "dungeon"
BONE = "#D8C9AB"
VERMILION = "#DF6351"
WAX = "#812A24"
PANEL = "#111212"
PARTY_ART = Path(__file__).resolve().parents[1] / "assets" / "dungeon-party.png"
KING_ART = PARTY_ART.with_name("dungeon-king.png")
PARTY_PANES = {"detail": 0, "library": 1, "plan": 2, "utility": 3}
PANE_SYMBOLS = {"detail": "folio", "library": "supplies", "plan": "route", "utility": "gate"}
LIGHT_MAX = 100
LIGHT_STEP = 25
LIGHT_INITIAL = LIGHT_STEP
# Darkness at the center and edges, then reflected firelight near and far.
_TORCH_LIGHT = (
    (46, 63, 0, 0),
    (32, 48, 35, 5),
    (16, 32, 71, 16),
    (6, 16, 108, 30),
    (0, 0, 145, 50),
)

STYLE = Template("""
QMenuBar {
    background: $menu; border-bottom: 1px solid $border;
}
QMenuBar::item { border-radius: 0; }
QMenuBar::item:selected, QMenuBar::item:pressed { background: $selection; color: $text; }
QMenuBar QLabel#wordmark {
    font-family: Georgia, 'Segoe UI'; font-size: 18px; font-weight: 700; color: $text;
}
QMenu {
    background: $surface; border: 1px solid $strong; border-top: 2px solid $wax;
}
QMenu::item:selected { background: $selection; color: $text; }
QDialog { background: $background; }
QFrame#toolbar {
    background: $menu; border: 1px solid $border; border-radius: 0;
}
QFrame#panel {
    border: 1px solid $border; border-top-color: $strong; border-radius: 0;
}
QFrame#paneHeader[scoreRole] {
    background: $menu; min-height: 41px; border: 0;
    border-bottom: 1px solid $border; border-radius: 0;
}
QFrame#paneHeader[scoreRole="plan"] {
    background: $inset; border-bottom-color: $wax;
}
QFrame#paneFooter {
    background: $inset; border-top-color: $border; border-radius: 0;
}
QFrame#factsCard, QFrame#problemCard { border-radius: 0; }
QLabel#panelTitle, QLabel#section, QLabel#detailTitle {
    font-family: Georgia, 'Microsoft YaHei UI'; font-weight: 700; color: $text;
}
QLabel#panelTitle[scoreGlyph] { padding-left: 22px; font-size: 15px; }
QLabel#countBadge, QLabel#priorityPill, QLabel#problemBadge, QLabel#badge {
    border-radius: 0; border: 1px solid $border;
}
QLabel#countBadge {
    font-family: Consolas; font-size: 12px; color: $text; background: $surface; padding: 2px 6px;
}
QLabel#priorityPill { color: $accent; background: $raised; }
QLabel#problemBadge[level="warning"] { border-color: $gold_border; }
QLabel#problemBadge[level="error"], QPushButton#errorFilter { border-color: $wax; }
QPushButton, QToolButton {
    border-radius: 0; border-color: $strong; border-bottom-color: $border;
}
QPushButton#quiet, QToolButton#quiet { background: $surface; border-color: $border; }
QPushButton#quiet:enabled:hover, QToolButton#quiet:enabled:hover {
    background: $raised; border-color: $strong;
}
QPushButton#quiet:enabled:pressed, QToolButton#quiet:enabled:pressed {
    background: $inset; border-color: $accent;
}
QPushButton#quiet:enabled:focus, QToolButton#quiet:enabled:focus { border-color: $accent; }
QPushButton#quiet:disabled, QToolButton#quiet:disabled {
    background: $inset; border-color: $border;
}
QPushButton#quiet[ruleDropTarget="true"] { background: $selection; border-color: $vermilion; }
QPushButton#primary:enabled, QPushButton#sortNow:enabled {
    background: $wax; border: 1px solid #A54B3E; border-top-color: $vermilion;
    border-bottom-color: #471A18; color: #FFF2E5; font-weight: 700;
}
QPushButton#primary:enabled:hover, QPushButton#sortNow:enabled:hover {
    background: #96382E; border-color: $vermilion;
}
QPushButton#primary:enabled:pressed, QPushButton#sortNow:enabled:pressed {
    background: $selection; border-color: $vermilion;
}
QPushButton#primary:enabled:focus, QPushButton#sortNow:enabled:focus,
QPushButton#applySave:enabled:focus { border-color: $accent; }
QPushButton#applySave:enabled {
    color: $text; background: $selection; border-color: $wax;
}
QPushButton#applySave:enabled:hover { border-color: $vermilion; }
QPushButton#applySave:enabled:pressed { background: $inset; border-color: $vermilion; }
QPushButton#saveProfile:enabled {
    color: $text; background: $raised; border-color: $strong;
}
QPushButton#saveProfile:enabled:hover, QPushButton#saveProfile:enabled:focus { border-color: $accent; }
QPushButton#saveProfile:enabled:pressed { background: $inset; border-color: $accent; }
QPushButton#warningFilter:disabled, QPushButton#errorFilter:disabled {
    background: $surface; color: $dim; border-color: $border;
}
QLineEdit, QComboBox, QPlainTextEdit, QTextBrowser {
    border-radius: 0; selection-background-color: $selection; selection-color: $text;
}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextBrowser:focus { border-color: $accent; }
QScrollArea#detailScroll QPlainTextEdit#description { background: transparent; }
QHeaderView::section { background: $inset; border-bottom: 1px solid $border; color: $muted; }
QScrollBar::handle { background: $strong; border-radius: 0; }
QScrollBar::handle:hover { background: $dim; }
QTabWidget::pane, QTabBar::tab { border-radius: 0; }
QTabBar::tab { border-top-left-radius: 0; border-top-right-radius: 0; }
QTabBar::tab:focus { border-bottom-color: $accent; }
QTabWidget#utilityTabs QTabBar::tab { background: $inset; border-bottom: 2px solid $border; }
QTabWidget#utilityTabs QTabBar::tab:selected {
    color: $text; background: $surface; border-bottom: 2px solid $vermilion; font-weight: 650;
}
QTabWidget#utilityTabs QTabBar::tab:hover { background: $raised; }
QTabWidget#utilityTabs QTabBar::tab:focus { border-bottom-color: $accent; }
QSplitter::handle, QSplitter#workbenchPanes::handle:horizontal { background: transparent; }
QSplitter::handle:hover, QSplitter#workbenchPanes::handle:horizontal:hover { background: $strong; }
QStatusBar { background: $menu; border-top: 1px solid $border; }
QStatusBar QLabel#muted[saveStatus="true"] {
    background: $surface; color: $text; padding: 1px 7px 1px 20px; border: 1px solid $border;
}
QToolTip { background: $raised; color: $text; border-color: $strong; }
""")


def is_dungeon():
    app = QApplication.instance()
    return app is not None and app.property("darksortTheme") == KEY


def paint_plate(painter, rect, cut=5):
    if rect.isEmpty():
        return
    left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    cut = min(cut, (right - left) / 2.4, (bottom - top) / 2)
    painter.drawPolygon(QPolygonF([
        QPointF(left + cut, top), QPointF(right - cut * 1.3, top),
        QPointF(right, top + cut), QPointF(right, bottom - cut),
        QPointF(right - cut, bottom), QPointF(left + cut * .6, bottom),
        QPointF(left, bottom - cut), QPointF(left, top + cut),
    ]))


def paint_notch(painter, x, y, radius, ink):
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(ink)
    painter.drawPolygon(QPolygonF([
        QPointF(x, y - radius), QPointF(x + radius * 1.4, y - 1),
        QPointF(x + radius * .5, y + radius), QPointF(x - radius, y + 1),
    ]))
    painter.restore()


def paint_symbol(painter, rect, symbol, ink):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(rect.left(), rect.top())
    painter.scale(rect.width() / 16, rect.height() / 16)
    painter.setPen(QPen(ink, 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.MiterJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if symbol == "torch":
        flame = QPainterPath(QPointF(11, 1))
        flame.lineTo(13, 4)
        flame.lineTo(12, 8)
        flame.lineTo(8.4, 9.7)
        flame.lineTo(5.7, 6.9)
        flame.lineTo(7.8, 3.3)
        flame.lineTo(8.2, 6.3)
        flame.closeSubpath()
        painter.fillPath(flame, ink)
        painter.drawPolyline(QPolygonF([
            QPointF(6, 9.1), QPointF(5.6, 11.5), QPointF(3, 15),
            QPointF(7.3, 12.4), QPointF(9.4, 10.8),
        ]))
        painter.drawLine(QPointF(6.2, 10.3), QPointF(8, 11.6))
    elif symbol == "folio":
        painter.drawPolyline(QPolygonF([
            QPointF(4, 14), QPointF(3, 12), QPointF(3, 2.5), QPointF(12.5, 2.5),
            QPointF(12.5, 12), QPointF(4, 12), QPointF(4, 14), QPointF(13, 14),
        ]))
        painter.drawLine(6, 5, 10, 5)
        painter.drawLine(6, 8, 9, 8)
    elif symbol == "supplies":
        painter.drawRect(QRectF(2.5, 4, 11, 9))
        painter.drawLine(3, 7, 13, 7)
        painter.drawLine(7, 7, 7, 10)
        painter.drawLine(9, 7, 9, 10)
        painter.drawLine(5, 2, 11, 2)
    elif symbol == "route":
        painter.drawPolyline(QPolygonF([
            QPointF(4, 12), QPointF(8, 12), QPointF(8, 4), QPointF(12, 4),
        ]))
        painter.drawEllipse(QRectF(2, 10.5, 3, 3))
        painter.drawEllipse(QRectF(11, 2.5, 3, 3))
        painter.drawLine(4, 15, 12, 15)
    else:
        arch = QPainterPath(QPointF(3, 13.5))
        arch.lineTo(3, 8)
        arch.quadTo(3, 5, 8, 2)
        arch.quadTo(13, 5, 13, 8)
        arch.lineTo(13, 13.5)
        painter.drawPath(arch)
        painter.drawLine(2, 14, 14, 14)
        painter.drawLine(6, 8, 6, 12)
        painter.drawLine(10, 8, 10, 12)
    painter.restore()


def _grain():
    tile = QPixmapCache.find("darksort-dungeon-grain")
    if tile is not None:
        return tile
    tile = QPixmap(171, 85)
    tile.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tile)
    random = Random(13)
    for _ in range(83):
        x, y = random.randrange(tile.width()), random.randrange(tile.height())
        painter.setPen(QColor(135, 137, 129, random.randrange(5, 24)))
        painter.drawLine(x, y, x + random.randrange(1, 12), y - random.randrange(1, 3))
    painter.end()
    QPixmapCache.insert("darksort-dungeon-grain", tile)
    return tile


def paint_canvas(painter, _rect, area):
    painter.fillRect(area, QColor("#080909"))
    painter.fillRect(area, QBrush(_grain()))


def paint_rail(painter, rect, *, plan=False):
    if rect.width() < 60:
        return
    painter.save()
    painter.fillRect(rect.adjusted(1, 1, -1, -1), QBrush(_grain()))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(WAX if plan else "#383B38"))
    left, top = rect.left(), rect.top()
    end = left + min(90, rect.width() * .23)
    painter.drawPolygon(QPolygonF([
        QPointF(left + 2, top + 1), QPointF(end, top + 1),
        QPointF(end - 11, top + 3), QPointF(left + 8, top + 4),
    ]))
    right, bottom = rect.right(), rect.bottom()
    painter.setBrush(QColor("#343633"))
    painter.drawPolygon(QPolygonF([
        QPointF(right - 2, bottom - 2), QPointF(right - 2, bottom - 11),
        QPointF(right - 6, bottom - 2),
    ]))
    painter.restore()


def paint_ornament(painter, rect):
    if rect.width() < 24 or rect.height() < 18:
        return
    center = rect.center()
    if rect.width() < 108:
        paint_symbol(painter, QRectF(center.x() - 9, center.y() - 9, 18, 18), "torch", QColor(BONE))
        return
    painter.save()
    center.setX(center.x() - 22)
    rail = min(120, rect.width() / 2)
    ink = QLinearGradient(rect.center().x() - rail, 0, rect.center().x() + rail, 0)
    ink.setColorAt(0, QColor(92, 94, 88, 0))
    ink.setColorAt(.35, QColor("#4B4F49"))
    ink.setColorAt(.65, QColor("#4B4F49"))
    ink.setColorAt(1, QColor(92, 94, 88, 0))
    painter.setPen(QPen(ink, 1))
    y = center.y() + 5
    painter.drawLine(QPointF(rect.center().x() - rail, y), QPointF(center.x() - 12, y))
    painter.drawLine(QPointF(center.x() + 69, y), QPointF(rect.center().x() + rail, y))
    paint_symbol(painter, QRectF(center.x() - 9, center.y() - 9, 18, 18), "torch", QColor(BONE))
    painter.setPen(Qt.PenStyle.NoPen)
    for offset, color in enumerate((VERMILION, "#A84637", WAX, "#45231F")):
        x = center.x() + 14 + offset * 13
        painter.setBrush(QColor(color))
        painter.drawPolygon(QPolygonF([
            QPointF(x, y - 4), QPointF(x + 11, y - 4), QPointF(x + 8, y), QPointF(x - 2, y),
        ]))
    painter.restore()


def _paint_torch_medallion(painter, rect, level, highlighted):
    painter.save()
    painter.translate(rect.topLeft())
    painter.scale(rect.width() / 40, rect.height() / 40)

    if level:
        glow = QRadialGradient(QPointF(20, 15), 9 + level * .08)
        glow.setColorAt(0, QColor(209, 84, 35, level))
        glow.setColorAt(1, QColor(209, 84, 35, 0))
        painter.fillRect(QRectF(3, 0, 34, 34), glow)

    frame = QColor("#B3A68A" if highlighted else "#71675B")
    painter.setPen(QPen(frame, 1.05))
    ring = QRectF(6.7, 4.8, 26.6, 27)
    painter.drawArc(ring, 15 * 16, 54 * 16)
    painter.drawArc(ring, 101 * 16, 61 * 16)
    painter.drawArc(ring, 194 * 16, 66 * 16)
    painter.drawArc(ring, 282 * 16, 72 * 16)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(frame)
    painter.drawPolygon(QPolygonF([
        QPointF(17, 5.6), QPointF(20.4, 1.1), QPointF(22.4, 5.2), QPointF(20.5, 4.1),
    ]))
    for x, direction in ((7, -1), (33, 1)):
        painter.drawPolygon(QPolygonF([
            QPointF(x, 12), QPointF(x + 4 * direction, 9.5),
            QPointF(x + 2 * direction, 14), QPointF(x - direction, 17),
        ]))

    painter.setPen(QPen(frame, .85))
    painter.setBrush(QColor("#1E1917"))
    painter.drawPolygon(QPolygonF([
        QPointF(13, 22), QPointF(17, 20.5), QPointF(23, 21), QPointF(27, 23),
        QPointF(23.6, 26.3), QPointF(21.6, 37.6), QPointF(18.7, 39),
        QPointF(16.8, 26.9),
    ]))
    painter.drawLine(QPointF(17.3, 29.5), QPointF(22.9, 27.8))
    painter.drawLine(QPointF(18, 33), QPointF(22.3, 31.3))
    painter.drawLine(QPointF(18.7, 36), QPointF(21.6, 34.7))

    if level:
        stage = level // LIGHT_STEP
        scale = .33 + .67 * level / LIGHT_MAX
        painter.save()
        painter.translate(20, 23)
        painter.scale(scale, scale)
        painter.translate(-20, -23)
        flame = QPainterPath(QPointF(19.4, 23))
        flame.cubicTo(11.6, 22.5, 12, 16.8, 14.8, 11)
        flame.cubicTo(14.7, 15.4, 17.6, 14.9, 17.8, 11.1)
        flame.cubicTo(18.2, 7.1, 21.5, 6, 22.6, 2.8)
        flame.cubicTo(23.3, 7.6, 20.7, 9.5, 23.6, 13.3)
        flame.lineTo(25.1, 10.8)
        flame.cubicTo(27.1, 16.4, 28.7, 21.4, 19.4, 23)
        painter.fillPath(flame, QColor(("#963923", "#BF492A", "#DC6130", "#F1823F")[stage - 1]))
        core = QPainterPath(QPointF(19.9, 21.8))
        core.cubicTo(15.3, 21.1, 16.9, 17.2, 19.8, 15.1)
        core.cubicTo(21.2, 13.9, 20.2, 11.4, 21.5, 9.9)
        core.cubicTo(21.5, 14.9, 26.7, 19.4, 19.9, 21.8)
        painter.fillPath(core, QColor(("#D77A4F", "#F2A367", "#F9C88D", "#FFE6B4")[stage - 1]))
        painter.restore()
        sparks = ((13.2, 10.5), (27.5, 7.6), (9.8, 6.1), (31.6, 12.1))
        painter.setPen(QPen(QColor("#DE9D64"), 1.1))
        for x, y in sparks[:stage]:
            painter.drawLine(QPointF(x, y), QPointF(x + .9, y - 1.6))
    else:
        smoke = QPainterPath(QPointF(20, 20.8))
        smoke.cubicTo(15.8, 17.6, 23.1, 16.4, 20.3, 13.4)
        smoke.cubicTo(17.2, 10.1, 22.6, 8.9, 22.8, 6.2)
        painter.setPen(QPen(QColor("#686A70"), .95))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(smoke)
    painter.restore()


def _paint_torch_bar(painter, inner, outer, y, level):
    step = (outer - inner) / (LIGHT_MAX // LIGHT_STEP)
    direction = 1 if outer > inner else -1
    gap = min(1.8, abs(step) * .15) * direction
    painter.setPen(QPen(QColor("#44413A"), 1))
    painter.drawLine(QPointF(inner, y + 3), QPointF(outer, y + 3))
    for index, fill in enumerate(("#EFA369", "#DC8251", "#B66642", "#9D4B33")):
        start, end = inner + index * step + gap, inner + (index + 1) * step - gap
        lit = level > index * LIGHT_STEP
        top = y - (2.4 if lit else 1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill if lit else "#303034"))
        painter.drawPolygon(QPolygonF([
            QPointF(start, y + 1), QPointF(start + gap, top),
            QPointF(end, top), QPointF(end - gap, y + 1),
        ]))
        painter.setPen(QPen(QColor("#62584C"), .8))
        painter.drawLine(QPointF(end, y - 2.8), QPointF(end - gap, y + 3))


def winter_enabled(preference, today=None):
    if preference is not None:
        return preference
    today = today or date.today()
    return today.month == 12 and today.day >= 18 or today.month == 1 and today.day <= 5


def _paint_winter_branch(painter, inner, outer, y, level):
    """Two sprigs above the gauge. Keep the four light segments readable below them."""
    span = abs(outer - inner)
    if span < 30:
        return
    painter.save()
    painter.translate(inner, y)
    painter.scale(1 if outer > inner else -1, 1)
    count = max(3, int(span / 9))
    for index in range(count):
        x = 2 + (span - 10) * index / count
        lift = (index / count - .5) ** 2 * 12
        branch = QPointF(x, -6 - lift)
        tip = QPointF(x + 9, -6.6 - lift)
        painter.setPen(QPen(QColor("#6B5B43"), 1.3))
        painter.drawLine(branch, tip)
        painter.setPen(Qt.PenStyle.NoPen)
        for delta, ink in ((-4.5, "#507765"), (2.5, "#315544"), (-1.2, "#77927E")):
            painter.setBrush(QColor(ink))
            painter.drawPolygon(QPolygonF([
                branch, QPointF(x + 9, -6 - lift + delta), QPointF(x + 4, -6.3 - lift),
            ]))
        if index % 3 != 1:
            painter.setPen(QPen(QColor("#D4E1DE"), 1.1))
            painter.drawLine(QPointF(x + 3, -8.2 - lift), QPointF(x + 7, -9.7 - lift))
    bulbs = min(5, max(1, int(span / 23)))
    for index in range(bulbs):
        t = (index + .5) / bulbs
        center = QPointF(span * t, -5.6 - (t - .5) ** 2 * 12)
        painter.setPen(Qt.PenStyle.NoPen)
        if level == LIGHT_MAX:
            glow = QRadialGradient(center, 8)
            glow.setColorAt(0, QColor(255, 194, 91, 195))
            glow.setColorAt(1, QColor(255, 166, 66, 0))
            painter.setBrush(QBrush(glow))
            painter.drawEllipse(center, 8, 8)
        painter.setBrush(QColor("#FFE0A3" if level == LIGHT_MAX else "#99513E"))
        painter.drawEllipse(center, 1.8, 1.8)
        painter.setBrush(QColor("#FFF0CA" if level == LIGHT_MAX else "#E49F78"))
        painter.drawEllipse(center - QPointF(.5, .6), .7, .7)
    painter.restore()


class TorchMeter(QAbstractButton):
    light_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.level = LIGHT_INITIAL
        self.winter = False
        self.setObjectName("dungeonTorch")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("火炬光度")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMaximumWidth(350)
        self.setFixedHeight(34)
        self._describe_light()
        self.clicked.connect(self._step_light)
        self.setVisible(is_dungeon())

    def sizeHint(self):
        return QSize(350, 34)

    def minimumSizeHint(self):
        return QSize(38, 34)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self.setVisible(is_dungeon())

    def _describe_light(self):
        text = f"火炬光度 {self.level}%\n单击升亮 · Shift + 单击降暗"
        if self.winter:
            text += "\n雪夜驿站 · 满光时点亮松枝灯串"
        self.setToolTip(text)
        self.setAccessibleDescription(text)

    def set_winter(self, enabled):
        self.winter = enabled
        self._describe_light()
        self.update()

    def _step_light(self):
        shift = QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
        level = min(LIGHT_MAX, max(0, self.level + (-LIGHT_STEP if shift else LIGHT_STEP)))
        if level == self.level:
            return
        self.level = level
        self._describe_light()
        self.update()
        self.light_changed.emit(level)

    def paintEvent(self, _event):
        bounds = QRectF(self.rect()).adjusted(4, .5, -4, -.5)
        size = min(bounds.height(), max(15, bounds.width() - 22))
        if size <= 12:
            return
        center = bounds.center()
        icon = QRectF(center.x() - size / 2, center.y() - size / 2, size, size)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if bounds.width() >= size + 12:
            y = center.y() + 2
            _paint_torch_bar(painter, icon.left() + 3, bounds.left() + 1, y, self.level)
            _paint_torch_bar(painter, icon.right() - 3, bounds.right() - 1, y, self.level)
            if self.winter:
                _paint_winter_branch(painter, icon.left(), bounds.left(), y, self.level)
                _paint_winter_branch(painter, icon.right(), bounds.right(), y, self.level)
        _paint_torch_medallion(painter, icon, self.level, self.underMouse() or self.isDown())
        if self.hasFocus():
            painter.setPen(QPen(QColor(BONE), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            paint_plate(painter, bounds, 4)
        painter.end()


class TorchShade(QWidget):
    def __init__(self, parent, meter):
        super().__init__(parent)
        self.meter = meter
        self.level = meter.level
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setVisible(is_dungeon())
        meter.light_changed.connect(self.set_level)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self.setVisible(is_dungeon())

    def set_level(self, level):
        self.level = level
        self.update()

    def paintEvent(self, event):
        area = self.rect()
        center, edges, nearby, distant = _TORCH_LIGHT[self.level // LIGHT_STEP]
        painter = QPainter(self)
        if edges:
            night = QRadialGradient(QPointF(area.center()), max(area.width() * .6, area.height() * .7))
            night.setColorAt(0, QColor(4, 7, 13, center))
            night.setColorAt(1, QColor(4, 7, 13, edges))
            painter.fillRect(event.rect(), night)
        if nearby:
            origin = self.meter.mapTo(self.parentWidget(), self.meter.rect().center())
            firelight = QRadialGradient(QPointF(origin), max(area.width() * .53, area.height() * 1.08))
            firelight.setColorAt(0, QColor(174, 115, 71, nearby))
            firelight.setColorAt(.34, QColor(137, 94, 66, (nearby + distant) // 2))
            firelight.setColorAt(.72, QColor(104, 94, 82, distant))
            firelight.setColorAt(1, QColor(88, 86, 82, distant))
            # Add reflected light while keeping the brightest strokes intact.
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
            painter.fillRect(event.rect(), firelight)
        painter.end()


def _king_portrait():
    reader = QImageReader(str(KING_ART))
    size = reader.size()
    if size.width() > 880 or size.height() > 880:
        size.scale(QSize(880, 880), Qt.AspectRatioMode.KeepAspectRatio)
        reader.setScaledSize(size)
    art = QPixmap.fromImage(reader.read())
    if art.isNull():
        return art

    # Frame the mask, upper body and sword together, then let the waist fade into ink.
    side = round(min(art.width(), art.height()) * .74)
    portrait = QPixmap(side, side)
    portrait.fill(Qt.GlobalColor.transparent)
    painter = QPainter(portrait)
    painter.drawPixmap(-(art.width() - side) // 2, 0, art)
    fade = QLinearGradient(0, side * .87, 0, side)
    fade.setColorAt(0, Qt.GlobalColor.white)
    fade.setColorAt(1, Qt.GlobalColor.transparent)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    painter.fillRect(portrait.rect(), fade)
    painter.end()
    return portrait


def _paint_party(painter, rect, member, opacity):
    king = member == PARTY_PANES["plan"]
    cache_key = "darksort-dungeon-king" if king else "darksort-dungeon-party"
    art = QPixmapCache.find(cache_key)
    if art is None:
        art = _king_portrait() if king else QPixmap(str(PARTY_ART))
        if not art.isNull():
            QPixmapCache.insert(cache_key, art)
    if art.isNull():
        return
    source = QRectF(art.rect())
    if not king:
        width, height = art.width() // 2, art.height() // 2
        source = QRectF(member % 2 * width, member // 2 * height, width, height)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    # Screen blending removes the black matte while keeping the paper-colored strokes.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
    painter.setOpacity(opacity)
    painter.drawPixmap(rect, art, source)
    painter.restore()


def party_bounds(rect, pane, *, content_bottom=None):
    width = rect.width() - 16
    limit = 292
    if pane == "detail":
        # Use the black margins in the atlas to fill the narrower detail pane.
        width = rect.width() * 1.05
        limit = 318
    elif pane == "plan":
        limit = min(380, max(276, rect.height() * .58))
        if content_bottom is not None:
            limit = min(limit, max(224, rect.bottom() - content_bottom - 6))
    size = min(limit, width, rect.height() - 6)
    if size < 80:
        return QRectF()
    return QRectF(rect.center().x() - size / 2, rect.bottom() - size - 2, size, size)


def paint_watermark(painter, rect, pane, *, content_bottom=None):
    target = party_bounds(rect, pane, content_bottom=content_bottom)
    if target.isEmpty() or (painter.hasClipping() and not painter.clipBoundingRect().intersects(target)):
        return
    member = PARTY_PANES[pane]
    behind_rows = .14
    below_rows = .38 if pane == "plan" else .32
    if content_bottom is None or content_bottom >= target.bottom():
        _paint_party(painter, target, member, behind_rows)
        return
    _paint_party(painter, target, member, below_rows)
    fade_end = content_bottom + 34
    if fade_end > target.top():
        # Blend into the panel color across the first few pixels below the rows.
        veil = QColor(PANEL)
        veil.setAlphaF(1 - behind_rows / below_rows)
        fade = QLinearGradient(0, content_bottom, 0, fade_end)
        fade.setColorAt(0, veil)
        veil.setAlpha(0)
        fade.setColorAt(1, veil)
        painter.fillRect(target, fade)


def paint_list_background(view, event, pane):
    viewport = view.viewport()
    bar = view.verticalScrollBar()
    if bar.value() < bar.maximum():
        content_bottom = viewport.height()
    elif view.count():
        content_bottom = view.visualItemRect(view.item(view.count() - 1)).bottom() + 1
    else:
        content_bottom = 0
    painter = QPainter(viewport)
    painter.setClipRegion(event.region())
    painter.fillRect(event.rect(), QColor(PANEL))
    paint_watermark(painter, QRectF(viewport.rect()), pane, content_bottom=content_bottom)
    painter.end()


def refresh_scrolled_background(viewport, pane, dx, dy):
    # The view can copy old pixels on scroll. Restore the art at its fixed position.
    target = party_bounds(QRectF(viewport.rect()), pane).toAlignedRect()
    if not target.isEmpty():
        viewport.update(target.united(target.translated(dx, dy)))


def paint_save_seal(painter, x, y, dirty, strength):
    painter.save()
    if strength:
        halo = QColor(BONE)
        halo.setAlphaF(.52 * strength)
        painter.setPen(QPen(halo, 1))
        radius = 5 + (1 - strength) * 3
        painter.drawEllipse(QPointF(x, y), radius, radius)
    ink = QColor(VERMILION if dirty else BONE)
    painter.setPen(QPen(ink, 1))
    painter.setBrush(QColor(WAX if dirty else "#292C29"))
    paint_plate(painter, QRectF(x - 4.5, y - 4.5, 9, 9), 2)
    if dirty:
        painter.drawLine(QPointF(x, y - 2), QPointF(x, y + 2))
    else:
        painter.drawPolyline(QPolygonF([
            QPointF(x - 2, y), QPointF(x - .5, y + 1.5), QPointF(x + 2.5, y - 1.5),
        ]))
    painter.restore()
