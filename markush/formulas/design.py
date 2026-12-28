"""Compare independently reconstructed drawings without changing the user's draft."""
from collections import Counter
from time import monotonic

from rdkit import Chem

from markush.chemistry import atom_variable_count, chain_length_sites, molecule
from markush.contracts import Revision
from markush.substituents.fragments.quality import fragment_profile
from .design_variables import annotated_scope, mapping_differences, pendant_rings
from markush.revisions.validation import clean_stage1, consistent_reference, stage1_preview
from markush.storage import digest, encode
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
    "ring_choice": "保留共同连接，改变末端环系",
    "network": "保留骨架网络中的共同多环结构",
    "ring_recovery": "保留共同环系，分离变化的外接片段",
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


def prefer_reviewable_macrocycle(audited):
    """Show a real common macrocycle even if a shorter projection has two placements.

    The fallback stays accessible, and validation, adoption and review continue
    to use the original non-clean audit. Never promote an unresolved value,
    incomplete enumeration or inconclusive projection as a design preference.
    """
    if not audited:
        return
    _, _, first = audited[0]
    base = first["summary"]
    for index, (_, candidate, option) in enumerate(audited):
        summary = option["summary"]
        if (not summary.get("mapping_only") or not summary.get("projection_examples")
                or summary["largest_ring"] < 8 or candidate["kind"] not in {"ring_mixed", "ring_length"}
                or summary["largest_ring"] <= base["largest_ring"] or base["largest_ring"] >= 8
                or summary["max_fragment"] >= base["max_fragment"]
                or not summary["largest_ring"] <= summary["input_min_largest_ring"]):
            continue
        summary["risks"].insert(0, "优先展示保留大环的画法，存在对称位置，暂不能直接采用。")
        summary["priority_review"] = True
        audited.insert(0, audited.pop(index))
        return


def check_ownership(records, group, alignment):
    """A fixed reference orientation must not hide a second valid row assignment."""
    from markush.substituents.review.assignment_trace import input_assignment_trace
    from markush.substituents.matching.candidates import solve_rows
    from markush.substituents.matching.site_equivalence import collapse
    from markush.substituents.matching.port_search import port_search
    from markush.revisions.mutations import combo_key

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
        search = port_search(group, preferred=group["assignments"])
        solved, pending = solve_rows({**group, "assignments": {}}, batch, search=search)
        collapse(group, batch, solved, pending, preferred=group["assignments"])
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
            "message": ("同一骨架有多种拆分方式，请核对取代基位置。" if review else
                        "部分分子未能独立确认变量位置，请核对相应编号。")}


def assess(records, groups, alignment, kind, limits):
    """Use the same claim wording and verification as saving. No rank can conceal a lost input."""
    from markush.work import calculate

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
        risk.append("请核对变量位置、片段或立体信息。")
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
    if len(groups) == 1:
        summary["fragments"] = fragment_profile(groups[0]["assignments"])
        annotated_scope(summary, groups[0])
        if (alignment.get("status") == "review" and alignment.get("review_ids")
                and not alignment.get("unassessed_ids") and scope["complete"]
                and not scope["extra_count"] and not stereo and text_ok
                and all(ok for key, ok in check["validation"]["checks"].items()
                        if key not in {"assignments", "reference"})
                and {issue["code"] for issue in check["validation"]["issues"]} == {"mapping_ambiguous"}
                and set(flagged) == set(alignment["review_ids"])):
            summary["mapping_only"] = True
            summary["projection_examples"] = mapping_differences(records, groups[0], alignment)
            summary["input_min_largest_ring"] = min(ring_size(molecule(row["key"])) for row in records)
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
                or trace.get("calculation_failed")
                or trace.get("shortlist_skipped") or trace.get("merge_limited")
                or any(trace.get("network", {}).get(k) for k in ("timeout", "truncated", "skipped_size"))
                or any(trace.get("rescue", {}).get(k) for k in (
                    "timeout", "size_limit", "site_limit", "match_limit", "search_limited", "calculation_failed"))
                or any(trace.get("reference", {}).get(k) for k in ("timeout", "not_started", "match_limit"))
                or any(trace.get("rejections", {}).get(k) for k in ("timeout", "match_limit"))
                or any(trace.get("topology", {}).get(k)
                       for k in ("timeout", "atom_limit", "match_limit", "site_limit", "search_limited", "anchor_limit")))


