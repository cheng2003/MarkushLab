"""Compare local, direct-model, and model-assisted Markush on fixed synthetic inputs."""
import argparse
import csv
import io
import json
import os
import random
from pathlib import Path
from time import perf_counter

import httpx
from pydantic import TypeAdapter, ValidationError
from rdkit import Chem, rdBase

from markush.chemistry import atom_variable_count, coverage, decompose, import_csv, molecule, propose
from markush.contracts import Candidate, Group
from scripts.stage1_bridge_benchmark import PANELS as BRIDGE_PANELS, source_case
from scripts.stage1_local_eval import CASES, ask
from scripts.stage1_mixed_benchmark import PANELS as MIXED_PANELS, panel


def numbered_rows(compounds):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(("id", "SMILES"))
    writer.writerows(compounds)
    return import_csv(buffer.getvalue().encode())


def blind_numbering(rows):
    shuffled = list(rows)
    random.Random(71).shuffle(shuffled)
    ids = {row["id"]: str(index) for index, row in enumerate(shuffled, 1)}
    renamed = numbered_rows((ids[row["id"]], row["raw"]) for row in shuffled)
    assert not any(row["problems"] for row in renamed)
    return renamed, ids


def fixtures():
    # Generated entirely from the benchmark sources in this repository.
    pyridine = numbered_rows((str(index), smiles) for index, smiles in enumerate(CASES[0]["molecules"], 1))
    aza = numbered_rows((str(index), smiles) for index, smiles in enumerate((
        "COc1cc2oc(NC)nc2cc1", "COc1cc2oc(NCC)nc2cc1", "CCOc1cc2oc(NCC)nc2cc1",
        "COc1nc2oc(NC)nc2cc1", "CCOc1nc2oc(N)nc2cc1", "COc1nc2oc(N)nc2cc1",
    ), 1))
    _, bridge_core, scenario = BRIDGE_PANELS["development"][0]
    bridge = import_csv(source_case(bridge_core, scenario, "development"))
    mixed = import_csv(panel(MIXED_PANELS["development"]["pyridine"], index=0, split="development"))
    for name, raw, families, required in (
            ("R 位联动", pyridine, (tuple(row["id"] for row in pyridine),), None),
            ("芳环 CH 或 N", aza, (tuple(row["id"] for row in aza),), "x1"),
            ("固定双环和可变连接链", bridge,
             (tuple(row["id"] for row in bridge if row["id"].startswith("A")),), "linker"),
            ("混合的两个系列", mixed,
             tuple(tuple(row["id"] for row in mixed if row["id"].startswith(prefix)) for prefix in "AB"), None)):
        rows, ids = blind_numbering(raw)
        expected = {frozenset(ids[number] for number in family) for family in families}
        used = set().union(*expected)
        expected.update(frozenset([row["id"]]) for row in rows if row["id"] not in used)
        yield name, rows, expected, required


def program_groups(rows):
    return [group for candidate in propose(rows) for group in candidate["groups"]]


def summary(rows, groups, expected, required):
    result = coverage(rows, groups)
    assignments = {frozenset(group["assignments"]): group for group in groups}
    grouping = set(assignments) == expected
    representation = True
    for family in expected:
        if len(family) == 1 or not required:
            continue
        group = assignments.get(family, {})
        core = molecule(group.get("core"))
        if required == "x1":
            representation &= atom_variable_count(group) == 1
        elif required == "linker":
            representation &= bool(core and len(Chem.GetMolFrags(core)) == 2)
    return {"exact": result["exact"], "expected_grouping": grouping,
            "target_representation": bool(representation), "passed": result["exact"] and grouping and representation,
            "groups": len(groups), "verified": len(result["verified_ids"]),
            "missing_ids": result["missing_ids"], "extra_count": len(result["extras"]),
            "issue_count": len(result["issues"])}


def parse(response, schema, limit):
    values = response.get("value")
    if not response["schema_ok"] or not values or len(values) > limit:
        return None
    try:
        return [item.model_dump() for item in TypeAdapter(list[schema]).validate_python(values)]
    except ValidationError:
        return None


def hybrid_groups(rows, candidates, baseline):
    if not candidates:
        return baseline, False, 0
    by_id = {row["id"]: row for row in rows}
    seen, groups = set(), []
    model_scaffolds = 0
    for candidate in candidates:
        numbers = candidate["input_ids"]
        ids = set(numbers or ())
        if not ids or len(ids) != len(numbers) or ids & seen or not ids <= by_id.keys():
            return baseline, False, 0
        selected = [by_id[number] for number in numbers]
        local = program_groups(selected)
        try:
            proposed = decompose(selected, candidate["core"])["groups"]
        except (ValueError, RuntimeError):
            proposed = []
        valid_model = len(proposed) == 1 and coverage(selected, proposed)["exact"]
        valid_local = len(local) == 1 and coverage(selected, local)["exact"]
        if not valid_model and not valid_local:
            return baseline, False, 0
        if valid_model and not (valid_local and (
                atom_variable_count(local[0]) or
                molecule(local[0]["core"]).GetNumHeavyAtoms() > molecule(proposed[0]["core"]).GetNumHeavyAtoms())):
            group, = proposed
            model_scaffolds += 1
        else:
            group, = local
        groups.append({**group, "name": f"Candidate {len(groups) + 1}"})
        seen.update(ids)
    if seen != by_id.keys() or not coverage(rows, groups)["exact"]:
        return baseline, False, 0
    return groups, True, model_scaffolds


