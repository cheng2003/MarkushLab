"""Read-only planning for a drawing. Only opaque choices can cross the model boundary."""

from collections import defaultdict
from time import monotonic
import json

from rdkit import Chem

from markush.chemistry import atom_variable_count, rebuild
from markush.infrastructure.ai_preview import checkpoint
from markush.contracts import DrawingPreview
from markush.revisions.changes import Stage1Conflict
from markush.revisions.validation import failed_assignments, verified_cut_plan
from markush.substituents.drawing.catalog import trial_plan
from markush.workspace_advice import request_advice

ACTIONS = ("atom", "site", "length")
MAX_VISITS = 36


def group_cases(trial):
    """Apply a common strategy only where every row has its own exact option."""
    if trial.get("positions") or trial.get("network", {}).get("blocked"):
        return []
    skip = set().union(
        *(
            trial.get(key, ())
            for key in ("protected_ids", "excluded_ids", "previous_batch_ids", "undoable_ids", "auto_ids")
        )
    )
    available = {}
    for family in trial["families"]:
        if family.get("alignments") or len(family["options"]) < 2:
            continue
        for key in family["ids"]:
            if key in skip or not all(key in option["assignments"] for option in family["options"]):
                continue
            available[key] = family
    cases = []

    def add(ids, strategies):
        options = []
        seen = set()
        for label, mapping in strategies:
            picks = defaultdict(list)
            for key in ids:
                f = available[key]
                option = mapping.get(key)
                if not any(o["key"] == option for o in f["options"]):
                    break
                picks[f["key"], option].append(key)
            else:
                signature = tuple(mapping[k] for k in ids)
                if signature in seen:
                    continue
                seen.add(signature)
                options.append(
                    dict(
                        label=label,
                        picks=[dict(family=f, option=o, ids=rows) for (f, o), rows in picks.items()],
                    )
                )
        if len(options) < 2:
            return
        cases.append(dict(ids=ids, family=available[ids[0]]["key"], options=options))
        for key in ids:
            del available[key]

    # Group distinct families only when the same explicit strategies exist on
    # every member. A similarity score or page position is not a mapping.
    plans = [*trial.get("position_choices", ()), *trial.get("batch_cuts", {}).get("plans", ())]
    aligned = defaultdict(list)
    for key in available:
        distinct = {}
        for i, plan in enumerate(plans):
            selected = plan["options_by_id"].get(key)
            if selected is not None:
                distinct.setdefault(selected, i)
        signature = tuple(distinct.values())
        if len(signature) >= 2:
            aligned[signature].append(key)
    for signature, ids in aligned.items():
        if len(ids) > 1 and len({available[k]["key"] for k in ids}) > 1:
            add(ids, [(plans[i]["title"], plans[i]["options_by_id"]) for i in signature])
    # A side chain that is constant across one row's options must not split
    # a shared decision. Require the full menu of variable terms and a
    # bijection, including port IDs, bond and stereo annotations.
    menus = defaultdict(dict)
    for key, family in available.items():
        terms = [tuple(opt["assignments"][key]) for opt in family["options"]]
        common = set.intersection(*(set(parts) for parts in terms))
        variants = [tuple(sorted(part for part in parts if part not in common)) for parts in terms]
        if not all(variants) or len(set(variants)) != len(variants):
            continue
        signature = tuple(sorted(variants))
        menus[signature][key] = {parts: opt["key"] for parts, opt in zip(variants, family["options"])}
    for signature, members in menus.items():
        if len({available[k]["key"] for k in members}) > 1:
            add(
                list(members),
                [
                    (f"共同拆法 {i}", {k: table[parts] for k, table in members.items()})
                    for i, parts in enumerate(signature, 1)
                ],
            )
    for family in trial["families"]:
        ids = [i for i in family["ids"] if i in available]
        if ids:
            add(
                ids,
                [
                    (f"拆法 {index}", dict.fromkeys(ids, option["key"]))
                    for index, option in enumerate(family["options"], 1)
                ],
            )
    return sorted(cases, key=lambda g: -len(g["ids"]))


def _evidence(lookup, automatic):
    """Count each other molecule once per exact directed, site-labelled term."""
    possible = defaultdict(set)
    for assignments in lookup.values():
        for key, parts in assignments.items():
            for part in parts:
                if part.startswith("R") and "=" in part:
                    possible[part].add(key)
    anchors = {part for parts in automatic.values() for part in parts if part.startswith("R") and "=" in part}
    return possible, anchors


