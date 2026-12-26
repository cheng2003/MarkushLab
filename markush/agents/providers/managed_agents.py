import json
import os
import queue
import re
import threading
import time
from pathlib import Path

import httpx

from markush.agents.model_policy import check_delivery, local_only


DEFAULT_API_BASE = "https://www.workbuddy.cn"
CONFIG_FILE = "workbuddy-managed-agent.json"
ENV_PREFIX = "WORKBUDDY_"


class WorkBuddyAPIError(Exception):
    pass


def _settings(data_root):
    config = {}
    if data_root is not None:
        path = Path(data_root) / CONFIG_FILE
        try:
            if path.is_file():
                config = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(config, dict):
                    raise ValueError
        except (OSError, ValueError):
            raise WorkBuddyAPIError("WorkBuddy Agent 配置文件格式有误。") from None
    values = {
        "api_base": os.getenv(ENV_PREFIX + "API_BASE") or config.get("api_base") or DEFAULT_API_BASE,
        "enterprise_id": os.getenv(ENV_PREFIX + "ENTERPRISE_ID") or config.get("enterprise_id"),
        "agent_id": os.getenv(ENV_PREFIX + "AGENT_ID") or config.get("agent_id"),
        "api_key": os.getenv(ENV_PREFIX + "API_KEY", "").strip(),
        "timeout": os.getenv(ENV_PREFIX + "TIMEOUT_SECONDS") or config.get("timeout_seconds") or 240,
    }
    return values


def _checked_settings(data_root):
    if local_only():
        raise WorkBuddyAPIError("纯本地模式已关闭外部模型。")
    values = _settings(data_root)
    missing = [name for name in ("enterprise_id", "agent_id", "api_key") if not values[name]]
    if missing:
        raise WorkBuddyAPIError("尚未完整配置 WorkBuddy 企业 ID、Agent ID 和 API Key。")
    for name in ("enterprise_id", "agent_id"):
        if not isinstance(values[name], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", values[name]):
            raise WorkBuddyAPIError("WorkBuddy 企业 ID 或 Agent ID 格式有误。")
    try:
        values["timeout"] = min(600, max(30, int(values["timeout"])))
        base = httpx.URL(values["api_base"])
    except (TypeError, ValueError, httpx.InvalidURL):
        raise WorkBuddyAPIError("WorkBuddy API 地址或超时配置有误。") from None
    if base.scheme != "https" and base.host not in {"127.0.0.1", "localhost"}:
        raise WorkBuddyAPIError("WorkBuddy API 必须使用 HTTPS。")
    values["api_base"] = values["api_base"].rstrip("/")
    return values


def available(data_root=None):
    try:
        _checked_settings(data_root)
        return True
    except WorkBuddyAPIError:
        return False


def _unwrap(response):
    if response.status_code == 401:
        raise WorkBuddyAPIError("WorkBuddy API Key 无效或已过期，请重新创建。")
    if response.status_code == 403:
        raise WorkBuddyAPIError("当前账号无权访问该企业或 Agent。")
    if response.status_code == 429:
        raise WorkBuddyAPIError("WorkBuddy 请求过于频繁，请稍后重试。")
    if response.is_error:
        raise WorkBuddyAPIError(f"WorkBuddy 服务暂时不可用（HTTP {response.status_code}）。")
    try:
        payload = response.json()
    except ValueError:
        raise WorkBuddyAPIError("WorkBuddy 返回了无法解析的响应。") from None
    if not isinstance(payload, dict):
        raise WorkBuddyAPIError("WorkBuddy 响应格式不正确。")
    code = payload.get("code")
    if code not in (0, "0"):
        raise WorkBuddyAPIError(f"WorkBuddy 接口返回错误（{code or '未知错误'}）。")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise WorkBuddyAPIError("WorkBuddy 响应缺少数据内容。")
    return data


def _control_post(client, settings, path, body=None):
    response = client.post(
        settings["api_base"] + path,
        headers={"Authorization": "Bearer " + settings["api_key"]},
        json=body,
    )
    return _unwrap(response)


def _create_session(client, settings):
    enterprise = settings["enterprise_id"]
    agent = settings["agent_id"]
    path = f"/v2/enterprises/{enterprise}/managedagent/agents/{agent}/sessions"
    data = _control_post(client, settings, path, {"AgentId": agent})
    session_id = data.get("sessionId")
    endpoints = data.get("endpointSet")
    if not session_id or not isinstance(endpoints, list):
        raise WorkBuddyAPIError("WorkBuddy 未返回可用的会话接入点。")
    selected = next((item for item in endpoints if item.get("endpointType") == "PUBLIC"), None)
    selected = selected or next((item for item in endpoints if isinstance(item, dict)), None)
    endpoint = selected.get("url") if selected else None
    if not endpoint:
        raise WorkBuddyAPIError("WorkBuddy 未返回可用的会话接入点。")
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL:
        raise WorkBuddyAPIError("WorkBuddy 会话接入点格式有误。") from None
    if url.scheme != "https" and url.host not in {"127.0.0.1", "localhost"}:
        raise WorkBuddyAPIError("WorkBuddy 会话接入点必须使用 HTTPS。")
    return session_id, endpoint


def _access_token(client, settings):
    path = f"/v2/enterprises/{settings['enterprise_id']}/managedagent/user-access-token"
    data = _control_post(client, settings, path)
    token = data.get("accessToken")
    if not token or not isinstance(token, str):
        raise WorkBuddyAPIError("WorkBuddy 未返回对话访问凭证。")
    return token


def _rpc_post(client, endpoint, token, connection_id, request, messages):
    if request["method"] == "session/prompt":
        check_delivery()
        if local_only():
            raise WorkBuddyAPIError("模型发送授权已失效。")
    response = client.post(
        endpoint,
        headers={
            "Authorization": "Bearer " + token,
            "Acp-Connection-Id": connection_id,
            "Content-Type": "application/json",
        },
        json=request,
    )
    if response.status_code == 401:
        raise WorkBuddyAPIError("WorkBuddy 对话凭证已失效，请重试。")
    if response.is_error:
        raise WorkBuddyAPIError(f"WorkBuddy 对话请求失败（HTTP {response.status_code}）。")
    if response.content:
        try:
            payload = response.json()
        except ValueError:
            return
        if isinstance(payload, dict) and payload.get("jsonrpc") == "2.0":
            messages.put(payload)


def _sse_messages(response, messages):
    data_lines = []

    def dispatch():
        if not data_lines:
            return
        try:
            payload = json.loads("\n".join(data_lines))
        except ValueError:
            return
        if isinstance(payload, dict):
            messages.put(payload)

    try:
        for line in response.iter_lines():
            if line == "":
                dispatch()
                data_lines = []
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        dispatch()
    except httpx.HTTPError:
        pass
    finally:
        messages.put({"reader_closed": True})


def _text_delta(message):
    if message.get("method") != "session/update":
        return ""
    params = message.get("params")
    if not isinstance(params, dict):
        return ""
    update = params.get("update", params)
    if not isinstance(update, dict) or update.get("sessionUpdate") != "agent_message_chunk":
        return ""
    content = update.get("content")
    if isinstance(content, dict) and content.get("type") == "text":
        text = content.get("text")
        return text if isinstance(text, str) else ""
    return ""


def _await_response(messages, request_id, deadline, chunks=None):
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise WorkBuddyAPIError("WorkBuddy Agent 响应超时，请稍后重试。")
        try:
            message = messages.get(timeout=min(remaining, 1))
        except queue.Empty:
            continue
        if message.get("reader_closed"):
            raise WorkBuddyAPIError("WorkBuddy 对话连接提前中断，请重试。")
        if "method" in message and "id" in message:
            raise WorkBuddyAPIError("该 Agent 请求了额外工具或人工授权，请改用仅生成审核建议的专用 Agent。")
        delta = _text_delta(message)
        if chunks is not None and delta:
            chunks.append(delta)
        if message.get("id") != request_id:
            continue
        if "error" in message:
            error = message.get("error") or {}
            raise WorkBuddyAPIError(f"WorkBuddy Agent 返回错误（{error.get('code', '未知错误')}）。")
        if "result" in message:
            return message["result"]


def _parse_suggestions(text, *, allow_guidance=False):
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I).strip()
    try:
        result = json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise WorkBuddyAPIError("WorkBuddy Agent 未返回建议 JSON。") from None
        try:
            result = json.loads(cleaned[start:end + 1])
        except ValueError:
            raise WorkBuddyAPIError("WorkBuddy Agent 返回的建议 JSON 无法解析。") from None
    items = result.get("suggestions") if isinstance(result, dict) else None
    if not isinstance(items, list) or (not items and not (
        allow_guidance and isinstance(result.get("patent_guidance"), dict) and result["patent_guidance"]
    )):
        raise WorkBuddyAPIError("WorkBuddy Agent 未返回有效的 suggestions 数组。")
    return result


