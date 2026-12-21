from __future__ import annotations

import json
import re
import sys
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from darksort.ai_client import (
    AIError,
    AIProvider,
    AIRequestCancelled,
    AISettingsStore,
    chat_endpoint,
    check_cancelled,
    request_chat,
    request_text,
)
from darksort.ai_tasks import (
    CHAT_PROMPT,
    LOG_PROMPT,
    MAX_ALIAS,
    MAX_MOD_TRANSLATION,
    MOD_TEXT_PROMPT,
    SORT_PROMPT,
    TEST_PROMPT,
    log_excerpt,
    parse_ai_order,
    parse_mod_text,
    prioritize,
    priority_choices,
    redact,
    short_field,
    sort_scope,
)
from darksort.assistant_brief import Brief, diagnosis_brief
from darksort.assistant_tools import (
    SCOPE_LABELS,
    TOOL_INSTRUCTIONS,
    AssistantData,
    ToolAccess,
    request_tool_chat,
)
from darksort.mod_text_batch import MOD_TEXT_BATCH_PROMPT
from darksort.plan_query import PlanLookup, in_reply_order
from darksort.redaction import redact_diagnostic_text
from darksort.search import ModLocation
from darksort.storage import default_data_dir
from darksort.tool_runtime import PLAN_READ, QUESTION_LIMIT, LookupContext
from darksort.ui.assistant_local import (
    GAME_LOG_QUERY,
    AssistantLogReader,
    check_now,
    message_html,
    plan_links,
    receipt_view,
    welcome_text,
)
from darksort.ui.plan_dialogs import text_view
from darksort.ui.theme import current_theme

MAX_CHAT_EVIDENCE_BYTES = 48_000


def invoke_ai(results, provider, prompt, payload, purpose, operations, operation, stopped, tools,
              stream=False, thinking=None):
    try:
        if tools:
            text = request_tool_chat(
                provider, prompt, payload, access=tools, purpose=purpose, parent=operation,
                cancelled=stopped.is_set, progress=lambda message: results.put(("tool", message)),
                receipt=lambda name, data: results.put(("receipt", (name, data))),
            )
        elif isinstance(payload, str):
            text = request_text(provider, prompt, payload, purpose=purpose)
        else:
            text = request_chat(
                provider, prompt, payload, purpose=purpose, cancelled=stopped.is_set,
                partial=(lambda text: results.put(("partial", text))) if stream else None,
                thinking=thinking,
            )
        check_cancelled(stopped.is_set)
    except Exception as exc:
        if isinstance(exc, AIRequestCancelled) or stopped.is_set():
            if operation:
                operations.record(operation, "cancelled")
            return
        expected = isinstance(exc, AIError)
        message = str(exc) if expected else "处理 AI 请求时发生错误，请检查服务配置后重试。"
        if operation:
            operations.record(
                operation, "failed", code="AI_REQUEST_FAILED" if expected else "AI_UNEXPECTED",
                error=exc, secret=provider.api_key,
            )
            message += f"\n操作编号：{operation.op_id}"
        results.put((False, AIError(
            message, retry_after=exc.retry_after if expected else None,
            truncated=exc.truncated if expected else False,
        )))
    else:
        if operation:
            operations.record(operation, "succeeded")
        results.put((True, text))


class AIRequest(QObject):
    completed = Signal(str)
    failed = Signal(str)
    busy_changed = Signal(bool)
    elapsed_changed = Signal(int)
    tool_changed = Signal(str)
    receipt_changed = Signal(str, str)
    partial_changed = Signal(str)

    def __init__(self, parent, operations=None):
        super().__init__(parent)
        self.results = None
        self.stopped = None
        self.operations = operations
        self.operation = None
        self.error = None
        self.timer = QTimer(self)
        self.timer.setInterval(90)
        self.timer.timeout.connect(self.poll)
        if isinstance(parent, QDialog):
            parent.finished.connect(self.stop)

    def start(self, provider, prompt, payload, *, purpose="chat", tools=None, stream=False, thinking=None):
        if self.results is not None:
            return
        self.error = None
        self.results = SimpleQueue()
        self.stopped = Event()
        self.started_at = monotonic()
        self.last_elapsed = 0
        self.operation = self.operations.start(f"ai.{purpose}", "worker") if self.operations else None
        Thread(
            target=invoke_ai,
            args=(self.results, provider, prompt, payload, purpose, self.operations, self.operation,
                  self.stopped, tools, stream, thinking),
            daemon=True,
        ).start()
        self.timer.start()
        self.busy_changed.emit(True)

    def stop(self):
        if self.stopped:
            self.stopped.set()
        if self.operation:
            self.operations.record(self.operation, "wait_stopped")
        self.reset()

    def reset(self):
        self.timer.stop()
        self.results = None
        self.stopped = None
        self.operation = None

    def poll(self):
        results = self.results
        while results is not None and self.results is results:
            try:
                success, message = results.get_nowait()
            except Empty:
                elapsed = int(monotonic() - self.started_at)
                if elapsed != self.last_elapsed:
                    self.last_elapsed = elapsed
                    self.elapsed_changed.emit(elapsed)
                return
            if success == "tool":
                self.tool_changed.emit(message)
                continue
            if success == "receipt":
                self.receipt_changed.emit(*message)
                continue
            if success == "partial":
                self.partial_changed.emit(message)
                continue
            self.reset()
            self.busy_changed.emit(False)
            if success:
                self.completed.emit(message)
            else:
                self.error = message
                self.failed.emit(str(message))


def plain_label(text="", name="muted"):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(name)
    label.setWordWrap(True)
    return label


def dialog_layout(dialog, title):
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(15, 13, 15, 13)
    layout.setSpacing(9)
    layout.addWidget(plain_label(title, "section"))
    return layout


def action_buttons(dialog, layout):
    buttons = QDialogButtonBox()
    buttons.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return buttons


