"""Let DeepSeek Flash compare only Stage 1 candidates already verified by RDKit."""
import argparse
import json
import os
from pathlib import Path

import httpx
from rdkit import Chem, rdBase

from markush.agents.candidate_comparison import FLASH as MODEL, checked_recommendation, verified_options as compare_options
from markush.chemistry import import_csv, molecule, propose
from scripts.stage1_local_eval import ask
from scripts.stage1_provider_comparison import fixtures


def core_signature(smiles):
    mol = molecule(smiles)
    for atom in mol.GetAtoms():
        atom.SetAtomMapNum(0)
    return Chem.MolToSmiles(mol, isomericSmiles=True)


def verified_options(rows, candidates):
    expected_ids = {row["id"] for row in rows}
    result, seen = [], set()
    for candidate in candidates:
        if set(candidate["input_ids"]) != expected_ids:
            continue
        for option in compare_options(rows, candidate):
            signature = core_signature(option["core"])
            if signature in seen:
                continue
            seen.add(signature)
            result.append({"id": option["candidate"], "core": option["core"],
                           "observed_combinations": option["observed_combinations"],
                           "verified_count": len(expected_ids), "missing": 0, "extra": 0})
    return result


def synthetic_cases():
    examples = (
        ("吡啶的烷氧基",
         ("Fc1ncc(OC)cc1", "Fc1ncc(OCC)cc1", "Clc1ncc(OC)cc1"),
         "把甲氧基和乙氧基作为完整的取代基表达，保留吡啶环。", "c1cc([*:1])ncc1[*:2]"),
        ("芳胺的固定氨基",
         ("Nc1ccc(F)cc1", "Nc1ccc(Cl)cc1", "Clc1ccc(N)cc1"),
         "把每个分子都有的氨基留在固定骨架，变量只表示卤素。", "Nc1ccc([*:1])cc1"),
        ("吲哚的末端变化",
         ("Cc1c[nH]c2ccccc12", "CCc1c[nH]c2ccccc12"),
         "在吲哚之外尽量固定两条都具有的靠环碳，使用氢和甲基表达末端变化。",
         "c1ccc2c(C[*:1])c[nH]c2c1"),
    )
    for name, structures, goal, reference in examples:
        data = "id,SMILES\n" + "".join(f"{index},{smiles}\n" for index, smiles in enumerate(structures, 1))
        yield name, import_csv(data.encode()), goal, reference
    _, rows, _, _ = next(case for case in fixtures() if case[3] == "x1")
    yield "只有一套已验证通式", rows, "保留一个芳环原子变量。", None


def compare(client):
    comparison = []
    for name, rows, goal, reference in synthetic_cases():
        with rdBase.BlockLogs():
            options = verified_options(rows, propose(rows))
            preferred = ([option["id"] for option in options
                          if core_signature(option["core"]) == core_signature(reference)]
                         if reference else [])
        trials = []
        if len(options) > 1:
            if reference and len(preferred) != 1:
                raise ValueError("程序的候选池未包含预设参考通式。")
            for ordered in (options, list(reversed(options))):
                aliases = {f"V{index}": option["id"] for index, option in enumerate(ordered, 1)}
                facts = [{"candidate": alias, "core": option["core"],
                          "observed_combinations": option["observed_combinations"],
                          "verified_count": option["verified_count"], "missing": 0, "extra": 0}
                         for alias, option in zip(aliases, ordered, strict=True)]
                prompt = (
                    "下面是 RDKit 已逐编号回拼通过的合成 Markush 通式。各方案覆盖相同的具体结构。"
                    "仅按本题撰写目标比较固定骨架和整组取代基取值。你只能推荐一个已有编号。"
                    "只用 JSON 回答，例如 {\"recommendation\":{\"candidate\":\"V1\",\"reason\":\"一句理由\"}}。"
                    "理由说明骨架和 R 位为什么符合目标，不要改写任何结构。\n"
                    f"撰写目标：{goal}\n候选 JSON：{json.dumps(facts, ensure_ascii=False)}"
                )
                api = ask(client, MODEL, prompt, "recommendation", {"type": "object"}, max_tokens=350)
                accepted = checked_recommendation(api["value"], aliases)
                choice = aliases[accepted["candidate"]] if accepted else None
                trials.append({"sent_order": list(aliases.values()), "recommended_option": choice,
                               "reason": accepted["reason"] if accepted else None,
                               "matches_preference": choice in preferred,
                               "wall_seconds": api["wall_seconds"], "finish_reason": api.get("finish_reason")})
        item = {"case": name, "goal": goal, "rows": len(rows), "verified_options": options,
                "preferred_options": preferred, "trials": trials, "skipped": len(options) < 2}
        comparison.append(item)
        print(f"{name} | 已核算候选 {len(options)} 套 | Flash 调用 {len(trials)} 次", flush=True)
    return comparison


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("输出文件已存在。")
    token = os.environ.pop("DEEPSEEK_API_KEY", "").strip()
    if not token:
        parser.error("当前实验进程没有 DeepSeek 凭据。")
    with httpx.Client(base_url="https://api.deepseek.com", headers={"Authorization": f"Bearer {token}"},
                      timeout=40, trust_env=False) as client:
        cases = compare(client)
    trials = [trial for case in cases for trial in case["trials"]]
    summary = {"requests": len(trials), "valid_recommendations": sum(bool(t["recommended_option"]) for t in trials),
               "matched_preference": sum(t["matches_preference"] for t in trials),
               "skipped_cases": sum(case["skipped"] for case in cases)}
    with args.output.open("x", encoding="utf-8") as output:
        json.dump({"synthetic": True, "model": MODEL, "summary": summary, "cases": cases},
                  output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(summary, flush=True)


if __name__ == "__main__":
    main()
