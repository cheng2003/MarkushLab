"""WorkBuddy one-shot JSON completion through the CodeBuddy SDK (key only, no tenant ids)."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

MODEL = "deepseek-v4.1-flash"
RUNNER = Path(__file__).resolve().parents[1] / "integrations" / "codebuddy-stage1" / "query.mjs"
SYSTEM = "Return one short JSON object that follows the supplied prompt. Do not call tools."


class WorkBuddySDKError(Exception):
    pass


def available():
    return (bool(os.environ.get("WORKBUDDY_API_KEY", "").strip()) and bool(shutil.which("node"))
            and (RUNNER.parent / "node_modules" / "@tencent-ai" / "agent-sdk" / "package.json").is_file())


def complete(prompt, system_prompt=SYSTEM, timeout=240, model=None, *, images=None, thinking=None):
    node = shutil.which("node")
    key = os.environ.get("WORKBUDDY_API_KEY", "").strip()
    requested = model or MODEL
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", requested):
        raise WorkBuddySDKError("模型名称格式有误。")
    if not available():
        raise WorkBuddySDKError("WorkBuddy 模型依赖或访问密钥尚未配置。")
    # The shell and the process command line never contain credentials or structures.
    env = {name: value for name, value in os.environ.items()
           if not name.upper().startswith(("WORKBUDDY_", "CODEBUDDY_", "DEEPSEEK_", "ANTHROPIC_", "OPENAI_"))}
    env["MARKUSH_STAGE1_SDK_KEY"] = key
    try:
        payload = {"prompt": prompt, "systemPrompt": system_prompt, "model": requested}
        if images:
            payload["images"] = images
        if thinking:
            payload["thinking"] = thinking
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
        raise WorkBuddySDKError("WorkBuddy 未能完成模型调用，请检查服务或额度后再试。")
    try:
        payload = json.loads(reply.stdout)
    except ValueError:
        raise WorkBuddySDKError("WorkBuddy 返回了无法解析的响应。") from None
    if not isinstance(payload, dict) or payload.get("model") != requested:
        raise WorkBuddySDKError("WorkBuddy 未按约定模型返回结果。")
    output = payload.get("output")
    if not isinstance(output, str) or not output.strip():
        raise WorkBuddySDKError("WorkBuddy 未返回可用的内容。")
    return output, {name: payload[name] for name in ("model", "seconds", "usage") if name in payload}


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
