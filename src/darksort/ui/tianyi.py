from pathlib import Path
from string import Template

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPixmapCache,
    QPolygonF,
)
from PySide6.QtWidgets import QApplication

KEY = "tianyi"
SKY = "#66CCFF"
JADE = "#368973"
PORTRAIT = Path(__file__).resolve().parents[1] / "assets" / "tianyi-portrait.png"
PORTRAIT_MAX_SIZE = 300

STYLE = Template("""
QMenuBar {
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #102F4A,stop:1 #204D6C);
    border-bottom: 2px solid $sky;
}
QMenuBar::item, QMenuBar QLabel#muted { color: #CEEBFA; }
QMenuBar::item:selected, QMenuBar::item:pressed {
    background: #2C5B7C; color: #FFFFFF; border-radius: 3px;
}
QMenuBar QLabel#wordmark {
    color: #F1FAFF; font-family: 'Segoe UI Variable Display', 'Segoe UI'; font-size: 17px;
    font-weight: 750;
}
QMenu {
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #F9FDFF,stop:1 #EAF5FC);
    border: 1px solid $strong; border-top: 2px solid $accent; border-radius: 4px;
}
QMenu::item:selected { background: $selection; color: $text; }
QDialog {
    background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #F4FBFF,stop:1 #DCEFF9);
}
QFrame#toolbar {
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #F8FDFF,stop:1 #D1E9F8);
    border: 1px solid $strong; border-top: 1px solid #FFFFFF;
    border-bottom: 2px solid #8BB9D4; border-radius: 7px;
}
QFrame#panel {
    border: 1px solid #A3C6DD; border-top-color: #F9FEFF;
    border-bottom-color: #8BB4CE; border-radius: 7px;
}
QFrame#paneHeader[scoreRole] {
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #F1FAFF,stop:1 #D4ECFA);
    border-bottom: 2px solid #A4CADF; border-top-left-radius: 6px; border-top-right-radius: 6px;
    min-height: 41px;
}
QFrame#paneHeader[scoreRole="plan"] {
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #123653,stop:1 #205575);
    border-bottom: 2px solid $sky;
}
QFrame#paneHeader[scoreRole="plan"] QLabel#panelTitle { color: #F0FAFF; }
QFrame#paneFooter {
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #F3FBFF,stop:1 #E4F2FA);
    border-bottom-left-radius: 6px; border-bottom-right-radius: 6px;
}
QFrame#factsCard, QFrame#problemCard { border-radius: 4px; }
QLabel#panelTitle, QLabel#section, QLabel#detailTitle {
    font-family: 'Segoe UI Variable Display', 'Segoe UI', 'Microsoft YaHei UI';
    font-weight: 700;
}
QLabel#panelTitle[scoreGlyph] { padding-left: 22px; }
QLabel#countBadge {
    font-family: 'Consolas'; font-size: 12px; color: $accent;
    background: #F1FAFF; border: 1px solid #B0D8EE; border-radius: 4px; padding: 2px 6px;
}
QLabel#priorityPill { border-radius: 4px; }
QPushButton, QToolButton {
    border-radius: 4px; border-top-right-radius: 9px;
}
QPushButton#quiet, QToolButton#quiet {
    background: #F3F9FE; border-color: #BFD5E4;
}
QPushButton#quiet:enabled:hover, QToolButton#quiet:enabled:hover {
    background: #E3F4FF; border-color: $accent;
}
QPushButton#quiet:enabled:pressed, QToolButton#quiet:enabled:pressed {
    background: #CBDEEE; border-color: $accent;
}
QPushButton#quiet:enabled:focus, QToolButton#quiet:enabled:focus {
    border-color: $accent;
}
QPushButton#quiet:disabled, QToolButton#quiet:disabled {
    background: $inset; border-color: $border;
}
QPushButton#quiet[ruleDropTarget="true"] { background: $selection; border-color: $accent; }
QPushButton#primary:enabled, QPushButton#sortNow:enabled {
    color: #123652;
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #D4F3FF,stop:1 $sky);
    border: 1px solid #4B9EC9; border-bottom: 2px solid #3484AE;
    font-weight: 700;
}
QPushButton#primary:enabled:hover, QPushButton#sortNow:enabled:hover {
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #EEFCFF,stop:1 #8DDBFF);
    border-color: $accent;
}
QPushButton#primary:enabled:pressed, QPushButton#sortNow:enabled:pressed {
    background: #79C3ED; border-color: $accent;
}
QPushButton#primary:enabled:focus, QPushButton#sortNow:enabled:focus {
    border-color: #164E73;
}
QPushButton#saveProfile:enabled {
    background: #E2F3EB; color: #24654F; border-color: #8CBBAD;
}
QPushButton#saveProfile:enabled:hover, QPushButton#saveProfile:enabled:focus { border-color: #24654F; }
QPushButton#saveProfile:enabled:pressed { background: #BCDCD0; border-color: #24654F; }
QPushButton#warningFilter:disabled, QPushButton#errorFilter:disabled {
    color: #BCD6E9; background: #224968; border-color: #4A7491;
}
QLineEdit, QComboBox, QPlainTextEdit, QTextBrowser {
    background: #F2F9FE; border-radius: 4px; border-bottom-color: #ABC8DC;
    selection-background-color: $selection; selection-color: $text;
}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextBrowser:focus { border-color: $accent; }
QComboBox QAbstractItemView { background: $surface; }
QPlainTextEdit#description { background: $surface; }
QTabWidget::pane { border-radius: 4px; }
QTabBar::tab {
    border-radius: 0; border-top-left-radius: 4px; border-top-right-radius: 4px;
}
QTabBar::tab:focus { border-bottom-color: $accent; }
QTabWidget#utilityTabs QTabBar::tab { background: #E4F1FA; border-bottom: 2px solid #B9D7E9; }
QTabWidget#utilityTabs QTabBar::tab:selected {
    background: $surface; color: $accent; border-bottom: 2px solid #2896CF; font-weight: 650;
}
QTabWidget#utilityTabs QTabBar::tab:hover { background: #DDF2FE; }
QTabWidget#utilityTabs QTabBar::tab:focus { border-bottom-color: $accent; }
QHeaderView::section { background: #E1EFF8; border-bottom: 1px solid #A8C9DE; }
QScrollBar::handle { background: #92B9D1; border-radius: 2px; }
QScrollBar::handle:hover { background: #5088AB; }
QSplitter::handle, QSplitter#workbenchPanes::handle:horizontal { background: transparent; }
QSplitter::handle:hover, QSplitter#workbenchPanes::handle:horizontal:hover { background: #95C3DF; }
QStatusBar { color: #D6ECFA; background: #133652; border-top: 1px solid #6AAFCF; }
QStatusBar QLabel#muted { color: #CEE5F5; }
QStatusBar QLabel#muted[saveStatus="true"] {
    color: #E0F7F0; background: #234E60; padding: 1px 7px 1px 19px; border-radius: 3px;
}
QToolTip { background: #173F5D; border-color: #73BCDD; color: #F2FAFF; }
""")


