from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from darksort.models import Source
from darksort.search import ModLocation
from darksort.ui.workspace_dock import data_table, fill_table


class WorkshopStatusDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner, windowTitle="工坊更新")
        self.owner = owner
        self.result = result = owner.scan_result
        self.resize(840, 405)
        layout = QVBoxLayout(self)
        total = sum(mod.source == Source.WORKSHOP for mod in result.mods)
        self.items = [change for change in result.workshop_updates if change.key in owner.mods_by_key]
        summary = f"Steam 本机清单  ·  已核对 {result.workshop_checked}/{total} 项"
        if owner.discovery is None:
            summary = "请先扫描本机 Mod，再核对 Steam 的工坊清单。"
        elif not result.workshop_checked:
            summary += "  ·  暂无可比较的版本记录"
        elif self.items:
            summary += f"  ·  {len(self.items)} 项有较新版本"
        else:
            summary += "  ·  已核对的项目中未发现较新版本"
        layout.addWidget(QLabel(summary, objectName="section"))
        note = QLabel(
            "仅比较上次扫描时 Steam 记录的版本日期，不联网、不代替 Steam 下载。"
            "清单可能滞后，未核对的项目和本地副本不能据此判断。", objectName="muted",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.table = data_table(["Mod", "当前方案", "已装版本", "清单版本", "工坊 ID"], [0, 97, 114, 114, 116])
        self.table.setSelectionMode(self.table.SelectionMode.SingleSelection)
        layout.addWidget(self.table, 1)
        positions = {r.mod.key: n for n, r in enumerate(owner.resolved, 1) if r.mod}

        def date(ts):
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

        fill_table(self.table, (
            (owner.mods_by_key[c.key].name, f"第 {positions[c.key]} 项" if c.key in positions else "未启用",
             date(c.installed_at), date(c.available_at), owner.mods_by_key[c.key].workshop_id)
            for c in self.items
        ))
        self.hint = QLabel("先在 Steam「下载」中完成更新，再回到主窗口按 F5 扫描。")
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.hint)
        bar = QHBoxLayout()
        self.jump = QPushButton("定位 Mod")
        self.jump.clicked.connect(self.locate)
        self.view = QPushButton("打开工坊")
        self.view.clicked.connect(self.open_page)
        for button in (self.jump, self.view):
            bar.addWidget(button)
            button.setEnabled(bool(self.items))
        bar.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        bar.addWidget(close)
        layout.addLayout(bar)
        if self.items:
            self.table.selectRow(0)
        self.table.itemDoubleClicked.connect(self.locate)

    def selected(self):
        if self.owner.scan_result is not self.result:
            self.hint.setText("扫描结果已变化，请重新打开工坊更新。")
            return None
        index = self.table.currentRow()
        if 0 <= index < len(self.items):
            return self.owner.mods_by_key.get(self.items[index].key)
        return None

    def locate(self):
        if not (mod := self.selected()):
            return
        target = next((ModLocation("profile", row.entry.id) for row in self.owner.resolved
                       if row.mod and row.mod.key == mod.key), None)
        if target is None and mod.key not in self.owner.available_keys:
            self.hint.setText("此项不在普通 Mod 列表，请查看「工具 → 游戏文件替换」。")
            return
        self.accept()
        self.owner.navigate(target or ModLocation("library", mod.key), select=True)

    def open_page(self):
        if mod := self.selected():
            self.owner.open_workshop(identifier=mod.workshop_id)
