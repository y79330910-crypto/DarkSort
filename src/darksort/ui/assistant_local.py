"""Read-only evidence for the assistant. A local check is not a model request."""
from __future__ import annotations

import json
import re
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QObject

from darksort.ai_tasks import log_excerpt
from darksort.assistant_brief import PlanFacts, diagnosis_brief, plan_brief
from darksort.log_files import load_log, recent_game_log
from darksort.redaction import redact_diagnostic_text
from darksort.ui.worker import LatestRead

GAME_LOG_QUERY = re.compile(
    r"(?:最近|上次|本次|这次|最新|刚才|当前|我的).{0,6}(?:游戏日志|进档日志|app\.log|日志报错|闪退日志)|"
    r"(?:查|看看|分析|读|整理).{0,6}(?:游戏日志|app\.log)|"
    r"(?:日志|app\.log).{0,8}(?:报错|异常|怎么回事)",
    re.I,
)


def facts_for(window):
    return PlanFacts(
        tuple(window.resolved), tuple(window.plan_problems), window.ordered_report,
        window.scan_result, window.settings.mod_aliases,
        frozenset(window.settings.ignored_problems.get(window.profile.id, ())),
        window.ai_provider.api_key,
    )


def check_now(window, question="", *, kind="", previous=None, problem=None):
    return plan_brief(
        facts_for(window), question, kind=kind, previous=previous,
        selected=window.assistant_plan_selection(), problem=problem,
    )


def plan_links(rows, ids):
    ids = set(ids)
    return {n: row.entry.id for n, row in enumerate(rows, 1) if row.entry.id in ids}


def receipt_view(label, content, rows):
    """Link only ranks in structured data. Never infer a rank from model prose."""
    packet = json.loads(content)
    numbers = set()
    lines = [f"[{packet['evidence_id']}] {label} · 本轮工具结果"]
    for item in packet.get("items", []):
        numbers.add(item.get("number"))
        numbers.update(mod["number"] for mod in item.get("mods", []))
        numbers.update(role["number"] for role in item.get("roles", []))
        for target in ("first", "second"):
            if isinstance(item.get(target), dict):
                numbers.update(item[target].get("numbers", ()))
        eid = item.get("evidence_id")
        if eid and re.fullmatch(r"E\d{1,8}", eid):
            lines.append(f"[{eid}] {item.get('summary', '')}")
    ids = {r.entry.id for n, r in enumerate(rows, 1) if n in numbers}
    lines.append(json.dumps(packet, indent=2, ensure_ascii=False))
    return "\n".join(lines), ids


def welcome_text(theme, size, mode):
    headline, body, example = {
        "chat": (
            "先查本机，再问 AI",
            f"当前计划 {size} 项。上方的本机检查不需要密钥。点回复里带下划线的序号，可回到计划中的那一项。",
            "进档前有哪些要处理？\n哪些 Mod 有更新？\n#2 和 #3 谁的数值生效？",
        ),
        "sort": (
            "只动你想调整的位置",
            "留空范围会分析完整计划。也可以先在主窗口多选，点「填入所选」，或直接输入 2-5、#8。",
            "返回的顺序先经过本地规则和联锁核对。只有你确认预览后，才会修改草稿。",
        ),
        "log": (
            "把第一条有用的错误找回来",
            "「最近游戏日志」在本机整理加载期错误和重复记录。也可以从「日志诊断」选中一组转到这里。",
            "日志是过去的记录。当前文件的归属只能用来缩小排查范围。",
        ),
    }[mode]
    return (
        f'<p style="margin:18px 10px 8px;color:{theme.accent};font-size:16px"><b>{headline}</b></p>'
        f'<p style="margin:0 10px 18px;color:{theme.text}">{body}</p>'
        f'<p style="margin:0 10px;color:{theme.muted}">{example.replace(chr(10), "<br><br>")}</p>'
    )


