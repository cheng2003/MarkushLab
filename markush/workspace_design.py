"""Make a small comparison shelf from the existing engine and representative actions."""
from time import monotonic

from rdkit import Chem, rdBase

from .chemistry import atom_variable_count, core_site_labels, molecule
from .storage import encode, fingerprint
from .total_formula import propose_total_formula
from .workspace_compare import align, recommend, valid_rows, Selection, Experiment
from .workspace_proposals import experiment, evaluate


def geometry(group):
    mol = molecule(group["core"])
    atoms = atom_variable_count(group)
    return dict(fixed=mol.GetNumHeavyAtoms()-atoms, rings=mol.GetRingInfo().NumRings(),
                variables=len(core_site_labels(mol))+atoms)


def signature(formula):
    """Site renumbering alone must not create a new option."""
    mol = molecule(formula["core"])
    domains = formula.get("atom_choices") or {}
    for atom in mol.GetAtoms():
        number = atom.GetAtomMapNum()
        if not atom.GetAtomicNum():
            atom.SetAtomMapNum(0)
        elif number:
            domain = sorted(domains.get(f"X{number}", ["CH", "N"]))
            atom.SetAtomMapNum(1 + sum(1 << ["CH", "C", "N", "O", "S"].index(a) for a in domain))
    return Chem.MolToSmiles(mol)


def _labels(group):
    count = atom_variable_count(group)
    return dict(core=group["core"], x_sites=count, atom_choices=group.get("atom_choices")
                or ({f"X{i+1}": ["CH", "N"] for i in range(count)} if count else None))


def compare_designs(rows, candidates, progress):
    valid = valid_rows(rows)
    groups = [g for c in candidates for g in c["groups"]]
    structural = [g for g in groups if geometry(g)["variables"]]
    primary = max(structural or groups, key=lambda g: len(g["assignments"]), default=None)
    start = monotonic()
    output = dict(options=[], baseline=[geometry(g) for g in groups], limited=False, notes=[])
    if len({r["key"] for r in valid}) < 2:
        output["notes"].append("本批有效输入只有一种结构，无需人为增加通式。")
        return output
    seen, pool = set(), []
    heavy = {r["id"]: molecule(r["key"]).GetNumHeavyAtoms() for r in valid}
    if len(groups) == 1:
        seen.add(signature(groups[0]))

    def collect(group, origin, summary=None):
        formula = _labels(group)
        key = signature(formula)
        if key in seen or not geometry(formula)["variables"]:
            return
        seen.add(key)
        if summary is None:
            summary, _, _ = evaluate(formula, rows)
        ids = summary["matched"]
        if not ids and not summary["ambiguous"]:
            return
        identifier = fingerprint(encode(formula))[:16]
        option = {k: summary[k] for k in ("matched", "ambiguous", "unresolved")}
        sizes = [heavy[key] for key in ids if key in heavy]
        backbone = molecule(formula["core"]).GetNumHeavyAtoms()
        # Compare the size of the portion outside the core, not the SMILES string length.
        tail = [max(0, size-backbone) for size in sizes]
        pool.append(dict(option, id=identifier, group=formula, origin=origin,
                         outside_max=max(tail,default=0), outside_mean=round(sum(tail)/max(1,len(tail)),1),
                         **geometry(formula)))

    progress("比较不同骨架保留程度和整批归属")
    if len(groups) > 1:
        try:
            total = propose_total_formula(valid, time_limit=4)
            if total.get("group"):
                collect(total["group"], "跨组共同骨架")
            output["limited"] |= bool(total.get("search", {}).get("limited"))
        except (RuntimeError, ValueError):
            output["notes"].append("跨组搜索未能完成，原有分组仍可核对。")
        if primary:
            collect(primary, "主要结构系列")
    for candidate in candidates:
        if len(pool) >= 4 or monotonic()-start > 7:
            output["limited"] = True
            break
        for alternative in candidate.get("alternatives", [])[:2]:
            if len(alternative.get("groups", [])) == 1:
                collect(alternative["groups"][0], "备选切分位置")

    picks = recommend(rows, 6)
    body = Selection(lines=[r["line"] for r in picks], expected_head=None)
    with rdBase.BlockLogs():
        view, mols, maps = align(rows, body, False)
        actions = Experiment(**body.model_dump(), basis=view["basis"])
        trial = experiment(rows, actions, view, mols, maps, lambda: False, budget=8)
    output["limited"] |= trial["limited"]
    if view["message"]:
        output["notes"].append(view["message"])
    for item in trial["proposals"]:
        collect(item["group"], item["reason"], item)

    def quality(item):
        return (len(item["matched"]), -len(item["ambiguous"]), item["rings"],
                -item["outside_max"], -item["outside_mean"], item["fixed"], -item["variables"])

    pool.sort(key=quality, reverse=True)
    if not pool:
        output["notes"].append("本轮未找到有实质差异的备选，可从代表分子调整切分边界。")
        return output
    selected = [pool[0]]
    # Prefer a genuinely different coverage trade-off to several similar high-scoring cuts.
    partial = [p for p in pool[1:] if 0 < len(p["matched"]) < len(valid)]
    if partial:
        selected.append(max(partial, key=lambda p: (p["fixed"], *quality(p))))
    for p in pool:
        if len(selected) >= 3:
            break
        if p not in selected:
            selected.append(p)
    base = geometry(primary) if primary else None
    for index, item in enumerate(selected):
        diff = item["fixed"]-base["fixed"] if base else 0
        item["delta"] = diff
        if len(item["matched"]) == len(valid):
            name = "单一通式" if len(groups) > 1 else "调整切分"
        else:
            name = "保留主系列" if item["matched"] else "先核对归属"
        item["name"] = f"{name} · {index+1}"
        item["reason"] = (f"相对原方案最大系列，{'多保留' if diff > 0 else '少保留'} {abs(diff)} 个固定重原子。"
                          if diff else "比较变量位置、连接方式与片段归属。")
        if item["ambiguous"] or item["unresolved"]:
            item["reason"] += "其余结构单列核对，未自动缩减母核。"
        item["group"]["name"] = item["name"]
    output.update(options=selected, examined=len(pool), reference=primary and primary["name"])
    return output
