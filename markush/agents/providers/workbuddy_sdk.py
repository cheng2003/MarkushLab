"""Bounded WorkBuddy SDK calls and single-use Stage 1 pre-initialization."""
import atexit
from contextlib import closing, contextmanager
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

from markush.infrastructure import ai_preview
from markush.agents.model_policy import check_delivery, effective_deadline, local_only
from .workbuddy_process import Runner

MODEL = "deepseek-v4.1-flash"
RUNNER = Path(__file__).resolve().parents[3] / "integrations" / "codebuddy-stage1" / "query.mjs"
SYSTEM = "Return one short JSON object that follows the supplied prompt. Do not call tools."

PRIORITY_INTERACTIVE = 0
PRIORITY_USER_JOB = 1
PRIORITY_BACKGROUND = 2
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_TIMEOUT = 240
_KEY_LOCK = threading.Lock()
_KEY_INDEX = 0


class WorkBuddySDKError(Exception):
    pass


def api_keys():
    if local_only():
        return []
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
        ai_preview.checkpoint()
        notified_wait = False
        token = None
        with self._cond:
            if deadline is not None and time.monotonic() >= deadline:
                raise WorkBuddySDKError("等待模型通道超时。")
            limit = max_concurrency()
            if self._active < limit and not self._waiters:
                self._active += 1
            else:
                ai_preview.set_stage("queued")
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
                        ai_preview.checkpoint()
                        if deadline is not None and time.monotonic() >= deadline:
                            raise WorkBuddySDKError("等待模型通道超时。")
                        limit = max_concurrency()
                        if self._active < limit and self._waiters and self._waiters[0] == token:
                            heapq.heappop(self._waiters)
                            self._active += 1
                            break
                        self._cond.wait(timeout=0.1 if deadline is None else min(0.1, deadline-time.monotonic()))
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


# A warm slot is an unused CLI, never an idle conversation. The only permitted
# configuration is one of four fixed Stage 1 profiles. No request content,
# tenant identifiers, accounting records or user context enter this pool.
SESSION_RUNNER = RUNNER.with_name("chain-session.mjs")
PROFILES = {"chain", "standard", "layout", "image"}
_IDLE_SECONDS = 90
_IDLE_LOCK = threading.Lock()
_IDLE = {}
_LAST_START = {}


def _enabled():
    return os.environ.get("MARKUSH_WORKBUDDY_PREWARM", "1").strip().lower() not in ("0", "false", "off")


def _spawn(key, profile):
    if local_only():
        raise WorkBuddySDKError("纯本地模式已关闭外部模型。")
    return Runner(shutil.which("node") or "node", SESSION_RUNNER, runner_environment(key), MODEL, profile)


def _expire(profile, runner):
    with _IDLE_LOCK:
        item = _IDLE.get(profile)
        if not item or item[1] is not runner:
            return
        del _IDLE[profile]
    runner.close()


def close_idle():
    with _IDLE_LOCK:
        items = list(_IDLE.values())
        _IDLE.clear()
        _LAST_START.clear()
    for _, runner, timer in items:
        timer.cancel()
        runner.close()


atexit.register(close_idle)


def prepare(profile):
    """Start a blank handshake only on UI intent, never in a recurring loop."""
    if profile not in PROFILES or not _enabled() or not available() or not SESSION_RUNNER.is_file():
        return False
    status = queue_status()
    if status["waiting"] or status["active"] >= status["max_concurrency"]:
        return False
    keys = api_keys()
    if not keys:
        return False
    with _KEY_LOCK:
        key = keys[_KEY_INDEX % len(keys)]
    with _IDLE_LOCK:
        if profile in _IDLE:
            return True
        if (len(_IDLE) >= min(2, status["max_concurrency"]-status["active"])
                or time.monotonic()-_LAST_START.get(profile, -10) < 3):
            return False
        _LAST_START[profile] = time.monotonic()
        try:
            runner = _spawn(key, profile)
        except (OSError, RuntimeError):
            return False
        timer = threading.Timer(_IDLE_SECONDS, _expire, (profile, runner))
        timer.daemon = True
        _IDLE[profile] = (key, runner, timer)
        timer.start()
        return True


