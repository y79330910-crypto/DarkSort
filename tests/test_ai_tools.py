from __future__ import annotations

import json
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import pytest

from darksort.ai_client import AIError, AIProvider
from darksort.assistant_tools import (
    DIAGNOSIS_READ,
    MAX_TOOL_CALLS,
    MAX_TOOL_RESULT_BYTES,
    MAX_TOOL_TOTAL_BYTES,
    AssistantData,
    ToolAccess,
    assistant_specs,
    request_tool_chat,
)
from darksort.diagnostics import PlanProblem
from darksort.log_diagnosis import TextLog
from darksort.models import OrderRule, Profile, ProfileEntry, ResolvedEntry, ScanResult
from darksort.operations import OperationLog
from darksort.scanning.discovery import Discovery
from darksort.tool_runtime import PLAN_READ, LookupContext, core_tools
from darksort.ui.main_window import MainWindow


def function_call(ident, name, args=None):
    return {
        "id": ident,
        "type": "function",
        "function": {
            "name": name,
            "arguments": args if isinstance(args, str) else json.dumps(args or {}),
        },
    }


def completion(*calls, text=None):
    message = {"content": text}
    if calls:
        message["tool_calls"] = list(calls)
    return {"choices": [{"message": message, "finish_reason": "tool_calls" if calls else "stop"}]}


