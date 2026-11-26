import json
import os
from time import monotonic

import httpx

from .chemistry import atom_variable_count, coverage, import_csv, labels, molecule


DEMO_CSV = b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n"
FLASH = "deepseek-flash"
FLASH_LABEL = "DeepSeek-V4.1-Flash-1017"


def verified_options(records, candidate):
    expected = set(candidate["input_ids"])
    rows = [row for row in records if row["id"] in expected and not row["problems"]]
    options = []
    for item in (candidate, *candidate.get("alternatives", ())):
        groups = item["groups"]
        if len(groups) != 1 or set(groups[0]["assignments"]) != expected:
            continue
        check = coverage(rows, groups)
        if not check["exact"] or set(check["verified_ids"]) != expected:
            continue
        group, = groups
        combinations = group.get("combinations")
        if combinations is None:
            combinations = group["assignments"].values()
        core = molecule(group["core"])
        x_sites = atom_variable_count(group)
        options.append({"candidate": item["id"], "core": group["core"], "x_sites": x_sites,
                        "r_sites": len(labels(core)), "fixed_heavy_atoms": core.GetNumHeavyAtoms() - x_sites,
                        "observed_combinations": sorted({tuple(sorted(parts)) for parts in combinations})})
    return options


def checked_recommendation(value, allowed_ids):
    if not isinstance(value, dict) or set(value) != {"candidate", "reason"}:
        return None
    candidate, reason = value["candidate"], value["reason"]
    if not isinstance(candidate, str) or candidate not in allowed_ids:
        return None
    if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 300:
        return None
    return {"candidate": candidate, "reason": reason.strip()}


def compare_demo(records, candidates, progress):
    result = {"status": "unavailable", "label": FLASH_LABEL, "recommendations": []}
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key or records != import_csv(DEMO_CSV):
        return result

    result["status"] = "no_alternatives"
    deadline = monotonic() + 30
    with httpx.Client(headers={"Authorization": f"Bearer {key}"}, trust_env=False, follow_redirects=False) as client:
        for candidate in candidates:
            if not candidate.get("alternatives"):
                continue
            options = verified_options(records, candidate)
            if len(options) < 2:
                continue
            progress(f"{FLASH_LABEL} 正在比较已核算候选")
            remaining = deadline - monotonic()
            if remaining <= 0:
                result["status"] = "failed"
                break
            try:
                recommendation = request_recommendation(client, options, min(12, remaining))
            except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError, IndexError):
                result["status"] = "failed"
                break
            if not recommendation:
                result["status"] = "invalid"
                continue
            result["recommendations"].append({"series": candidate["id"], **recommendation})
            if result["status"] == "no_alternatives":
                result["status"] = "done"
    return result


def request_recommendation(client, options, timeout):
    prompt = (
        "以下 Markush 候选的已列整组组合都经过 RDKit 回拼，覆盖相同的结构。比较固定骨架与 X 位、R 位表达。"
        "fixed_heavy_atoms 是 RDKit 核算的固定骨架重原子数。保留共同环系，在变量位数量相近时，"
        "优先用完整的取代基或官能团表达实际变化。用一句中文说明所选方案在固定骨架或取值写法上的优点。"
        "仅推荐已有的候选编号，勿新增结构、组合或推断专利范围。"
        '仅输出 JSON，格式为 {"candidate":"已有编号","reason":"简述理由"}。\n'
        + json.dumps(options, ensure_ascii=False)
    )
    body = {"model": FLASH, "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": 512,
            "messages": [{"role": "user", "content": prompt}], "response_format": {"type": "json_object"}}
    response = client.post("https://api.deepseek.com/chat/completions", json=body, timeout=timeout)
    response.raise_for_status()
    choice = response.json()["choices"][0]
    if choice.get("finish_reason") != "stop":
        return None
    value = json.loads(choice["message"]["content"])
    return checked_recommendation(value, {option["candidate"] for option in options})
