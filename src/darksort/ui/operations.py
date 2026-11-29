from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QVBoxLayout

from darksort.operations import OperationLog, format_operation
from darksort.ui.plan_dialogs import confirmation_dialog, text_view


class OperationLogDialog(QDialog):
    def __init__(self, operations: OperationLog, parent=None, *, secret=""):
        super().__init__(parent, windowTitle="操作记录")
        self.operations = operations
        self.secret = secret
        self.resize(820, 540)

        layout = QVBoxLayout(self)
        self.status = QLabel(self)
        layout.addWidget(self.status)
        self.records = text_view()
        layout.addWidget(self.records, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        self.copy_button = buttons.addButton("复制记录", QDialogButtonBox.ButtonRole.ActionRole)
        self.copy_button.clicked.connect(self.copy_records)
        refresh = buttons.addButton("刷新", QDialogButtonBox.ButtonRole.ActionRole)
        refresh.clicked.connect(self.reload)
        clear = buttons.addButton("清除操作记录…", QDialogButtonBox.ButtonRole.ActionRole)
        clear.clicked.connect(self.clear_records)
        layout.addWidget(buttons)
        self.reload()

    def reload(self):
        events, warnings = self.operations.read()
        text = "\n\n".join(format_operation(event, secret=self.secret) for event in reversed(events))
        self.records.setPlainText(text)
        count = f"显示最近 {len(events)} 条事件。" if events else "暂无操作记录。"
        self.status.setText(" ".join((count, *warnings)))
        self.copy_button.setEnabled(bool(events))

    def copy_records(self):
        QApplication.clipboard().setText(self.records.toPlainText())
        self.status.setText("已复制显示的操作记录。")

    def clear_records(self):
        if not confirmation_dialog(
            self, "清除操作记录", "清除当前操作记录及其轮转备份？", "清除记录",
        ):
            return
        failures = self.operations.clear()
        self.reload()
        if failures:
            self.status.setText("无法清除 " + "、".join(failures))
        else:
            self.status.setText("已清除操作记录。")