def _metrics(option, lookup, cache, evidence):
    values = set()
    members = {k for pick in option["picks"] for k in pick["ids"]}
    possible, anchors = evidence
    for pick in option["picks"]:
        assignments = lookup[pick["family"], pick["option"]]
        for key in pick["ids"]:
            values.update(assignments[key])
    for part in values:
        if part not in cache:
            if part.startswith("X") and "=" in part:
                cache[part] = 1
                continue
            raw = part.split("=", 1)[1] if part.startswith("R") and "=" in part else part
            mol = Chem.MolFromSmiles(raw, sanitize=False) if raw and raw[0] not in "<{" else None
            cache[part] = mol.GetNumHeavyAtoms() if mol is not None else 0
    # No structure leaves this function. A short two-port linker is only a
    # last preference for display. It cannot make two allocations equivalent.
    links = [p for p in values if p.startswith("R") and "=" in p and p.count("*:") == 2]
    return dict(
        values=len(values),
        largest=max((cache[p] for p in values), default=0),
        reused=len(values.intersection(anchors)),
        support=sum(len(possible.get(p, set()) - members) for p in values),
        linker=max((cache[p] for p in links), default=0),
    )


def _menu_size(scope):
    """How many finite combinations does this trial define for inspection?

    This is the size of the current menu, never a count of distinct products,
    extras, or the coverage of the remaining unassigned molecules.
    """
    if scope.get("work_limited") or scope.get("stop_reasons") or scope.get("failed_combinations"):
        return None
    counts = [c.get("candidate_combinations") for c in scope.get("claim_checks", ())]
    if not counts or any(type(n) is not int or n <= 0 for n in counts):
        return None
    size = sum(counts)
    return size if size < 2**53 else None


def _compare_menus(choices):
    if any(o["menu"] is None for o in choices):
        for o in choices:
            o["menu"] = None


def _rank(o):
    return (
        o["extras"] is None,
        o["extras"] or 0,
        o.get("menu") or 0,
        -o["reused"],
        -o["support"],
        o["largest"],
        o["values"],
        o["linker"],
        o.get("profile", {}).get("divergent", 0),
        -o.get("profile", {}).get("aligned", 0),
    )


def _unique(options, index):
    return sum(_rank(o) == _rank(options[index]) for o in options) == 1


def _fair_visits(pools):
    """Try two choices per group before a third in any group."""
    for start, stop in [(0, 2), *((i, i + 1) for i in range(2, max(map(len, pools), default=0)))]:
        for index, pool in enumerate(pools):
            for option in pool[start:stop]:
                yield index, option