def public_result(result):
    if not result:
        return result
    public = {k: v for k, v in result.items() if k not in {"_resume", "designs"}}
    if "designs" in result:
        public["designs"] = [{k: v for k, v in item.items() if k != "groups"} for item in result["designs"]]
    return public


def observed_alternative(records, winner):
    """Re-evaluate explicit tuple limits as a separate opt-in drawing."""
    stats = winner["summary"]
    if (stats["validation"] not in {"expanded", "partial"} or not stats["extra"]
            or not consistent_reference(winner["alignment"])):
        return None
    limited = assess(records, winner["groups"], winner["alignment"], winner["kind"], True)
    if (not limited or not limited["summary"]["clean"]
            or limited["summary"]["stereo_warnings"] != stats["stereo_warnings"]):
        return None
    limited["id"] = "observed-" + limited["id"]
    limited["summary"].update(observed_only=True, title="同一骨架，限定已列组合",
                              reason="仅保留核对过的变量搭配，采用后会写入组合限定。",
                              max_fragment=stats["max_fragment"], parts=stats["parts"])
    return limited


def _unique_bridge_ends(group, members):
    """Re-cut a single, uniquely projected linker from each input and compare both ends.

    Two identical ends cannot establish orientation. The empty-assignment
    refit must already have proved a unique ordered value for the bridge.
    """
    from markush.substituents.review.assignment_trace import input_assignment_trace

    def signature(fragment):
        ports = [a for a in fragment.GetAtoms() if not a.GetAtomicNum()]
        if len(ports) != 1 or ports[0].GetDegree() != 1:
            return None
        ports[0].SetAtomMapNum(0)
        return Chem.MolToSmiles(fragment, isomericSmiles=True)

    core = molecule(group["core"])
    if atom_variable_count(group) or chain_length_sites(core):
        return False
    ends = Chem.GetMolFrags(core, asMols=True)
    expected = {signature(mol) for mol in ends}
    if len(ends) != 2 or None in expected or len(expected) != 2:
        return False
    for row in members:
        trace = input_assignment_trace(row, {"groups": [group]})
        entries = trace["assignments"]
        if trace["status"] != "rebuilt" or len(entries) != 1 or len(entries[0]["terms"]) != 1:
            return False
        term = entries[0]["terms"][0]
        if term["alignment"] != "unique" or len(term["sites"]) != 2:
            return False
        raw = molecule(row.get("raw") or row["key"])
        inner = set(term["atom_indices"])
        cuts = [b.GetIdx() for b in raw.GetBonds()
                if (b.GetBeginAtomIdx() in inner) != (b.GetEndAtomIdx() in inner)]
        if len(cuts) != 2:
            return False
        split = Chem.FragmentOnBonds(raw, cuts, dummyLabels=[(0, 0)]*2)
        pieces = Chem.GetMolFrags(split, asMols=True)
        if len(pieces) != 3 or {signature(m) for m in pieces} != expected | {None}:
            return False
    return True


def verified_grouped_limits(records, groups):
    """Offer a safer partition when the single formula has uncertain locations."""
    from .hierarchy import _same_drawing, _same_terms

    if (len(groups) < 2 or not any(any(g["assignments"].values()) for g in groups)
            or any(g.get("combinations") is not None or g.get("partial_evidence") or g.get("sub_definitions")
                   for g in groups)):
        return None
    by_id = {r["id"]:r for r in records}
    if Counter(i for group in groups for i in group["assignments"]) != Counter(by_id.keys()):
        return None
    proof = dict(status="consistent", review_ids=[], unassessed_ids=[],
                 message="分组逐条独立重拆，核对了原始编号、变量归属和已列组合。")
    deadline = monotonic() + _merge_budget(groups) + len(records)/8
    for group in groups:
        members = [by_id[key] for key in group["assignments"]]
        if len(members) == 1 and not any(group["assignments"].values()):
            continue
        if not members:
            return None
        try:
            refitted = _same_drawing(group, members, deadline, {})
        except TimeoutError:
            return None
        if not refitted or not _same_terms(group, refitted[0]):
            return None
        if len(Chem.GetMolFrags(molecule(group["core"]))) > 1 and not _unique_bridge_ends(group, members):
            return None
    result = assess(records, groups, proof, "merged", True)
    if not result or not result["summary"]["clean"]:
        return None
    result["id"] = "partition-" + result["id"]
    result["summary"].update(title="保留原分组，限定已列组合", observed_only=True,
                             reason="单一骨架仍有疑点。保留各组独立取值，按实测组合复核通过。")
    return result