class AISettingsDialog(QDialog):
    def __init__(self, store: AISettingsStore, provider: AIProvider, warning="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 接入设置")
        self.resize(780, 536)
        self.store = store
        self.original = provider
        self.provider = None
        self.session_only = False
        layout = dialog_layout(self, "AI 接入设置")
        tabs = QTabWidget()
        setup = QWidget()
        form = QFormLayout(setup)
        form.setContentsMargins(12, 14, 12, 12)
        self.endpoint = QLineEdit(provider.endpoint.removesuffix("/chat/completions"))
        self.endpoint.setPlaceholderText("https://服务商域名/v1")
        self.model = QLineEdit(provider.model)
        self.model.setPlaceholderText("服务商提供的模型 ID")
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setMaxLength(8192)
        self.api_key.setPlaceholderText(
            "已配置 · 同一接口留空沿用" if provider.api_key else "本地免密服务可留空"
        )
        self.remember = QCheckBox("使用 Windows 加密记住密钥")
        self.remember.setChecked(provider.remember_key)
        self.remember.setEnabled(sys.platform == "win32")
        self.clear_key = QCheckBox("清除已有密钥")
        self.clear_key.setVisible(bool(provider.api_key))
        form.addRow("Base URL", self.endpoint)
        form.addRow("模型 ID", self.model)
        form.addRow("API Key", self.api_key)
        form.addRow("", self.remember)
        form.addRow("", self.clear_key)
        form.addRow(plain_label("使用兼容 Chat Completions 的服务。测试连接只发送一句测试消息。"))
        self.reuse = None
        if not provider.model and (store.path.parent / "preview.ready").is_file():
            normal = AISettingsStore(default_data_dir())
            if normal.path != store.path and normal.path.is_file():
                self.reuse = QPushButton("仅本次沿用正式版的 AI 接入")
                self.reuse.clicked.connect(self.use_existing)
                form.addRow("试用版", self.reuse)
                form.addRow(plain_label("点击才会读取原接入。仅用于本次运行，不复制密钥，不自动发送或测试。"))
        tabs.addTab(setup, "连接")
        prompts = QTabWidget()
        prompts.addTab(text_view(SORT_PROMPT), "排序提示词")
        prompts.addTab(text_view(LOG_PROMPT), "日志提示词")
        prompts.addTab(text_view(CHAT_PROMPT), "问答提示词")
        prompts.addTab(text_view(f"{MOD_TEXT_PROMPT}\n\n批量生成\n\n{MOD_TEXT_BATCH_PROMPT}"), "翻译与别名")
        tabs.addTab(prompts, "内置提示词")
        layout.addWidget(tabs, 1)
        self.status = plain_label(warning)
        layout.addWidget(self.status)
        buttons = action_buttons(self, layout)
        self.probe = buttons.addButton("测试连接", QDialogButtonBox.ButtonRole.ActionRole)
        self.save = buttons.addButton("保存设置", QDialogButtonBox.ButtonRole.ActionRole)
        self.save.setObjectName("primary")
        self.probe.clicked.connect(self.test_connection)
        self.save.clicked.connect(self.save_provider)
        self.job = AIRequest(self, getattr(parent, "operations", None))
        self.job.completed.connect(self.show_test_success)
        self.job.failed.connect(self.status.setText)
        self.job.busy_changed.connect(self.set_busy)

    def use_existing(self):
        if not self.reuse or self.job.results is not None:
            return
        try:
            provider, warning = AISettingsStore(default_data_dir()).load()
        except (OSError, ValueError, RecursionError):
            self.status.setText("正式版接入设置无法读取，可在此独立填写。")
            return
        if warning or not provider.configured:
            self.status.setText(warning or "正式版没有可用的接入，请在这里填写。")
            return
        self.provider = replace(provider, remember_key=False)
        self.session_only = True
        self.accept()

    def selected_provider(self):
        endpoint = chat_endpoint(self.endpoint.text())
        key = self.api_key.text().strip()
        if not key and endpoint == self.original.endpoint and not self.clear_key.isChecked():
            key = self.original.api_key
        return AIProvider.from_input(
            endpoint, self.model.text(), key, remember_key=self.remember.isChecked()
        )

    def test_connection(self):
        try:
            provider = self.selected_provider()
        except AIError as exc:
            self.status.setText(str(exc))
            return
        self.status.setText(f"正在测试 {provider.destination} · {provider.model} …")
        self.job.start(provider, TEST_PROMPT, "请回复 OK。", purpose="probe")

    def set_busy(self, busy):
        self.probe.setEnabled(not busy)
        self.save.setEnabled(not busy)
        if self.reuse:
            self.reuse.setEnabled(not busy)

    def show_test_success(self, _):
        self.status.setText("连接成功，模型已返回文本。")

    def save_provider(self):
        try:
            provider = self.selected_provider()
            self.store.save(provider)
        except (OSError, AIError) as exc:
            self.status.setText(str(exc))
            return
        self.provider = provider
        self.accept()


class ModTextDialog(QDialog):
    def __init__(self, owner, mod, alias, translation, note=""):
        super().__init__(owner)
        from darksort.settings import MAX_MOD_NOTE

        self.owner, self.mod = owner, mod
        self.clear_requested = False
        self.setWindowTitle("编辑 Mod 别名、简介与备注")
        self.resize(730, 460)
        layout = dialog_layout(self, "编辑 Mod 文本")
        layout.addWidget(plain_label(f"原名 · {mod.name}"))
        self.alias = QLineEdit(alias, maxLength=MAX_ALIAS)
        self.alias.setPlaceholderText("在列表和详情中显示的短名称")
        form = QFormLayout()
        form.addRow("显示别名", self.alias)
        self.note = QLineEdit(note, maxLength=MAX_MOD_NOTE)
        self.note.setPlaceholderText("仅自己查看的备注")
        form.addRow("备注", self.note)
        layout.addLayout(form)
        panes = QHBoxLayout()
        original = QVBoxLayout()
        original.addWidget(plain_label("原文"))
        original.addWidget(text_view(mod.description or "作者没有提供简介。"), 1)
        panes.addLayout(original, 1)
        translated = QVBoxLayout()
        translated.addWidget(plain_label("中文简介"))
        self.translation = QPlainTextEdit(translation)
        self.translation.setPlaceholderText("输入译文，或点击 AI 生成填入建议")
        translated.addWidget(self.translation, 1)
        panes.addLayout(translated, 1)
        layout.addLayout(panes, 1)

        self.status = plain_label("点击 AI 生成会把原名和简介摘录交给当前 AI 接口。")
        layout.addWidget(self.status)
        buttons = QDialogButtonBox()
        self.generate_button = buttons.addButton("AI 生成", QDialogButtonBox.ButtonRole.ActionRole)
        self.generate_button.clicked.connect(self.generate)
        self.save = buttons.addButton("保存显示", QDialogButtonBox.ButtonRole.AcceptRole)
        self.save.setObjectName("primary")
        self.clear = buttons.addButton("清除自定义", QDialogButtonBox.ButtonRole.ResetRole)
        self.clear.clicked.connect(self.clear_text)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.validate_text)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.job = AIRequest(self, owner.operations)
        self.job.completed.connect(self.show_suggestion)
        self.job.failed.connect(self.status.setText)
        self.job.busy_changed.connect(self.set_busy)
        self.job.elapsed_changed.connect(lambda seconds: self.status.setText(f"正在生成 · 已等待 {seconds} 秒"))

    def generate(self):
        previous = self.owner.ai_provider
        if not self.owner.ai_ready():
            self.status.setText("请先在 AI 接入设置填写模型。")
            return
        provider = self.owner.ai_provider
        if previous != provider:
            self.status.setText("接入已变化，尚未发送。请核对模型后再点生成。")
            return
        payload = json.dumps({
            "title": short_field(self.mod.name, provider.api_key, 260),
            "description": redact_diagnostic_text(self.mod.description[:7000], provider.api_key),
        }, ensure_ascii=False)
        self.status.setText(f"正在用 {provider.model} 生成…")
        self.job.start(provider, MOD_TEXT_PROMPT, payload, purpose="translation")

    def show_suggestion(self, response):
        try:
            alias, translation = parse_mod_text(response, self.owner.ai_provider.api_key)
        except AIError as exc:
            self.status.setText(str(exc))
            return
        self.alias.setText(alias)
        self.translation.setPlainText(translation if self.mod.description.strip() else "")
        self.status.setText("已填入建议，可以编辑后保存。")

    def set_busy(self, busy):
        for control in (self.alias, self.translation, self.generate_button, self.save, self.clear):
            control.setEnabled(not busy)

    def clear_text(self):
        self.clear_requested = True
        self.alias.clear()
        self.translation.clear()
        self.note.clear()

    def text_values(self):
        return self.alias.text().strip(), self.translation.toPlainText().strip()

    def validate_text(self):
        if len(self.text_values()[1]) > MAX_MOD_TRANSLATION:
            self.status.setText(f"中文简介最多 {MAX_MOD_TRANSLATION} 个字符。")
            return
        self.accept()


