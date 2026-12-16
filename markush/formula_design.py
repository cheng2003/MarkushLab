"""Compare independently reconstructed drawings without changing the user's draft."""
from collections import Counter
from time import monotonic

from rdkit import Chem

from .chemistry import atom_variable_count, chain_length_sites, molecule
from .contracts import Revision
from .stage1_validation import clean_stage1, consistent_reference, stage1_preview
from .storage import digest, encode
from .total_formula import (
    ALIGNMENT_VERSION, checked_total_candidate, formula_metrics, same_formula, search_templates,
)

LABELS = {
    "ring_atom": "保留环系，改变环内原子", "linker_atom": "保留两端，改变连接原子",
    "ring_length": "保留闭环，改变链长", "linker_length": "限定连接链长度",
    "ring_mixed": "同时改变环内原子与链长", "linker_mixed": "同时改变连接原子与链长",
    "linker": "逐种列出连接片段", "ring_substituent": "保留环系，改变取代基",
    "bridge": "固定两端，以片段连接", "literal": "保留相同原子与连接",
    "variable": "按共同位置设置变量", "merged": "合并相近系列，单列其余结构",
}


def ring_size(mol):
    # A chain-length position counts as its minimum number of carbons.
    chains = chain_length_sites(mol)
    return max((sum(chains.get(mol.GetAtomWithIdx(i).GetAtomMapNum(), (1,))[0]
                    if not mol.GetAtomWithIdx(i).GetAtomicNum() else 1 for i in ring)
                for ring in mol.GetRingInfo().AtomRings()), default=0)


def shape(candidate):
    group, metrics = candidate["group"], candidate["metrics"]
    core = molecule(group["core"])
    return (consistent_reference(candidate["alignment"]), ring_size(core),
            sum(metrics["fixed_atoms"]), -metrics["max_fragment_atoms"],
            -metrics["fixed_parts"], -metrics["r_sites"] - atom_variable_count(group))


def prefer_shared_ring(audited, distinct):
    """Don't hide a second common ring in a large R just to eliminate a small expansion.

    This is a presentation preference only. The expanded option still requires
    explicit review. The exact-scope alternative remains available alongside it.
    """
    if not audited or not audited[0][2]["summary"]["clean"]:
        return

    def cyclic_atoms(candidate):
        return sum(atom.IsInRing() and atom.GetAtomicNum() > 0
                   for atom in molecule(candidate["group"]["core"]).GetAtoms())

    _, current, preferred = audited[0]
    base = preferred["summary"]
    if base["max_fragment"] < 3:
        return
    rings = cyclic_atoms(current)
    for index, (_, candidate, option) in enumerate(audited[1:], 1):
        s = option["summary"]
        # At most one extra per four distinct inputs. Duplicate rows must
        # never inflate this allowance, and partial counts cannot qualify.
        if (s["validation"] == "expanded" and s["complete"] and 0 < 4*s["extra"] <= distinct
                and not s["flagged_ids"] and not s["stereo_warnings"]
                and consistent_reference(candidate["alignment"])
                and s["largest_ring"] >= base["largest_ring"] and cyclic_atoms(candidate) >= rings + 3
                and sum(s["fixed_atoms"]) > sum(base["fixed_atoms"])
                and s["max_fragment"] < base["max_fragment"]):
            s["reason"] = (f"保留更多共同环系，缩小取代基。自由组合会多出 {s['extra']} 种结构，"
                           "请核对组合限定，或比较范围更窄的方案。")
            # Expanded drawings display risks instead of the green verdict.
            s["risks"] = ["保留更多共同环系，缩小取代基。", *s["risks"],
                          "请核对组合限定，或比较范围更窄的方案。"]
            audited.insert(0, audited.pop(index))
            return


