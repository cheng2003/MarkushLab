import json
from functools import cmp_to_key
from time import monotonic

import httpx
from rdkit import Chem

from markush.chemistry import atom_variable_count, core_site_labels, coverage, import_csv, molecule
from markush.contracts import Revision
from .model_policy import check_delivery, deepseek_key


DEMO_CSV = b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n"
FLASH = "deepseek-flash"
FLASH_LABEL = "DeepSeek-V4.1-Flash-1017"


_FUNCTIONAL_BONDS = {
    "amide": Chem.MolFromSmarts("[C;X3](=[O;X1])[N]"),
    "ester": Chem.MolFromSmarts("[C;X3](=[O;X1])[O;X2]"),
    "sulfonyl": Chem.MolFromSmarts("[S;X4](=[O;X1])(=[O;X1])"),
}


def _functional_group_bonds(source):
    bonds = set()
    for name, query in _FUNCTIONAL_BONDS.items():
        if query is None:
            continue
        for match in source.GetSubstructMatches(query, uniquify=True):
            if name in ("amide", "ester"):
                pair = (match[0], match[2])
                bond = source.GetBondBetweenAtoms(*pair)
                if bond is not None:
                    bonds.add(bond.GetIdx())
            else:
                sulfur = source.GetAtomWithIdx(match[0])
                for bond in sulfur.GetBonds():
                    if bond.GetBondType() == Chem.BondType.SINGLE:
                        bonds.add(bond.GetIdx())
    return bonds


def _row_boundary_risk(source, assignments):
    """Return ring/functional boundary flags, or None when source mapping is incomplete."""
    variable_atoms, boundary_bonds = set(), set()
    for assignment in assignments:
        if assignment.get("status") != "rebuilt" or assignment.get("missing_sites"):
            return None
        for term in assignment.get("terms", ()):
            kind = term.get("kind")
            if kind == "absent":
                continue
            if kind == "atom":
                if term.get("alignment") != "unique":
                    return None
                indices = term.get("atom_indices")
                if not isinstance(indices, (tuple, list)) or not indices or any(type(i) is not int or not 0 <= i < source.GetNumAtoms()
                                                        for i in indices):
                    return None
                variable_atoms.update(indices)
                continue
            if kind == "hydrogen":
                continue
            if term.get("alignment") != "unique":
                return None
            atom_indices = term.get("atom_indices")
            bond_indices = term.get("bond_indices")
            if not isinstance(atom_indices, (tuple, list)) or not isinstance(bond_indices, (tuple, list)):
                return None
            if any(type(i) is not int or not 0 <= i < source.GetNumAtoms() for i in atom_indices):
                return None
            if any(type(i) is not int or not 0 <= i < source.GetNumBonds() for i in bond_indices):
                return None
            atom_set = set(atom_indices)
            listed_bonds = set(bond_indices)
            if atom_set:
                touching = {bond.GetIdx() for atom_index in atom_set
                            for bond in source.GetAtomWithIdx(atom_index).GetBonds()}
                # The trace carries both internal and cut bonds. If any touching
                # source bond is absent, this row cannot support a zero-risk claim.
                if not touching <= listed_bonds:
                    return None
                boundary_bonds.update(
                    index for index in touching
                    if ((source.GetBondWithIdx(index).GetBeginAtomIdx() in atom_set)
                        != (source.GetBondWithIdx(index).GetEndAtomIdx() in atom_set))
                )
            elif kind in ("single_bond", "double_bond", "triple_bond", "repeat_zero"):
                # These zero-atom terms still identify a physical source bond.
                boundary_bonds.update(listed_bonds)

    boundary_bonds = {
        index for index in boundary_bonds
        if not ({source.GetBondWithIdx(index).GetBeginAtomIdx(),
                 source.GetBondWithIdx(index).GetEndAtomIdx()} & variable_atoms)
    }
    if not boundary_bonds:
        return None
    functional_bonds = _functional_group_bonds(source)
    return (
        any(source.GetBondWithIdx(index).IsInRing() for index in boundary_bonds),
        bool(boundary_bonds & functional_bonds),
    )


