from __future__ import annotations

import base64
import ctypes
import hashlib
import logging
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from darksort import __version__
from darksort.storage import atomic_json, read_json
from darksort.updates import (
    FEED,
    RELEASES,
    discard_stage,
    packaged,
    program_root,
    stage_update,
    start_program,
)

VOID_CALLBACK = ctypes.CFUNCTYPE(None)
INSTALL_CALLBACK = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_wchar_p)
ASSETS = Path(__file__).resolve().parents[1] / "assets"


def mirror_url(value: str) -> str:
    value = value.strip()
    if value:
        parts = urlsplit(value)
        if (len(value) > 2048 or parts.scheme != "https" or not parts.hostname
                or parts.username is not None or parts.fragment or any(char.isspace() for char in value)):
            raise ValueError("备用源需要使用无账户信息的 HTTPS 更新清单地址。")
        _ = parts.port  # Also validate an explicitly supplied port.
    return value


class WinSparkle:
    def __init__(self, url, data_dir, installer, restart, status):
        self.dll = ctypes.CDLL(str(ASSETS / "WinSparkle.dll"))
        key = (ASSETS / "update-public-key.txt").read_bytes().strip()
        if len(base64.b64decode(key, validate=True)) != 32:
            raise ValueError("更新签名公钥无效。")
        if self.call("set_eddsa_public_key", (ctypes.c_char_p,), key, result=ctypes.c_int) != 1:
            raise ValueError("更新签名公钥无法加载。")
        self.call("set_appcast_url", (ctypes.c_char_p,), url.encode("utf-8"))
        identifier = hashlib.sha256(str(data_dir).casefold().encode("utf-8")).hexdigest()[:24]
        self.call("set_registry_path", (ctypes.c_char_p,), f"Software\\DarkSort\\Updates\\{identifier}".encode())
        self.call("set_app_details", (ctypes.c_wchar_p,) * 3, "DarkSort", "DarkSort", __version__)
        self.call("set_lang", (ctypes.c_char_p,), b"zh_CN")
        self.call("set_automatic_check_for_updates", (ctypes.c_int,), 0)
        self.installer = INSTALL_CALLBACK(installer)
        self.call("set_user_run_installer_callback", (INSTALL_CALLBACK,), self.installer)
        self.callbacks = []
        self.set_callback("shutdown_request", restart)
        for action, message in (
            ("error", "检查或下载失败。可重试，或在发布页手动下载。"),
            ("did_not_find_update", "当前已是最新正式版。"),
            ("did_find_update", "发现新版本。请查看更新窗口。"),
            ("update_cancelled", "更新已取消或暂缓。"),
        ):
            self.set_callback(action, lambda message=message: status(message))
        self.call("init", ())

    def set_callback(self, name, function):
        callback = VOID_CALLBACK(function)
        self.callbacks.append(callback)
        self.call(f"set_{name}_callback", (VOID_CALLBACK,), callback)

    def call(self, operation, types, *args, result=None):
        function = getattr(self.dll, f"win_sparkle_{operation}")
        function.argtypes = types
        function.restype = result
        return function(*args)