def check_ownership(records, group, alignment):
    """A fixed reference orientation must not hide a second valid row assignment."""
    from .assignment_trace import input_assignment_trace
    from .stage1_candidates import solve_rows
    from .stage1_mutations import combo_key

    provisional = set(alignment.get("provisional_ids", ()))
    # A canceled MCS does not establish maximality. Its partial mapping may
    # still cover *every* fixed atom of this specific drawing. Only a separate
    # unique decomposition and atom projection can close that gap.
    retry = (alignment["status"] == "incomplete" and bool(provisional) and not alignment.get("review_ids")
             and set(alignment["unassessed_ids"]) == provisional)
    if not consistent_reference(alignment) and not retry:
        return alignment
    review, incomplete = [], []
    for offset in range(0, len(records), 32):
        batch = records[offset:offset+32]
        solved, pending = solve_rows({**group, "assignments": {}}, batch)
        for record in batch:
            key = record["id"]
            if key in solved:
                if combo_key(solved[key]) != combo_key(group["assignments"][key]):
                    review.append(key)
                elif key in provisional:
                    trace = input_assignment_trace(record, {"groups": [group]})
                    if trace["status"] != "rebuilt" or len(trace["assignments"]) != 1:
                        incomplete.append(key)
                        continue
                    assignment = trace["assignments"][0]
                    positions = {term["alignment"] for term in assignment["terms"]}
                    if "ambiguous" in positions:
                        review.append(key)
                    elif assignment["missing_sites"] or positions - {"unique", "equivalent", "not_applicable"}:
                        incomplete.append(key)
            elif pending.get(key, {}).get("code") == "ambiguous_assignment":
                review.append(key)
            else:
                incomplete.append(key)
    if not review and not incomplete:
        if retry:
            return {**alignment, "status": "consistent", "unassessed_ids": [],
                    "message": "部分搜索达到时限，已独立复核整批唯一拆分及相关编号的原子位置。"}
        return alignment
    return {**alignment, "status": "review" if review else "incomplete",
            "review_ids": review, "unassessed_ids": incomplete,
            "message": ("同一骨架存在不同的变量归属，请核对相应编号。" if review else
                        "部分分子未能独立确认变量位置，请核对相应编号。")}


def assess(records, groups, alignment, kind, limits):
    """Use the same claim wording and verification as saving. No rank can conceal a lost input."""
    from .work import calculate

    ids = Counter(r["id"] for r in records)
    if Counter(key for g in groups for key in g["assignments"]) != ids:
        return None
    rules = Revision(batch_id="design", title="基础通式", stage=1, groups=groups,
                     write_combination_limits=limits).model_dump()
    check = calculate(records, rules, [], lambda *_: None, alignment=alignment)
    if not check["exact"] or Counter(check["verified_ids"]) != ids:
        return None
    scope = check["draft_scope"]
    text_ok = bool(stage1_preview(rules)["text_audit"]["ok"])
    clean = clean_stage1(check) and text_ok
    metrics = formula_metrics(groups)
    largest = max(ring_size(molecule(g["core"])) for g in groups)
    risk = []
    if not consistent_reference(alignment):
        risk.append(alignment["message"])
    if not scope["complete"]:
        risk.append("部分取值组合尚未核完，不能确认完整范围。")
    if scope["extra_count"]:
        qualifier = "" if scope["complete"] else "至少"
        risk.append(f"正文还会包含{qualifier} {scope['extra_count']} 种输入以外的结构。")
    if not text_ok:
        risk.append("图与正文的取值待复核。")
    if not clean and not risk:
        risk.append("请核对变量归属、片段或立体信息。")
    flagged = sorted(set(alignment.get("review_ids", ())) | set(alignment.get("unassessed_ids", ())) |
                     {issue["id"] for issue in check["validation"]["issues"] if issue.get("id")})
    stereo = len(check.get("unspecified_stereo_ids", ()))
    variables = metrics["r_sites"] + sum(atom_variable_count(g) for g in groups)
    title = LABELS[kind]
    if kind == "literal":
        title = f"固定 {metrics['fixed_atoms'][0]} 个重原子，变化部分设为 R"
    summary = dict(verified=len(ids), total=len(records), group_count=len(groups),
                   cores=[g["core"] for g in groups[:3]], fixed_atoms=metrics["fixed_atoms"],
                   x_sites=[atom_variable_count(g) for g in groups[:3]],
                   atom_choices=[g.get("atom_choices") for g in groups[:3]],
                   variables=variables, largest_ring=largest, extra=scope["extra_count"],
                   complete=scope["complete"], clean=clean, stereo_warnings=stereo,
                   validation=check["validation"]["status"],
                   title=title, risks=risk, flagged_ids=flagged)
    return dict(id=digest(encode(groups).encode())[:20], kind=kind, groups=groups, alignment=alignment,
                summary=summary)


