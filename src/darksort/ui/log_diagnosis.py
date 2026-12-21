from pathlib import Path

from PySide6.QtGui import QTextCursor, QTextFormat
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from darksort.log_diagnosis import (
    TextLog,
    collect_diagnostics,
    render_preview,
    write_diagnostics,
)
from darksort.log_files import MAX_LOG_FILE_BYTES, recent_game_log
from darksort.search import ModLocation
from darksort.ui.plan_dialogs import text_view
from darksort.ui.worker import LatestRead


def group_label(index, group):
    summary = " ".join(group.evidence[0].summary.split())
    resource = next((item.resource for item in group.evidence if item.resource), "")
    lowered = summary.casefold()
    if "could not open eon file" in lowered and resource:
        summary = "EON 打开失败 · " + resource.rsplit("/", 1)[-1]
    elif "couldn't find bone:" in lowered:
        summary = "找不到骨骼 · " + summary[lowered.index("couldn't find bone:") + 19:].strip()
    elif "script error (" in lowered:
        summary = "脚本错误 · " + summary[lowered.index("script error (") + 14:].strip()
    if len(summary) > 60:
        summary = summary[:59] + "…"
    return f"{index:02d} · {group.level} · {group.count:,} 次 · {summary}"


class LogDiagnosisDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner, windowTitle="日志诊断")
        self.owner = owner
        self.profile_id = ""
        self.report = None
        self.plan_context = None
        self.reader = LatestRead(self)
        self.reader.completed.connect(self.display_result)
        self.reader.failed.connect(self.read_failed)
        self.finished.connect(lambda *_: self.reader.cancel())
        self.resize(880, 620)

        layout = QVBoxLayout(self)
        sources = QHBoxLayout()
        for caption, action in (
            ("最近游戏日志", self.read_recent),
            ("DarkSort 日志", self.read_application_log),
            ("打开日志…", self.open_log),
            ("粘贴日志…", self.paste_log),
        ):
            button = QPushButton(caption, self)
            if action == self.read_recent:
                button.setObjectName("primary")
                button.setToolTip("在已扫描的游戏目录中选择最近写入的 app.log，仅在本机分析")
                self.recent_button = button
            button.clicked.connect(action)
            sources.addWidget(button)
        sources.addStretch()
        layout.addLayout(sources)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.groups = QComboBox(self)
        self.groups.setAccessibleName("快速定位日志记录")
        self.groups.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.groups.setMinimumContentsLength(25)
        self.groups.currentIndexChanged.connect(self.jump_to_group)
        layout.addWidget(self.groups)
        self.preview = text_view()
        layout.addWidget(self.preview, 1)

        navigation = QHBoxLayout()
        self.related = QComboBox(self)
        self.related.setAccessibleName("相关 Mod")
        self.related.setPlaceholderText("本次没有定位到相关 Mod")
        self.jump_button = QPushButton("定位相关 Mod", self)
        self.related.currentIndexChanged.connect(lambda i: self.jump_button.setEnabled(i >= 0))
        self.jump_button.clicked.connect(self.jump_to_mod)
        navigation.addWidget(self.related, 1)
        navigation.addWidget(self.jump_button)
        layout.addLayout(navigation)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        self.copy_button = buttons.addButton("复制报告", QDialogButtonBox.ButtonRole.ActionRole)
        self.copy_button.clicked.connect(self.copy_report)
        self.export_button = buttons.addButton("导出报告…", QDialogButtonBox.ButtonRole.ActionRole)
        self.export_button.clicked.connect(self.export_report)
        self.ask_button = buttons.addButton("问 AI…", QDialogButtonBox.ButtonRole.ActionRole)
        self.ask_button.setToolTip("先在助手中核对脱敏证据，点击发送后才会提交")
        self.ask_button.clicked.connect(self.ask_assistant)
        layout.addWidget(buttons)
        self.read_application_log()

    def read_application_log(self):
        self.generate()

    def read_recent(self):
        path = recent_game_log(self.owner.game_locations())
        if not path:
            self.read_failed("未找到可读的游戏日志。请先扫描游戏目录，或点「打开日志…」选择 app.log。")
            return
        self.generate(path, background=True)

    def open_log(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择日志", "", "日志和文本 (*.log *.txt);;所有文件 (*)")
        if not file:
            return
        self.generate(Path(file))

    def paste_log(self):
        text, accepted = QInputDialog.getMultiLineText(self, "粘贴日志", "粘贴要在本机诊断的日志")
        if accepted:
            self.generate(TextLog("粘贴的日志", text, extended=True), background=True)

    def reset_output(self):
        self.reader.cancel()
        self.report = None
        self.ask_button.setEnabled(False)
        self.preview.clear()
        self.preview.setExtraSelections([])
        self.groups.clear()
        self.groups.hide()
        self.related.clear()
        for control in (self.related, self.jump_button, self.copy_button, self.export_button):
            control.setEnabled(False)

    def read_failed(self, message):
        self.reset_output()
        self.status.setText(message)

    def generate(self, external=None, *, background=False):
        self.reset_output()
        self.plan_context = self.owner.sort_context()
        profile_id = self.owner.profile.id
        scan_result = self.owner.scan_result
        operations = self.owner.operations
        params = dict(
            external=external, rows=tuple(self.owner.resolved),
            conflicts=self.owner.ordered_report, profile_name=self.owner.profile.name,
            installed=tuple(m for m in self.owner.mods if m.key not in self.owner.file_tool_keys),
            secret=self.owner.ai_provider.api_key,
        )

        def read(cancelled):
            try:
                report = collect_diagnostics(operations, **params, cancelled=cancelled)
                return profile_id, scan_result, report, render_preview(report)
            except (OSError, ValueError) as exc:
                raise ValueError("无法读取所选日志。请确认文件仍存在并且可读。") from exc
            except Exception as exc:
                operation = operations.failure(
                    "diagnostics.generate", "ui", exc, code="DIAGNOSTICS_FAILED",
                )
                raise RuntimeError(f"无法生成报告。操作编号 {operation.op_id}。") from exc

        try:
            if background or (external is not None and self.owner.mods) or (
                isinstance(external, Path) and external.stat().st_size > MAX_LOG_FILE_BYTES
            ):
                self.status.setText("正在本机读取日志并核对资源，切换来源或关闭窗口可停止。")
                self.reader.submit(read)
            else:
                self.display_result(read(lambda: False))
        except OSError:
            self.read_failed("无法读取所选日志。")
        except (ValueError, RuntimeError) as exc:
            self.read_failed(str(exc))

    def display_result(self, result):
        profile_id, scan_result, report, (rendered, starts) = result
        if profile_id != self.owner.profile.id or scan_result is not self.owner.scan_result:
            self.read_failed("扫描或方案已变化，请重新生成诊断。")
            return
        self.preview.setPlainText(rendered)
        self.report = report
        self.ask_button.setEnabled(bool(starts))
        self.profile_id = profile_id
        self.scan_result = scan_result
        self.related.clear()
        self.groups.addItem("快速定位 · 报告开头", (0, None))
        for index, (group, block) in enumerate(zip(report.groups, starts), 1):
            links = dict(link for item in group.evidence for link in item.related_mods)
            self.groups.addItem(group_label(index, group), (block, next(iter(links), None)))
            for identity, label in links.items():
                if self.related.findData(identity) < 0:
                    self.related.addItem(label, identity)
        self.groups.setVisible(len(starts) > 1)
        self.related.setPlaceholderText(
            "本组未定位到 Mod，可手动选择其他记录中的 Mod" if self.related.count()
            else "本次没有定位到相关 Mod"
        )
        self.related.setEnabled(bool(self.related.count()))
        self.related.setCurrentIndex(0 if self.related.count() else -1)
        self.jump_button.setEnabled(self.related.currentIndex() >= 0)
        self.copy_button.setEnabled(True)
        self.export_button.setEnabled(True)
        self.status.setText(f"本机诊断 · 展示 {len(starts)} 组记录 · 可定位 {self.related.count()} 个 Mod")

    def jump_to_group(self, index):
        if index < 0:
            return
        self.ask_button.setText("问 AI · 本组…" if index else "问 AI · 摘要…")
        block, identity = self.groups.itemData(index)
        cursor = QTextCursor(self.preview.document().findBlockByNumber(block))
        self.preview.setTextCursor(cursor)
        if index:
            heading = QTextEdit.ExtraSelection()
            heading.cursor = cursor
            heading.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            heading.format.setBackground(self.preview.palette().highlight())
            heading.format.setForeground(self.preview.palette().highlightedText())
            self.preview.setExtraSelections([heading])
            self.preview.centerCursor()
            self.related.setCurrentIndex(self.related.findData(identity) if identity else -1)
        else:
            self.preview.setExtraSelections([])
            self.preview.verticalScrollBar().setValue(0)
            if self.related.count():
                self.related.setCurrentIndex(0)

    def ask_assistant(self):
        if not self.report or not self.owner.sort_context_matches(self.plan_context):
            self.status.setText("当前方案已变化，请重新生成诊断。")
            return
        assistant = self.owner.assistant
        if assistant and assistant.is_busy():
            self.status.setText("助手正在处理请求，请稍后再附上。")
            return
        report, group = self.report, self.groups.currentIndex()
        self.accept()
        self.owner.open_ai_assistant().attach_diagnosis(report, group)

    def jump_to_mod(self):
        identity = self.related.currentData()
        if not identity:
            return
        target = ModLocation("profile", identity)
        if identity.startswith("library:"):
            target = ModLocation("library", identity.removeprefix("library:"))
        if (
            self.profile_id != self.owner.profile.id or self.scan_result is not self.owner.scan_result
            or not self.owner.location_exists(target)
        ):
            self.status.setText("当前方案已变化，请重新生成诊断。")
            return
        self.accept()
        self.owner.navigate(target, select=True)

    def copy_report(self):
        QApplication.clipboard().setText(self.preview.toPlainText())
        self.status.setText("已复制脱敏诊断报告。")

    def export_report(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "导出脱敏诊断报告", "DarkSort-诊断报告.txt", "文本文件 (*.txt)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return
        output = Path(path)
        if not output.suffix:
            output = output.with_suffix(".txt")
        try:
            write_diagnostics(output, self.preview.toPlainText())
        except FileExistsError:
            self.status.setText("文件已存在，请选择新文件名。")
        except (OSError, ValueError):
            self.status.setText("无法写入报告，请选择可写的位置。")
        else:
            self.status.setText("已导出脱敏诊断报告。")