def integrate_levels(best, designs, levels, trace):
    """Every accepted hierarchy level must point to a previewable candidate."""
    references = {level["design_id"]: level for level in trace.get("merge_levels", [])}
    for item in levels:
        where = references.get(item["id"])
        if not where:
            continue
        if len(item["groups"]) == 1:
            comparable = [("primary", best["group"], best["summary"])] if best.get("group") else []
            comparable += [(d["id"], d["groups"][0], d["summary"]) for d in designs
                           if len(d["groups"]) == 1 and not d["summary"].get("observed_only")]
            match = next(((key, summary) for key, group, summary in comparable
                          if summary["validation"] == item["summary"]["validation"]
                          and same_formula(group, item["groups"][0])), None)
            if match:
                where["design_id"] = match[0]
                match[1]["merge_level"] = where["level"]
                continue
        if not any(d["id"] == item["id"] for d in designs):
            designs.append(item)


def recheck_drawing(result, records, groups, limits):
    """Recompute all context-dependent choices using only the current project."""
    from .hierarchy import plan_hierarchy

    start = monotonic()
    winner = assess(records, [result["group"]], result["alignment"], result.get("kind", "literal"), limits)
    if not winner:
        return None
    result["summary"] = winner["summary"]
    result["summary"].update(max_fragment=result["metrics"]["max_fragment_atoms"],
                             parts=result["metrics"]["fixed_parts"])
    trace = {"mode": "rechecked"}
    designs = []
    if not limits and (limited := observed_alternative(records, winner)):
        designs.append(limited)
    if len(groups) >= 3:
        levels = plan_hierarchy(records, groups, start + _merge_budget(groups), False, limits, trace)
        integrate_levels(result, designs, levels, trace)
    trace.update(limited=_limited(trace), elapsed_ms=round((monotonic()-start)*1000))
    return {**result, "search": trace, "designs": designs}


def _merge_budget(groups):
    return min(30, 3 + len(groups)*.27)