def is_tianyi():
    app = QApplication.instance()
    return app is not None and app.property("darksortTheme") == KEY


def paint_plate(painter, rect, cut=5):
    """Draw the clipped corners shared by the stage, selection plates and drop targets."""
    if rect.isEmpty():
        return
    left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    cut = min(cut, (right - left) / 2, (bottom - top) / 2)
    painter.drawPolygon(QPolygonF([
        QPointF(left, top), QPointF(right - cut, top), QPointF(right, top + cut),
        QPointF(right, bottom), QPointF(left + cut, bottom), QPointF(left, bottom - cut),
    ]))


def paint_jade(painter, x, y, size, color):
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPolygon(QPolygonF([
        QPointF(x, y - size), QPointF(x + size, y),
        QPointF(x, y + size), QPointF(x - size, y),
    ]))
    painter.restore()


def paint_braid(painter, rect, color, jade):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    scale = min(rect.width() / 38, rect.height() / 18)
    painter.translate(QRectF(rect).center())
    painter.scale(scale, scale)
    painter.setPen(QPen(color, 2.05, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath(QPointF(0, 1.4))
    path.cubicTo(-5.0, -0.6, -8.3, -7, -14.0, -6.0)
    path.cubicTo(-21, -4.6, -17.8, 3.2, -12.4, 5.1)
    path.cubicTo(-7.4, 7.0, -3.8, 3.7, 0, 1.4)
    path.cubicTo(4.6, -1.3, 9.0, -6.8, 14.3, -5.9)
    path.cubicTo(20.8, -4.6, 18.0, 3.4, 12.4, 5.0)
    path.cubicTo(7.4, 6.7, 4.6, 3.9, 0, 1.4)
    painter.drawPath(path)
    paint_jade(painter, 0, 1.4, 2.9, jade)
    painter.restore()


def paint_staff(painter, rect):
    """Engrave a quiet five-line staff and the hair-loop ornament into a free surface."""
    if rect.width() < 54 or rect.height() < 18:
        return
    painter.save()
    center = rect.center()
    ink = QLinearGradient(rect.left(), 0, rect.right(), 0)
    ink.setColorAt(0, QColor(108, 168, 199, 0))
    ink.setColorAt(0.5, QColor(87, 160, 198, 125))
    ink.setColorAt(1, QColor(108, 168, 199, 0))
    painter.setPen(QPen(ink, 1))
    for offset in (-6, -3, 0, 3, 6):
        y = center.y() + offset
        painter.drawLine(QPointF(rect.left(), y), QPointF(center.x() - 25, y))
        painter.drawLine(QPointF(center.x() + 25, y), QPointF(rect.right(), y))
    paint_braid(painter, QRectF(center.x() - 19, center.y() - 9, 38, 18),
                QColor("#397FA7"), QColor(JADE))
    painter.restore()


def paint_braid_badge(painter, rect):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#8DBAD6"), 1))
    painter.setBrush(QColor("#E0F4FE"))
    painter.drawEllipse(rect.adjusted(.5, .5, -.5, -.5))
    paint_braid(painter, rect.adjusted(3, 2, -3, -2), QColor("#24668E"), QColor(JADE))
    painter.restore()


def paint_portrait(painter, rect):
    # Load at most once while Qt's shared pixmap cache can hold the original.
    portrait = QPixmapCache.find("darksort-tianyi-portrait")
    if portrait is None:
        reader = QImageReader(str(PORTRAIT))
        pixels = PORTRAIT_MAX_SIZE * 2
        reader.setScaledSize(QSize(pixels, pixels))
        portrait = QPixmap.fromImage(reader.read())
        if not portrait.isNull():
            QPixmapCache.insert("darksort-tianyi-portrait", portrait)
    if portrait.isNull():
        paint_staff(painter, rect)
        return
    painter.save()
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    paint_jade(painter, rect.left() + rect.width() * .14, rect.top() + rect.height() * .46,
               2.8, QColor("#83BCA9"))
    paint_jade(painter, rect.right() - rect.width() * .14, rect.top() + rect.height() * .25,
               2.8, QColor(SKY))
    painter.drawPixmap(rect, portrait, QRectF(portrait.rect()))
    painter.restore()


def paint_canvas(painter, rect, area):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    width, height = rect.width(), rect.height()
    paper = QLinearGradient(0, 0, width, height)
    paper.setColorAt(0, QColor("#D3EBFA"))
    paper.setColorAt(.40, QColor("#F1F9FE"))
    paper.setColorAt(1, QColor("#B6DDF4"))
    painter.fillRect(area, paper)
    for offset, color in ((-12, "#E8F8FE"), (0, "#FAFDFF"), (12, "#CEE8F8")):
        arc = QPainterPath(QPointF(0, height * .78 + offset))
        arc.cubicTo(width * .30, height * 1.12 + offset, width * .68, height * .04 + offset,
                    width, height * .38 + offset)
        painter.setPen(QPen(QColor(color), 2))
        painter.drawPath(arc)
