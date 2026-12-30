"""Make a small comparison shelf from the existing engine and representative actions."""
from time import monotonic

from rdkit import Chem, rdBase

from markush.chemistry import atom_variable_count, core_site_labels, molecule, x1_atom
from markush.substituents.matching.candidates import scaffold_query
from markush.infrastructure.serialization import encode, fingerprint
from markush.formulas.total_formula import propose_total_formula
from .representatives import AlignmentInput, TrialInput, align, recommend, valid_rows
from .proposals import experiment, evaluate
from . import ring_retry
from .series_search import challengers, needs_comparison
from .candidate_review import grouped_review, review_candidates


def geometry(group):
    mol = molecule(group["core"])
    atoms = atom_variable_count(group)
    sites = [f"X{i+1}" for i in range(atoms)]+list(core_site_labels(mol).values())
    return dict(fixed=mol.GetNumHeavyAtoms()-atoms, rings=mol.GetRingInfo().NumRings(),
                variables=len(sites), sites=sites)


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


def _explicit_sites(group):
    """Only break ties. Do not infer CH for a carbon, or change a supplied domain."""
    domains = group.get("atom_choices") or {}
    if not domains:
        return 0
    return sum(x1_atom(atom) and "CH" in domains.get(f"X{atom.GetAtomMapNum()}", ())
               for atom in molecule(group["core"]).GetAtoms() if atom.GetAtomMapNum())


