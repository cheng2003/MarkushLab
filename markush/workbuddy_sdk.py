"""WorkBuddy one-shot JSON completion through the CodeBuddy SDK (key only, no tenant ids)."""
from contextlib import contextmanager
import heapq
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

MODEL = "deepseek-v4.1-flash"
RUNNER = Path(__file__).resolve().parents[1] / "integrations" / "codebuddy-stage1" / "query.mjs"
SYSTEM = "Return one short JSON object that follows the supplied prompt. Do not call tools."

PRIORITY_INTERACTIVE = 0
PRIORITY_USER_JOB = 1
PRIORITY_BACKGROUND = 2
DEFAULT_MAX_CONCURRENCY = 4
_KEY_LOCK = threading.Lock()
_KEY_INDEX = 0


class WorkBuddySDKError(Exception):
    pass


def api_keys():
    multi = os.environ.get("WORKBUDDY_API_KEYS", "").strip()
    if multi:
        keys = [part.strip() for part in re.split(r"[,;\r\n]+", multi) if part.strip()]
        if keys:
            return keys
    single = os.environ.get("WORKBUDDY_API_KEY", "").strip()
    return [single] if single else []


def _next_key(keys):
    global _KEY_INDEX
    if len(keys) == 1:
        return keys[0]
    with _KEY_LOCK:
        chosen = keys[_KEY_INDEX % len(keys)]
        _KEY_INDEX += 1
        return chosen


def max_concurrency():
    raw = os.environ.get("MARKUSH_WORKBUDDY_CONCURRENCY", "").strip()
    if raw.isdigit():
        return max(1, min(24, int(raw)))
    return min(16, DEFAULT_MAX_CONCURRENCY * max(1, len(api_keys())))


class PriorityGate:
    """Global priority-aware concurrency limiter for WorkBuddy Node subprocesses."""

    def __init__(self):
        self._cond = threading.Condition()
        self._active = 0
        self._seq = 0
        self._waiters = []

    def status(self):
        with self._cond:
            return {
                "active": self._active,
                "waiting": len(self._waiters),
                "max_concurrency": max_concurrency(),
                "key_count": len(api_keys()),
            }

    @contextmanager
    def slot(self, priority=PRIORITY_INTERACTIVE, on_wait=None, deadline=None):
        notified_wait = False
        token = None
        with self._cond:
            if deadline is not None and time.monotonic() >= deadline:
                raise WorkBuddySDKError("等待模型通道超时。")
            limit = max_concurrency()
            if self._active < limit and not self._waiters:
                self._active += 1
            else:
                self._seq += 1
                token = (int(priority), self._seq)
                heapq.heappush(self._waiters, token)
                ahead = sum(1 for item in self._waiters if item < token) + self._active
                if on_wait:
                    notified_wait = True
                try:
                    if notified_wait:
                        self._cond.release()
                        try:
                            on_wait(ahead)
                        finally:
                            self._cond.acquire()
                    while True:
                        if deadline is not None and time.monotonic() >= deadline:
                            raise WorkBuddySDKError("等待模型通道超时。")
                        limit = max_concurrency()
                        if self._active < limit and self._waiters and self._waiters[0] == token:
                            heapq.heappop(self._waiters)
                            self._active += 1
                            break
                        self._cond.wait(timeout=0.5 if deadline is None else min(0.5, deadline-time.monotonic()))
                except BaseException:
                    if token in self._waiters:
                        self._waiters.remove(token)
                        heapq.heapify(self._waiters)
                        self._cond.notify_all()
                    raise
        try:
            yield
        finally:
            with self._cond:
                self._active = max(0, self._active - 1)
                self._cond.notify_all()


GATE = PriorityGate()


def queue_status():
    return GATE.status()


def available():
    return (bool(api_keys()) and bool(shutil.which("node"))
            and (RUNNER.parent / "node_modules" / "@tencent-ai" / "agent-sdk" / "package.json").is_file())


