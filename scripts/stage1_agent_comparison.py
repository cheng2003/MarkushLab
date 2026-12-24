"""Paired Stage 1 experiment on embedded synthetic cases only. No project or database input.

python -B -m scripts.stage1_agent_comparison --output path.json
Add --live to opt into real WorkBuddy requests. No external calls by default.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from rdkit import rdBase

from markush.agents.providers import workbuddy_sdk
from markush.agents.chain_advisor import compare_chain_plans
from markush.chemistry import decompose, import_csv, rebuild
from markush.contracts import ChainComparison, CoreEdit, Revision
from markush.formulas.core_edit import plan_edit
from markush.revisions.mutations import combo_key

# Each answer is a manually constructed list of connected segments, from the core out.
# None means the caller must decide. The local and remote runs never receive these labels.
TWO = "[*:4][*:7]"
THREE = TWO + "[*:9]"
FOUR = THREE + "[*:12]"
FORK = "[*:4]([*:7])[*:9]"
CASES = (
    ("ether", "COc1ncc({})cc1", THREE, "OCCc2ccccc2", "只把醚氧给R4，亚乙基给R7，苯基留给R9。",
     ("O", "CC", "c2ccccc2")),
    ("amide", "CC(=O)Nc1cc({})cnc1", THREE, "NC(=O)CC", "R4仅留氨基氮，R7为羰基，乙基在末位。",
     ("N", "C(=O)", "CC")),
    ("ring-before", "Fc1ccc2nc({})ccc2c1", TWO, "NC3CCCCC3F", "环和环上的氟必须整体放在外侧变量。",
     ("N", "C3CCCCC3F")),
    ("ring-after", "CCOc1ncc({})nc1", TWO, "Oc2ccccc2Cl", "内侧保留连接氧及整个芳环，最末端只放氯。",
     ("Oc2ccccc2", "Cl")),
    ("direct", "CC1CCN(C(=O)c2nc({})ncc2)CC1", THREE, "CO", "R4为亚甲基，R7是单键直连，最外侧为羟基。",
     ("C", "", "O")),
    ("hydrogen", "O=C(NC)c1cc({})sc1", THREE, "CN", "三个变量都存在。中间保留氮，末端填氢。",
     ("C", "N", "[H]")),
    ("fork", "O=C1CCN(c2ccc({})cc2)C1", FORK, "C(F)N", "中心碳留在R4，R7只放氟，R9放氨基。",
     ("C", "F", "N")),
    ("four", "COC(=O)c1cncc({})c1", FOUR, "OCCNC", "贴近母核是醚氧，第二位是亚乙基，第三位为氮，最后为甲基。",
     ("O", "CC", "N", "C")),
    ("branched", "CCOc1cnc({})s1", THREE, "NC(C)CO", "第一段只留氮，第二段保留有甲基支链的碳链，末位是羟基。",
     ("N", "C(C)C", "O")),
    ("unclear-chain", "Fc1cc({})cc(F)c1", THREE, "CCCCC", "", None),
    ("unclear-side", "CS(=O)(=O)c1ncccc1{}", THREE, "CC(C)CC", "只要能回拼就行，没有决定支链归属。", None),
    ("conflict", "CNC(=O)c1ccc({})cn1", TWO, "Nc2ccccc2Br", "整个苯环必须同时完整地只归内侧和只归外侧。", None),
)


def prepare(case):
    _, skeleton, pattern, tail, _, reference = case
    data = f"id,SMILES\nprivate-row,{skeleton.format(tail)}\n"
    records = import_csv(data.encode(), retain_unspecified=True)
    assert len(records)==1 and not records[0]["problems"]
    start, = decompose(records, skeleton.format("[*:4]"), name="G")["groups"]
    start['name'] = 'G'
    rules = Revision(batch_id="synthetic", stage=1, title="synthetic", groups=[start]).model_dump()
    edited = plan_edit(rules, records, CoreEdit(group="G", replacement=skeleton.format(pattern)))["strict"]
    answer = None
    if reference:
        if pattern == FORK:
            parts = ["R4=[*:4]C([*:1])[*:2]", "R7=[*:1]F", "R9=[*:2]N"]
        else:
            parts = []
            for i, value in enumerate(reference):
                end = f"[*:{i+1}]" if i < len(reference)-1 else ""
                parts.append(f"R{(4,7,9,12)[i]}=[*:{i or 4}]{value}{end}")
        core = edited["rules"]["groups"][0]["core"]
        assert rebuild(core, parts)==records[0]["key"], case[0]
        answer = combo_key(parts)
    return records, edited, answer


def run(case, mode, fixed=True):
    records, edited, answer = prepare(case)
    request = ChainComparison(group="G", instruction=case[4], use_model=mode!="local",
                              model_mode="single" if mode=="single" else "multi")
    start = monotonic()
    result = compare_chain_plans(edited["rules"], records, edited["outcome"], request, fixed=fixed)
    elapsed = round(monotonic()-start,3)
    matches, keys = [], []
    for trial in result["trials"]:
        if not trial["passed"]:
            keys.append(None)
            continue
        assignment = trial["proposal"]["assignments"]["private-row"]
        assert rebuild(edited["rules"]["groups"][0]["core"], assignment)==records[0]["key"]
        key = combo_key(assignment)
        keys.append(key)
        if answer is not None and key == answer:
            matches.append(trial["trial"])
    raw = result["model_selected"]
    abstained = result["model_status"]=="abstained"
    def score(selected):
        if selected:
            return "right" if selected in matches else ("wrong" if answer else "should_ask")
        return "asked" if answer is None else "deferred"
    # A highlighted preview is scored separately from an explicit AI recommendation.
    model_score = None if mode=="local" else (score(raw) if raw or abstained else "unavailable")
    preview_score = score(result["selected"])
    if not result["rounds"] and not keys and edited["outcome"]["verified_ids"]==["private-row"]:
        parts = edited["rules"]["groups"][0]["assignments"]["private-row"]
        preview_score = "auto_right" if answer==combo_key(parts) else "auto_wrong"
        model_score = "not_needed" if mode!="local" else None
    return dict(case=case[0], mode=mode, fixed=fixed, expects_review=answer is None,
                candidates=result["candidates"], attempts=result["attempts"], trials=len(keys),
                checked=sum(k is not None for k in keys), matches=matches,
                trial_hash=sha256(json.dumps(keys).encode()).hexdigest(),
                raw=raw, local=result["local_selected"], displayed=result["selected"],
                status=result["model_status"], model_score=model_score, preview_score=preview_score,
                rounds=result["rounds"], tools=result["history"], timing=result["timing"], seconds=elapsed)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--expand", action="store_true", help="Second experiment allowing new trial orders")
    parser.add_argument("--count", type=int, choices=range(1,len(CASES)+1), default=len(CASES))
    args = parser.parse_args()
    if args.live and not workbuddy_sdk.available():
        parser.error("WorkBuddy SDK not configured")
    rows = []
    failures = 0
    report = dict(synthetic=True, model=workbuddy_sdk.MODEL if args.live else None,
                  sample_hash=sha256(json.dumps(CASES).encode()).hexdigest(), runs=rows)
    with args.output.open("x", encoding="utf-8") as target, rdBase.BlockLogs():
        for i, case in enumerate(CASES[:args.count]):
            modes = ["local"]
            if args.live:
                modes += ["multi", "single"] if i%2 else ["single", "multi"]
                if args.expand:
                    modes.append("expand")
            for mode in modes:
                row = run(case, mode, fixed=mode!="expand")
                if mode=="local":
                    fixed_hash = row["trial_hash"]
                elif mode!="expand":
                    assert fixed_hash==row["trial_hash"], "different fixed trials"
                rows.append(row)
                print(case[0],mode,row["checked"],row["status"],row["model_score"],row["preview_score"],
                      row["rounds"],row["seconds"],flush=True)
                if mode!="local" and row["rounds"]:
                    failures = failures+1 if row["status"]=="unavailable" else 0
                if failures>=3:
                    break
            else:
                continue
            break
        report["summary"] = {
            mode:{k:dict(Counter(row[k] for row in rows if row["mode"]==mode)) for k in
                  ("preview_score","model_score","status")} for mode in modes}
        json.dump(report, target, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
