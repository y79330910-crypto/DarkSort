from __future__ import annotations

import base64
import binascii
import ctypes
import ipaddress
import json
import logging
import socket
import ssl
import sys
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from time import monotonic
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from darksort.redaction import redact_diagnostic_text
from darksort.storage import atomic_json, read_json

DEFAULT_ENDPOINT = "https://api.openai.com/v1/chat/completions"
MAX_REQUEST_BYTES = 160_000
MAX_RESPONSE_BYTES = 1_048_576
RequestPurpose = Literal["probe", "chat", "log", "sort", "translation"]
REQUEST_TIMEOUTS = {"probe": 20, "chat": 90, "log": 120, "sort": 180, "translation": 120}
logger = logging.getLogger(__name__)


class AIError(ValueError):
    def __init__(self, message: str, *, retry_after: float | None = None, truncated: bool = False):
        super().__init__(message)
        self.retry_after = retry_after
        self.truncated = truncated


class ToolCallingUnsupported(AIError):
    pass


class AIRequestCancelled(AIError):
    pass


def check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled and cancelled():
        raise AIRequestCancelled("已停止等待。")


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def chat_endpoint(address: str) -> str:
    address = address.strip()
    try:
        parts = urlsplit(address)
        port = parts.port
    except ValueError as exc:
        raise AIError("接口地址或端口格式无效。") from exc
    if (
        parts.scheme not in ("http", "https") or not parts.hostname or port == 0
        or parts.username is not None or parts.password is not None or parts.query or parts.fragment
        or any(character.isspace() or ord(character) < 32 for character in address)
        or len(address) > 1800
    ):
        raise AIError("请输入 HTTP 或 HTTPS 的兼容接口地址，密钥请填写在单独的输入框。")
    path = parts.path.rstrip("/")
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    return urlunsplit((parts.scheme, parts.netloc.lower(), path, "", ""))


@dataclass(frozen=True)
class AIProvider:
    endpoint: str = DEFAULT_ENDPOINT
    model: str = ""
    api_key: str = field(default="", repr=False)
    remember_key: bool = False

    @classmethod
    def from_input(cls, address: str, model: str, api_key: str, *, remember_key=False) -> AIProvider:
        endpoint, model, api_key = chat_endpoint(address), model.strip(), api_key.strip()
        if not model or len(model) > 240:
            raise AIError("请填写服务商提供的模型 ID。")
        if len(api_key) > 8192 or any(not 32 < ord(character) < 127 for character in api_key):
            raise AIError("API Key 中包含无效字符。")
        parts = urlsplit(endpoint)
        if api_key and parts.scheme != "https" and not is_loopback(parts.hostname):
            raise AIError("带 API Key 的远程接口需要 HTTPS。")
        return cls(endpoint, model, api_key, bool(api_key and remember_key))

    @property
    def destination(self) -> str:
        parts = urlsplit(self.endpoint)
        return parts.netloc

    @property
    def is_deepseek(self) -> bool:
        return urlsplit(self.endpoint).hostname == "api.deepseek.com"

    @property
    def configured(self) -> bool:
        return bool(self.model and (self.api_key or not self.is_deepseek))