def request_suggestions(prompt, data_root=None, *, before_send=None, allow_guidance=False):
    settings = _checked_settings(data_root)
    messages = queue.Queue()
    try:
        timeout = httpx.Timeout(settings["timeout"], connect=10)
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            session_id, endpoint = _create_session(client, settings)
            token = _access_token(client, settings)
            headers = {"Authorization": "Bearer " + token, "Accept": "text/event-stream"}
            with client.stream("GET", endpoint, headers=headers) as events:
                if events.status_code == 401:
                    raise WorkBuddyAPIError("WorkBuddy 对话凭证无效，请重试。")
                if events.is_error:
                    raise WorkBuddyAPIError(f"WorkBuddy 对话连接失败（HTTP {events.status_code}）。")
                connection_id = events.headers.get("Acp-Connection-Id")
                if not connection_id:
                    raise WorkBuddyAPIError("WorkBuddy 对话连接缺少 Acp-Connection-Id。")
                reader = threading.Thread(target=_sse_messages, args=(events, messages), daemon=True)
                reader.start()
                deadline = time.monotonic() + settings["timeout"]
                calls = [
                    (1, "initialize", {"protocolVersion": 1, "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False}
                    }}),
                    (2, "session/load", {"sessionId": session_id, "cwd": "/workspace", "mcpServers": []}),
                ]
                for request_id, method, params in calls:
                    request = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
                    _rpc_post(client, endpoint, token, connection_id, request, messages)
                    _await_response(messages, request_id, deadline)
                chunks = []
                request = {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {
                    "sessionId": session_id, "prompt": [{"type": "text", "text": prompt}],
                }}
                if local_only() or (before_send and not before_send()):
                    raise WorkBuddyAPIError("模型发送授权已失效。")
                _rpc_post(client, endpoint, token, connection_id, request, messages)
                result = _await_response(messages, 3, deadline, chunks)
                stop_reason = result.get("stopReason") if isinstance(result, dict) else None
                if stop_reason not in (None, "end_turn"):
                    raise WorkBuddyAPIError(f"WorkBuddy Agent 本轮输出未完成（{stop_reason}）。")
                return _parse_suggestions("".join(chunks), allow_guidance=allow_guidance)
    except WorkBuddyAPIError:
        raise
    except httpx.HTTPError:
        raise WorkBuddyAPIError("无法连接 WorkBuddy 服务，请检查网络和企业服务状态。") from None