def _limits(records, deep):
    unique = {r["key"] for r in records if r.get("key") and not r.get("problems")}
    samples = [molecule(k) for k in sorted(unique)]
    complexity = max((m.GetNumHeavyAtoms() + 4*m.GetRingInfo().NumRings() for m in samples if m), default=0)
    seconds = min(85, 40 + len(unique)//10 + max(0, complexity-35)//3)
    return min(240, seconds*3) if deep else seconds


def _limited(trace):
    return bool(trace.get("deadline") or trace.get("scaffold_timeout") or trace.get("truncated")
                or trace.get("shortlist_skipped") or trace.get("merge_limited")
                or any(trace.get("reference", {}).get(k) for k in ("timeout", "not_started", "match_limit"))
                or any(trace.get("rejections", {}).get(k) for k in ("timeout", "match_limit"))
                or any(trace.get("topology", {}).get(k)
                       for k in ("timeout", "atom_limit", "match_limit", "site_limit", "search_limited")))


def public_result(result):
    if not result:
        return result
    public = {k: v for k, v in result.items() if k not in {"_resume", "designs"}}
    if "designs" in result:
        public["designs"] = [{k: v for k, v in item.items() if k != "groups"} for item in result["designs"]]
    return public


def design_formulas(records, progress, *, time_limit, deep, groups, limits, previous):
    start = monotonic()
    budget = _limits(records, deep) if time_limit is None else time_limit
    deadline = start + budget
    trace = {"mode": "deep" if deep else "quick", "seconds": budget}
    if time_limit is not None or len(records) < 2 or any(r["problems"] for r in records) or len(
            {r["key"] for r in records}) == 1:
        # Small bounded searches also run inside grouped decomposition. Never recurse from there.
        result = search_templates(records, progress, deadline=deadline, trace=trace, deep=deep)
        trace.update(deadline=monotonic() >= deadline, elapsed_ms=round((monotonic()-start)*1000))
        trace["limited"] = _limited(trace)
        return {**result, "search": trace}

    from .topology_candidates import discover_topologies

    fingerprint = digest(encode([(r["id"], r["key"]) for r in records]).encode())
    previous = previous or {}
    if (previous.get("algorithm_version") != ALIGNMENT_VERSION
            or previous.get("_resume", {}).get("fingerprint") != fingerprint):
        previous = {}
    pool = {}

    def collect(kind, item):
        if item is None:
            return
        key = item["group"]["core"]
        if key not in pool or shape(item) > shape(pool[key][1]):
            pool[key] = (kind, item)

    if previous.get("status") == "verified":
        collect(previous["kind"], checked_total_candidate(records, previous["group"], previous["alignment"]))
    for old in previous.get("designs", []):
        if len(old["groups"]) == 1:
            collect(old["kind"], checked_total_candidate(records, old["groups"][0], old["alignment"]))
    progress("核对完整环系、连接原子和链长", completed=0, total=3)
    topology = trace["topology"] = {}
    top_deadline = min(deadline, start + budget * .36)
    for kind, group, alignment in discover_topologies(records, deadline=top_deadline, deep=deep, trace=topology):
        collect(kind, checked_total_candidate(records, group, alignment))
    trace["topology_ms"] = round(1000 * (monotonic() - start))
    # Once a large series has a full, position-checked topology, keep a
    # separate comparison window for the original search. Do not spend the
    # entire interactive budget enumerating much smaller repeated anchors.
    challenge = not deep and len(records) > 200 and any(consistent_reference(c["alignment"])
                                                         for _, c in pool.values())
    comparison_deadline = min(deadline, monotonic()+22) if challenge else deadline
    direct = search_templates(records, progress, deadline=comparison_deadline, deep=deep, trace=trace,
                              previous=previous.get("_resume"), collect=collect)
    trace["deadline"] = monotonic() >= comparison_deadline
    trace["comparison_window"] = 22 if challenge else None
    cache = {"fingerprint": fingerprint, **trace.pop("_cache", {})}
    partial = None
    if (len(groups) > 1 and (not pool or deep or not any(consistent_reference(c["alignment"])
                                                           for _, c in pool.values()))):
        try:
            partial = merge_groups(records, groups, deadline, deep, limits, trace)
            if partial and len(partial["groups"]) == 1:
                collect(partial["kind"], checked_total_candidate(records, partial["groups"][0], partial["alignment"]))
                partial = None
        except (ValueError, RuntimeError):
            trace["merge_failed"] = True
    trace["exact_candidates"] = len(pool)
    progress("比较成文范围、闭环和取代基大小", completed=2, total=3)
    shortlist = []
    for kind, cand in sorted(pool.values(), key=lambda item: shape(item[1]), reverse=True):
        if any(same_formula(old["group"], cand["group"]) for _, old in shortlist):
            continue
        shortlist.append((kind, cand))

    # Bound expensive whole-claim audits, keeping the established direct winner in the comparison.
    n = (8 if deep else 5) if len(records) <= 200 else (5 if deep else 3)
    trace["shortlist_skipped"] = max(0, len(shortlist) - n)
    selected = shortlist[:n]
    for keep in (direct, previous):
        if keep.get("group") and not any(same_formula(keep["group"], c["group"]) for _, c in selected):
            selected.append(pool[keep["group"]["core"]])
    audited = []
    for kind, cand in selected:
        try:
            if kind in {"bridge", "variable", "literal"}:
                cand = {**cand, "alignment": check_ownership(records, cand["group"], cand["alignment"])}
            option = assess(records, [cand["group"]], cand["alignment"], kind, limits)
        except (ValueError, RuntimeError):
            option = None
        if option is None:
            trace["audit_failed"] = trace.get("audit_failed", 0) + 1
            continue
        stats = option["summary"]
        stats.update(max_fragment=cand["metrics"]["max_fragment_atoms"], parts=cand["metrics"]["fixed_parts"])
        # A partial enumeration is a lower bound. Do not rank it by the extras seen.
        # Prefer ordered attachment ends on a tie to preserve explicit bridge orientation.
        geometry = shape(cand)
        rank = (stats["clean"], geometry[0], not cand["alignment"]["review_ids"],
                stats["complete"], *geometry[1:4], kind == "bridge",
                -stats["extra"] if stats["complete"] else 0, *geometry[4:])
        audited.append((rank, {**cand, "kind": kind}, option))
    audited.sort(key=lambda x: x[0], reverse=True)
    prefer_shared_ring(audited, len({r["key"] for r in records}))
    if audited:
        _, best, winner = audited[0]
        best["summary"] = winner["summary"]
        if best["summary"]["clean"]:
            smaller = any(option["summary"]["largest_ring"] < best["summary"]["largest_ring"]
                          for _, _, option in audited[1:])
            best["summary"]["reason"] = ("优先保留较大的闭环，同时覆盖整批。" if smaller else
                                         "整批可由一张通式表达，位置明确且未扩大成文范围。")
        position = best["alignment"]
        trace["position_review"] = position["review_ids"]
        trace["position_incomplete"] = position["unassessed_ids"]
    else:
        best = direct if direct["status"] != "verified" else {
            "status": "search_limited", "message": "完整核算未通过，请保留当前分组并核对编号。"}
    designs = [item for _, _, item in audited[1:4]]
    if audited and len(groups) > 1:
        trace["whole"] = {"groups": len(groups), "rows": len(records), "kind": best["kind"]}
    if partial:
        designs = [partial, *designs[:2]]
    if trace.get("audit_failed") or trace.get("merge_failed"):
        trace["calculation_failed"] = trace.get("calculation_failed", 0) + 1
    trace["limited"] = _limited(trace) or bool(trace.get("calculation_failed"))
    trace["elapsed_ms"] = round((monotonic()-start)*1000)
    if not audited and trace["limited"]:
        best = {"status": "search_limited", "message": "部分搜索尚未完成。可继续深度分析，或从代表分子指定母核。"}
    return {**best, "designs": designs, "search": trace, "_resume": cache,
            "algorithm_version": ALIGNMENT_VERSION}


def merge_groups(records, groups, deadline, deep, limits, trace):
    """Agglomerate related series. Similarity proposes a union, never proves it."""
    from rdkit import DataStructs
    from rdkit.Chem import rdFingerprintGenerator
    from .topology_candidates import discover_topologies

    rows = {r["id"]: r for r in records}
    if (Counter(key for g in groups for key in g["assignments"]) != Counter(rows.keys())
            or any(not g["assignments"] for g in groups)):
        return None
    nodes = {(i,): g for i, g in enumerate(groups, 1)}
    generator = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024)
    fp = {i: generator.GetFingerprint(molecule(rows[next(iter(g["assignments"]))]["key"]))
          for (i,), g in nodes.items()}
    # Compare the nearest group representatives in blocks, not all subsets of the batch.
    edges = []
    ids = list(fp)
    for offset, i in enumerate(ids):
        if monotonic() >= deadline:
            trace["merge_limited"] = True
            break
        others = ids[offset+1:]
        scores = DataStructs.BulkTanimotoSimilarity(fp[i], [fp[j] for j in others])
        edges.extend(sorted((-score, i, j) for score, j in zip(scores, others, strict=True)
                            if score >= .25)[:8 if deep else 4])
    steps, tried, last_accepted = [], set(), None
    owner = {i: (i,) for i in ids}
    for _, i, j in sorted(edges):
        a, b = owner[i], owner[j]
        union = tuple(sorted(a+b))
        if a == b or union in tried:
            continue
        if monotonic() >= deadline or len(tried) >= (96 if deep else 24):
            trace["merge_limited"] = True
            break
        tried.add(union)
        members = [rows[key] for node in (a, b) for key in nodes[node]["assignments"]]
        for kind, group, alignment in discover_topologies(members, deadline=deadline, deep=deep,
                                                          trace=trace["topology"]):
            if not consistent_reference(alignment):
                continue
            candidate = checked_total_candidate(members, group, alignment)
            if not candidate:
                continue
            checked = assess(members, [candidate["group"]], alignment, kind, limits)
            if not checked or not checked["summary"]["clean"]:
                continue
            del nodes[a], nodes[b]
            last_accepted = checked
            nodes[union] = candidate["group"]
            for n in union:
                owner[n] = union
            steps.append({"from": [list(a), list(b)], "rows": len(members), "kind": kind, "source": "merge"})
            break
    trace["merge_trials"] = len(tried)
    if not steps:
        return None
    trace["merge_steps"] = steps
    if len(nodes) == 1:
        return last_accepted
    merged = [{**g, "name": f"系列 {idx}"} for idx, (_, g) in enumerate(sorted(nodes.items()), 1)]
    # Unchanged groups did not participate in the new projection proof. Keep
    # their unresolved positions visible even when the union is exact.
    retained = [key for indexes, group in nodes.items() if len(indexes) == 1 and len(group["assignments"]) > 1
                for key in group["assignments"]]
    alignment = dict(status="incomplete" if retained else "consistent", review_ids=[], unassessed_ids=retained,
                     message=("保留的原分组尚需单独核对变量位置。" if retained else
                              "合并系列已分别核对连接位置，其他分子保留原分组。"))
    return assess(records, merged, alignment, "merged", limits)