def search_budget(rows, groups, *, single, extended):
    """Soft seconds for cross-series search, excluding the initial decomposition."""
    mols = [molecule(key) for key in sorted({r["key"] for r in rows})]
    sizes = [mol.GetNumHeavyAtoms() for mol in mols]
    rings = [mol.GetRingInfo().NumRings() for mol in mols]
    sites = max((geometry(g)["variables"] for g in groups), default=0)
    variation = max(sizes) - min(sizes) + 3 * (max(rings) - min(rings))
    complexity = sum(sizes) / len(sizes) + 4 * max(rings) + min(20, variation)
    seconds = min(90, 7 + len(mols) // 5 + max(0, int(complexity) - 12) // 2
                  + min(12, len(groups) + sites // 2))
    if extended:
        return min(240, max(30, 3 * seconds))
    return seconds if single else min(12, max(3, seconds // 5))


def _unfinished(item):
    return {r["id"] for r in item["unresolved"]
            if r["code"] in ("search_limited", "calculation_failed", "ownership_pending")}


def _with_forward_proof(item, identifiers):
    """Keep previously verified inverse options separate from a full reconstruction."""
    if item.get("forward"):
        return dict(item)
    inverse = set(item["verified"])
    choices = [key for key in item["ambiguous"] if key in inverse]
    waiting = [dict(row, code="ownership_pending", reason="已按原组合回拼，反向核对未完成。" + row["reason"])
               for row in item["unresolved"]]
    waiting.extend(dict(id=key, code="ownership_pending", reason="已按原组合回拼，暂无可核对的反向选项。")
                   for key in item["ambiguous"] if key not in inverse)
    return dict(item, forward=True, verified=list(identifiers), ambiguous=choices, unresolved=waiting)


def _checked(item):
    # A forward witness proves reconstruction, but cannot finish an inverse search.
    return len(set(item["verified"]) - _unfinished(item))


def _outside(item, formula, heavy):
    """Measure all checked inputs, including those awaiting an orientation."""
    checked = set(item["verified"]) - _unfinished(item)
    backbone = molecule(formula["core"]).GetNumHeavyAtoms()
    tail = [max(0, heavy[key] - backbone) for key in checked if key in heavy]
    return dict(outside_max=max(tail, default=0), outside_mean=round(sum(tail) / max(1, len(tail)), 1))


def rank_option(item, valid):
    """All keys sort ascending. Only actual reconstructible IDs count."""
    n = _checked(item)
    determined = len(item["matched"])
    incomplete = len(_unfinished(item))
    tier = 0 if determined == valid else 1 if n == valid else 2 if n else 3
    # Compare writing effort only at equal reconstruction and ownership.
    # Missing measurements must not beat a measured zero.
    fragments = (item.get("review_cost") if n > determined else item.get("fragments")) or {}
    # Preserve full coverage and the normal broad-cut order on small panels.
    # Only give a partial option priority for a substantial ready-to-review set.
    ready = determined if tier == 2 and determined >= 32 else 0
    return [tier, -ready, -n, -determined, incomplete,
            fragments.get("largest", 10**9), fragments.get("total_atoms", 10**9),
            fragments.get("max_per_site", 10**9), -item["rings"], item.get("outside_max", 0),
            item.get("outside_mean", 0), -item["fixed"], item["variables"],
            -_explicit_sites(item["group"])]


def _alternatives(candidate):
    for alternative in candidate.get("alternatives", [])[:2]:
        if len(alternative.get("groups", [])) == 1:
            yield alternative["groups"][0]


def _broad_alternative(candidates, seen, targets, best):
    """Reserve at most one exact check for a cut that could improve partial coverage."""
    if best == len(targets):
        return None
    priority, selected = None, None
    for candidate in candidates:
        for group in _alternatives(candidate):
            key = signature(group)
            if key in seen or not geometry(group)["variables"]:
                continue
            query = scaffold_query(group)
            # A hit ignores bond order, R placement and stereochemistry. Only
            # collect() can award coverage, after the normal inverse check.
            possible = sum(mol.HasSubstructMatch(query) for mol in targets)
            if possible <= best:
                continue
            rank = (-possible, -len(group.get("assignments", {})), key)
            if priority is None or rank < priority:
                priority, selected = rank, group
    return selected


def compare_designs(rows, candidates, progress, *, goal="balanced", extended=False, previous=None,
                    scope_check=None):
    evidence = {}
    output = _compare(rows, candidates, progress, goal=goal, extended=extended, previous=previous,
                      evidence=evidence)
    # Existing and resumed choices are read-only. Summaries describe this
    # ordered input, never a prior run's position, search or draft state.
    groups = [g for c in candidates for g in c["groups"]]
    output["review"] = grouped_review(rows, groups)
    options = ([output["existing"]] if "existing" in output else []) + output["options"]
    review_candidates(rows, options, evidence, limited=output["limited"])
    if scope_check is not None:
        for item in options:
            group = item.get("group") or groups[0]
            item["preview_extras"] = scope_check(rows, group, evidence.get(item.get("id")))
    valid = len(valid_rows(rows))
    output["workload"] = dict(
        valid=valid, series=len(groups),
        grouped=sum(len(g["ids"]) for g in output["review"]["groups"] if g["kind"] == "matched"),
        remaining=valid-len(min(options, key=lambda x: x["rank"])["matched"]) if options else None,
    )
    return output


def _compare(rows, candidates, progress, *, goal, extended, previous, evidence):
    valid = valid_rows(rows)
    groups = [g for c in candidates for g in c["groups"]]
    structural = [g for g in groups if geometry(g)["variables"]]
    primary = max(structural or groups, key=lambda g: len(g["assignments"]), default=None)
    start = monotonic()
    output = dict(options=[], baseline=[geometry(g) for g in groups], limited=False, notes=[],
                  status="grouped", goal=goal, extended=extended)
    if len({r["key"] for r in valid}) < 2:
        output["status"] = "unnecessary"
        output["notes"].append("本批有效输入只有一种结构，无需人为增加通式。")
        return output
    if goal == "series":
        return output
    single = goal == "single"
    allowance = search_budget(valid, groups, single=single, extended=extended)
    previous_search = (previous or {}).get("search", {})
    spent = previous_search.get("cumulative_ms", 0)
    # Supplemental comparisons use a separate allowance. Charging their
    # discovery and full inverse checks to a later cross-group run can
    # crowd out an otherwise successful standard or extended search.
    series_ms = previous_search.get("series_ms", 0)
    excluded = previous_search.get("excluded_ms", series_ms)
    # Reserve a useful final pass even if an indivisible verification overran.
    seconds = max(min(allowance, 5), allowance - max(0, spent - excluded) // 1000)
    seen, pool = set(), []
    targets = [molecule(r["key"]) for r in valid]
    heavy = {r["id"]: mol.GetNumHeavyAtoms() for r, mol in zip(valid, targets, strict=True)}
    prior = (previous or {}).get("options", [])
    reused = 0
    if len(groups) == 1:
        seen.add(signature(groups[0]))
        if structural:
            # Having one group is not proof that each input has one assignment.
            existing, evidence[None], _ = evaluate(_labels(groups[0]), valid)
            existing["review_count"] = len(valid)-len(existing["matched"])
            existing.update(_outside(existing, groups[0], heavy))
            existing["rank"] = rank_option({**existing, **geometry(groups[0]), "group": groups[0]}, len(valid))
            output["existing"] = existing
            if len(existing["matched"])==len(valid):
                output["status"] = "equivalent"
                if single and not needs_comparison(len(valid), [existing]):
                    return output

    def collect(group, origin, summary=None, *, witness=None, trial_terms=None,
                ring_base=None, partial_base=None):
        nonlocal reused
        formula = _labels(group)
        key = signature(formula)
        if key in seen or not geometry(formula)["variables"]:
            return
        seen.add(key)
        # previous_run binds the shelf to the algorithm and ordered batch.
        # Reuse only an identical labelled cut, never a renumbered signature
        # or an unfinished inverse search. A new witness is checked afresh.
        if summary is None and not witness:
            summary = next((old for old in prior if _labels(old["group"]) == formula
                            and not _unfinished(old)), None)
            if summary is not None:
                reused += 1
        resolved = trial_terms.get(summary["id"]) if trial_terms is not None else None
        if summary is None:
            summary, resolved, _ = evaluate(formula, valid)
        ids = summary["matched"]
        verified = summary.get("verified", ids)
        forward = bool(witness and witness.get("verified") == len(valid) and not witness.get("missing")
                       and not witness.get("extra") and set(group.get("assignments", {})) == set(heavy))
        if ring_base is not None and (not forward or not ring_retry.improves(
                ring_base, summary, set(heavy), group["assignments"], resolved)):
            return
        if partial_base is not None:
            # A forward witness never supplies the inverse choices. Preserve the
            # incumbent's determined IDs and require real evidence for every row.
            if (not forward or summary["unresolved"] or len(verified) != len(valid)
                    or set(verified) != set(heavy) or set(resolved or ()) != set(ids)
                    or len(ids) + len(summary["ambiguous"]) != len(valid)
                    or set(ids).union(summary["ambiguous"]) != set(heavy)
                    or not set(partial_base["matched"]) < set(ids)):
                return
        # Never transfer a witness between renumbered cuts. previous_run checks
        # the ordered input, goal, algorithm and project before supplying prior.
        forward |= any(old.get("forward") and _labels(old["group"]) == formula
                       and set(old["verified"]) == set(heavy) for old in prior)
        if not forward and not verified and not summary["ambiguous"]:
            return
        identifier = fingerprint(encode(formula))[:16]
        if resolved is not None:
            evidence[identifier] = resolved
        option = {k: summary[k] for k in ("matched", "ambiguous", "unresolved")}
        option.update(verified=verified, equivalent=summary.get("equivalent", []),
                      fragments=summary.get("fragments"), review_count=len(valid)-len(ids))
        if "review_cost" in summary:
            option["review_cost"] = summary["review_cost"]
        if forward:
            option = _with_forward_proof(option, heavy)
        pool.append(dict(option, id=identifier, group=formula, origin=origin,
                         **_outside(option, formula, heavy), **geometry(formula)))
        if trial_terms is not None:
            pool[-1]["source"] = "representatives"
        pool[-1]["rank"] = rank_option(pool[-1], len(valid))
        return pool[-1]

    progress("比较不同骨架保留程度和整批归属")
    if len(groups) > 1 or single:
        try:
            progress("在原始输入中寻找单一通式" if single else "限时核对跨组共同骨架")
            total = propose_total_formula(valid, time_limit=seconds, deep=extended, preview=True,
                                          previous=(previous or {}).get("_search"))
            trace = total.get("search", {})
            output["search"] = {k: trace[k] for k in (
                "seconds", "elapsed_ms", "alignment_ms", "alignment_seconds", "attempted",
                "reused_rows", "exact_candidates", "limited") if k in trace}
            # Keep the original finite witness server-side. Never use it to approve a cut.
            output["_search"] = total
            if total.get("group"):
                collect(total["group"], "跨组共同骨架", witness=total.get("check"))
            # A slow inverse check of the direct winner can hide a better
            # already reconstructed topology. Reserve one independent re-fit,
            # never a transfer of its assignments or a new topology search.
            reserved = False
            for extra in total.get("designs", []):
                if monotonic() >= start + .94 * seconds:
                    # Only full design searches load revision validation.
                    # Keep drawing-only trials independent of storage.
                    from markush.revisions.validation import consistent_reference

                    output["limited"] = True
                    if reserved:
                        break
                    group = extra["groups"][0]
                    if (not consistent_reference(extra.get("alignment"))
                            or set(group.get("assignments", {})) != set(heavy)
                            or signature(group) in seen
                            or geometry(group)["fixed"] <= max(
                                (p["fixed"] for p in pool if _checked(p) == len(valid)), default=0)):
                        continue
                    reserved = True
                collect(extra["groups"][0], "跨组骨架备选")
            output["limited"] |= total.get("status") == "search_limited" or bool(trace.get("limited"))
        except (RuntimeError, ValueError):
            output["limited"] = True
            output["notes"].append("跨组搜索未能完成，原有分组仍可核对。")
        if primary:
            collect(primary, "主要结构系列")
            # A single broad drawing may encode almost every molecule in one
            # substituent. Reserve one full inverse check for a supported
            # larger core, even when the cross-series search exhausted its slot.
            base_size = geometry(primary)["fixed"]
            focus = [(len(g["assignments"]), geometry(g)["fixed"], signature(g), g)
                     for g in structural if len(g["assignments"]) > 1 and geometry(g)["fixed"] > base_size
                     and signature(g) not in seen]
            if focus:
                _, _, _, larger = max(focus, key=lambda x: (x[0]*x[1], x[0], x[1], x[2]))
                collect(larger, "保留较大母核的系列")
    if single:
        # The primary and larger series can consume the entire soft budget.
        # Give one promising alternative the same protection on slow machines.
        known = pool + prior + ([output["existing"]] if "existing" in output else [])
        best = max((_checked(item) for item in known), default=0)
        broad = _broad_alternative(candidates, seen, targets, best)
        if broad:
            collect(broad, "备选切分位置")
    for candidate in candidates:
        if len(pool) >= 4 or monotonic()-start > seconds:
            output["limited"] = True
            break
        for alternative in _alternatives(candidate):
            collect(alternative, "备选切分位置")

    progress("复核代表分子切口和整批逐条还原")
    try:
        trial_terms = {}
        picks = recommend(valid, 6)
        body = AlignmentInput(lines=[r["line"] for r in picks], expected_head=None)
        with rdBase.BlockLogs():
            view, mols, maps = align(valid, body, False)
            actions = TrialInput(**body.model_dump(), basis=view["basis"])
            cap = 24 if extended else 12 if single else 8
            remaining = max(0, min(cap, start+seconds-monotonic()))
            # One bounded local pass for unresolved multi-series batches, even
            # when an indivisible broad check used the entire soft budget.
            reserve = len(groups) > 1 and not any(
                len(item["matched"]) == len(valid) for item in pool + prior)
            trial = experiment(valid, actions, view, mols, maps, lambda: False,
                               budget=cap if reserve else remaining,
                               **({"capture": trial_terms} if groups else {}))
        output["limited"] |= trial["limited"] or view.get("partial", False)
        if view["message"]:
            output["notes"].append(view["message"])
        for item in trial["proposals"]:
            collect(item["group"], item["reason"], item, trial_terms=trial_terms)
    except (ValueError, RuntimeError, IndexError, OverflowError):
        output["limited"] = True
        output["notes"].append("局部试算未完成，保留已核对的方案。")

    known = pool + prior + ([output["existing"]] if "existing" in output else [])
    extra_ms = 0
    if needs_comparison(len(valid), known):
        progress("核对跨系列的环系、连接段和实际取代位置")
        # This is a bounded optional comparison, like the reserved primary
        # series check. Only collect() can publish verified input IDs.
        series_trace = {}
        series_start = monotonic()
        try:
            deadline = series_start + (18 if extended else 10)
            additions = challengers(valid, targets, known, signature, deadline, seen=seen, trace=series_trace)
        except (TimeoutError, ValueError, RuntimeError, OverflowError):
            additions = []
            series_trace["limited"] = True
        for challenger in additions:
            try:
                collect(challenger, "跨系列共同片段")
            except (ValueError, RuntimeError, OverflowError):
                series_trace["limited"] = True
        if series_trace.get("limited"):
            output["limited"] = output["series_search_limited"] = True
        extra_ms = round((monotonic()-series_start)*1000)

    # An initial one-group drawing is carried separately, without an option ID.
    # Attach geometry only to this local comparison, never to the published summary.
    retry_ms = 0
    retained = None
    search = output.get("_search", {}).get("search", {})
    if search.get("limited") or search.get("topology", {}).get("timeout"):
        known = pool + prior
        if "existing" in output:
            known.append(dict(output["existing"], group=groups[0], **geometry(groups[0])))
        best = min(known, key=lambda item: (item["rank"], item.get("id", "")), default=None)
        ring = search.get("topology", {}).get("timeout") and ring_retry.missing_ring(best, targets, set(heavy))
        # A resumed whole-batch proof may have no usable inverse assignments.
        # Try one fresh standard window, without resuming the same unfinished fit.
        partial = (single and not extended and previous and search.get("limited")
                   and best and best["rank"][0] == 2 and best["matched"]
                   and any(p.get("forward") and not p["matched"] and set(p["verified"]) == set(heavy)
                           for p in known))
        if ring or partial:
            progress("复核跨位片段中的大环" if ring else "重新核对整批通式的取代位置")
            retry_start = monotonic()
            added = None
            try:
                if ring:
                    recovery = ring_retry.recover(valid, best, geometry)
                    if recovery:
                        added = collect(recovery["group"], "保留共同大环",
                                        witness=recovery["check"], ring_base=best)
                else:
                    fresh = propose_total_formula(valid, time_limit=allowance, deep=False, preview=True, previous=None)
                    if fresh.get("group") and fresh.get("check"):
                        added = collect(fresh["group"], "整批重新核对", witness=fresh["check"], partial_base=best)
            except (TimeoutError, ValueError, RuntimeError, OverflowError):
                output["notes"].append("补充核对未完成，保留已核对的方案。")
            if added:
                retained = best.get("id")
            else:
                output["series_search_limited"] = True
            retry_ms = round((monotonic() - retry_start) * 1000)
            output["search"]["ring_retry_ms" if ring else "single_retry_ms"] = retry_ms

    # A balanced single group can skip the cross-group search entirely.
    # Preserve diagnostics without charging this local-only round to a retry.
    if "search" in output or extra_ms or previous_search:
        elapsed = round((monotonic()-start)*1000)
        excluded += extra_ms + retry_ms if "search" in output else elapsed
        output.setdefault("search", {}).update(
            cumulative_ms=spent + elapsed, series_ms=series_ms + extra_ms, excluded_ms=excluded,
            target_seconds=allowance, reused_options=reused)
    # An extension augments the previous verified shortlist even if a new
    # strategy times out. Its source is checked by workspace_runs.previous_run.
    for old in prior:
        repeated = next((p for p in pool if p["id"] == old["id"]), None)
        # Normalize both sides before comparing ranks. A late forward proof
        # does not make an old empty inverse menu into a selectable assignment.
        if (repeated and repeated.get("forward") and not old.get("forward")
                and _labels(repeated["group"]) == _labels(old["group"])):
            old = _with_forward_proof(old, heavy)
            old["rank"] = rank_option(old, len(valid))
        if repeated is None or old["rank"] < repeated["rank"]:
            if repeated:
                pool.remove(repeated)
            # A reused summary has no raw term evidence from this evaluation.
            evidence.pop(old["id"], None)
            pool.append({**old, "group": dict(old["group"])})
    pool.sort(key=lambda item: (item["rank"], item["id"]))
    if output["status"] != "equivalent":
        available = pool + ([output["existing"]] if "existing" in output else [])
        if available:
            best = min(available, key=lambda item: item["rank"])
            output["status"] = ("found", "ambiguous", "partial", "limited")[best["rank"][0]]
        else:
            output["status"] = "limited" if output["limited"] else "no_candidate"
    if not pool:
        output["notes"].append("本轮未找到有实质差异的备选，可从代表分子调整切分边界。")
        return output
    selected = [pool[0]]
    # Prefer a genuinely different coverage trade-off to several similar high-scoring cuts.
    partial = [p for p in pool[1:] if 0 < len(p["verified"]) < len(valid)]
    larger = [p for p in partial if p["fixed"] > pool[0]["fixed"] and len(p["matched"]) > 1]
    if larger:
        selected.append(min(larger, key=lambda p: (-p["fixed"] * len(p["matched"]), p["rank"])))
    elif partial and len([p for p in pool if p["rank"][0] < 2]) < 3:
        selected.append(min(partial, key=lambda p: (-p["fixed"], p["rank"])))
    # Keep the strongest full forward proof visible as a trade-off.
    if not any(len(p["verified"]) == len(valid) for p in selected):
        proof = next((p for p in pool if len(p["verified"]) == len(valid)), None)
        if proof:
            selected.append(proof)
    if len(selected) < 3 and selected[0]["rank"][0] == 2:
        broadest = max(pool, key=_checked)
        if _checked(broadest) > _checked(selected[0]) and broadest not in selected:
            selected.append(broadest)
    # A tiny, fully determined cut keeps first place. Preserve one useful
    # full-batch alternative if it demonstrably reduces the largest fragment
    # at the cost of a choice. Forward-only and unfinished cuts cannot qualify.
    first = selected[0]
    if len(selected) < 3 and len(first["matched"]) == len(valid) and first.get("fragments"):
        alternative = next((p for p in pool if p.get("review_cost") and p["fixed"] > first["fixed"]
                            and p["review_cost"]["largest"] < first["fragments"]["largest"]
                            and _checked(p) == len(valid)), None)
        if alternative:
            selected.append(alternative)
    # Keep an informative near-complete drawing accessible beside a smaller
    # full cut and a more specialised family. Never displace the actual winner.
    if len(selected) < 3 and len(first["matched"]) == len(valid):
        broad = next((p for p in larger if p.get("origin") == "跨系列共同片段"
                      and len(p["matched"]) > len(valid) / 2 and p not in selected), None)
        if broad:
            selected.append(broad)
    # Reserve a free slot for a complementary partial drawing only when
    # neither a verified ID nor an automatic assignment would be lost.
    # The winner, larger-core choice and full proofs above stay in place.
    remaining = [p for p in pool if p not in selected]
    while remaining and len(selected) < 3:
        pick = remaining[0]
        partials = [p for p in selected if len(p["verified"]) < len(valid)]
        verified = {k for p in partials for k in p["verified"]}
        automatic = {k for p in partials for k in p["matched"]}
        if (len(pick["verified"]) < len(valid)
                and any(p["fixed"] >= pick["fixed"] for p in partials)
                and set(pick["verified"]) <= verified and set(pick["matched"]) <= automatic):
            extra = [p for p in remaining if set(p["matched"]) - automatic]
            if extra:
                pick = min(extra, key=lambda p: (-len(set(p["matched"]) - automatic), p["rank"]))
        selected.append(pick)
        remaining.remove(pick)
    if retained is not None and all(p["id"] != retained for p in selected):
        selected = selected[:2] + [next(p for p in pool if p["id"] == retained)]
    selected.sort(key=lambda item: item["rank"])
    base = geometry(primary) if primary else None
    for index, item in enumerate(selected):
        diff = item["fixed"]-base["fixed"] if base else 0
        item["delta"] = diff
        if len(item["matched"]) == len(valid):
            name = "单一通式" if single or len(groups) > 1 else "调整切分"
        elif len(item["verified"]) == len(valid):
            name = "单一通式 · 待核对"
        else:
            name = "保留主系列" if item["matched"] else "先核对归属"
        item["name"] = (f"单一通式 {index+1} · 待核对" if name == "单一通式 · 待核对"
                        else f"{name} · {index+1}")
        item["reason"] = (f"相对原方案最大系列，{'多保留' if diff > 0 else '少保留'} {abs(diff)} 个固定重原子。"
                          if diff else "比较变量位置、连接方式与片段归属。")
        if len(item["verified"]) == len(valid) and len(item["matched"]) < len(valid):
            item["reason"] += "全部输入均有回拼证据，变量归属仍需核对。"
        elif item["ambiguous"] or item["unresolved"]:
            item["reason"] += "其余结构单列核对，未自动缩减母核。"
        item["group"]["name"] = item["name"]
    output.update(options=selected, examined=len(pool), reference=primary and primary["name"])
    return output