class UpdateController(QObject):
    status_changed = Signal(str)
    restart_requested = Signal()

    def __init__(self, window, *, no_auto_scan=False):
        super().__init__(window)
        self.window = window
        self.data_dir = window.data_dir
        self.no_auto_scan = no_auto_scan
        self.settings_file = self.data_dir / "updates.json"
        self.executable = Path(sys.executable)
        self.root = program_root(self.executable)
        self.sparkle = None
        self.staged = None
        self.install_requested = False
        self.helper_started = False
        self.dialog = None
        self.startup = True
        self.mirror = ""
        self.status = "可检查最新正式版。"
        try:
            if self.settings_file.is_file():
                settings = read_json(self.settings_file, max_bytes=8192)
                self.startup = settings.get("startup", True) is not False
                value = settings.get("mirror", "")
                self.mirror = mirror_url(value) if isinstance(value, str) else ""
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("Unable to read update preferences", exc_info=True)
        self.feed = None
        self.status_changed.connect(self.update_status, Qt.ConnectionType.QueuedConnection)
        self.restart_requested.connect(self.request_restart, Qt.ConnectionType.QueuedConnection)

    def update_status(self, message):
        self.status = message
        if self.dialog:
            self.dialog.status.setText(message)
            self.dialog.install.setVisible(self.staged is not None)

    def check(self, *, manual=True):
        if not packaged():
            if manual:
                self.update_status("源码模式可在发布页手动下载正式版。")
            return
        if not manual and not self.startup:
            return
        try:
            if self.sparkle is None:
                self.feed = self.mirror or FEED
                self.sparkle = WinSparkle(
                    self.feed, self.data_dir, self.receive_verified_archive, self.restart_requested.emit,
                    self.status_changed.emit,
                )
            self.update_status("正在检查最新正式版…")
            operation = "check_update_with_ui" if manual else "check_update_without_ui"
            self.sparkle.call(operation, ())
        except (OSError, ValueError, AttributeError) as exc:
            logging.getLogger(__name__).warning("Unable to initialize WinSparkle", exc_info=True)
            self.update_status(f"自动更新组件无法启动。可在发布页手动下载。\n{exc}")

    def receive_verified_archive(self, filename):
        # Called by WinSparkle's native thread after its Ed25519 verification succeeds.
        try:
            staged = stage_update(Path(filename), self.root, self.data_dir, __version__)
            if self.staged is not None:
                discard_stage(self.staged.directory, self.staged.directory.parent)
            self.staged = staged
        except Exception as exc:
            operation = self.window.operations.failure(
                "update.prepare", "worker", exc, code="UPDATE_PREPARE_FAILED",
            )
            self.status_changed.emit(f"更新包无法准备。{exc}\n操作编号：{operation.op_id}")
            return -1  # Never hand an unhandled payload to ShellExecute.
        self.status_changed.emit(f"{staged.version} 已下载并校验。")
        return 1

    def request_restart(self):
        if self.staged is None:
            return
        if QApplication.activeModalWidget() is not None:
            self.update_status("更新已就绪。关闭当前对话框后可安装并重启。")
            return
        self.install_requested = True
        self.window.close()

    def cancel_restart(self):
        if self.install_requested:
            self.install_requested = False
            self.update_status("更新已就绪。可在更新设置中再次安装。")

    def launch_on_close(self) -> bool:
        if not self.install_requested or self.staged is None:
            return True
        args = ["--apply-update", self.staged.directory.name, str(os.getpid()), "--data-dir", str(self.data_dir)]
        if self.no_auto_scan:
            args.append("--no-auto-scan")
        try:
            start_program(self.executable, args, hidden=True)
        except OSError as exc:
            self.cancel_restart()
            QMessageBox.warning(self.window, "无法启动更新", str(exc))
            return False
        self.helper_started = True
        return True

    def close(self):
        if self.sparkle is not None:
            self.sparkle.call("cleanup", ())
        if self.staged is not None and not self.helper_started:
            discard_stage(self.staged.directory, self.staged.directory.parent)

    def show_settings(self):
        if self.dialog:
            self.dialog.raise_()
            self.dialog.activateWindow()
            return
        self.dialog = dialog = QDialog(self.window)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(self.settings_closed)
        dialog.setWindowTitle("更新设置 · DarkSort")
        dialog.resize(490, 200)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        form.addRow("当前版本", QLabel(__version__))
        startup = QCheckBox("启动时检查最新正式版", checked=self.startup)
        form.addRow(startup)
        mirror = QLineEdit(self.mirror, maxLength=2048)
        mirror.setPlaceholderText("留空使用 GitHub Releases")
        mirror.setToolTip("填入所信任的 HTTPS Appcast 清单地址。更改在下次启动时生效。")
        form.addRow("备用更新源", mirror)
        layout.addLayout(form)
        dialog.status = QLabel(self.status, wordWrap=True)
        dialog.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(dialog.status)
        buttons = QHBoxLayout()
        check = QPushButton("检查更新 / 重试")
        check.clicked.connect(lambda: self.check())
        manual = QPushButton("打开发布页")
        manual.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASES)))
        dialog.install = QPushButton("安装并重启")
        dialog.install.clicked.connect(self.request_restart)
        dialog.install.setVisible(self.staged is not None)
        save = QPushButton("保存设置")
        save.clicked.connect(lambda: self.save_preferences(startup.isChecked(), mirror.text()))
        for button in (check, manual, dialog.install, save):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        dialog.show()

    def settings_closed(self, _result):
        self.dialog = None

    def save_preferences(self, startup, mirror):
        try:
            mirror = mirror_url(mirror)
            atomic_json(self.settings_file, {"startup": startup, "mirror": mirror}, max_bytes=8192)
        except (OSError, ValueError) as exc:
            self.update_status(str(exc))
            return
        self.startup, self.mirror = startup, mirror
        self.update_status(
            "设置已保存。备用源会在下次启动时生效。"
            if self.feed and self.feed != (mirror or FEED) else "更新设置已保存。"
        )

    def start(self):
        QTimer.singleShot(1500, self, lambda: self.check(manual=False))