@contextmanager
def runner_environment(key):
    """The parent owns a fresh temp root until the SDK and its child have exited."""
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(
        ("WORKBUDDY_", "CODEBUDDY_", "DEEPSEEK_", "ANTHROPIC_", "OPENAI_", "MARKUSH_"))}
    with tempfile.TemporaryDirectory(prefix="markush-sdk-", ignore_cleanup_errors=True) as directory:
        env.update(MARKUSH_STAGE1_SDK_KEY=key, CBC_CLI_EXIT_GRACE_MS="450",
                   TMP=directory, TEMP=directory, TMPDIR=directory)
        yield env


def _run_once(node, key, requested, prompt, system_prompt, timeout, images, thinking):
    # The shell and the process command line never contain credentials or structures.
    payload = {"prompt": prompt, "systemPrompt": system_prompt, "model": requested}
    if images:
        payload["images"] = images
    if thinking:
        payload["thinking"] = thinking
    try:
        with runner_environment(key) as env:
            reply = subprocess.run(
                [node, str(RUNNER)], input=json.dumps(payload, ensure_ascii=False),
                cwd=RUNNER.parent, env=env, text=True, encoding="utf-8", errors="replace",
                capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False, timeout=timeout,
            )
    except subprocess.TimeoutExpired:
        raise WorkBuddySDKError("WorkBuddy 模型调用超时，请稍后重试。") from None
    except OSError:
        raise WorkBuddySDKError("WorkBuddy 本地运行组件无法启动，请检查服务环境。") from None
    if reply.returncode != 0:
        return None, "WorkBuddy 未能完成模型调用，请检查服务或额度后再试。"
    try:
        data = json.loads(reply.stdout)
    except ValueError:
        return None, "WorkBuddy 返回了无法解析的响应。"
    if not isinstance(data, dict) or data.get("model") != requested:
        return None, "WorkBuddy 未按约定模型返回结果。"
    output = data.get("output")
    if not isinstance(output, str) or not output.strip():
        return None, "WorkBuddy 未返回可用的内容。"
    fields = ("model", "seconds", "usage", "bootstrap_ms", "first_event_ms", "assistant_ms")
    return (output, {name: data[name] for name in fields if name in data}), None


def complete(
    prompt,
    system_prompt=SYSTEM,
    timeout=240,
    model=None,
    *,
    images=None,
    thinking=None,
    priority=PRIORITY_INTERACTIVE,
    retries=1,
    on_wait=None,
    deadline=None,
):
    node = shutil.which("node")
    keys = api_keys()
    requested = model or MODEL
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", requested):
        raise WorkBuddySDKError("模型名称格式有误。")
    if not available():
        raise WorkBuddySDKError("WorkBuddy 模型依赖或访问密钥尚未配置。")
    attempts = max(1, 1 + int(retries))
    last_error = "WorkBuddy 未能完成模型调用，请检查服务或额度后再试。"
    queue_seconds = 0
    for attempt in range(attempts):
        key = _next_key(keys)
        queued = time.monotonic()
        with GATE.slot(priority=priority, on_wait=on_wait if attempt == 0 else None, deadline=deadline):
            queue_seconds += time.monotonic()-queued
            remaining = timeout if deadline is None else min(timeout, deadline-time.monotonic())
            if remaining <= 0:
                raise WorkBuddySDKError("模型调用超时。")
            result, error = _run_once(node, key, requested, prompt, system_prompt, remaining, images, thinking)
        if result is not None:
            return result[0], {**result[1], "queue_ms":round(1000*queue_seconds)}
        last_error = error or last_error
        if attempt + 1 < attempts:
            time.sleep(1.5 + random.uniform(0.2, 1.0))
    raise WorkBuddySDKError(last_error)


def parse_json(text):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise WorkBuddySDKError("WorkBuddy 未返回 JSON 建议。") from None
        try:
            return json.loads(cleaned[start:end + 1])
        except ValueError:
            raise WorkBuddySDKError("WorkBuddy 返回的 JSON 无法解析。") from None