@dataclass(frozen=True)
class AssistantAttachment:
    kind: str
    label: str
    text: str
    brief: Brief | None = None
    context: tuple | None = None


@dataclass(frozen=True)
class AssistantTurn:
    prompt: str
    messages: tuple[tuple[str, str], ...]
    display: str
    history_label: str
    sort_context: tuple | None = None
    sort_count: int = 0
    lookup: PlanLookup | None = None
    lookup_scope: str = ""
    evidence: str = ""
    plan_ids: tuple[str, ...] = ()
    tool_access: ToolAccess | None = None
    tool_stamp: tuple | None = None
    brief: Brief | None = None
    only: tuple[int, ...] = ()


class AssistantPanel(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle("DarkSort · AI 助手")
        self.resize(770, 682)
        self.setMinimumSize(510, 515)
        self.mode = "chat"
        self.attachment = None
        self.transcript = []
        self.links = {}
        self.tool_ids = set()
        self.citations = {}
        self.partial = ""
        self.latest_evidence = ""
        self.latest_actions = ()
        self.comparison = ()
        self.action_context = None
        self.history = []
        self.history_positions = ()
        self.pending = None
        self.proposal = None
        self.last_answer = ""
        self.last_lookup: PlanLookup | None = None
        self.local_turn = None
        self.last_scope = None
        self.lookup_profile = owner.profile.id
        self.reader = AssistantLogReader(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        bar = QHBoxLayout()
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(plain_label("AI 助手", "section"))
        self.destination = plain_label()
        heading.addWidget(self.destination)
        bar.addLayout(heading, 1)
        self.new_chat = self.control("新对话", self.reset_chat)
        self.settings = self.control("接入设置", owner.configure_ai)
        bar.addWidget(self.new_chat)
        bar.addWidget(self.settings)
        layout.addLayout(bar)

        quick = QHBoxLayout()
        quick.setSpacing(6)
        quick.addWidget(plain_label("本机检查"))
        self.check_plan = self.control("方案体检", lambda: self.quick_check("check"))
        self.check_item = self.control("查选中项", lambda: self.quick_check("selection"))
        self.check_authors = self.control("作者说明", lambda: self.quick_check("authors"))
        self.check_authors.setToolTip("从当前安装的原文简介找加载顺序和前置线索，不会转成硬性规则")
        self.check_item.setToolTip("在主窗口的计划里选一项，检查它的前置、覆盖与技能定义")
        self.check_workshop = self.control("工坊更新", lambda: self.quick_check("updates"))
        self.check_log = self.control("最近游戏日志", lambda: self.reader.start())
        self.quick_buttons = (
            self.check_plan, self.check_item, self.check_authors, self.check_workshop, self.check_log,
        )
        for button in self.quick_buttons:
            quick.addWidget(button)
        quick.addStretch()
        layout.addLayout(quick)
        self.chat = QTextBrowser(objectName="assistantChat")
        self.chat.setOpenLinks(False)
        self.chat.setOpenExternalLinks(False)
        self.chat.anchorClicked.connect(self.follow_link)
        self.chat.setAccessibleName("AI 对话")
        self.chat.setPlaceholderText(
            "可以问「我加了哪些皮肤？」「哪些原版角色还缺皮肤？」或「查 #12 的技能文件」。"
        )
        layout.addWidget(self.chat, 1)
        response_actions = QHBoxLayout()
        self.status = plain_label()
        response_actions.addWidget(self.status, 1)
        self.copy = self.control("复制回复", lambda: QApplication.clipboard().setText(self.last_answer))
        self.proof = self.control("查看依据…", self.show_evidence)
        self.fix = self.control("预览配套…", self.review_companion)
        self.options = self.control("对比顺序", None)
        self.options.setToolTip("可先在本机预览不同文件优先时的结果，也可只让 AI 排这几项。")
        self.choice_menu = QMenu(self.options)
        self.options.setMenu(self.choice_menu)
        self.review = self.control("核对排序…", self.review_order, primary=True)
        response_actions.addWidget(self.proof)
        response_actions.addWidget(self.copy)
        response_actions.addWidget(self.fix)
        response_actions.addWidget(self.options)
        response_actions.addWidget(self.review)
        layout.addLayout(response_actions)

        actions = QHBoxLayout()
        self.modes = QButtonGroup(self)
        self.mode_buttons = {}
        for mode, name in (("chat", "提问"), ("sort", "AI 排序"), ("log", "整理日志")):
            button = self.control(name, lambda _checked=False, mode=mode: self.set_mode(mode))
            button.setObjectName("assistantMode")
            button.setCheckable(True)
            self.modes.addButton(button)
            self.mode_buttons[mode] = button
            actions.addWidget(button)
        actions.addStretch()
        self.attach = self.control("附日志", None)
        menu = QMenu(self.attach)
        menu.addAction("最近游戏日志 · 本机诊断", lambda: self.reader.start())
        menu.addAction("选择日志文件…", self.browse_log)
        menu.addAction("粘贴日志…", self.paste_log)
        self.local_log = owner.data_dir / "darksort.log"
        menu.addAction("载入 DarkSort 日志", lambda: self.read_log(self.local_log))
        self.attach.setMenu(menu)
        actions.addWidget(self.attach)
        layout.addLayout(actions)

        references = QHBoxLayout()
        self.context = plain_label("", "assistantContext")
        references.addWidget(self.context, 1)
        self.detach = self.control("移除", self.detach_context)
        references.addWidget(self.detach)
        layout.addLayout(references)
        self.local_sort = QWidget(self)
        sort_bar = QHBoxLayout(self.local_sort)
        sort_bar.setContentsMargins(0, 0, 0, 0)
        sort_bar.addWidget(plain_label("只调这些位置"))
        self.sort_range = QLineEdit(self.local_sort)
        self.sort_range.setAccessibleName("局部排序范围")
        self.sort_range.setMaxLength(32767)
        self.sort_range.setPlaceholderText("留空排全部；例如 2-5 或 #2、#7")
        self.sort_range.textChanged.connect(self.scope_changed)
        self.use_selection = self.control("填入所选", self.fill_selection)
        sort_bar.addWidget(self.sort_range, 1)
        sort_bar.addWidget(self.use_selection)
        layout.addWidget(self.local_sort)
        self.sharing = QWidget(self)
        sharing = QHBoxLayout(self.sharing)
        sharing.setContentsMargins(0, 0, 0, 0)
        sharing.addWidget(plain_label("本轮可发送资料"))
        self.tool_scope = QComboBox(self.sharing)
        self.tool_scope.setAccessibleName("本轮可发送资料")
        self.tool_scope.setToolTip(
            "原有文本问答使用关键词查询和手动附件。选择工具范围后发送，"
            "允许当前模型收到该范围内按需取得的脱敏资料。"
        )
        self.tool_scope.currentIndexChanged.connect(self.update_controls)
        sharing.addWidget(self.tool_scope, 1)
        layout.addWidget(self.sharing)
        self.editor = QPlainTextEdit(objectName="assistantInput")
        self.editor.setAccessibleName("输入问题")
        self.editor.setFixedHeight(76)
        self.editor.textChanged.connect(self.update_controls)
        self.editor.textChanged.connect(self.forget_local_turn)
        layout.addWidget(self.editor)
        bottom = QHBoxLayout()
        self.preview = self.control("发送预览…", self.preview_request)
        self.local_only = self.control("仅本机查", self.query_locally)
        self.local_only.setToolTip("按输入的问题查本机资料；不调用模型，也不扣费")
        self.stream = self.option("流式回复")
        self.stream.setChecked(owner.ai_provider.is_deepseek)
        self.stream.setToolTip("问答和日志逐段显示。需要接口支持；排序和工具调用使用完整回复。")
        self.deep = self.option("深入分析")
        self.deep.setToolTip("使用 DeepSeek 思考模式。只显示最终回答，不保留中间推理。")
        self.stop_wait = self.control("停止等待", self.stop_request)
        self.send = self.control("发送给 AI", self.send_request, primary=True)
        self.send.setToolTip("Ctrl+Enter 发送")
        bottom.addWidget(self.local_only)
        bottom.addWidget(self.preview)
        bottom.addWidget(self.stream)
        bottom.addWidget(self.deep)
        bottom.addStretch()
        bottom.addWidget(self.stop_wait)
        bottom.addWidget(self.send)
        layout.addLayout(bottom)
        send_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self.editor)
        send_shortcut.activated.connect(self.send.click)

        self.job = AIRequest(self, owner.operations)
        self.job.completed.connect(self.receive)
        self.job.failed.connect(self.fail)
        self.job.busy_changed.connect(self.update_controls)
        self.job.elapsed_changed.connect(self.show_wait_time)
        self.job.tool_changed.connect(self.show_tool_progress)
        self.job.receipt_changed.connect(self.show_receipt)
        self.job.partial_changed.connect(self.show_partial)
        self.finished.connect(lambda *_: self.reader.cancel())
        self.set_mode("chat")

    def is_busy(self):
        return self.reader.busy or self.job.results is not None

    @staticmethod
    def option(label):
        toggle = QPushButton(f"{label} · 关", objectName="assistantMode")
        toggle.setAutoDefault(False)
        toggle.setCheckable(True)
        toggle.toggled.connect(lambda on: toggle.setText(f"{label} · {'开' if on else '关'}"))
        return toggle

    @staticmethod
    def control(label, action, *, primary=False):
        button = QPushButton(label, objectName="primary" if primary else "quiet")
        button.setAutoDefault(False)
        if action:
            button.clicked.connect(action)
        return button

    def set_mode(self, mode):
        if self.is_busy():
            return
        if self.mode != mode:
            self.proposal = None
            if mode == "log" and self.attachment and self.attachment.kind != "log":
                self.attachment = None
            elif mode == "chat" and self.attachment and self.attachment.kind == "log":
                self.attachment = None
            if mode in {"sort", "log"}:
                self.latest_actions = ()
                self.comparison = ()
        self.mode = mode
        with QSignalBlocker(self.tool_scope):
            self.tool_scope.clear()
            self.tool_scope.addItem("本次日志与问题，不追加查询" if mode == "log" else "问题、对话上下文和所附资料，不追加查询", "")
            scopes = SCOPE_LABELS if mode == "chat" else ("diagnostics",) if mode == "log" else ()
            for scope in scopes:
                self.tool_scope.addItem(self.scope_label(scope), scope)
        self.sharing.setVisible(mode != "sort")
        self.local_sort.setVisible(mode == "sort")
        self.mode_buttons[mode].setChecked(True)
        self.editor.setPlaceholderText({
            "chat": "例如「#2 和 #3 谁生效？」或「我的 Mod 哪些有更新？」",
            "sort": "可补充排序偏好，例如「补丁和汉化放在各自的本体上方」",
            "log": "可补充想排查的现象，例如「进档时闪退」",
        }[mode])
        self.status.clear()
        self.update_controls()
        if not self.transcript:
            self.render_chat()

    def scope_changed(self):
        self.last_scope = self.owner.sort_context() if self.sort_range.text().strip() else None
        if self.proposal:
            self.proposal = None
            self.status.setText("局部范围已变化，请重新请求排序。")
        self.update_controls()

    def forget_local_turn(self):
        self.local_turn = None

    def request_game_log(self):
        if (
            self.mode == "chat" and not self.attachment and not self.tool_scope.currentData()
            and GAME_LOG_QUERY.search(self.editor.toPlainText())
        ):
            self.reader.start()
            return True
        return False

    def scope_label(self, scope):
        if (
            scope == "diagnostics" and self.attachment and self.attachment.brief
            and self.attachment.brief.report is not None
        ):
            return "仅本次选中的诊断证据"
        return SCOPE_LABELS[scope]

    def update_controls(self, *_):
        if self.lookup_profile != self.owner.profile.id:
            self.lookup_profile = self.owner.profile.id
            self.last_lookup = None
            self.local_turn = None
            self.history.clear()
            self.transcript.clear()
            self.links.clear()
            self.citations.clear()
            self.attachment = self.proposal = None
            self.latest_evidence = self.last_answer = self.partial = ""
            self.latest_actions = ()
            self.comparison = ()
            self.reader.cancel()
            with QSignalBlocker(self.sort_range):
                self.sort_range.clear()
            self.last_scope = None
            self.clear_tool_scope()
            self.status.setText("已切换方案，旧方案的对话和附件已清除。")
            self.render_chat()
        provider = self.owner.ai_provider
        if self.pending and self.pending.tool_stamp and not self.tool_stamp_matches(self.pending):
            self.job.stop()
            self.pending = None
            self.partial = ""
            self.render_chat()
            self.clear_tool_scope()
            self.status.setText("方案或接口已变化，本轮请求已停止。")
        destination = f"{provider.model}  ·  {provider.destination}" if provider.model else "尚未接入 AI"
        if provider.model and not provider.configured:
            destination += "  ·  本次尚未填写 API Key"
        self.destination.setText(destination)
        busy = self.is_busy()
        for widget in (
            self.new_chat, self.settings, self.attach, self.editor, self.tool_scope, *self.mode_buttons.values(),
            *self.quick_buttons, self.sort_range, self.use_selection, self.local_only, self.stream, self.deep,
        ):
            widget.setEnabled(not busy)
        streaming = self.mode != "sort" and not self.tool_scope.currentData()
        self.stream.setVisible(streaming)
        self.deep.setVisible(streaming and provider.is_deepseek)
        self.local_only.setVisible(self.mode == "chat" and (not self.attachment or self.attachment.kind == "brief"))
        self.local_only.setEnabled(not busy and (not self.attachment or bool(self.editor.toPlainText().strip())))
        valid_scope = True
        if self.mode == "sort":
            count = len(self.owner.resolved)
            try:
                only = self.requested_positions()
                label = (
                    f"只调整 {len(only)} 个位置 · 其余 {count - len(only)} 项保持不动"
                    if only else f"附带完整计划 · {count} 个 Mod"
                )
            except AIError as exc:
                valid_scope = False
                label = str(exc)
        elif self.attachment:
            label = self.attachment.label
            if self.attachment.context and not self.owner.sort_context_matches(self.attachment.context):
                label = "资料已过期 · 重新核对或移除后再发送"
        elif self.mode == "log":
            label = "本轮可查询 DarkSort 应用日志" if self.tool_scope.currentData() else "先附一份日志"
        else:
            name = redact(self.owner.profile.name, provider.api_key)
            label = f"使用方案「{name}」 · {len(self.owner.resolved)} 个 Mod"
            if self.last_lookup and self.last_lookup.focus in self.owner.plan_positions:
                index = self.owner.plan_positions[self.last_lookup.focus]
                label += f" · 可追问 #{index + 1:02d}"
        self.context.setText(label)
        self.context.setVisible(bool(label))
        self.detach.setVisible(bool(self.attachment and self.mode != "sort"))
        self.detach.setEnabled(not busy)
        content = self.editor.toPlainText().strip()
        if self.mode == "sort":
            sendable = len(self.owner.resolved) >= 2 and valid_scope
        elif self.mode == "log":
            sendable = bool(self.tool_scope.currentData() or (self.attachment and self.attachment.kind == "log"))
        else:
            sendable = bool(content or self.attachment)
        self.preview.setEnabled(sendable and not busy)
        self.send.setEnabled(sendable and not busy)
        self.stop_wait.setVisible(busy)
        self.copy.setVisible(bool(self.last_answer))
        self.proof.setVisible(bool(self.latest_evidence))
        self.fix.setVisible(bool(self.latest_actions) and self.mode == "chat")
        self.fix.setEnabled(not busy)
        self.options.setVisible(bool(self.comparison) and self.mode == "chat")
        self.options.setEnabled(not busy)
        if self.latest_actions:
            first = self.latest_actions[0]
            self.fix.setText("预览配套…" if len(self.latest_actions) > 1 else (
                "预览补入前置…" if first.companion[0] == "add" else "预览调整顺序…"
            ))
        self.review.setVisible(self.proposal is not None)
        self.review.setEnabled(not busy)

    def reset_chat(self):
        self.transcript.clear()
        self.links.clear()
        self.citations.clear()
        self.history.clear()
        self.latest_evidence = self.partial = ""
        self.latest_actions = ()
        self.comparison = ()
        self.history_positions = ()
        self.sort_range.clear()
        self.last_lookup = self.local_turn = None
        self.attachment = None
        self.proposal = None
        self.last_answer = ""
        self.editor.clear()
        self.render_chat()
        self.set_mode("chat")

    def provider_changed(self, old):
        self.local_turn = None
        if old.endpoint != self.owner.ai_provider.endpoint or old.api_key != self.owner.ai_provider.api_key:
            self.history.clear()
            self.last_lookup = None
            self.proposal = None
            if old.configured:
                self.attachment = None
                self.latest_actions = ()
                self.comparison = ()
            self.stream.setChecked(self.owner.ai_provider.is_deepseek)
            self.status.setText("已切换接口。后续提问从新的上下文开始。")
        if old != self.owner.ai_provider:
            self.clear_tool_scope()
        self.update_controls()

    def clear_tool_scope(self):
        with QSignalBlocker(self.tool_scope):
            self.tool_scope.setCurrentIndex(0)

    def render_chat(self, *, start_at=None):
        theme = current_theme()
        rows = [
            f'<a name="entry{i}"></a>' + message_html(
                role, text, theme, i, self.links.get(i, {}), self.citations.get(i, (None, ()))[1],
            )
            for i, (role, text) in enumerate(self.transcript)
        ]
        if self.partial:
            rows.append(message_html("preview", self.partial, theme, -1, {}))
        self.chat.setHtml("".join(rows) or welcome_text(theme, len(self.owner.resolved), self.mode))
        if start_at is None:
            self.chat.verticalScrollBar().setValue(self.chat.verticalScrollBar().maximum())
        else:
            self.chat.scrollToAnchor(f"entry{start_at}")

    def add_message(self, role, text, *, ids=()):
        if len(self.transcript) >= 60:
            self.transcript = self.transcript[10:]
            self.links = {i-10: link for i, link in self.links.items() if i >= 10}
            self.citations = {i-10: cite for i, cite in self.citations.items() if i >= 10}
        index = len(self.transcript)
        if ids:
            self.links[index] = plan_links(self.owner.resolved, ids)
        if role in ("local", "assistant") and self.latest_evidence:
            refs = set(re.findall(r"(?m)^\[([ELT][0-9]{1,8})\]", self.latest_evidence))
            if refs:
                self.citations[index] = (self.latest_evidence, refs)
        self.transcript.append((role, text))
        self.render_chat(start_at=index if role in {"local", "assistant"} else None)

    def follow_link(self, url):
        reference = re.fullmatch(r"darksort-ref:(\d{1,7})/([ELT]\d{1,8})", url.toString())
        if reference:
            evidence, refs = self.citations.get(int(reference[1]), ("", ()))
            if reference[2] in refs:
                self.show_evidence(evidence=evidence, anchor=reference[2])
            return
        match = re.fullmatch(r"darksort-row:(\d{1,7})/(\d{1,5})", url.toString())
        if not match:
            return
        identity = self.links.get(int(match[1]), {}).get(int(match[2]))
        if self.lookup_profile != self.owner.profile.id or identity not in self.owner.plan_positions:
            self.status.setText("对应条目已移出，无法按旧序号跳转。")
            return
        self.owner.navigate(ModLocation("profile", identity), select=True)
        n = self.owner.plan_positions[identity] + 1
        self.status.setText(f"已定位到当前计划 #{n:02d}。")

    def fill_selection(self):
        numbers = self.owner.selected_profile_indices()
        if len(numbers) < 2:
            self.status.setText("请在主窗口 Ctrl 多选至少两个计划条目，也可直接填写范围。")
            return
        text = "、".join(f"#{n + 1}" for n in numbers)
        if len(text) > self.sort_range.maxLength():
            self.status.setText("所选序号过多，请用 2-20 这样的连续范围填写。")
            return
        self.sort_range.setText(text)
        self.scope_changed()
        self.status.clear()

    def quick_check(self, kind):
        if self.is_busy():
            return
        result = check_now(self.owner, kind=kind)
        if kind == "selection" and not result.entry_ids:
            self.status.setText(result.text)
            return
        self.attach_brief(result)

    def set_evidence(self, text, brief=None):
        self.latest_evidence = text
        self.tool_ids.clear()
        self.latest_actions = brief.actions if brief else ()
        self.comparison = brief.comparison if brief and 2 <= len(brief.comparison) <= 16 else ()
        self.action_context = self.owner.sort_context() if self.latest_actions or self.comparison else None
        self.choice_menu.clear()
        if self.comparison:
            choices = priority_choices(self.owner.ordered_report, self.comparison)
            for n, (_, label) in choices.items():
                name = short_field(self.owner.resolved[n-1].entry.name, self.owner.ai_provider.api_key, 34)
                self.choice_menu.addAction(
                    f"预览 #{n} 优先 · {label} · {name.replace('&', '&&')}",
                    lambda _checked=False, n=n: self.choose_files(n),
                )
            if choices:
                self.choice_menu.addSeparator()
            self.choice_menu.addAction(f"转入 AI 局部排序 · 仅 {len(self.comparison)} 项…", self.plan_comparison)

    def current_comparison(self):
        if self.is_busy() or not self.comparison:
            return False
        if not self.action_context or not self.owner.sort_context_matches(self.action_context):
            self.comparison = ()
            self.status.setText("计划已经改变，请重新核对生效方。")
            self.update_controls()
            return False
        return True

    def plan_comparison(self):
        if not self.current_comparison():
            return
        scope = "、".join(f"#{n}" for n in self.comparison)
        self.detach_context()
        self.set_mode("sort")
        self.sort_range.setText(scope)
        self.scope_changed()
        self.status.setText("已填入相关位置。可以补充希望保留的效果，尚未发送。")
        self.editor.setFocus()

    def choose_files(self, n):
        if not self.current_comparison():
            return
        choice = priority_choices(self.owner.ordered_report, self.comparison).get(n)
        if not choice:
            self.status.setText("没有找到当前的文件关系，请重新核对。")
            return
        proposal = prioritize(len(self.owner.resolved), n, choice[0])
        if self.owner.review_ai_sort(proposal, self.action_context, preferred_file=n):
            self.comparison = self.latest_actions = ()
            self.attachment = self.last_lookup = None
            self.status.setText("已调整草稿，Ctrl+Z 可撤销。请重新核对文件生效方。")
            self.update_controls()

    def attach_brief(self, brief, *, source="", kind="brief"):
        self.local_turn = None
        mode = "log" if brief.report is not None else "chat"
        text = (f"日志修改时间 · {source}\n" if source else "") + brief.text
        self.attachment = AssistantAttachment(
            "log" if mode == "log" else kind, f"已附 · {brief.title} · 仅在本机，发送前可移除",
            text, brief, self.owner.sort_context(),
        )
        self.set_evidence(text, brief)
        if mode == "chat":
            self.remember_lookup(brief.lookup())
        self.set_mode(mode)
        self.add_message("local", text, ids=brief.entry_ids)
        self.status.setText("本机核对完成，尚未发送。")

    def attach_diagnosis(self, report, group=0):
        if self.is_busy():
            return
        self.attach_brief(diagnosis_brief(
            report, self.owner.resolved, group=group, secret=self.owner.ai_provider.api_key,
        ))

    def query_locally(self):
        if self.is_busy():
            return
        if self.attachment and self.attachment.kind == "brief":
            self.detach_context()
        if self.request_game_log():
            return
        if not self.editor.toPlainText().strip():
            self.quick_check("check")
            return
        try:
            turn = self.prepare(local_only=True)
        except AIError as exc:
            self.status.setText(str(exc))
            return
        if not turn.lookup:
            self.status.setText("未匹配本机查询。可输入 #序号、文件名，或点「方案体检」。")
            return
        self.local_turn = (turn, self.owner.assistant_plan_selection(), self.owner.file_report)
        self.remember_lookup(turn.lookup)
        self.set_evidence(turn.evidence, turn.brief)
        self.add_message("local", turn.evidence, ids=turn.lookup.matches)
        self.status.setText("仅查本机，未发送。")
        self.update_controls()

    def show_evidence(self, *, evidence="", anchor=""):
        dialog = QDialog(self, windowTitle="本机依据")
        dialog.resize(680, 490)
        layout = dialog_layout(dialog, "上次核对的资料 · 以当时的方案为准")
        view = text_view(evidence or self.latest_evidence)
        layout.addWidget(view, 1)
        if anchor:
            if match := re.search(rf"(?m)^\[{re.escape(anchor)}\]", evidence):
                start = len(evidence[:match.start()].encode("utf-16-le")) // 2
                cursor = view.textCursor()
                cursor.setPosition(start)
                cursor.setPosition(start + len(anchor) + 2, cursor.MoveMode.KeepAnchor)
                view.setTextCursor(cursor)
                QTimer.singleShot(0, view.centerCursor)
        action_buttons(dialog, layout)
        dialog.exec()
        dialog.deleteLater()

    def review_companion(self):
        if not self.latest_actions or self.is_busy():
            return
        choices = self.latest_actions
        context = self.action_context
        index = 0
        if len(choices) > 1:
            options = [f"{i}. {p.message}" for i, p in enumerate(choices, 1)]
            chosen, ok = QInputDialog.getItem(self, "选择配套问题", "要核对哪一条？", options, 0, False)
            if not ok:
                return
            index = options.index(chosen)
        issue = choices[index]
        ignored = self.owner.settings.ignored_problems.get(self.owner.profile.id, ())
        if (
            not self.owner.sort_context_matches(context) or issue not in self.owner.plan_problems
            or issue.key in ignored
        ):
            self.latest_actions = ()
            self.status.setText("方案或问题已变化，请重新体检。")
            self.update_controls()
            return
        self.owner.resolve_companion(issue)
        if not self.owner.sort_context_matches(context):
            self.latest_actions = self.comparison = ()
            self.attachment = None
            self.status.setText("已调整草稿，Ctrl+Z 可撤销。要继续核对请重新体检。")
            self.update_controls()

    def detach_context(self):
        self.attachment = None
        if self.mode != "sort":
            with QSignalBlocker(self.tool_scope):
                self.tool_scope.setCurrentIndex(0)
                index = self.tool_scope.findData("diagnostics")
                if index != -1:
                    self.tool_scope.setItemText(index, self.scope_label("diagnostics"))
        self.update_controls()

    def attach_problem(self, problem, entries):
        if self.is_busy():
            self.status.setText("回复结束后可以附上这个问题。")
            return
        parties = [
            f"{role} #{entries[identity][0]} {entries[identity][1]}"
            for identity, role in problem.targets if identity in entries
        ]
        if problem in self.owner.plan_problems:
            self.attach_brief(check_now(self.owner, kind="problem", problem=problem), kind="problem")
        else:
            text = "\n".join((problem.title, problem.message, *parties, problem.advice))
            self.attachment = AssistantAttachment(
                "problem", f"附带问题 · {problem.title}",
                redact_diagnostic_text(text, self.owner.ai_provider.api_key), context=self.owner.sort_context(),
            )
            self.set_mode("chat")

    def browse_log(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择日志", "", "日志和文本 (*.log *.txt);;所有文件 (*)")
        if file:
            self.read_log(Path(file))

    def read_log(self, path):
        self.reader.start(path)

    def paste_log(self):
        text, accepted = QInputDialog.getMultiLineText(self, "粘贴日志", "粘贴要交给 AI 的日志")
        if accepted:
            self.attach_log(text, "粘贴的日志")

    def attach_log(self, original, name, *, clipped=False):
        secret = self.owner.ai_provider.api_key
        log = log_excerpt(original, secret=secret)
        if not original.strip():
            self.status.setText("这份日志是空的。")
            return
        if log.clipped:
            from darksort.log_diagnosis import TextLog

            self.reader.start(pasted=TextLog(name, original, clipped=clipped, extended=True))
            return
        self.attach_excerpt(log, name, clipped=clipped)

    def attach_excerpt(self, log, name, *, clipped=False):
        secret = self.owner.ai_provider.api_key
        if not log.line_count:
            self.status.setText("这份日志是空的。")
            return
        size = f"{log.line_count} 行" + (" · 末尾摘录" if log.clipped or clipped else "")
        text = redact_diagnostic_text(log.text, secret)
        self.attachment = AssistantAttachment("log", f"{redact(name, secret)[:80]} · {size}", text)
        self.set_evidence(text)
        self.set_mode("log")

    def requested_positions(self):
        if self.last_scope and not self.owner.sort_context_matches(self.last_scope):
            raise AIError("方案或扫描已变化，请重新填写范围，或点「填入所选」。")
        return sort_scope(self.sort_range.text(), len(self.owner.resolved))

    def prepare(self, *, local_only=False):
        provider = self.owner.ai_provider
        scope = "" if local_only else self.tool_scope.currentData()
        question = self.editor.toPlainText().strip()
        if len(question) > QUESTION_LIMIT:
            raise AIError(f"问题最多 {QUESTION_LIMIT} 字。较长的日志可用「附日志」添加。")
        clean = redact_diagnostic_text(question, provider.api_key)
        stamp = (self.owner.sort_context(), self.owner._file_version, provider)
        if self.mode == "sort":
            only = self.requested_positions()
            payload, count, context = self.owner.prepare_ai_sort(clean, only=only)
            display = clean or "请检查当前方案，给我一个排序建议。"
            selection = f"局部排序 · 指定 {len(only)} 个位置" if only else f"附带当前方案 · {count} 个 Mod"
            return AssistantTurn(
                SORT_PROMPT, (("user", payload),), display + "\n" + selection, display,
                sort_context=context, sort_count=count, only=only, tool_stamp=stamp,
            )
        attachment = self.attachment
        if attachment and attachment.context and not self.owner.sort_context_matches(attachment.context):
            raise AIError("方案或扫描已经改变，请先移除旧附件或重新核对。")
        if self.mode == "log" and not scope and (not attachment or attachment.kind != "log"):
            raise AIError("请先附上日志。")
        if not clean and not attachment and not (self.mode == "log" and scope):
            raise AIError("请先输入问题。")
        display = clean or ("请整理这份日志。" if self.mode == "log" else "请解释这条提醒。")
        if not clean and attachment and attachment.kind == "brief":
            display = "请根据这次核对结果，按优先级告诉我先处理什么，哪些不必动。"
        payload = display
        lookup = None
        evidence = ""
        brief = attachment.brief if attachment else None
        if self.mode == "chat" and clean and not attachment and (not scope or scope == "plan"):
            if not scope and self.local_turn:
                previous, selected, report = self.local_turn
                if (
                    self.tool_stamp_matches(previous) and selected == self.owner.assistant_plan_selection()
                    and report is self.owner.file_report
                ):
                    return previous
            if not scope:
                brief = check_now(self.owner, question, previous=self.last_lookup)
            if brief:
                lookup = brief.lookup()
            else:
                result = self.owner.tools.invoke(
                    "plan.lookup", {"question": question},
                    context=LookupContext(
                        self.owner.resolved, self.owner.classifications, previous=self.last_lookup,
                        selected=self.owner.assistant_plan_selection(), metadata_only=bool(scope),
                        aliases=self.owner.settings.mod_aliases if not scope else None,
                    ),
                    permissions={PLAN_READ}, source="assistant",
                )
                if not result.succeeded:
                    raise AIError(result.failure_message)
                lookup = result.value
            if lookup:
                evidence = self.lookup_text(lookup, provider.api_key)
                excerpt = evidence
                evidence_bytes = evidence.encode("utf-8")
                if len(evidence_bytes) > MAX_CHAT_EVIDENCE_BYTES:
                    excerpt = evidence_bytes[:MAX_CHAT_EVIDENCE_BYTES].decode("utf-8", "ignore").rsplit("\n", 1)[0]
                    excerpt += "\n（还有条目因长度限制未附带。）"
                payload += "\n\n本机查到的当前方案资料\n" + excerpt
                display += "\n附带本机查询资料"
        if attachment:
            evidence = redact_diagnostic_text(attachment.text, provider.api_key)
            payload += "\n\n附带资料\n" + evidence
            if brief:
                lookup = brief.lookup()
        prompt = LOG_PROMPT if self.mode == "log" else CHAT_PROMPT
        current_ids = tuple(row.entry.id for row in self.owner.resolved)
        context = () if scope or self.history_positions != current_ids else tuple(
            (role, redact_diagnostic_text(content, provider.api_key)) for role, content in self.history
        )
        if scope:
            payload = redact_diagnostic_text(payload, provider.api_key)
        messages = (("user", payload),) if self.mode == "log" else (*context, ("user", payload))
        history_label = display
        if attachment:
            display += "\n" + attachment.label
        access = None
        if scope:
            access = self.prepare_tools(scope, provider, attachment)
            display += "\n授权追加资料 · " + self.scope_label(scope)
        return AssistantTurn(
            prompt, messages, display, history_label, lookup=lookup,
            lookup_scope=self.owner.profile.id if self.mode == "chat" else "", evidence=evidence,
            plan_ids=current_ids, tool_access=access, tool_stamp=stamp, brief=brief,
        )

    def prepare_tools(self, scope, provider, attachment):
        external = None
        prepared = attachment.brief.report if attachment and attachment.brief else None
        if scope == "diagnostics" and attachment and attachment.kind == "log" and prepared is None:
            try:
                from darksort.log_diagnosis import TextLog
            except Exception:
                raise AIError("诊断模块暂时无法使用，可使用原有文本问答发送这份日志。") from None
            excerpt = re.sub(r"(?m)^\[L\d+\] ", "", attachment.text)
            external = TextLog("本轮日志摘录", excerpt, clipped=True)
        lookup = LookupContext(
            list(self.owner.resolved), dict(self.owner.classifications), previous=self.last_lookup,
            selected=self.owner.assistant_plan_selection(), metadata_only=True,
        )
        data = AssistantData(
            deepcopy(self.owner.profile), lookup, deepcopy(self.owner.rule_marks()),
            tuple(self.owner.plan_problems), self.owner.ordered_report,
            self.owner.operations, external, provider.api_key,
            scan=self.owner.scan_result if scope == "workshop" else None,
            prepared_report=prepared,
        )
        return ToolAccess(self.owner.tools, data, scope)

    def tool_stamp_matches(self, turn):
        if not turn.tool_stamp:
            return True
        context, file_version, provider = turn.tool_stamp
        return (
            provider == self.owner.ai_provider and file_version == self.owner._file_version
            and self.owner.sort_context_matches(context)
        )

    def lookup_text(self, lookup, secret):
        count = len(self.owner.resolved)
        matched = sum(bool(row.mod) for row in self.owner.resolved)
        return (
            f"当前方案「{redact_diagnostic_text(self.owner.profile.name, secret)}」 · {count} 个 Mod，有 {matched} 个已定位\n\n"
            + redact_diagnostic_text(lookup.text, secret)
        )

    def preview_request(self):
        if self.request_game_log():
            return
        try:
            turn = self.prepare()
        except AIError as exc:
            self.status.setText(str(exc))
            return
        provider = self.owner.ai_provider
        dialog = QDialog(self, windowTitle="发送预览")
        dialog.resize(690, 480)
        layout = QVBoxLayout(dialog)
        label = f"将发送给 {provider.destination} · {provider.model}" if provider.configured else "尚未接入，可先核对资料。"
        layout.addWidget(plain_label(label))
        if turn.tool_access:
            scope = turn.tool_access.scope
            source = ""
            if scope == "diagnostics":
                source = " · 本轮选中的日志" if (
                    turn.tool_access.data.external_log or turn.tool_access.data.prepared_report is not None
                ) else " · 应用日志"
            layout.addWidget(plain_label(f"允许模型追加查询和接收 · {self.scope_label(scope)}{source}"))
        content = "\n\n".join(
            f"{'你的信息' if role == 'user' else '此前的 AI 回复'}\n{body}"
            for role, body in turn.messages
        )
        context_size = sum(len(s.encode("utf-8")) for _, s in turn.messages)
        layout.addWidget(plain_label(f"消息正文 {context_size / 1024:.1f} KiB · 不含服务请求头和后续查询"))
        tabs = QTabWidget()
        tabs.addTab(text_view(content), "发送内容")
        definitions = turn.tool_access.definitions() if turn.tool_access else ()
        tabs.addTab(text_view(turn.prompt + (TOOL_INSTRUCTIONS if definitions else "")), "系统提示")
        if definitions:
            tabs.addTab(text_view(json.dumps(definitions, ensure_ascii=False, indent=2)), "授权的工具")
        layout.addWidget(tabs, 1)
        action_buttons(dialog, layout)
        dialog.exec()
        dialog.deleteLater()

    def send_request(self):
        if self.is_busy() or self.request_game_log():
            return
        try:
            provider = self.owner.ai_provider
            turn = self.prepare()
            if not self.owner.ai_ready():
                self.status.setText("请在「接入设置」配置模型，再发送问题。")
                self.update_controls()
                return
            if provider != self.owner.ai_provider:
                self.clear_tool_scope()
                self.status.setText("接入已变化，尚未发送。请核对发送预览，再点「发送给 AI」。")
                self.update_controls()
                return
        except AIError as exc:
            self.status.setText(str(exc))
            return
        self.pending = turn
        self.local_turn = None
        self.partial = ""
        self.proposal = None
        self.set_evidence(turn.evidence, turn.brief)
        self.add_message("user", turn.display)
        self.show_wait_time(0)
        self.job.start(
            self.owner.ai_provider, turn.prompt, turn.messages, purpose=self.mode, tools=turn.tool_access,
            stream=self.stream.isChecked() and not turn.tool_access and self.mode != "sort",
            thinking=self.deep.isChecked() if self.owner.ai_provider.is_deepseek else None,
        )

    def remember_lookup(self, lookup):
        if lookup and (lookup.focus or lookup.matches or lookup.topics):
            self.last_lookup = lookup

    def show_wait_time(self, seconds):
        count = len(self.pending.only) or self.pending.sort_count if self.pending else 0
        action = f"AI 正在排序 {count} 个 Mod" if count else "AI 正在回复"
        self.status.setText(f"{action} · 已等待 {seconds} 秒")

    def show_tool_progress(self, message):
        if self.pending and self.pending.tool_access and self.tool_stamp_matches(self.pending):
            self.add_message("tool", message)

    def show_receipt(self, name, data):
        if self.pending and self.pending.tool_access and self.tool_stamp_matches(self.pending):
            proof, ids = receipt_view(name, data, self.owner.resolved)
            self.tool_ids.update(ids)
            self.latest_evidence = (self.latest_evidence + "\n\n" + proof).strip()
            self.proof.show()

    def show_partial(self, message):
        if self.pending and self.tool_stamp_matches(self.pending):
            self.partial = message
            self.render_chat()

    def receive(self, result):
        turn, self.pending = self.pending, None
        self.partial = ""
        if not turn:
            return
        if not self.tool_stamp_matches(turn):
            self.render_chat()
            self.status.setText("方案或接口已变化，已丢弃本轮结果。")
            return
        if turn.lookup_scope and turn.lookup_scope != self.owner.profile.id:
            self.status.setText("已切换方案。再次发送可查询当前方案。")
            return
        secret = self.owner.ai_provider.api_key
        if turn.sort_context:
            try:
                proposal = parse_ai_order(result, turn.sort_count, secret=secret, only=turn.only)
            except AIError as exc:
                self.status.setText(str(exc))
                return
            self.proposal = (proposal, turn.sort_context)
            answer = "\n".join(proposal.notes) or "已收到一份排序建议。"
            if turn.only:
                answer += f"\n局部范围 · {len(turn.only)} 个位置，其他位置不动。"
            answer += "\n点「核对排序」看哪些 Mod 会移动。"
        else:
            answer = redact_diagnostic_text(result, secret)
            if turn.lookup:
                self.remember_lookup(in_reply_order(turn.lookup, answer, turn.plan_ids))
            if not turn.tool_access:
                if turn.plan_ids != self.history_positions or self.mode == "log":
                    self.history.clear()
                self.history_positions = turn.plan_ids
                self.history = [*self.history, ("user", turn.history_label[:3200]), ("assistant", answer[:3200])][-8:]
            else:
                self.history.clear()
            self.detach_context()
            self.set_mode("chat")
        self.editor.clear()
        self.last_answer = answer
        trusted = set(turn.lookup.matches if turn.lookup else ())
        if turn.tool_access:
            trusted.update(self.tool_ids)
        self.add_message("assistant", answer, ids=trusted)
        self.status.clear()
        if trusted:
            ranks = plan_links(self.owner.resolved, trusted)
            unknown = {int(x) for x in re.findall(r"#(\d{1,5})(?!\d)", answer)} - set(ranks)
            if unknown:
                self.status.setText("有序号未在本机依据中核实，仅带下划线的序号可跳转。")
        refs = self.citations.get(len(self.transcript) - 1, (None, ()))[1]
        if refs and set(re.findall(r"\[([ELT]\d{1,8})\]", answer)) - set(refs):
            self.status.setText("回答里有未核实的证据编号。点带下划线的编号可查看原证据。")
        self.update_controls()

    def fail(self, message):
        turn, self.pending = self.pending, None
        if self.partial:
            self.partial = ""
            self.render_chat()
        if not turn:
            return
        if not self.tool_stamp_matches(turn):
            self.status.setText("方案或接口已变化，已丢弃本轮工具结果。")
            return
        if turn.lookup and turn.lookup_scope == self.owner.profile.id:
            self.remember_lookup(turn.lookup)
            self.last_answer = turn.evidence
            if not self.attachment:
                self.add_message("local", turn.evidence, ids=turn.lookup.matches)
            message += " 已显示本机资料，可以重新发送。"
        self.status.setText(message)
        self.update_controls()

    def stop_request(self):
        self.reader.cancel()
        self.job.stop()
        self.pending = None
        self.partial = ""
        self.render_chat()
        self.clear_tool_scope()
        self.status.setText("已停止等待。可以改写消息后再发送。")
        self.update_controls()

    def review_order(self):
        proposal, context = self.proposal
        if not self.owner.sort_context_matches(context):
            self.status.setText("方案已变化，请按当前顺序重新请求 AI 排序。")
            self.proposal = None
        elif self.owner.review_ai_sort(proposal, context):
            self.proposal = None
            self.status.setText("排序已放入方案草稿。")
        self.update_controls()

    def reject(self):
        if self.is_busy():
            self.stop_request()
        self.hide()