class AISettingsStore:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "ai-settings.json"

    def load(self) -> tuple[AIProvider, str]:
        try:
            data = read_json(self.path, max_bytes=65_536)
        except FileNotFoundError:
            return AIProvider(), ""
        endpoint, model = data.get("endpoint"), data.get("model")
        encrypted = data.get("protected_key", "")
        if data.get("version") != 1 or not all(isinstance(x, str) for x in (endpoint, model, encrypted)):
            raise AIError("AI 接入设置格式无效。")
        provider = AIProvider.from_input(endpoint, model, "")
        if not encrypted:
            return provider, ""
        try:
            secure = base64.b64decode(encrypted, validate=True)
            key = protect_key(secure, provider.endpoint, decrypt=True).decode("ascii")
            return AIProvider.from_input(endpoint, model, key, remember_key=True), ""
        except (OSError, AIError, binascii.Error, UnicodeError):
            return provider, "保存的 API Key 无法解密，请重新输入。"

    def save(self, provider: AIProvider) -> None:
        data = {"version": 1, "endpoint": provider.endpoint, "model": provider.model}
        if provider.api_key and provider.remember_key:
            encrypted = protect_key(provider.api_key.encode("ascii"), provider.endpoint)
            data["protected_key"] = base64.b64encode(encrypted).decode("ascii")
        atomic_json(self.path, data)


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def protect_key(data: bytes, endpoint: str, *, decrypt=False) -> bytes:
    """Protect the persisted key for the Windows user and the configured endpoint."""
    if sys.platform != "win32":
        raise AIError("此系统可在本次运行中使用密钥，Windows 支持加密记住密钥。")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    process = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    blob_pointer = ctypes.POINTER(DataBlob)
    process.argtypes = [
        blob_pointer, ctypes.c_void_p, blob_pointer, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, blob_pointer,
    ]
    process.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    entropy_bytes = ("DarkSort AI " + endpoint).encode("utf-8")
    entropy_buffer = ctypes.create_string_buffer(entropy_bytes)
    input_blob = DataBlob(len(data), ctypes.addressof(buffer))
    entropy_blob = DataBlob(len(entropy_bytes), ctypes.addressof(entropy_buffer))
    output = DataBlob()
    try:
        if not process(ctypes.byref(input_blob), None, ctypes.byref(entropy_blob), None, None, 1, ctypes.byref(output)):
            raise OSError("Windows 无法加密或解密此 API Key。")
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(ctypes.addressof(buffer), 0, ctypes.sizeof(buffer))
        if output.data:
            if decrypt:
                ctypes.memset(output.data, 0, output.size)
            kernel32.LocalFree(output.data)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_text(
    provider: AIProvider, prompt: str, payload: str, *,
    timeout: float | None = None, purpose: RequestPurpose = "chat",
) -> str:
    return request_chat(provider, prompt, (("user", payload),), timeout=timeout, purpose=purpose)


def request_chat(
    provider: AIProvider, prompt: str, messages: tuple[tuple[str, str], ...], *,
    timeout: float | None = None, purpose: RequestPurpose = "chat",
    cancelled: Callable[[], bool] | None = None, partial: Callable[[str], None] | None = None,
    thinking: bool | None = None,
) -> str:
    choice = request_choice(
        provider, [{"role": "system", "content": prompt},
                   *({"role": role, "content": text} for role, text in messages)],
        timeout=timeout, purpose=purpose, cancelled=cancelled, partial=partial, thinking=thinking,
    )
    return reply_text(choice, purpose)


def read_chat_stream(response, partial, cancelled, secret: str):
    """Read a bounded Chat Completions SSE response. Ignore reasoning and metadata.

    Only a completed answer is returned to chat history. Preview full lines or
    sentences, not unfinished bearer tokens or a fragment of a local file path.
    """
    used, parts, events, finished, last, text = 0, [], [], "", 0.0, ""
    last_preview = ""
    while True:
        check_cancelled(cancelled)
        line = response.readline(min(MAX_RESPONSE_BYTES - used + 1, 65_537))
        if not line and not events:
            break
        used += len(line)
        if used > MAX_RESPONSE_BYTES or len(line) > 65_536:
            raise AIError("AI 流式回复过长。请缩短输入或关闭流式回复。")
        raw = line.rstrip(b"\r\n")
        if raw:
            if raw.startswith(b"data:"):
                events.append(raw[5:].lstrip(b" "))
            continue
        if not events:
            continue
        packet = b"\n".join(events)
        events.clear()
        if packet.strip() == b"[DONE]":
            finished = finished or "stop"
            break
        try:
            event = json.loads(packet)
            choices = event["choices"]
            if not isinstance(choices, list):
                raise TypeError
            if not choices:  # usage-only trailer
                continue
            choice = choices[0]
            delta = choice.get("delta") or {}
            piece = delta.get("content")
            reason = choice.get("finish_reason")
            if piece is not None and not isinstance(piece, str):
                raise TypeError
            if reason is not None and not isinstance(reason, str):
                raise TypeError
        except (KeyError, AttributeError, ValueError, TypeError, RecursionError):
            raise AIError("无法读取流式回复，请关闭「流式回复」后再试。") from None
        if reason:
            finished = reason
        if not piece:
            continue
        parts.append(piece.encode("utf-8", errors="replace").decode("utf-8"))
        now = monotonic()
        if now - last < .15 or not any(c in piece for c in "。！？；\n"):
            continue
        text += "".join(parts)
        parts.clear()
        last = now
        boundary = max(text.rfind(c) for c in "。！？；\n") + 1
        preview = redact_diagnostic_text(text[:boundary], secret)
        if preview and preview != last_preview:
            check_cancelled(cancelled)
            partial(preview)
            last_preview = preview
    check_cancelled(cancelled)
    if not finished:
        raise AIError("流式连接提前中断，未收到完整回答。可以重试，或关闭「流式回复」。")
    if finished not in ("stop", "length"):
        raise AIError("服务未能完成本轮文字回复，请检查接口或换个问法。")
    return {"message": {"content": text + "".join(parts)}, "finish_reason": finished}


