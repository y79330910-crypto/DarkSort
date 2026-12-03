from __future__ import annotations

from dataclasses import dataclass
from math import ceil, floor
from time import perf_counter

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from darksort.actor_assets import Action, Appearance, LocalAsset
from darksort.spine.atlas import read_atlas, read_png
from darksort.spine.gl import GpuRenderer, GraphicsError
from darksort.spine.model import Mesh, PreviewError
from darksort.spine.render import Preview, pose_bounds
from darksort.ui.conflict_dialog import plain_label
from darksort.ui.theme import current_theme
from darksort.ui.worker import LatestRead

FRAMES_PER_SECOND = 30


def portrait_image(asset: LocalAsset | None) -> QImage:
    return read_png(asset.path(), 4 * 1024 * 1024) if asset else QImage()


@dataclass(slots=True)
class LoadedAction:
    preview: Preview | None
    portrait: QImage
    reason: str
    resources: tuple[PreviewResource, ...] = ()


@dataclass(frozen=True, slots=True)
class PreviewResource:
    kind: str
    name: str
    source: str
    asset: LocalAsset | None


def load_action(appearance: Appearance, action: Action | None, cancelled) -> LoadedAction:
    resources = []

    def record(kind, asset, name):
        source = appearance.source(asset) if asset else "未匹配"
        resources.append(
            PreviewResource(
                kind, asset.relative.rsplit("/", 1)[-1] if asset else name, source, asset
            )
        )

    def texture(name):
        asset = appearance.page_asset(action, name)
        record("纹理", asset, name)
        return asset.path() if asset else None

    reason = ""
    portrait_asset = appearance.portrait()
    record("头像", portrait_asset, "静态头像")
    try:
        portrait = portrait_image(portrait_asset)
    except (OSError, ValueError) as exc:
        portrait, reason = QImage(), f"静态图读取失败（{exc}）"
    if cancelled():
        return LoadedAction(None, QImage(), "")
    if action:
        record("骨骼", action.skel, f"{action.stem}.skel")
        record("图集", action.atlas, f"{action.stem}.atlas")
    atlas = None
    try:
        if action is None:
            raise PreviewError("当前外观没有骨骼动画文件")
        atlas = action.atlas.path() if action.atlas else None
        if not action.skel or not action.atlas:
            missing = ".skel" if not action.skel else ".atlas"
            raise PreviewError(f"{action.name} · 缺少配对的 {missing}")
        preview = Preview.load(action.skel.path(), atlas, texture, cancelled)
        return LoadedAction(preview, portrait, reason, tuple(resources))
    except (OSError, ValueError) as exc:
        if atlas and not cancelled() and not any(resource.kind == "纹理" for resource in resources):
            try:
                for page in read_atlas(atlas):
                    record("纹理", appearance.page_asset(action, page.name), page.name)
            except PreviewError:
                pass
        return LoadedAction(
            None, portrait, " · ".join(filter(None, (str(exc), reason))), tuple(resources)
        )


def combo(label: str) -> QComboBox:
    widget = QComboBox()
    widget.setAccessibleName(label)
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    widget.setMinimumContentsLength(8)
    widget.currentTextChanged.connect(widget.setToolTip)
    return widget