COMMON_PROMPT = """下面只含独立生成的合成 SMILES。提取有实质共同骨架的 Markush 系列，把不相干的分子分别单列。
保留固定结构的连接和立体信息。所有输入编号都应只归入一个系列。
图中连接位使用 [*:1]、[*:2] 等。若两个固定环通过变化的链相连，可以用点号分开两段固定骨架。"""

DIRECT_PROMPT = """\n请直接给完整规则，只输出 JSON。例：
{"groups":[{"name":"series 1","core":"[*:1]c1ccccc1","assignments":{"1":["C[*:1]"]},"combinations":null}]}
assignments 的键是原编号，值是一组实际出现的片段。combinations 为 null，使用已列的整组取值。
跨两个 R 位的桥接片段要同时带两个连接编号。固定的单个分子用完整 SMILES 作 core，映射到 []。
若同一个芳环位置取 CH 或 N，把该位置写为 [cH:1]、添加 "x_sites":1，给每组加入 "X1=CH" 或 "X1=N"。"""

HYBRID_PROMPT = """\n只提供系列和候选骨架，由本机程序重新拆分和逐条核对，勿输出片段。
只输出 JSON，例如 {"proposals":[{"core":"[*:1]c1ccccc1","input_ids":["1"]}]}。
涉及 CH 或 N 的原子变量时任选一种实际骨架作为候选，程序会在该组独立检查原子变化。"""


def evaluate(client, model, *, thinking_probe=False):
    reports = []
    for name, rows, expected, required in fixtures():
        if thinking_probe and not required:
            continue
        context = COMMON_PROMPT + "\n" + "\n".join(f"{row['id']},{row['raw']}" for row in rows)
        prompt = context + DIRECT_PROMPT
        if thinking_probe:
            prompt += "\ngroups 内只允许示例中的字段以及可选的 x_sites，禁止其他字段。"
            direct = ask(client, model, prompt, "groups", {"type": "array"},
                         max_tokens=6000, reasoning_effort="high")
            direct_groups = parse(direct, Group, len(rows))
            with rdBase.BlockLogs():
                result = summary(rows, direct_groups or [], expected, required)
            result.update(schema_ok=direct_groups is not None, api=direct)
            reports.append({"case": name, "rows": len(rows), "direct": result})
            print(f"{name} | {len(rows)} 条 | 思考模式直接回拼 {result['verified']}/{len(rows)}", flush=True)
            continue
        with rdBase.BlockLogs():
            start = perf_counter()
            base = program_groups(rows)
            base_result = summary(rows, base, expected, required)
            base_result["seconds"] = round(perf_counter() - start, 3)
        direct = ask(client, model, prompt, "groups", {"type": "array"}, max_tokens=3500)
        assisted = ask(client, model, context + HYBRID_PROMPT, "proposals", {"type": "array"}, max_tokens=1600)
        direct_groups = parse(direct, Group, len(rows))
        candidates = parse(assisted, Candidate, len(rows))
        with rdBase.BlockLogs():
            direct_result = summary(rows, direct_groups or [], expected, required)
            hybrid, model_grouping, model_scaffolds = hybrid_groups(rows, candidates, base)
            hybrid_result = summary(rows, hybrid, expected, required)
        direct_result.update(schema_ok=direct_groups is not None, api=direct)
        hybrid_result.update(model_grouping=model_grouping, model_scaffolds=model_scaffolds, api=assisted)
        reports.append({"case": name, "rows": len(rows), "rdkit": base_result,
                        "direct": direct_result, "hybrid": hybrid_result})
        print(f"{name} | {len(rows)} 条 | RDKit {base_result['passed']} | "
              f"直接 {direct_result['verified']}/{len(rows)} | 结合 {hybrid_result['passed']}", flush=True)
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("deepseek-flash",), default="deepseek-flash")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--thinking-probe", action="store_true", help="Repeat only the direct X1 and linker cases")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("输出文件已存在。")
    token = os.environ.pop("DEEPSEEK_API_KEY", "").strip()
    if not token:
        parser.error("当前实验进程没有 DeepSeek 凭据。")
    with httpx.Client(base_url="https://api.deepseek.com", headers={"Authorization": f"Bearer {token}"},
                      timeout=90 if args.thinking_probe else 45, trust_env=False) as client:
        cases = evaluate(client, args.model, thinking_probe=args.thinking_probe)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump({"synthetic": True, "model": args.model,
                   "thinking": "high" if args.thinking_probe else "disabled", "cases": cases},
                  output, ensure_ascii=False, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