def design_formulas(records, progress, *, time_limit, deep, groups, limits, previous, preview=False):
    start = monotonic()
    budget = _limits(records, deep) if time_limit is None else time_limit
    deadline = start + budget
    trace = {"mode": "deep" if deep else "quick", "seconds": budget}
    if preview:
        # Preview uses the same topology, direct-template and rescue searches. Leave
        # time to verify the finite combinations separately from site ownership.
        trace["alignment_seconds"] = round(budget * .28, 3)
        deadline = start + budget * .76
    if (time_limit is not None and not preview) or len(records) < 2 or any(r["problems"] for r in records) or len(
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
    topology_budget = budget * (.12 if preview else .36)
    if preview:
        # Short previews otherwise often stop in the middle of the independent
        # per-row verification of an intact ring system. Borrow only from this
        # same soft budget, retaining time for the direct-template search.
        topology_budget = max(topology_budget, min(budget * .5, 6.0))
    top_deadline = min(deadline, start + topology_budget)
    # If an intact scaffold is already drawn, let its one in-flight check
    # borrow from template fitting, never from the final audit or next run.
    finish_by = min(deadline, top_deadline + 6) if preview else None
    for kind, group, alignment in discover_topologies(
        records, deadline=top_deadline, deep=deep, trace=topology,
        include_conserved=preview, finish_by=finish_by,
    ):
        collect(kind, checked_total_candidate(records, group, alignment))
    if topology.get("calculation_failed"):
        trace["calculation_failed"] = trace.get("calculation_failed", 0) + topology["calculation_failed"]
    trace["topology_ms"] = round(1000 * (monotonic() - start))
    # Once a large series has a full, position-checked topology, keep a
    # separate comparison window for the original search. Do not spend the
    # entire interactive budget enumerating much smaller repeated anchors.
    challenge = not deep and len(records) > 200 and any(consistent_reference(c["alignment"])
                                                         for _, c in pool.values())
    comparison_deadline = min(deadline, monotonic()+22) if challenge else deadline
    merge_seconds = _merge_budget(groups)
    if len(groups) >= 3:
        reserve = budget * .48 if deep else merge_seconds
        comparison_deadline = min(comparison_deadline, max(monotonic(), deadline - reserve))
    direct = search_templates(records, progress, deadline=comparison_deadline, deep=deep, trace=trace,
                              previous=previous.get("_resume"), collect=collect)
    trace["deadline"] = monotonic() >= comparison_deadline
    if not trace["deadline"]:
        from .ring_recovery import recover_core

        diagnostics = {}
        recovered = recover_core(records, [c for _, c in pool.values()],
                                 min(comparison_deadline, monotonic() + (9 if deep else 3)),
                                 deep=deep, trace=diagnostics)
        if recovered:
            collect("ring_recovery", checked_total_candidate(records, *recovered))
        if diagnostics:
            trace["rescue"] = diagnostics
    trace["comparison_window"] = 22 if challenge else None
    cache = {"fingerprint": fingerprint, **trace.pop("_cache", {})}
    if preview:
        # Keep the original direct winner, including its per-row assignments.
        # A later scope audit must still use the real revision and its rules.
        ordered = sorted(pool.values(), key=lambda pair: shape(pair[1]), reverse=True)
        if direct.get("group"):
            ordered.sort(key=lambda pair: pair[1]["group"]["core"] != direct["group"]["core"])
        choices = [{"kind": kind, **item} for kind, item in ordered[:4]]
        trace.update(exact_candidates=len(pool), elapsed_ms=round((monotonic()-start)*1000))
        trace["limited"] = _limited(trace)
        best = choices[0] if choices else direct
        others = [dict(kind=c["kind"], groups=[c["group"]], alignment=c["alignment"])
                  for c in choices[1:]]
        return {**best, "designs": others, "search": trace, "_resume": cache,
                "algorithm_version": ALIGNMENT_VERSION}
    partial, levels = [], []
    if len(groups) > 1 and (len(groups) >= 3 or deep or not any(
            consistent_reference(c["alignment"]) for _, c in pool.values())):
        from .hierarchy import plan_hierarchy
        try:
            progress("逐层合并相近系列并复验例外", completed=1, total=3)
            merge_started = monotonic()
            merge_deadline = deadline if deep else min(deadline, merge_started + merge_seconds)
            levels = plan_hierarchy(records, groups, merge_deadline, deep, limits, trace)
            trace["merge_ms"] = round(1000 * (monotonic() - merge_started))
            for item in levels:
                if len(item["groups"]) == 1:
                    collect(item["kind"], checked_total_candidate(records, item["groups"][0], item["alignment"]))
                else:
                    partial.append(item)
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
    # Avoid losing the only closure solely because its shortest homologues
    # have two valid projections. Include it in the expensive independent audit.
    closure = next(((k, c) for k,c in shortlist[n:] if k in {"ring_length", "ring_mixed"}
                    and shape(c)[1] >= 8), None)
    if closure:
        selected.append(closure)
    for keep in (direct, previous):
        if keep.get("group") and not any(same_formula(keep["group"], c["group"]) for _, c in selected):
            selected.append(pool[keep["group"]["core"]])
    audited = []
    for kind, cand in selected:
        try:
            if kind in {"bridge", "variable", "literal", "network"}:
                cand = {**cand, "alignment": check_ownership(records, cand["group"], cand["alignment"])}
            if consistent_reference(cand["alignment"]):
                named = pendant_rings(cand["group"])
                if named and consistent_reference(check_ownership(records, named, cand["alignment"])):
                    relabelled = checked_total_candidate(records, named, cand["alignment"])
                    if relabelled:
                        cand, kind = relabelled, "ring_choice"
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
                stats["complete"], *geometry[1:4], -stats["fragments"]["total_atoms"], kind == "bridge",
                -stats["extra"] if stats["complete"] else 0, *geometry[4:])
        audited.append((rank, {**cand, "kind": kind}, option))
    audited.sort(key=lambda x: x[0], reverse=True)
    # A newly resolvable same-anchor closure must not displace an equally
    # exact named terminal ring in automatic design. Keep both in comparison.
    if audited and audited[0][1]["kind"] == "literal":
        from markush.substituents.review.joint_values import shared_ring
        _, first, entry = audited[0]
        base = entry["summary"]
        group = first["group"]
        if base["clean"] and base["complete"] and not base["extra"] and group["assignments"]:
            core = molecule(group["core"])
            if all(len(parts) == 1 and shared_ring(core, parts[0])
                   for parts in group["assignments"].values()):
                for i, (_, candidate, alternative) in enumerate(audited[1:], 1):
                    stats = alternative["summary"]
                    if (candidate["kind"] == "ring_choice" and stats["clean"] and stats["complete"]
                            and not stats["extra"] and stats["verified"] == base["verified"]
                            and stats["largest_ring"] >= base["largest_ring"]
                            and candidate["group"]["assignments"].keys() == group["assignments"].keys()):
                        audited.insert(0, audited.pop(i))
                        break
    prefer_shared_ring(audited, len({r["key"] for r in records}))
    prefer_reviewable_macrocycle(audited)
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
    if audited and not limits:
        try:
            limited = observed_alternative(records, winner)
        except (ValueError, RuntimeError):
            trace["audit_failed"] = trace.get("audit_failed", 0) + 1
        else:
            if limited:
                designs.insert(0, limited)
        # A larger intact core can lose to a smaller drawable fragment when
        # its free combinations exceed the audit budget. Keep a separate,
        # fully verified *paired* drawing without changing the primary claim.
        for _, _, option in audited[1:]:
            if (option["kind"] != "ring_recovery"
                    or sum(option["summary"]["fixed_atoms"]) <= sum(winner["summary"]["fixed_atoms"])
                    or option["summary"]["max_fragment"] >= winner["summary"]["max_fragment"]):
                continue
            try:
                paired = observed_alternative(records, option)
            except (ValueError, RuntimeError):
                trace["audit_failed"] = trace.get("audit_failed", 0) + 1
            else:
                if paired:
                    paired["summary"].update(title="保留共同环系，限定已列组合",
                                             reason="保留更大的共同骨架。仅写入原分子中实际出现的搭配。")
                    designs.insert(0, paired)
            break
    if audited and len(groups) > 1:
        trace["whole"] = {"groups": len(groups), "rows": len(records), "kind": best["kind"]}
    if partial:
        designs = [partial[0], *designs, *partial[1:]]
    integrate_levels(best, designs, levels, trace)
    if (not limits and len(groups) > 1 and not best.get("summary", {}).get("clean")
            and not any(d["summary"]["clean"] for d in designs)):
        try:
            fallback = verified_grouped_limits(records, groups)
            if fallback:
                designs.insert(0, fallback)
        except (ValueError, RuntimeError):
            trace["audit_failed"] = trace.get("audit_failed", 0) + 1
    if failures := trace.get("merge_rejections", {}).get("calculation_failed"):
        trace["calculation_failed"] = trace.get("calculation_failed", 0) + failures
    if trace.get("audit_failed") or trace.get("merge_failed"):
        trace["calculation_failed"] = trace.get("calculation_failed", 0) + 1
    trace["limited"] = _limited(trace)
    trace["elapsed_ms"] = round((monotonic()-start)*1000)
    if not audited and trace["limited"]:
        best = {"status": "search_limited", "message": "部分搜索尚未完成。可继续深度分析，或从代表分子指定母核。"}
    return {**best, "designs": designs, "search": trace, "_resume": cache,
            "algorithm_version": ALIGNMENT_VERSION}


def merge_groups(records, groups, deadline, deep, limits, trace):
    """Compatibility entry point for clients requesting a single merge."""
    from .hierarchy import plan_hierarchy

    levels = plan_hierarchy(records, groups, deadline, deep, limits, trace)
    return levels[0] if levels else None