class PreviewCanvas(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("英雄动画画布")
        self.setToolTip("滚轮缩放，按住鼠标左键拖动。")
        self.setMinimumSize(276, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.scene = None
        self.pose = None
        self.gpu = None
        self.software = False
        self.static = QImage()
        self.bounds = QRectF()
        self.zoom = 1.0
        self.pan = QPointF()
        self.drag = None
        self.mirror = self.show_bones = self.show_mesh = False
        self.message = ""

    def release(self, *, close=False):
        self.pose = self.scene = None
        self.static = QImage()
        self.drag = None
        self.unsetCursor()
        if self.gpu:
            try:
                if close:
                    self.gpu.close()
                    self.gpu = None
                else:
                    self.gpu.bind(None)
            except GraphicsError:
                self.use_software()
        self.update()

    def use_software(self):
        if self.gpu:
            self.gpu.close()
            self.gpu = None
        self.software = True

    def set_scene(self, scene: Preview):
        if self.scene is scene:
            return
        self.scene = scene
        self.static = QImage()
        if not self.software:
            try:
                if self.gpu is None:
                    self.gpu = GpuRenderer()
                self.gpu.bind(scene)
            except (GraphicsError, RuntimeError, ValueError, TypeError):
                self.use_software()

    def set_static(self, image: QImage, message: str):
        self.release()
        self.static = image
        self.message = message
        self.reset_view()

    def reset_view(self):
        self.pan = QPointF()
        self.zoom = 1.0
        self.update()

    def camera(self) -> QTransform:
        scale = (
            min(
                (self.width() - 26) / max(1, self.bounds.width()),
                (self.height() - 26) / max(1, self.bounds.height()),
            )
            * self.zoom
        )
        center = self.bounds.center()
        return (
            QTransform()
            .translate(self.width() / 2 + self.pan.x(), self.height() / 2 + self.pan.y())
            .scale(-scale if self.mirror else scale, -scale)
            .translate(-center.x(), -center.y())
        )

    def zoom_by(self, factor: float, anchor: QPointF | None = None):
        zoom = max(0.2, min(8.0, self.zoom * factor))
        if anchor is not None:
            center = QPointF(self.width() / 2, self.height() / 2)
            self.pan += (anchor - center - self.pan) * (1 - zoom / self.zoom)
        self.zoom = zoom
        self.update()

    def paintEvent(self, event):
        theme = current_theme()
        background = QColor(theme.inset)
        painter = QPainter(self)
        painter.fillRect(self.rect(), background)
        if self.scene and self.pose:
            camera = self.camera()
            if self.gpu:
                try:
                    ratio = min(self.devicePixelRatioF(), 2048 / max(self.width(), self.height()))
                    transform = camera * QTransform.fromScale(ratio, ratio)
                    image = self.gpu.draw(
                        self.pose,
                        max(1, round(self.width() * ratio)),
                        max(1, round(self.height() * ratio)),
                        transform,
                        background,
                    )
                    painter.drawImage(self.rect(), image)
                except (GraphicsError, RuntimeError, ValueError, TypeError):
                    self.use_software()
            painter.setWorldTransform(camera)
            if self.gpu is None:
                self.scene.draw(painter, self.pose)
            self.debug(painter, theme)
        elif not self.static.isNull():
            w, h = self.static.width(), self.static.height()
            scale = min((self.width() - 40) / w, (self.height() - 40) / h, 3)
            w, h = w * scale, h * scale
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(
                QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), self.static
            )
        elif self.message:
            painter.setPen(QColor(theme.muted))
            painter.drawText(
                self.rect().adjusted(20, 12, -20, -12),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self.message,
            )
        painter.end()

    def debug(self, painter: QPainter, theme):
        if self.show_mesh:
            path = QPainterPath()
            for draw in self.pose.draws:
                if isinstance(draw.attachment, Mesh):
                    for i, j, k in draw.attachment.triangles:
                        path.moveTo(*draw.points[i])
                        path.lineTo(*draw.points[j])
                        path.lineTo(*draw.points[k])
                        path.closeSubpath()
            painter.setPen(QPen(QColor("#59b7f0"), 0))
            painter.drawPath(path)
        if self.show_bones:
            painter.setPen(QPen(QColor(theme.accent), 0))
            points = []
            for start, end in self.pose.bones:
                point = QPointF(*start)
                painter.drawLine(point, QPointF(*end))
                points.append(point)
            joint = QPen(QColor(theme.accent))
            joint.setWidth(2)
            joint.setCosmetic(True)
            joint.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(joint)
            painter.drawPoints(QPolygonF(points))

    def wheelEvent(self, event):
        if self.scene and event.angleDelta().y():
            self.zoom_by(1.18 ** (event.angleDelta().y() / 120), event.position())
            event.accept()
        else:
            event.ignore()

    def mousePressEvent(self, event):
        if self.scene and event.button() == Qt.MouseButton.LeftButton:
            self.drag = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.pan += event.position() - self.drag
            self.drag = event.position()
            self.update()
            event.accept()

    def mouseReleaseEvent(self, event):
        if self.drag is not None and event.button() == Qt.MouseButton.LeftButton:
            self.drag = None
            self.unsetCursor()
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class SpinePreview(QWidget):
    appearance_changed = Signal()
    resources_changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("heroSpinePreview")
        self.looks = ()
        self.baseline = ()
        self.baseline_label = ""
        self.scheme_look = None
        self.loaded = None
        self.duration = self.seconds = 0.0
        self.enabled_preview = True
        self.last_tick = 0.0
        self.auto_play = True
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.read = LatestRead(self)
        self.read.completed.connect(self.show_loaded)
        self.read.failed.connect(self.failed)

        self.canvas = PreviewCanvas()
        self.look = combo("外观")
        self.compare = QPushButton(checkable=True, toggled=self.toggle_comparison)
        self.action = combo("动作")
        self.clip = combo("动画片段")
        self.skin = combo("骨骼皮肤")
        self.look.currentIndexChanged.connect(lambda _: self.choose_appearance(self.action_stem()))
        self.action.currentIndexChanged.connect(self.request)
        self.clip.currentIndexChanged.connect(self.choose_clip)
        self.skin.currentIndexChanged.connect(self.choose_clip)
        self.speed = combo("播放速度")
        self.speed.setMinimumContentsLength(4)
        for speed in (0.25, 0.5, 1, 1.5, 2):
            self.speed.addItem(f"{speed:g}×", speed)
        self.speed.setCurrentIndex(2)
        self.loop = QCheckBox("循环", checked=True)
        self.play = QPushButton("播放", clicked=self.toggle)
        self.prev = QPushButton("上一帧", clicked=lambda: self.step(-1))
        self.next = QPushButton("下一帧", clicked=lambda: self.step(1))
        for button in (self.prev, self.next):
            button.setToolTip("每帧 1/30 秒")
        self.timeline = QSlider(Qt.Orientation.Horizontal)
        self.timeline.setAccessibleName("播放进度")
        self.timeline.valueChanged.connect(self.scrub)
        self.time_label = QLabel()
        self.status = plain_label("", "muted")
        self.close_preview = QPushButton("关闭预览", clicked=self.toggle_preview)
        mirror = QCheckBox("镜像", toggled=self.mirror)
        bones = QCheckBox("骨骼", toggled=self.bones)
        mesh = QCheckBox("网格", toggled=self.mesh)
        minus = QPushButton("−", clicked=lambda: self.canvas.zoom_by(1 / 1.25))
        plus = QPushButton("+", clicked=lambda: self.canvas.zoom_by(1.25))
        for button, name in ((minus, "缩小"), (plus, "放大")):
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setFixedWidth(30)
        center = QPushButton("适应", clicked=self.canvas.reset_view)
        center.setToolTip("重置缩放和平移")
        self.view_controls = (mirror, bones, mesh, minus, plus, center)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.form = QFormLayout()
        appearance_row = QHBoxLayout()
        appearance_row.addWidget(self.look, 1)
        appearance_row.addWidget(self.compare)
        self.form.addRow("外观", appearance_row)
        self.form.addRow("动作", self.action)
        self.form.addRow("片段", self.clip)
        self.form.addRow("骨骼皮肤", self.skin)
        layout.addLayout(self.form)
        layout.addWidget(self.canvas, 1)
        view = QHBoxLayout()
        for control in self.view_controls:
            view.addWidget(control)
        view.addStretch()
        view.addWidget(self.close_preview)
        layout.addLayout(view)
        seek = QHBoxLayout()
        seek.addWidget(self.timeline, 1)
        seek.addWidget(self.time_label)
        layout.addLayout(seek)
        controls = QHBoxLayout()
        for widget in (self.play, self.prev, self.next):
            controls.addWidget(widget)
        controls.addStretch()
        controls.addWidget(self.speed)
        controls.addWidget(self.loop)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        self.update_controls()

    def set_looks(
        self,
        looks: tuple[Appearance, ...],
        keep_choice=False,
        *,
        baseline: tuple[Appearance, ...] = (),
        baseline_label="原版",
    ):
        prior = self.look.currentData() if keep_choice else None
        action = self.action_stem() if keep_choice else ""
        self.looks = looks
        self.baseline = baseline
        self.baseline_label = baseline_label
        if not keep_choice or not baseline:
            self.scheme_look = None
            with QSignalBlocker(self.compare):
                self.compare.setChecked(False)
        self.fill_looks(prior, action)

    def action_stem(self) -> str:
        action = self.action.currentData()
        return action.stem if action else ""

    def default_clip_index(self, action: Action) -> int:
        return max(0, self.clip.findText(action.name))

    def fill_looks(self, prior: Appearance | None, action: str):
        looks = self.baseline if self.compare.isChecked() else self.looks
        with QSignalBlocker(self.look):
            self.look.clear()
            for look in looks:
                self.look.addItem(look.label, look)
            if prior:
                palette = next(
                    (i for i, look in enumerate(looks) if look.palette == prior.palette), 0
                )
                index = next(
                    (i for i, look in enumerate(looks) if look.label == prior.label), palette
                )
                self.look.setCurrentIndex(index)
        self.look.setToolTip(self.look.currentText())
        self.choose_appearance(action)

    def toggle_comparison(self, checked: bool):
        prior = self.look.currentData()
        if checked:
            self.scheme_look = prior
        elif prior and self.scheme_look and prior.palette == self.scheme_look.palette:
            prior = self.scheme_look
        self.fill_looks(prior, self.action_stem())

    def choose_appearance(self, previous=""):
        look = self.look.currentData()
        with QSignalBlocker(self.action):
            self.action.clear()
            if look:
                actions = look.actions()
                for action in actions:
                    self.action.addItem(action.name, action)
                index = next((i for i, action in enumerate(actions) if action.stem == previous), 0)
                self.action.setCurrentIndex(index if actions else -1)
        self.action.setToolTip(self.action.currentText())
        self.request()
        self.appearance_changed.emit()

    def play_actions(self, names: tuple[str, ...]) -> str:
        for name in names:
            target = name.casefold()
            for index in range(self.action.count()):
                action = self.action.itemData(index)
                if target not in (action.name.casefold(), action.stem):
                    continue
                self.auto_play = True
                if index != self.action.currentIndex():
                    self.action.setCurrentIndex(index)
                elif self.clip.count():
                    clip_index = self.default_clip_index(action)
                    if clip_index != self.clip.currentIndex():
                        self.clip.setCurrentIndex(clip_index)
                    elif self.canvas.scene:
                        self.set_time(0)
                        self.start()
                return action.name
            for index in range(self.clip.count()):
                if self.clip.itemText(index).casefold() == target:
                    self.auto_play = True
                    if index != self.clip.currentIndex():
                        self.clip.setCurrentIndex(index)
                    else:
                        self.set_time(0)
                        self.start()
                    return self.clip.itemText(index)
        return ""

    def clear(self, *, close=False):
        self.read.cancel()
        self.timer.stop()
        self.loaded = None
        self.duration = self.seconds = 0
        self.canvas.release(close=close)
        with QSignalBlocker(self.clip), QSignalBlocker(self.skin):
            self.clip.clear()
            self.skin.clear()
        self.update_controls()
        self.status.clear()
        self.status.setToolTip("")
        self.resources_changed.emit(())

    def request(self):
        look = self.look.currentData()
        self.clear(close=not self.enabled_preview or look is None)
        if not self.enabled_preview:
            self.canvas.message = "动画预览已关闭"
            return
        if look:
            action = self.action.currentData()
            self.canvas.message = "正在读取预览资源…"
            self.read.submit(lambda cancelled: load_action(look, action, cancelled))

    def show_loaded(self, result: LoadedAction):
        self.loaded = result
        self.resources_changed.emit(result.resources)
        if result.preview is None:
            self.failed(result.reason)
            return
        skeleton = result.preview.skeleton
        with QSignalBlocker(self.clip), QSignalBlocker(self.skin):
            for clip in skeleton.animations:
                self.clip.addItem(clip.name, clip)
            if not skeleton.animations:
                self.clip.addItem("绑定姿势")
            action = self.action.currentData()
            if action:
                self.clip.setCurrentIndex(self.default_clip_index(action))
            for skin in skeleton.skins:
                self.skin.addItem(skin)
        self.choose_clip()

    def choose_clip(self):
        if not self.loaded or not self.loaded.preview:
            return
        self.stop()
        preview = self.loaded.preview
        clip = self.clip.currentData()
        skin = self.skin.currentText()
        self.duration = clip.duration if clip else 0
        self.seconds = 0
        try:
            pose = preview.pose(clip, 0, skin)
            bounds = pose_bounds(pose)
            for fraction in (0.1, 0.5, 1):
                if bounds.isValid():
                    break
                bounds = pose_bounds(preview.pose(clip, self.duration * fraction, skin))
            if not bounds.isValid():
                raise PreviewError("当前片段没有可绘制的贴图")
        except PreviewError as exc:
            self.failed(str(exc))
            return
        self.canvas.set_scene(preview)
        self.timer.setInterval(16 if self.canvas.gpu else 33)
        self.canvas.bounds = bounds
        self.canvas.pose = pose
        self.canvas.reset_view()
        if not self.duration:
            self.status.setText("单帧姿势 · 该动作的时长为 0")
        else:
            self.status.setText("Qt 软件绘制" if self.canvas.software else "")
        self.update_controls()
        if self.auto_play and self.duration:
            self.start()

    def failed(self, reason):
        self.stop()
        self.duration = self.seconds = 0
        portrait = self.loaded.portrait if self.loaded else QImage()
        self.canvas.set_static(portrait, "没有可用的静态图片")
        self.status.setText(("静态预览 · " if not portrait.isNull() else "无法预览 · ") + reason)
        self.status.setToolTip(reason)
        self.update_controls()

    def update_controls(self):
        playing = self.timer.isActive()
        animated = bool(self.duration and self.canvas.scene)
        for button in (self.play, self.prev, self.next, self.timeline, self.speed, self.loop):
            button.setEnabled(animated)
        for control in self.view_controls:
            control.setEnabled(self.canvas.scene is not None)
        for choice in (self.look, self.action):
            choice.setEnabled(self.enabled_preview and choice.count() > 0)
        self.compare.setVisible(bool(self.baseline))
        self.compare.setEnabled(self.enabled_preview and bool(self.baseline))
        self.compare.setText(
            "返回所选外观" if self.compare.isChecked() else f"查看{self.baseline_label}"
        )
        self.form.setRowVisible(self.clip, self.clip.count() > 1)
        self.form.setRowVisible(self.skin, self.skin.count() > 1)
        self.close_preview.setText("关闭预览" if self.enabled_preview else "打开预览")
        self.close_preview.setEnabled(bool(self.looks))
        self.play.setText("暂停" if playing else "播放")
        self.update_clock()

    def update_clock(self):
        with QSignalBlocker(self.timeline):
            self.timeline.setRange(0, round(self.duration * 1000))
            self.timeline.setValue(round(self.seconds * 1000))
        self.time_label.setText(
            f"{self.seconds:.2f} / {self.duration:.2f} 秒" if self.duration else ""
        )

    def set_time(self, seconds):
        self.seconds = max(0.0, min(self.duration, seconds))
        try:
            self.canvas.pose = self.canvas.scene.pose(
                self.clip.currentData(), self.seconds, self.skin.currentText()
            )
        except PreviewError as exc:
            self.failed(str(exc))
            return
        self.update_clock()
        self.canvas.update()

    def scrub(self, value):
        if self.canvas.scene:
            self.auto_play = False
            self.stop()
            self.set_time(value / 1000)

    def start(self):
        if not self.duration or not self.canvas.scene:
            return
        self.last_tick = perf_counter()
        self.timer.start()
        self.play.setText("暂停")

    def stop(self):
        self.timer.stop()
        self.play.setText("播放")

    def toggle(self):
        self.auto_play = not self.timer.isActive()
        if self.timer.isActive():
            self.stop()
        elif self.duration:
            if self.seconds >= self.duration:
                self.set_time(0)
            self.start()

    def tick(self):
        now = perf_counter()
        target = self.seconds + (now - self.last_tick) * self.speed.currentData()
        self.last_tick = now
        if target >= self.duration:
            if not self.loop.isChecked():
                self.stop()
                self.set_time(self.duration)
                return
            target %= self.duration
        self.set_time(target)

    def step(self, direction):
        self.auto_play = False
        self.stop()
        frame = self.seconds * FRAMES_PER_SECOND
        target = floor(frame + 1e-6) + 1 if direction > 0 else ceil(frame - 1e-6) - 1
        self.set_time(target / FRAMES_PER_SECOND)

    def toggle_preview(self):
        self.enabled_preview = not self.enabled_preview
        self.request()

    def mirror(self, checked):
        self.canvas.mirror = checked
        self.canvas.update()

    def bones(self, checked):
        self.canvas.show_bones = checked
        self.canvas.update()

    def mesh(self, checked):
        self.canvas.show_mesh = checked
        self.canvas.update()
