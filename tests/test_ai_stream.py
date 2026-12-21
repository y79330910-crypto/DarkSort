"""SSE and thinking-mode transport. No live account or public service required."""
from __future__ import annotations

import json
from io import BytesIO
from threading import Event

import pytest

from darksort.ai_client import (
    AIError,
    AIProvider,
    AIRequestCancelled,
    read_chat_stream,
    request_chat,
    request_choice,
)


def chunk(text=None, reason=None, thinking=None):
    delta = {"content": text, "reasoning_content": thinking}
    item = {"choices": [{"delta": delta, "finish_reason": reason}]}
    return b"data: " + json.dumps(item, ensure_ascii=False).encode("utf-8") + b"\r\n\r\n"


def fake_service(monkeypatch, responses):
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append((json.loads(request.data), request.headers, timeout))
            kind, payload = responses.pop(0)
            response = BytesIO(payload)
            response.headers = {"Content-Type": kind}
            return response

    monkeypatch.setattr("darksort.ai_client.build_opener", lambda *_: Opener())
    return calls


@pytest.mark.parametrize("deep", (True, False))
def test_deepseek_stream_exposes_only_finished_answer_and_clean_partials(monkeypatch, deep):
    body = (
        b": keep-alive\n\n"
        + chunk(thinking="INTERNAL NOTES")
        + chunk("第一句。Bearer sec")
        + chunk("ret-test\n")
        + chunk("核对 #37。", "stop")
        + b'data: {"choices":[],"usage":{"total_tokens":43}}\n\ndata: [DONE]\n\n'
    )
    calls = fake_service(monkeypatch, [("text/event-stream; charset=utf-8", body)])
    provider = AIProvider.from_input("https://api.deepseek.com", "deepseek-flash", "secret-test")
    partial = []
    answer = request_chat(provider, "s", (("user", "u"),), partial=partial.append, thinking=deep)
    params, headers, _ = calls[0]
    assert params["thinking"]["type"] == ("enabled" if deep else "disabled")
    assert params["stream"] and "event-stream" in headers["Accept"]
    assert "secret-test" not in json.dumps(params)
    assert partial[0] == "第一句。" and "INTERNAL" not in answer and "INTERNAL" not in str(partial)
    assert all("secret-test" not in text for text in partial)
    assert answer.startswith("第一句。") and answer.endswith("核对 #37。")


def test_compatible_services_do_not_get_deepseek_parameters_and_can_return_json(monkeypatch):
    json_body = b'{"choices":[{"message":{"content":"OK"}}]}'
    responses = [
        ("application/json", json_body),
        ("text/event-stream", chunk("有效。") + b"data: [DONE]\n\n"),
        ("application/json", json_body),
        ("application/json", json_body),
    ]
    calls = fake_service(monkeypatch, responses)
    provider = AIProvider.from_input("http://localhost:2345/v1", "compat", "")
    texts = []
    assert request_chat(provider, "s", (), thinking=True, partial=texts.append) == "OK"
    assert request_chat(provider, "s", (), partial=texts.append, purpose="log") == "有效。"
    assert request_chat(provider, "s", (), partial=texts.append, purpose="sort") == "OK"
    request_choice(provider, [], partial=texts.append, tools=({"type": "function"},))
    assert texts == ["有效。"]
    assert all("thinking" not in params for params, _, _ in calls)
    assert all("stream" not in params for params, _, _ in calls[2:])


@pytest.mark.parametrize("body", (
    chunk("残缺的一句。"), chunk("内容。", "content_filter"), b"data: not-json\n\n",
    b'data: {"error":{"message":"not public"}}\n\n', b"data: " + b"x" * 70_000 + b"\n\n",
    b'data: {"choices":[{"delta":{"content":{}}}]}\n\n',
))
def test_stream_errors_never_turn_partial_text_into_a_final_message(body):
    with pytest.raises(AIError) as exc:
        read_chat_stream(BytesIO(body), lambda _: None, None, "")
    assert "not public" not in str(exc.value)


def test_transport_handles_cancellation_and_truncated_finish(monkeypatch):
    stopped = Event()
    response = BytesIO(chunk("开始。") + chunk("结束。", "stop"))
    with pytest.raises(AIRequestCancelled):
        read_chat_stream(response, lambda _: stopped.set(), stopped.is_set, "")
    fake_service(monkeypatch, [("text/event-stream", chunk("超长回复", "length") + b"data: [DONE]\n\n")])
    provider = AIProvider.from_input("http://localhost:3333", "demo", "")
    with pytest.raises(AIError, match="截断") as exc:
        request_chat(provider, "s", (), partial=lambda _: None)
    assert exc.value.truncated


def test_deepseek_translations_use_fast_json_without_streaming(monkeypatch):
    calls = fake_service(monkeypatch, [("application/json", b'{"choices":[{"message":{"content":"{}"}}]}')])
    provider = AIProvider.from_input("https://api.deepseek.com/v1", "deepseek-flash", "mock-key")
    answer = request_chat(
        provider, "Return JSON", (), purpose="translation", thinking=True, partial=lambda _: pytest.fail(),
    )
    assert answer == "{}"
    params, _, timeout = calls[0]
    assert params["response_format"] == {"type": "json_object"} and "stream" not in params
    assert params["thinking"] == {"type": "disabled"} and timeout >= 90