def request_choice(
    provider: AIProvider, messages: list[dict], *,
    timeout: float | None = None, purpose: RequestPurpose = "chat",
    tools: tuple[dict, ...] = (), tool_choice: Literal["auto", "none"] = "auto",
    cancelled: Callable[[], bool] | None = None,
    partial: Callable[[str], None] | None = None, thinking: bool | None = None,
) -> dict:
    timeout = REQUEST_TIMEOUTS[purpose] if timeout is None else timeout
    options = {"model": provider.model, "messages": messages}
    if tools:
        options.update(tools=tools, tool_choice=tool_choice)
    streaming = partial is not None and not tools and purpose in ("chat", "log")
    if streaming:
        options["stream"] = True
    if provider.is_deepseek:
        if not provider.api_key:
            raise AIError("本次运行未加载 DeepSeek 的 API Key，请在「接入设置」重新填写。")
        if tools or purpose in ("probe", "sort", "translation"):
            options["thinking"] = {"type": "disabled"}
        elif thinking is not None:
            options["thinking"] = {"type": "enabled" if thinking else "disabled"}
        if purpose in ("probe", "sort", "translation"):
            options["max_tokens"] = 32 if purpose == "probe" else 8192
        if purpose in ("sort", "translation"):
            options["response_format"] = {"type": "json_object"}
    body = json.dumps(options, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_REQUEST_BYTES:
        raise AIError("本次内容超过 AI 请求大小上限，请缩短输入。")
    accept = "text/event-stream, application/json" if streaming else "application/json"
    headers = {"Accept": accept, "Content-Type": "application/json"}
    if provider.api_key:
        headers["Authorization"] = "Bearer " + provider.api_key
    request = Request(provider.endpoint, data=body, method="POST", headers=headers)
    handlers = [NoRedirect()]
    if is_loopback(urlsplit(provider.endpoint).hostname):
        handlers.append(ProxyHandler({}))
    check_cancelled(cancelled)
    choice = None
    try:
        with build_opener(*handlers).open(request, timeout=timeout) as response:
            content_type = getattr(response, "headers", {}).get("Content-Type", "").lower()
            if streaming and "text/event-stream" in content_type:
                choice = read_chat_stream(response, partial, cancelled, provider.api_key)
            else:
                # Some compatible services ignore stream=true and still return normal JSON.
                raw = response.read(MAX_RESPONSE_BYTES + 1)
    except AIError:
        raise
    except HTTPError as exc:
        try:
            rejected_tools = bool(tools) and tools_unsupported(exc)
        finally:
            exc.close()
        check_cancelled(cancelled)
        logger.warning("AI %s HTTP status %d", purpose, exc.code)
        if rejected_tools:
            raise ToolCallingUnsupported("当前接口拒绝原生工具调用。") from None
        if 300 <= exc.code < 400:
            raise AIError("接口返回跳转，请填写实际的 API 地址。") from None
        help_text = {
            400: "检查模型 ID 和服务商的兼容接口。",
            401: "请检查 API Key。" if provider.api_key else "请先在接入设置填写 API Key。",
            402: "账户余额不足，请到服务商控制台核对额度。",
            403: "请检查密钥和模型访问权限。",
            404: "请核对接口地址和模型 ID。",
            408: "请求在服务端超时，请稍后重试。",
            413: "服务商拒绝了过大的请求，可缩短日志或检查方案大小。",
            422: "服务商不能处理这组请求参数，请核对模型和接口类型。",
            429: "请求频率或额度达到限制，请稍后重试。",
            502: "服务商网关暂时不可用，请稍后重试。",
            503: "服务暂时繁忙，请稍后重试。",
            504: "服务商网关等待超时，请稍后重试。",
        }.get(exc.code, "请检查服务状态。")
        retry = None
        if exc.code in (429, 502, 503, 504):
            header = exc.headers.get("Retry-After", "").strip() if exc.headers else ""
            if not header or (header.isascii() and header.isdecimal() and len(header) <= 2):
                delay = int(header) if header else 4
                if delay <= 30:
                    retry = delay
        if streaming and exc.code in (400, 422):
            help_text += "若接口不支持流式输出，请取消「流式回复」。"
        raise AIError(f"AI 服务返回 HTTP {exc.code}。{help_text}", retry_after=retry) from None
    except (OSError, HTTPException, ValueError) as exc:
        check_cancelled(cancelled)
        reason = exc.reason if isinstance(exc, URLError) else exc
        logger.warning("AI %s transport failure (%s)", purpose, type(reason).__name__)
        raise AIError(transport_message(reason, timeout)) from None
    check_cancelled(cancelled)
    if choice is None:
        if len(raw) > MAX_RESPONSE_BYTES:
            raise AIError("AI 返回内容过长。")
        try:
            choice = json.loads(raw)["choices"][0]
            if not isinstance(choice, dict) or not isinstance(choice["message"], dict):
                raise ValueError
        except (IndexError, KeyError, TypeError, ValueError, RecursionError):
            raise AIError("服务返回的响应不符合 Chat Completions 文本格式。") from None
    if choice.get("finish_reason") == "length":
        raise AIError("模型的回答被截断。请换用支持更长输出的模型或缩短输入。", truncated=True)
    return choice


def tools_unsupported(error: HTTPError) -> bool:
    if error.code not in (400, 422):
        return False
    try:
        message = error.read(8192).decode("utf-8", errors="replace").casefold()
    except (OSError, HTTPException, ValueError):
        return False
    mentions_tools = any(word in message for word in ("tool", "function call", "工具"))
    rejects_tools = any(word in message for word in (
        "not support", "doesn't support", "unsupported", "not allowed", "unknown field",
        "unrecognized", "unexpected field", "extra_forbidden", "extra inputs", "不支持",
    ))
    return mentions_tools and rejects_tools


def reply_text(choice: dict, purpose: RequestPurpose) -> str:
    content = choice["message"].get("content")
    if not isinstance(content, str) or not content.strip():
        if purpose == "sort":
            raise AIError("模型返回了空的排序结果，可以重试或使用本地智能排序。")
        raise AIError("模型没有返回可用文本，请检查模型配置。")
    return content.strip().encode("utf-8", errors="replace").decode("utf-8")


def transport_message(reason, timeout):
    if isinstance(reason, TimeoutError):
        return f"等待 AI 回复超时（{timeout:g} 秒）。可先用「测试连接」核对短请求，再重试。"
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "AI 接口的 HTTPS 证书无法验证，请检查系统时间和代理证书。"
    if isinstance(reason, socket.gaierror):
        return "找不到 AI 接口域名，请核对地址或检查 DNS。"
    if isinstance(reason, ConnectionRefusedError):
        return "AI 接口或代理拒绝连接，请检查服务和代理是否已启动。"
    if isinstance(reason, (ConnectionResetError, HTTPException)):
        return "连接在收到完整回复前中断，请检查网络或代理后重试。"
    return "无法建立 AI 接口连接。请检查网络和系统代理后重试。"