@pytest.fixture
def tool_server():
    requests, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            index = len(requests)
            requests.append(body)
            reply = replies[index] if index < len(replies) else completion(text="最终回复")
            if callable(reply):
                reply = reply(body)
            status, content = reply if isinstance(reply, tuple) else (200, reply)
            data = json.dumps(content, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            provider = AIProvider.from_input(
                f"http://127.0.0.1:{server.server_port}/v1", "mock", ""
            )
            yield provider, requests, replies
        finally:
            server.shutdown()
            worker.join(timeout=2)


def data_for(tmp_path, rows=(), *, problems=(), external=None, secret=""):
    operations = OperationLog(tmp_path)
    profile = Profile("test", "当前方案", [row.entry for row in rows])
    return AssistantData(
        profile,
        LookupContext(list(rows), {}),
        {},
        problems,
        None,
        operations,
        external,
        secret,
    )


def run(provider, data, scope, *, permissions=None):
    registry = core_tools(data.operations, assistant_specs())
    access = ToolAccess(registry, data, scope)
    if permissions is not None:
        access = replace(access, permissions=permissions)
    parent = data.operations.start("ai.test", "worker")
    return request_tool_chat(
        provider,
        "仅用给定资料。",
        (("user", "请查询资料"),),
        access=access,
        purpose="chat",
        parent=parent,
        cancelled=lambda: False,
        progress=lambda _: None,
    )


def tool_outputs(request):
    return [
        (message["tool_call_id"], json.loads(message["content"]))
        for message in request["messages"]
        if message["role"] == "tool"
    ]


def new_panel(qtbot, path, provider, mods=()):
    window = MainWindow(path, auto_scan=False)
    qtbot.addWidget(window, before_close_func=lambda _: setattr(window, "maybe_save", lambda: True))
    window.ai_provider = provider
    if mods:
        window.on_scan_completed(Discovery(), ScanResult(mods=list(mods)))
        window.add_keys([mod.key for mod in mods])
        window._file_timer.stop()
    return window, window.open_ai_assistant()


def test_assistant_native_tool_rounds_use_v1_and_keep_tool_results_out_of_later_history(
    qtbot,
    tmp_path,
    mods,
    tool_server,
):
    provider, requests, replies = tool_server
    first = function_call("order_1", "plan_order", {"limit": 2})
    second = function_call("rules_1", "plan_rules")
    replies[:] = [
        completion(first),
        completion(second),
        completion(text="已用 [T1] 和 [T2] 核对。"),
    ]
    window, panel = new_panel(qtbot, tmp_path, provider, mods)
    entries = window.profile.entries
    window.profile = replace(
        window.profile, rules=[OrderRule(entries[0].reference, entries[1].reference)]
    )
    window.render_lists()
    panel.tool_scope.setCurrentIndex(panel.tool_scope.findData("plan"))
    panel.editor.setPlainText("帮我核对现有加载顺序和规则。")
    panel.send.click()
    qtbot.waitUntil(lambda: "已用 [T1]" in panel.last_answer, timeout=5000)

    assert [tool["function"]["name"] for tool in requests[0]["tools"]] == [
        "plan_lookup",
        "plan_order",
        "plan_rules",
    ]
    assert requests[1]["messages"][-2]["tool_calls"][0]["id"] == "order_1"
    order, rules = tool_outputs(requests[2])
    assert order[0] == "order_1" and order[1]["items"][0]["name"] == mods[0].name
    assert order[1]["items"][1]["number"] == 2 and order[1]["next_offset"] == 2
    assert rules[0] == "rules_1" and rules[1]["items"][0]["first"]["numbers"] == [1]
    assert rules[1]["items"][0]["second"]["numbers"] == [2]
    assert "工具调用" in panel.chat.toPlainText()
    assert panel.tool_scope.currentData() == ""
    events, _ = window.operations.read()
    root = next(event for event in events if event["name"] == "ai.chat")
    executed = [
        event for event in events if event["source"] == "model" and event["status"] == "succeeded"
    ]
    assert [event["name"] for event in executed] == ["plan.order", "plan.rules"]
    assert all(
        event["tool_version"] == 1 and event["parent_id"] == root["op_id"] for event in executed
    )
    assert window.profile.entries == entries
    assert "[T1] plan.order" in panel.latest_evidence and "[T2] plan.rules" in panel.latest_evidence
    assert "darksort-ref:" in panel.chat.toHtml() and "/T2" in panel.chat.toHtml()
    assert "darksort-ref:" not in str(requests[-1])

    panel.editor.setPlainText("继续")
    panel.send.click()
    qtbot.waitUntil(lambda: panel.last_answer == "最终回复", timeout=5000)
    assert "tools" not in requests[-1]
    assert len(requests[-1]["messages"]) == 2


def test_both_permissions_malformed_arguments_and_duplicates(tool_server, tmp_path):
    provider, requests, replies = tool_server
    replies[:] = [
        completion(
            function_call("unknown", "not_registered"),
            function_call("not_shared", "plan_order"),
            function_call("not_local", "operations_trace", {"id": "b" * 16}),
            function_call("invalid", "diagnostics_report", '{"limit":NaN}'),
            function_call("read", "diagnostics_report", {"limit": 1, "offset": 0}),
            function_call("repeat", "diagnostics_report", '{"offset":0,"limit":1}'),
        ),
        completion(text="部分资料可用"),
    ]
    data = data_for(tmp_path)
    assert (
        run(provider, data, "diagnostics", permissions={DIAGNOSIS_READ, PLAN_READ})
        == "部分资料可用"
    )
    assert [tool["function"]["name"] for tool in requests[0]["tools"]] == ["diagnostics_report"]
    results = [result for _, result in tool_outputs(requests[1])]
    assert [p.get("code") for p in results] == [
        "TOOL_UNKNOWN",
        "TOOL_SEND_DENIED",
        "TOOL_DENIED",
        "TOOL_INVALID_ARGUMENTS",
        None,
        "TOOL_DUPLICATE",
    ]
    assert all(not p.get("items") for p in results if p.get("code"))
    assert requests[1]["tool_choice"] == "none"


def test_conflicts_and_diagnostics_send_numbered_redacted_evidence(tool_server, tmp_path, mods):
    provider, requests, replies = tool_server
    provider = replace(provider, api_key="fixture-sensitive-value")
    row = ResolvedEntry(ProfileEntry.from_mod(mods[0]), mods[0])
    problem = PlanProblem(
        "review",
        "同名资源",
        r"D:\Private Assets\config.json",
        "请检查",
        ((row.entry.id, "涉及"),),
        "heroes/vestal/project.xml",
    )
    data = data_for(
        tmp_path,
        (row,),
        problems=(problem,),
        secret=provider.api_key,
        external=TextLog(
            "附件", f"ERROR Workshop ID=1001\nAuthorization: Bearer {provider.api_key}"
        ),
    )
    op = data.operations.start("mods.scan", "worker")
    data.operations.record(
        op,
        "failed",
        code="SCAN_FAILED",
        error=RuntimeError(
            r"fixture-sensitive-value at C:\Users\PrivateName\something",
        ),
    )
    replies[:] = [
        completion(function_call("conflict", "conflicts_evidence", {"number": 1})),
        completion(text="冲突摘要"),
        completion(
            function_call("logs", "diagnostics_report"),
            function_call(
                "trace",
                "operations_trace",
                {"id": op.op_id},
            ),
        ),
        completion(text="诊断摘要"),
    ]
    assert run(provider, data, "conflicts") == "冲突摘要"
    assert run(provider, data, "diagnostics") == "诊断摘要"
    conflict = tool_outputs(requests[1])[0][1]["items"][0]
    assert conflict["evidence_id"] == "E001" and conflict["status"] == "candidate"
    assert conflict["mods"][0]["number"] == 1
    assert conflict["resource"] == "heroes/vestal/project.xml"
    log, trace = [packet for _, packet in tool_outputs(requests[3])]
    assert log["items"][0]["evidence_id"] == "E001"
    assert any(
        item.get("op_id") == op.op_id and item.get("trace_id") == op.trace_id
        for item in trace["items"]
    )
    assert all(
        secret not in json.dumps(requests)
        for secret in (
            "Private Assets",
            "PrivateName",
            "fixture-sensitive-value",
        )
    )


def test_model_lookup_cannot_read_files_even_with_local_lookup_permission(
    tool_server,
    tmp_path,
    mods,
    monkeypatch,
):
    provider, requests, replies = tool_server
    rows = (ResolvedEntry(ProfileEntry.from_mod(mods[0]), mods[0]),)

    def unexpected_read(*_args, **_kwargs):
        pytest.fail("模型调用不应打开 Mod 文件")

    monkeypatch.setattr("darksort.plan_query.inspect_mod_files", unexpected_read)
    replies[:] = [
        completion(function_call("files", "plan_lookup", {"question": "查 #1 的 project.xml"})),
        completion(text="只有元数据"),
    ]
    assert run(provider, data_for(tmp_path, rows), "plan") == "只有元数据"
    assert "元数据" in tool_outputs(requests[1])[0][1]["items"][0]["text"]


def test_native_limits_return_valid_bounded_json_and_force_final_text(tool_server, tmp_path, mods):
    provider, requests, replies = tool_server
    rows = tuple(
        ResolvedEntry(ProfileEntry.from_mod(source), source)
        for i in range(80)
        for source in (replace(mods[0], name=f"{i:02d}" + "测试" * 250),)
    )
    replies[:] = [
        completion(function_call(f"page_{i}", "plan_order", {"offset": i * 20, "limit": 20}))
        for i in range(3)
    ] + [completion(text="资料已达上限")]
    assert run(provider, data_for(tmp_path, rows), "plan") == "资料已达上限"
    assert len(requests) == 4 and requests[-1]["tool_choice"] == "none"
    sent = [m["content"] for m in requests[-1]["messages"] if m["role"] == "tool"]
    assert len(sent) == 3 and any(json.loads(s)["truncated"] for s in sent)
    assert max(len(s.encode("utf-8")) for s in sent) <= MAX_TOOL_RESULT_BYTES
    assert sum(len(s.encode("utf-8")) for s in sent) <= MAX_TOOL_TOTAL_BYTES


def test_excessive_batch_reads_nothing_and_requests_summary(tool_server, tmp_path):
    provider, requests, replies = tool_server
    replies[:] = [
        completion(*(function_call(f"c_{i}", "plan_order") for i in range(MAX_TOOL_CALLS + 1))),
        completion(text="请缩小查询"),
    ]
    data = data_for(tmp_path)
    assert run(provider, data, "plan") == "请缩小查询"
    assert requests[1]["tool_choice"] == "none" and not tool_outputs(requests[1])
    assert all(event["source"] != "model" for event in data.operations.read()[0])


@pytest.mark.parametrize("reject", [False, True])
def test_native_model_text_and_explicit_unsupported_fallback(tool_server, tmp_path, reject):
    provider, requests, replies = tool_server
    if reject:
        replies.append((422, {"error": {"message": "tools is not supported by this model"}}))
    replies.append(completion(text="普通文本答案"))
    assert run(provider, data_for(tmp_path), "plan") == "普通文本答案"
    assert len(requests) == (2 if reject else 1)
    assert "tools" in requests[0]
    if reject:
        assert "tools" not in requests[1] and "tool_choice" not in requests[1]
        assert requests[1]["messages"][0]["content"] == "仅用给定资料。"


def test_other_http_errors_do_not_retry_as_text(tool_server, tmp_path):
    provider, requests, replies = tool_server
    replies.append((400, {"error": {"message": "invalid model ID"}}))
    with pytest.raises(AIError, match="HTTP 400"):
        run(provider, data_for(tmp_path), "plan")
    assert len(requests) == 1


@pytest.mark.parametrize("change", ["stop", "profile"])
def test_cancellation_or_plan_switch_prevents_a_late_tool_call(
    tool_server,
    qtbot,
    tmp_path,
    mods,
    change,
):
    provider, requests, replies = tool_server
    waiting, release = Event(), Event()

    def delayed(_request):
        waiting.set()
        release.wait(5)
        return completion(function_call("late", "plan_order"))

    replies.append(delayed)
    window, panel = new_panel(qtbot, tmp_path, provider, mods)
    panel.tool_scope.setCurrentIndex(panel.tool_scope.findData("plan"))
    panel.editor.setPlainText("现在的排序是什么？")
    panel.send.click()
    try:
        qtbot.waitUntil(waiting.is_set, timeout=5000)
        if change == "stop":
            panel.stop_wait.click()
        else:
            window.activate_profile(window.store.new("另一个方案"))
        assert panel.pending is None and panel.job.results is None
        assert panel.tool_scope.currentData() == ""
    finally:
        release.set()
    qtbot.waitUntil(
        lambda: any(
            event["status"] == "cancelled" and event["name"] == "ai.chat"
            for event in window.operations.read()[0]
        ),
        timeout=5000,
    )
    assert len(requests) == 1 and not panel.last_answer
    assert all(event["source"] != "model" for event in window.operations.read()[0])


def test_switching_plan_discards_a_late_final_answer(tool_server, qtbot, tmp_path, mods):
    provider, requests, replies = tool_server
    waiting, release = Event(), Event()

    def delayed(_request):
        waiting.set()
        release.wait(5)
        return completion(text="这是旧方案的回复")

    replies[:] = [completion(function_call("first", "plan_order")), delayed]
    window, panel = new_panel(qtbot, tmp_path, provider, mods)
    panel.tool_scope.setCurrentIndex(panel.tool_scope.findData("plan"))
    panel.editor.setPlainText("现在的排序是什么？")
    panel.send.click()
    try:
        qtbot.waitUntil(waiting.is_set, timeout=5000)
        assert tool_outputs(requests[1])
        window.activate_profile(window.store.new("另一个方案"))
        assert panel.pending is None
    finally:
        release.set()
    qtbot.waitUntil(
        lambda: any(event["status"] == "cancelled" for event in window.operations.read()[0]),
        timeout=5000,
    )
    assert "这是旧方案的回复" not in panel.chat.toPlainText() and len(requests) == 2


def test_unsupported_tools_still_use_keyword_evidence(qtbot, tool_server, tmp_path, mods):
    provider, requests, replies = tool_server
    replies[:] = [
        (400, {"error": {"message": "tools unsupported"}}),
        completion(text="文本查询已完成"),
    ]
    _window, panel = new_panel(qtbot, tmp_path, provider, mods)
    panel.tool_scope.setCurrentIndex(panel.tool_scope.findData("plan"))
    panel.editor.setPlainText("查 #1")
    panel.send.click()
    qtbot.waitUntil(lambda: panel.last_answer == "文本查询已完成", timeout=5000)
    assert mods[0].name in requests[1]["messages"][-1]["content"]
    assert "tools" not in requests[1] and "退回文本问答" in panel.chat.toPlainText()