def _bridge(part, cache):
    if part in cache:
        return cache[part]
    cache[part] = None
    if not part.startswith("R") or "=" not in part or part.count("*:") != 2:
        return None
    label, raw = part.split("=", 1)
    if not label[1:].isdigit() or "." in raw or raw.startswith(("<", "{")):
        return None
    mol = Chem.MolFromSmiles(raw, sanitize=False)
    if mol is None:
        return None
    ports = [a for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
    if len(ports) != 2 or any(a.GetDegree() != 1 for a in ports):
        return None
    names = tuple(sorted(a.GetAtomMapNum() for a in ports))
    if not names[0] or names[0] == names[1]:
        return None
    path = Chem.GetShortestPath(mol, *(a.GetIdx() for a in ports))
    if len(path) < 2:
        return None
    length = sum(mol.GetAtomWithIdx(i).GetAtomicNum() > 1 for i in path)
    cache[part] = ((label, names), length, mol.GetNumHeavyAtoms() - length)
    return cache[part]


def _reference_paths(automatic, cache):
    """Only a consistent span observed at the same ports on independent rows is evidence."""
    observations = defaultdict(dict)
    for row, parts in automatic.items():
        for part in parts:
            bridge = _bridge(part, cache)
            if bridge is not None:
                key, length, _ = bridge
                observations[key].setdefault(length, set()).add(row)
    return {
        key: next(iter(values))
        for key, values in observations.items()
        if len(values) == 1 and len(next(iter(values.values()))) >= 2
    }


def _profiles(group, lookup, cache, anchors):
    # Drop values shared by every choice for a given row. Otherwise a large
    # unrelated fragment can mask every difference that actually matters.
    rows = [
        {key: set(lookup[p["family"], p["option"]][key]) for p in op["picks"] for key in p["ids"]}
        for op in group["options"]
    ]
    common = {key: set.intersection(*(row[key] for row in rows)) for key in group["ids"]}
    for op, row in zip(group["options"], rows, strict=True):
        changing = {v for k, parts in row.items() for v in parts - common[k]}
        links = [link for part in changing if (link := _bridge(part, cache)) is not None]
        op["profile"] = dict(
            path=sum(n for _, n, _ in links),
            side=sum(n for _, _, n in links),
            aligned=sum(anchors.get(k) == n for k, n, _ in links),
            divergent=sum(k in anchors and anchors[k] != n for k, n, _ in links),
        )


def _distinguishable(choices, index):
    def key(o):
        return _rank(o), tuple(sorted(o.get("profile", {}).items()))

    target = key(choices[index])
    return sum(key(o) == target for o in choices) == 1


def _compare_groups(report, issues, model, fresh):
    order = ACTIONS
    menus = []
    for group in report["groups"]:
        options = group["options"]
        # A tie on top cannot justify choosing a worse, unrelated candidate.
        allowed = [o for o in options if group["recommended"] or _rank(o) == _rank(options[0])]
        group["model_eligible"] = any(_distinguishable(allowed, i) for i in range(len(allowed)))
        if group["model_eligible"]:
            menus.append((group, allowed))
    report.update(model_rows=0, model_eligible_rows=sum(len(g["ids"]) for g, _ in menus))
    if not model or not (menus or issues):
        return order
    # One bounded request. Give genuinely undecided groups first place.
    menus.sort(key=lambda item: (bool(item[0]["recommended"]), -len(item[0]["ids"])))
    sent = []
    remaining = 256
    for group, choices in menus:
        if len(choices) <= remaining:
            sent.append((group, choices))
            remaining -= len(choices)
        else:
            report["limited"] = True
    fresh()
    reply = _advise([{"options": options} for _, options in sent], issues, fresh)
    fresh()
    if "choices" not in reply:
        report["warning"] = reply["warning"]
        return order
    report["used_model"] = True
    for (group, options), choice in zip(sent, reply["choices"], strict=True):
        report["model_rows"] += len(group["ids"])
        group["compared_by_model"] = True
        if not choice or not _distinguishable(options, choice - 1):
            continue
        selected = options[choice - 1]
        best = options[0]
        if best["extras"] is not None and (selected["extras"] is None or selected["extras"] > best["extras"]):
            continue
        group["recommended"] = choice
        group["ai"] = True
    if reply["first"] in ACTIONS:
        order = tuple(sorted(ACTIONS, key=lambda a: a != reply["first"]))
    return order


def _advise(groups, issues, fresh):
    # Never interpolate job/row IDs, labels, text, structures or model-supplied explanations.
    fields = ("values", "largest", "extras", "reused", "support", "linker", "menu")
    geometry = ("aligned", "divergent", "path", "side")
    options = [
        [{**{k: o[k] for k in fields}, **{k: o["profile"][k] for k in geometry}} for o in g["options"]]
        for g in groups
    ]
    menu = dict(groups=options, issues=issues)
    # Repeating keys thousands of times makes group boundaries easy to lose.
    # With larger menus give each group an explicit task-local ordinal.
    if sum(map(len, options)) > 12:
        menu.update(
            columns=[*fields, *geometry],
            groups=[
                dict(group=i, options=[list(row.values()) for row in entries])
                for i, entries in enumerate(options, 1)
            ],
        )
    size = len(groups)
    template = json.dumps(dict(choices=[0] * size, first="none"), separators=(",", ":"))
    prompt = (
        f"一共有{size}组。只返回如下 JSON，把 choices 的每个 0 换成对应组的最佳选项序号（从1开始），"
        f"无法区分的组保留0。必须恰好{size}个整数。模板 {template}。"
        "groups 按输入顺序排列，一组只对应一个整数。若出现 columns，每个 options 数组内的每一行是一项，按列名解释数值。"
        "只比较同一组内的选项，不按列表顺序猜。null 代表未知。先避免多余组合 extras，"
        "优先同位取值复用 reused 多、连接长度符合已确定分子 aligned 多、偏离 divergent 少的方案。"
        "其次参考其他分子中同位置的候选复现次数 support 较多，待检组合 menu 较少。"
        "再考虑最大片段 largest、取值种数 values、双端段长 linker、变化连接段的总主路径长度 path 和支链总大小 side 较小。"
        "以上都是匿名统计。组合数不能证明范围正确。"
        + (
            "另给 first 指定优先尝试的工具 atom、site、length 或 none。"
            if issues
            else 'first 固定为 "none"。'
        )
        + "\n"
        + json.dumps(menu, separators=(",", ":"))
    )

    def validate(reply):
        if not isinstance(reply, dict) or set(reply) != {"choices", "first"}:
            return None
        order = reply["choices"]
        if not isinstance(order, list) or len(order) != len(groups):
            return None
        if not all(type(i) is int and 0 <= i <= len(g["options"]) for i, g in zip(order, groups)):
            return None
        if reply["first"] not in (*ACTIONS, "none") or (not issues and reply["first"] != "none"):
            return None
        return reply

    return request_advice(
        prompt,
        fresh,
        validate,
        correction="\n请仅按上述菜单和格式返回，勿新增候选。",
        unavailable="AI 暂不可用，已保留本机核验结果。请检查服务或剩余额度。",
        invalid="AI 回复与候选不符，已保留本机核验结果。",
        stale="建议已过期，请以当前预览为准。",
    )


def _repair_issues(trial):
    counts = defaultdict(int)
    for row in trial.get("pending", ()):
        kind = (row.get("diagnosis") or {}).get("kind")
        if kind in ("stereo_mapping", "mapping_limit", "bond_review") or row["code"] not in (
            "template_mismatch",
            "chain_domain",
            "missing_site",
        ):
            continue
        counts[kind if kind in ("chain_domain", "fixed_part") else "other"] += 1
    return dict(counts)


def _joint(groups, check, fresh, grouped):
    """Never infer that a subset passed. Every offered set has its own trial."""
    active = [g for g in groups if g["recommended"]]
    if not active:
        return None
    deadline = monotonic() + 12
    # With row-level evidence a single extra pass usually suffices. Missing
    # evidence about a global conflict must not be attributed to any one row.
    for attempt in range(4):
        if attempt and monotonic() >= deadline:
            break
        fresh()
        picks = [p for g in active for p in g["options"][g["recommended"] - 1]["picks"]]
        failed = set()
        plan = check(picks, failed)
        if plan is not None:
            return plan
        if not grouped:
            return None
        if not failed:
            break
        remaining = []
        for g in active:
            if failed.intersection(g["ids"]):
                g.update(recommended=0, ai=False, blocked=True)
            else:
                remaining.append(g)
        if not remaining or len(remaining) == len(active):
            break
        active = remaining
    for g in active:
        g.update(recommended=0, ai=False, blocked=True)
    return None


def analyze(batch, previous, records, prior, history, decisions, trial, body, *, model, fresh):
    result = dict(groups=[], repairs=[], combined=None, used_model=False, warning="", limited=False)
    if (
        trial.get("positions")
        or trial.get("network", {}).get("blocked")
        or body.instruction.strip()
        or body.lock
        or body.selections
        or body.manual_ids
        or body.fragment_picks
        or body.batches
        or body.position_pick
        or body.scope_option
        or body.undo_ids
        or body.learned_ids
    ):
        return result

    def check(picks, failed=None):
        ids = [k for p in picks for k in p["ids"]]
        try:
            spec = DrawingPreview(
                expected_head=body.expected_head,
                job_id=body.job_id,
                excluded_ids=trial["excluded_ids"],
                selections=picks,
                learned_ids=ids,
            )
            plan = trial_plan(batch, previous, records, prior, history, decisions, trial, spec)
            summary = plan["summary"]
            if not verified_cut_plan(plan, ids) or summary.get("preference_review"):
                if failed is not None:
                    failed.update(failed_assignments(plan["outcome"], ids))
                    failed.update(set(ids).difference(summary["applied_ids"]))
                return None
            return dict(
                ids=ids,
                picks=picks,
                extras=summary["extra_count"] if summary["scope_complete"] else None,
                menu=_menu_size(plan["outcome"]["draft_scope"]),
                sampled_extras=plan["outcome"]["draft_scope"].get("extra_count")
                if not summary["scope_complete"]
                else None,
            )
        except (Stage1Conflict, ValueError, RuntimeError):
            return None

    groups = result["groups"]
    lookup = {(f["key"], o["key"]): o["assignments"] for f in trial["families"] for o in f["options"]}
    cache = {}
    evidence = _evidence(lookup, trial.get("auto", {}))
    visits = 0
    cases = group_cases(trial)
    # Whole-draft expansion on each alternative can exhaust the entire budget on
    # the first row. Verify the candidate sets against each source molecule,
    # then recheck the actual joint proposal with the normal draft validator.
    grouped = (
        len(records) > 64 and previous is None and not history and not decisions and not trial.get("pins")
    )
    sources = {row["id"]: row["key"] for row in records if not row["problems"]}
    deadline = monotonic() + 12

    def verify_rows(picks):
        try:
            for pick in picks:
                checkpoint()
                for k in pick["ids"]:
                    if k not in sources or monotonic() >= deadline:
                        return None
                    original = sources[k]
                    terms = lookup[pick["family"], pick["option"]][k]
                    if (
                        rebuild(
                            trial["core"],
                            terms,
                            x_sites=atom_variable_count(trial),
                            atom_choices=trial.get("atom_choices"),
                            input_key=original,
                        )
                        != original
                    ):
                        return None
            return dict(extras=None)
        except (ValueError, RuntimeError, IndexError, OverflowError):
            return None

    shape_cache = {}
    anchors = _reference_paths(trial.get("auto", {}), shape_cache)
    active = []
    pools = []
    # Per-row checks cost much less than a whole draft expansion. A large
    # batch shares the time budget across groups, not the first few rows.
    budget = min(1024, max(96, 4 * len(cases))) if grouped else max(MAX_VISITS, 2 * len(cases))
    depth = 8 if grouped else 3
    for case in cases:
        if monotonic() >= deadline:
            result["limited"] = True
            break
        checkpoint()
        for o in case["options"]:
            o.update(_metrics(o, lookup, cache, evidence))
        proposals = sorted(case["options"], key=lambda o: _rank(dict(o, extras=None)))
        active.append(case)
        pools.append(proposals[:depth])
    checked_by_group = [[] for _ in active]
    for index, o in _fair_visits(pools):
        if visits >= budget or monotonic() >= deadline:
            result["limited"] = True
            break
        visits += 1
        proof = verify_rows(o["picks"]) if grouped else check(o["picks"])
        if proof:
            checked_by_group[index].append(dict(o, extras=proof["extras"], menu=proof.get("menu")))
    for case, checked in zip(active, checked_by_group, strict=True):
        if len(checked) < 2:
            continue
        _compare_menus(checked)
        group = dict(ids=case["ids"], options=checked, total=len(case["options"]))
        _profiles(group, lookup, shape_cache, anchors)
        checked.sort(key=_rank)
        group["recommended"] = 1 if _unique(checked, 0) else 0
        groups.append(group)
    result["uncompared_ids"] = [
        key
        for case, checked in zip(cases, checked_by_group, strict=False)
        if len(checked) < 2
        for key in case["ids"]
    ]
    result["uncompared_ids"].extend(key for case in cases[len(active) :] for key in case["ids"])
    if any(g["total"] > len(g["options"]) for g in groups) or result["uncompared_ids"]:
        result["limited"] = True
    issues = {}
    if (
        previous is None
        and body.expected_head is None
        and not decisions
        and not history
        and not trial.get("pins")
        and not trial.get("protected_ids")
        and not trial.get("excluded_ids")
        and not trial.get("undoable_ids")
    ):
        issues = _repair_issues(trial)
    order = _compare_groups(result, issues, model, fresh)
    result["combined"] = _joint(groups, check, fresh, grouped)
    if any(g.get("blocked") for g in groups):
        blocked = sum(len(g["ids"]) for g in groups if g.get("blocked"))
        result["warning"] = (
            result["warning"] + f" 已排除联合核对未通过的 {blocked} 条，请按片段核对。"
        ).strip()
    if issues:
        from markush.substituents.drawing.repair_tools import repair_options

        fresh()
        result["repairs"] = repair_options(trial, records, previous=previous, actions=order)
        if not result["repairs"]:
            result["review_needed"] = True
    return result
