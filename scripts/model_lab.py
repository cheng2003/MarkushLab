"""Benchmark an already approved, local-only Ollama instance with synthetic data."""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

import httpx

from markush.contracts import Suggestion

MODEL_CHOICES = ("qwen3:1.7b", "qwen3:4b-instruct")
CASES = [
    {
        "id": "scaffold", "question": "优先推荐能把 2 位和 4 位分别作为 R 位的骨架。"
        "C1 是保留吡啶环并在 2、4 位设 R 位；C2 将 4 位碳链的一部分固定在骨架。"
        "输入 1 为 2-F/4-Me、2 为 2-F/4-Et、3 为 2-Cl/4-Me。返回推荐候选编号。",
        "candidate": "C1", "evidence": [], "claim": None,
    },
    {
        "id": "layering", "question": "按案例 CASE-1 采用宽母项和较窄优选项。"
        "本案 SUPPORT-1 仅记载氟与氯两种选择，较窄项仅氟。指出 C2 如何依附 C1，引用 CASE-1 和 SUPPORT-1。",
        "candidate": None, "evidence": ["CASE-1", "SUPPORT-1"], "claim": "C2",
    },
    {
        "id": "prior_art", "question": "草稿 C1 含氯/乙基组合。指定材料 PRIOR-1 的实施例 2 明确记载相同结构；"
        "PRIOR-2 仅讨论另一个系列。定位需要核查的条款，引用明确命中的证据，不作新颖性结论。",
        "candidate": None, "evidence": ["PRIOR-1"], "claim": "C1",
    },
]
SCHEMA = {
    "type": "object", "required": ["suggestions"], "additionalProperties": False,
    "properties": {"suggestions": {"type": "array", "minItems": 1, "maxItems": 3, "items": Suggestion.model_json_schema()}},
}


def peak_memory():
    if os.name != "nt":
        return []
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "Get-Process -Name 'ollama*' -ErrorAction SilentlyContinue | "
             "Select-Object ProcessName,Id,PeakWorkingSet64 | ConvertTo-Json -Compress"],
            capture_output=True, text=True, check=False, timeout=8,
        )
        return json.loads(result.stdout) if result.stdout.strip() else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def measure(client, model, case):
    start = time.perf_counter()
    result = {"case": case["id"], "schema_ok": False, "expected_anchors": False}
    try:
        payload = {
            "model": model, "stream": False, "think": False, "format": SCHEMA,
            "messages": [{"role": "system", "content": "你在处理合成测试资料。返回 suggestions JSON，每条含 severity、text、evidence_ids，以及已知的 candidate_id 或 claim_id。"},
                         {"role": "user", "content": case["question"]}],
            "options": {"num_ctx": 2048, "temperature": 0, "num_predict": 384}, "keep_alive": "1m",
        }
        response = client.post("/api/chat", json=payload)
        response.raise_for_status()
        data = response.json()
        items = [Suggestion.model_validate(item) for item in json.loads(data["message"]["content"])["suggestions"]]
        result["schema_ok"] = 1 <= len(items) <= 3
        result["expected_anchors"] = bool(items) and all(set(item.evidence_ids) <= set(case["evidence"]) for item in items) and any(
            (not case["candidate"] or item.candidate_id == case["candidate"]) and
            (not case["claim"] or item.claim_id == case["claim"]) and set(case["evidence"]) <= set(item.evidence_ids)
            for item in items)
        result["suggestions"] = [item.model_dump() for item in items]
        result["prompt_tokens"] = data.get("prompt_eval_count")
        result["output_tokens"] = data.get("eval_count")
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        result["error"] = type(exc).__name__
    result["wall_seconds"] = round(time.perf_counter() - start, 3)
    result["ollama_process_lifetime_peak_bytes"] = peak_memory()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODEL_CHOICES, default=MODEL_CHOICES[0])
    parser.add_argument("--repeats", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if os.environ.get("MARKUSH_ENABLE_LOCAL_MODEL_LAB") != "1":
        parser.error("本地推理获准后设置 MARKUSH_ENABLE_LOCAL_MODEL_LAB=1。")
    with httpx.Client(base_url="http://127.0.0.1:11434", timeout=120, trust_env=False) as client:
        trials = [measure(client, args.model, case) for _ in range(args.repeats) for case in CASES]
    report = {"model": args.model, "context": 2048, "synthetic": True, "trials": trials,
              "schema_passed": sum(row["schema_ok"] for row in trials),
              "anchors_passed": sum(row["expected_anchors"] for row in trials)}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as output:
            output.write(text + "\n")
    else:
        print(text)
    return 0 if report["schema_passed"] == len(trials) else 1


if __name__ == "__main__":
    raise SystemExit(main())