def message_html(role, text, theme, message_index, links, references=()):
    """Only application-created links to verified entries, never provider markup or URLs."""
    author = {
        "user": "你", "local": "本机核对", "assistant": "AI 助手",
        "tool": "工具调用", "preview": "AI 正在回复",
    }[role]
    color = theme.muted if role == "user" else theme.accent
    content = escape(text)
    if role in {"assistant", "local"}:
        content = re.sub(r"\*\*([^*\n]{1,240})\*\*", r"<b>\1</b>", content)
        content = re.sub(r"(?m)^#{1,4} +([^\n]{1,220})$", r"<b>\1</b>", content)
        content = re.sub(r"(?m)^[-*] +", "•  ", content)

        def link(match):
            n = int(match[1])
            if n not in links:
                return match[0]
            return (
                f'<a style="color:{theme.accent};text-decoration:underline;" '
                f'href="darksort-row:{message_index}/{n}">{match[0]}</a>'
            )

        content = re.sub(r"(?<![A-Za-z0-9_&])#([0-9]{1,5})(?!\d)", link, content)
        if references:
            def cite(match):
                if match[1] not in references:
                    return match[0]
                return (
                    f'<a style="color:{theme.accent};text-decoration:underline;" '
                    f'href="darksort-ref:{message_index}/{match[1]}">{match[0]}</a>'
                )

            content = re.sub(r"\[([ELT][0-9]{1,8})\]", cite, content)
        if role == "local":
            content = re.sub(
                r"(?m)^(英雄文件对比|优先排查 · |符合预期 · |需处理 · |反击声明不一致：|EON 资源排查线索 · |"
                r"外观 · |数值 · |数值对照 · |反击 ID 不同：|警告 · |ERROR · |FATAL · |作者位置提示 · |Steam 本机清单|全方案 · )",
                rf'<b style="color:{theme.accent}">\1</b>', content,
            )
    content = content.replace("\n", "<br>")
    return (
        f'<p style="margin:12px 7px 4px;color:{color};"><b>{author}</b></p>'
        f'<p style="margin:0 7px 10px;color:{theme.text};">{content}</p>'
    )


class AssistantLogReader(QObject):
    """No network access. Capture the plan before leaving the UI thread."""
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.worker = LatestRead(self)
        self.worker.completed.connect(self.done)
        self.worker.failed.connect(self.fail)
        self.context = None

    @property
    def busy(self):
        return self.context is not None

    def cancel(self):
        self.worker.cancel()
        self.context = None

    def start(self, path: Path | None = None, *, pasted=None):
        from darksort.log_diagnosis import collect_diagnostics

        panel = self.panel
        if panel.is_busy():
            return
        owner = panel.owner
        recent = path is None and pasted is None
        if recent:
            path = recent_game_log(owner.game_locations())
            if path is None:
                panel.status.setText("没找到最近的 app.log，请先扫描游戏或使用「附日志」。")
                return
        self.context = owner.sort_context()
        params = dict(
            external=pasted or path, rows=tuple(owner.resolved), conflicts=owner.ordered_report,
            profile_name=owner.profile.name, secret=owner.ai_provider.api_key,
            installed=tuple(m for m in owner.mods if m.key not in owner.file_tool_keys),
        )
        operations = owner.operations
        panel.status.setText("正在本机分析日志并核对资源，不会自动发送。")
        panel.update_controls()

        def work(cancelled):
            try:
                stamp = "" if pasted else datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
                report = collect_diagnostics(operations, cancelled=cancelled, **params)
                if cancelled():
                    return None
                if not recent and not any(g.level in ("WARNING", "ERROR", "FATAL") for g in report.groups):
                    # Preserve explicit raw text attachment for files without recognized messages.
                    text, clipped = (pasted.text, pasted.clipped) if pasted else load_log(path)
                    excerpt = log_excerpt(text, secret=params["secret"])
                    return None, (pasted or path).name, (excerpt, clipped)
                brief = diagnosis_brief(report, params["rows"], secret=params["secret"])
                return brief, stamp, None
            except (OSError, ValueError) as exc:
                raise ValueError("无法读取这份日志，请确认文件仍在且可以打开。") from exc
            except Exception as exc:
                op = operations.failure("diagnostics.generate", "ui", exc, code="DIAGNOSTICS_FAILED")
                raise RuntimeError(f"生成本机诊断失败。操作编号 {op.op_id}。") from exc

        self.worker.submit(work)

    def done(self, result):
        panel = self.panel
        context, self.context = self.context, None
        if not result or not context or not panel.owner.sort_context_matches(context):
            self.fail("方案或扫描已变化，请重新读取日志。")
            return
        brief, source, fallback = result
        if fallback:
            excerpt, clipped = fallback
            panel.attach_excerpt(excerpt, redact_diagnostic_text(source), clipped=clipped)
        else:
            panel.attach_brief(brief, source=source)
        panel.update_controls()

    def fail(self, error):
        self.context = None
        self.panel.status.setText(error)
        self.panel.update_controls()