class TaskSession:
    """Own one private runner from checkout until the last turn or cancellation."""
    def __init__(self, key, profile):
        self.profile, self.key = profile, key
        self.turn = 0
        with _IDLE_LOCK:
            item = _IDLE.pop(profile, None)
        self.runner = None
        if item:
            saved_key, runner, timer = item
            timer.cancel()
            if (_enabled() and saved_key == key and runner.process.poll() is None
                    and time.monotonic()-runner.created < _IDLE_SECONDS):
                self.runner = runner
            else:
                runner.close()
        self.prepared = self.runner is not None
        if not self.runner:
            self.runner = _spawn(key, profile)

    def close(self):
        self.runner.close()

    def request(self, prompt, images, end, *, before_send=None):
        if local_only():
            raise WorkBuddySDKError("纯本地模式已关闭外部模型。")
        self.turn += 1
        if self.turn > (3 if self.profile == "chain" else 1):
            raise WorkBuddySDKError("已达到对话上限。")
        began = time.monotonic()
        warm = self.prepared and self.runner.ready.is_set()
        if self.turn == 1:
            try:
                self.runner.initialize(end)
            except OSError as exc:
                if not self.prepared or isinstance(exc, TimeoutError):
                    raise
                # Retry only an unused, broken handshake. The prompt has not
                # entered the pipe. Never replay a possibly delivered message.
                self.runner.close()
                ai_preview.checkpoint()
                self.runner = _spawn(self.key, self.profile)
                self.prepared = warm = False
                self.runner.initialize(end)
        wait = round(1000*(time.monotonic()-began))

        def ready_to_write():
            if local_only() or (before_send is not None and before_send() is False):
                raise WorkBuddySDKError("任务或访问权限已更新，已停止发送结构。")
            check_delivery()
            if local_only():
                raise WorkBuddySDKError("纯本地模式已关闭外部模型。")

        ready_to_write()
        reply = self.runner.exchange(prompt, images, end, ready_to_write)
        if (reply.get("model") != MODEL or type(reply.get("turn")) is not int or reply["turn"] != self.turn
                or not isinstance(reply.get("output"), str) or not reply["output"].strip()):
            raise WorkBuddySDKError("未收到当前轮次的有效回复。")
        fields = ("model", "turn", "seconds", "bootstrap_ms", "connect_ms", "initialize_ms",
                  "wait_input_ms", "send_ms", "first_event_ms", "first_delta_ms", "assistant_ms",
                  "api_ms", "model_ms")
        meta = {k:reply[k] for k in fields if k in reply}
        if isinstance(reply.get("usage"), dict):
            meta["usage"] = {k:v for k,v in reply["usage"].items() if type(v) in (float, int)}
        meta.update(prepared=self.prepared and self.turn == 1, warm=warm and self.turn == 1, init_wait_ms=wait)
        return reply["output"], meta


def _stage1_request(key, profile, prompt, images, end, *, before_send=None):
    try:
        with closing(TaskSession(key, profile)) as task:
            output, meta = task.request(prompt, images, end, before_send=before_send)
            done = time.monotonic()
        meta["close_ms"] = round(1000*(time.monotonic()-done))
        return output, meta
    except TimeoutError:
        raise WorkBuddySDKError("WorkBuddy 模型调用超时，请稍后重试。") from None
    except OSError:
        raise WorkBuddySDKError("WorkBuddy 本地运行组件未能完成请求。") from None


def _run_once(node, key, requested, prompt, system_prompt, timeout, images, thinking, before_send=None, deadline=None):
    # The shell and the process command line never contain credentials or structures.
    payload = {"prompt": prompt, "systemPrompt": system_prompt, "model": requested}
    if images:
        payload["images"] = images
    if thinking:
        payload["thinking"] = thinking
    try:
        with runner_environment(key) as env:
            data = json.dumps(payload, ensure_ascii=False)
            if before_send is not None and before_send() is False:
                raise WorkBuddySDKError("任务或访问权限已更新，已停止发送结构。")
            check_delivery()
            if local_only():
                raise WorkBuddySDKError("纯本地模式已关闭外部模型。")
            ai_preview.checkpoint()
            if deadline is not None:
                timeout = min(timeout, deadline-time.monotonic())
                if timeout <= 0:
                    raise WorkBuddySDKError("模型调用超时。")
            reply = subprocess.run(
                [node, str(RUNNER)], input=data,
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
    timeout=DEFAULT_TIMEOUT,
    model=None,
    *,
    images=None,
    thinking=None,
    priority=PRIORITY_INTERACTIVE,
    retries=1,
    on_wait=None,
    deadline=None,
    profile=None,
    before_send=None,
):
    if local_only():
        raise WorkBuddySDKError("纯本地模式已关闭外部模型。")
    deadline = effective_deadline(deadline)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    if type(timeout) not in (int, float) or not 0 < timeout < float("inf"):
        raise WorkBuddySDKError("模型调用超时必须是有限的正数。")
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
            if local_only() or (before_send is not None and before_send() is False):
                raise WorkBuddySDKError("任务或访问权限已更新，已停止发送结构。")
            check_delivery()
            remaining = timeout if deadline is None else min(timeout, deadline-time.monotonic())
            if remaining <= 0:
                raise WorkBuddySDKError("模型调用超时。")
            if profile is not None:
                expected = "Return a short JSON object from the supplied SMILES." if profile == "layout" else SYSTEM
                if (profile not in ("standard", "layout", "image") or requested != MODEL
                        or expected != system_prompt or bool(images) != (profile == "image")
                        or thinking != ("disabled" if images else None)):
                    raise WorkBuddySDKError("模型请求配置与当前通道不符。")
                output, meta = _stage1_request(key, profile, prompt, images, time.monotonic()+remaining,
                                               before_send=before_send)
                return output, {**meta, "queue_ms": round(1000*queue_seconds)}
            result, error = _run_once(node, key, requested, prompt, system_prompt, remaining, images, thinking,
                                      before_send, deadline)
        if result is not None:
            return result[0], {**result[1], "queue_ms":round(1000*queue_seconds)}
        last_error = error or last_error
        if attempt + 1 < attempts:
            delay = 1.5 + random.uniform(0.2, 1.0)
            if deadline is not None:
                delay = min(delay, deadline - time.monotonic())
            if delay > 0:
                time.sleep(delay)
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
