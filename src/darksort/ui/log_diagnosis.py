from pathlib import Path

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
    QVBoxLayout,
)

from darksort.log_diagnosis import (
    TextLog,
    collect_diagnostics,
    render_diagnostics,
    write_diagnostics,
)
from darksort.log_files import load_log
from darksort.ui.plan_dialogs import text_view


class LogDiagnosisDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner, windowTitle="日志诊断")
        self.owner = owner
        self.profile_id = ""
        self.resize(880, 620)

        layout = QVBoxLayout(self)
        sources = QHBoxLayout()
        for caption, action in (
            ("DarkSort 日志", self.read_application_log),
            ("打开日志…", self.open_log),
            ("粘贴日志…", self.paste_log),
        ):
            button = QPushButton(caption, self)
            button.clicked.connect(action)
            sources.addWidget(button)
        sources.addStretch()
        layout.addLayout(sources)
        self.status = QLabel(self)
        layout.addWidget(self.status)
        self.preview = text_view()
        layout.addWidget(self.preview, 1)

        navigation = QHBoxLayout()
        self.related = QComboBox(self)
        self.related.setAccessibleName("相关 Mod")
        self.jump_button = QPushButton("定位相关 Mod", self)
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
        layout.addWidget(buttons)
        self.read_application_log()

    def read_application_log(self):
        self.generate()

    def open_log(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择日志", "", "日志和文本 (*.log *.txt);;所有文件 (*)")
        if not file:
            return
        try:
            path = Path(file)
            text, clipped = load_log(path)
        except (OSError, ValueError):
            self.status.setText("无法读取所选日志。")
            return
        self.generate(TextLog(path.name, text, clipped))

    def paste_log(self):
        text, accepted = QInputDialog.getMultiLineText(self, "粘贴日志", "粘贴要在本机诊断的日志")
        if accepted:
            self.generate(TextLog("粘贴的日志", text))

    def generate(self, external=None):
        try:
            report = collect_diagnostics(
                self.owner.operations, external=external, rows=tuple(self.owner.resolved),
                conflicts=self.owner.ordered_report, profile_name=self.owner.profile.name,
                secret=self.owner.ai_provider.api_key,
            )
            rendered = render_diagnostics(report)
        except Exception as exc:
            self.preview.clear()
            self.related.clear()
            self.copy_button.setEnabled(False)
            self.export_button.setEnabled(False)
            self.jump_button.setEnabled(False)
            operation = self.owner.operations.failure(
                "diagnostics.generate", "ui", exc, code="DIAGNOSTICS_FAILED",
            )
            self.status.setText(f"无法生成报告。操作编号 {operation.op_id}。")
            return
        self.preview.setPlainText(rendered)
        self.profile_id = self.owner.profile.id
        self.related.clear()
        for identity, label in dict.fromkeys(
            link for group in report.groups for item in group.evidence
            if f"[{item.evidence_id}]" in rendered
            for link in item.related_mods
        ):
            self.related.addItem(label, identity)
        self.related.setEnabled(bool(self.related.count()))
        self.jump_button.setEnabled(bool(self.related.count()))
        self.copy_button.setEnabled(True)
        self.export_button.setEnabled(True)
        self.status.setText("报告已在本机生成。下方内容可复制或导出。")

    def jump_to_mod(self):
        identity = self.related.currentData()
        if self.profile_id != self.owner.profile.id or identity not in self.owner.plan_positions:
            self.status.setText("当前方案已变化，请重新生成诊断。")
            return
        self.accept()
        self.owner.jump_to_problem_mod(identity)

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