def _boundary_assessment(rows, report):
    source_by_id = {row["id"]: row for row in rows}
    ring_ids, functional_ids, checked_ids = set(), set(), set()
    for trace in report.get("rows", ()):
        source_row = source_by_id.get(trace.get("id"))
        if source_row is None or source_row.get("problems") or trace.get("status") != "rebuilt":
            continue
        source = molecule(source_row.get("raw") or source_row.get("key") or "")
        if source is None:
            continue
        risk = _row_boundary_risk(source, trace.get("assignments", ()))
        if risk is None:
            continue
        checked_ids.add(trace["id"])
        ring_cut, functional_cut = risk
        if ring_cut:
            ring_ids.add(trace["id"])
        if functional_cut:
            functional_ids.add(trace["id"])
    return {"ring_cuts": len(ring_ids), "functional_cuts": len(functional_ids),
            "boundary_checked": len(checked_ids)}


def _assessment(rows, option, calculate):
    """Measure an option against the same input rows and default draft as its peers."""
    groups = option["groups"]
    ids = [row["id"] for row in rows]
    assigned = [identifier for group in groups for identifier in group["assignments"]]
    if not ids or sorted(assigned) != sorted(ids) or len(ids) != len(set(ids)) or any(row["problems"] for row in rows):
        return {"status": "unavailable"}
    rules = Revision(batch_id="comparison", stage=1, title="候选核算", groups=groups).model_dump()
    result = calculate(rows, rules, [], lambda _: None)
    report = result["validation"]
    return {
        "status": report["status"], "total": len(rows), "verified": len(result["verified_ids"]),
        "mapping_issues": sum(issue["code"].startswith("mapping_") for issue in report["issues"]),
        "variables": sum(len(core_site_labels(molecule(g["core"]))) + atom_variable_count(g) for g in groups),
        "fragments": len(report["fragments"]),
        **_boundary_assessment(rows, report),
    }


def assess_candidates(records, candidates, calculate):
    """Attach local evidence for display only. Keep original identities and auto-save choice."""
    order = {"verified": 0, "expanded": 1, "partial": 2, "needs_correction": 3, "unavailable": 4}

    def base_priority(metrics):
        return (order[metrics["status"]], -metrics.get("verified", 0), metrics.get("mapping_issues", 0))

    def compare(left, right):
        left_base, right_base = base_priority(left), base_priority(right)
        if left_base != right_base:
            return -1 if left_base < right_base else 1
        same_complete_boundary_set = (
            left.get("total", 0) > 0 and left.get("total") == right.get("total")
            and left.get("boundary_checked") == left["total"]
            and right.get("boundary_checked") == right["total"]
        )
        if same_complete_boundary_set:
            left_risk = (left.get("ring_cuts", 0), left.get("functional_cuts", 0))
            right_risk = (right.get("ring_cuts", 0), right.get("functional_cuts", 0))
            if left_risk != right_risk:
                return -1 if left_risk < right_risk else 1
        left_rest = (left.get("variables", 0), left.get("fragments", 0))
        right_rest = (right.get("variables", 0), right.get("fragments", 0))
        if left_rest == right_rest:
            return 0
        return -1 if left_rest < right_rest else 1

    for candidate in candidates:
        if not candidate.get("alternatives"):
            continue
        expected = set(candidate["input_ids"])
        rows = [row for row in records if row["id"] in expected]
        assessments = []
        for option in (candidate, *candidate["alternatives"]):
            try:
                metrics = (_assessment(rows, option, calculate) if len(rows) == len(expected)
                           else {"status": "unavailable"})
            except (ValueError, RuntimeError):
                metrics = {"status": "unavailable"}
            option["assessment"] = metrics
            assessments.append(metrics)
        for rank, metrics in enumerate(sorted(assessments, key=cmp_to_key(compare)), start=1):
            metrics["rank"] = rank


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
                        "r_sites": len(core_site_labels(core)), "fixed_heavy_atoms": core.GetNumHeavyAtoms() - x_sites,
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
    key = deepseek_key()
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
    check_delivery()
    response = client.post("https://api.deepseek.com/chat/completions", json=body, timeout=timeout)
    check_delivery()
    response.raise_for_status()
    choice = response.json()["choices"][0]
    if choice.get("finish_reason") != "stop":
        return None
    value = json.loads(choice["message"]["content"])
    return checked_recommendation(value, {option["candidate"] for option in options})
