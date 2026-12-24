"""Run the fixed synthetic Stage 1 benchmark against llama.cpp or DeepSeek."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

from markush.chemistry import coverage, decompose, import_csv, propose
from scripts.diagnostics.scaffolds import evaluate

CASES = (
    {
        "id": "pyridine_r_sites",
        "molecules": ("Fc1nccc(C)c1", "Fc1nccc(CC)c1", "Clc1nccc(C)c1"),
        "constraint": "保留共同的吡啶环。把卤素和甲基／乙基分别当作完整取代基。",
        "reference": "[*:1]c1nccc([*:2])c1",
        "alternatives": ("c1cc(C[*:2])cc([*:1])n1", "[*:1]c1ccc([*:2])cc1"),
    },
    {
        "id": "two_point_bridge",
        "molecules": ("c1ccc2c(c1)OCO2", "COc1ccccc1OC"),
        "constraint": "保留苯环，允许一段桥连片段同时连接两个位点。为两条输入选用同一套骨架。",
        "reference": "[*:1]c1ccccc1[*:2]",
        "alternatives": ("[*:1]c1ccc([*:2])cc1", "[*:1]c1ccccc1"),
    },
    {
        "id": "fluorine_anchored_ring",
        "molecules": ("Fc1ccc(-c2ccc(Cl)cc2)cc1", "Fc1ccc(-c2ccncc2)cc1"),
        "constraint": "将直接连 F 的苯环保留为固定骨架，把另一整只环当作一个取代基。",
        "reference": "Fc1ccc([*:1])cc1",
        "alternatives": ("c1ccccc1", "Clc1ccc([*:1])cc1"),
    },
)


def verify(records, gold, core):
    if not core:
        return {"parsed": False, "matching_skeleton_and_sites": 0, "exact": False}
    try:
        result = decompose(records, core)
        trial = evaluate(records, gold, {"groups": result["groups"], "review_seconds": None})
        return {"parsed": True, "matching_skeleton_and_sites": trial["matching_skeleton_and_sites"],
                "exact": trial["exact"], "pending": [entry["id"] for entry in result["pending"]]}
    except (ValueError, RuntimeError):
        return {"parsed": False, "matching_skeleton_and_sites": 0, "exact": False}


def ask(client, model, prompt, field, value_schema, *, max_tokens=128, reasoning_effort=None):
    deepseek = client.base_url.host == "api.deepseek.com"
    if deepseek:
        path = "/chat/completions"
        options = {"thinking": {"type": "enabled" if reasoning_effort else "disabled"},
                   "response_format": {"type": "json_object"}}
        if reasoning_effort:
            options["reasoning_effort"] = reasoning_effort
    else:
        path = "/v1/chat/completions"
        schema = {"type": "object", "properties": {field: value_schema},
                  "required": [field], "additionalProperties": False}
        options = {"seed": 42, "chat_template_kwargs": {"enable_thinking": False},
                   "response_format": {"type": "json_schema", "json_schema": {"name": "scaffold", "schema": schema}}}
    start = perf_counter()
    result = {"schema_ok": False, "value": None}
    try:
        response = client.post(path, json={
            "model": model, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": "你在处理合成分子。根据结构与撰写目标给一个骨架建议。按要求输出 JSON。"},
                         {"role": "user", "content": prompt}],
            **options,
        })
        response.raise_for_status()
        data = response.json()
        result["usage"] = data.get("usage")
        result["timings"] = {k: v for k, v in data.get("timings", {}).items()
                             if k in {"predicted_per_second", "predicted_ms", "prompt_ms"}}
        choice = data["choices"][0]
        result["finish_reason"] = choice.get("finish_reason")
        obj = json.loads(choice["message"]["content"])
        value = obj[field]
        if "enum" in value_schema:
            valid_value = value in value_schema["enum"]
        elif value_schema["type"] == "array":
            valid_value = isinstance(value, list)
        elif value_schema["type"] == "object":
            valid_value = isinstance(value, dict)
        else:
            valid_value = value is None or isinstance(value, str)
        result["schema_ok"] = set(obj) == {field} and valid_value
        if result["schema_ok"]:
            result["value"] = value
    except httpx.HTTPError as exc:
        if deepseek:
            detail = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            raise SystemExit(f"DeepSeek benchmark stopped: {detail}.") from None
        result["error"] = type(exc).__name__
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        result["error"] = type(exc).__name__
    result["wall_seconds"] = round(perf_counter() - start, 3)
    return result


def rank_candidates(client, model, records, gold, context, choices, reference):
    ranked = []
    for position in range(min(len(choices), 2)):
        ordered = choices[position:] + choices[:position]
        candidates = {f"C{index}": core for index, core in enumerate(ordered, 1)}
        prompt = (context + "\n按目标选一个候选的编号。请返回恰好一个 JSON 对象，格式如 "
                  '{"candidate":"C1"}。candidate 必须是下面给出的编号之一。\n' + "\n".join(
                      f"{key} {core}" for key, core in candidates.items()))
        trial = ask(client, model, prompt, "candidate", {"type": "string", "enum": list(candidates)})
        trial["reference_id"] = next((key for key, core in candidates.items() if core == reference), None)
        trial["core"] = candidates.get(trial["value"])
        trial["verification"] = verify(records, gold, trial["core"])
        ranked.append(trial)
    return ranked


def evaluate_case(client, model, case):
    compounds = list(enumerate(case["molecules"], 1))
    rows = import_csv(("no.,SMILES\n" + "".join(f"{number},{smiles}\n" for number, smiles in compounds)).encode())
    gold = decompose(rows, case["reference"])["groups"]
    if not coverage(rows, gold)["exact"]:
        raise ValueError("测试参考通式需要先通过逐编号回拼。")
    proposals = propose(rows)
    baseline = [group for candidate in proposals for group in candidate["groups"]]
    base = evaluate(rows, gold, {"groups": baseline, "review_seconds": None})
    program_options = [option for candidate in proposals for option in candidate.get("alternatives", [])]
    alternative_matches = [evaluate(rows, gold, {"groups": option["groups"], "review_seconds": None})
                           for option in program_options]
    context = "\n".join(f"编号 {number}：{smiles}" for number, smiles in compounds) + "\n目标：" + case["constraint"]
    choices = [case["alternatives"][0], case["reference"], case["alternatives"][1]]
    ranked = rank_candidates(client, model, rows, gold, context, choices, case["reference"])
    viable = [core for core in choices if verify(rows, gold, core)["exact"]]
    screened = {
        "viable_candidates": len(viable),
        "unique_core": viable[0] if len(viable) == 1 else None,
        "ranked": rank_candidates(client, model, rows, gold, context, viable, case["reference"])
                  if len(viable) > 1 else [],
    }
    prompt = (context + "\n直接提出一个带 R 位的骨架 SMILES，R 位写作 [*:1]、[*:2]。"
              "只返回 core 字段。无法确定时 core 返回 null。")
    generated = ask(client, model, prompt, "core", {"type": ["string", "null"]})
    generated["verification"] = verify(rows, gold, generated["value"])
    return {"id": case["id"], "molecule_count": len(rows), "reference": case["reference"],
            "baseline": base, "program_alternatives": alternative_matches,
            "ranked": ranked, "screened": screened, "generated": generated}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18089)
    parser.add_argument("--deepseek", action="store_true", help="Send the fixed synthetic benchmark to the DeepSeek API.")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("输出文件已存在，请选择新的实验记录路径。")
    headers = {}
    if args.deepseek:
        secret = os.environ.pop("DEEPSEEK_API_KEY", "").strip()
        if not secret:
            parser.error("DEEPSEEK_API_KEY is required in the benchmark process.")
        headers["Authorization"] = f"Bearer {secret}"
    base_url = "https://api.deepseek.com" if args.deepseek else f"http://127.0.0.1:{args.port}"
    with httpx.Client(base_url=base_url, headers=headers, timeout=40 if args.deepseek else 100, trust_env=False) as client:
        if args.deepseek:
            model = "deepseek-flash"
        else:
            response = client.get("/v1/models")
            response.raise_for_status()
            model = response.json()["data"][0]["id"]
        cases = [evaluate_case(client, model, case) for case in CASES]
    ranked = [trial for case in cases for trial in case["ranked"]]
    generated = [case["generated"] for case in cases]
    unique = [case for case in cases if case["screened"]["unique_core"]]
    screened = [trial for case in cases for trial in case["screened"]["ranked"]]
    summary = {"ranking_trials": len(ranked), "ranking_correct": sum(row["value"] == row["reference_id"] for row in ranked),
               "ranking_exact_roundtrip": sum(row["verification"]["exact"] for row in ranked),
               "rdkit_unique_cases": len(unique),
               "rdkit_unique_correct": sum(case["screened"]["unique_core"] == case["reference"] for case in unique),
               "screened_ranking_trials": len(screened),
               "screened_ranking_correct": sum(row["value"] is not None and row["value"] == row["reference_id"] for row in screened),
               "screened_ranking_exact": sum(row["verification"]["exact"] for row in screened),
               "generation_trials": len(generated), "generation_exact_roundtrip": sum(row["verification"]["exact"] for row in generated),
               "generation_matching_all_sites": sum(case["generated"]["verification"]["matching_skeleton_and_sites"] == case["molecule_count"]
                                                    for case in cases),
               "format_passed": sum(row["schema_ok"] for row in ranked + generated + screened),
               "ranking_median_seconds": round(median(row["wall_seconds"] for row in ranked), 3),
               "generation_median_seconds": round(median(row["wall_seconds"] for row in generated), 3)}
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump({"synthetic": True, "model": model, "summary": summary, "cases": cases}, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
