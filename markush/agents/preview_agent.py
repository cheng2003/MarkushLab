"""Read-only planning for a drawing. Only opaque choices can cross the model boundary."""

from collections import defaultdict
from time import monotonic
import json

from rdkit import Chem

from markush.chemistry import atom_variable_count, rebuild
from markush.infrastructure.ai_preview import checkpoint
from markush.contracts import DrawingPreview
from markush.revisions.changes import Stage1Conflict
from markush.revisions.validation import verified_cut_plan
from markush.substituents.drawing.catalog import trial_plan
from markush.workspace_advice import request_advice

ACTIONS = ("atom", "site", "length")
GROUP_LIMIT = 16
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
    )


def _unique(options, index):
    return sum(_rank(o) == _rank(options[index]) for o in options) == 1


def _advise(groups, issues, fresh):
    # Never interpolate job/row IDs, labels, text, structures or model-supplied explanations.
    menu = dict(
        groups=[
            [
                {k: o[k] for k in ("values", "largest", "extras", "reused", "support", "linker", "menu")}
                for o in g["options"]
            ]
            for g in groups
        ],
        issues=issues,
    )
    prompt = (
        "为已核过的取代基候选排序，每组只选一项。优先避免清单外组合 extras（null 未知），"
        "同组 menu 较小表示本次需查的有限取值组合少，不能据此推断完整范围或清单外结构数。"
        "优先复用已确定的同位取值 reused，其次考虑相同位置的取值在组外候选中复现次数 support，这仅是参考。"
        "其余条件相近时，兼顾较小的最大取代基 largest、不同取值数 values 和双端连接段最大长度 linker。"
        "有失配时另选优先试的本机工具 atom 环内换原子、site 增补位置、length 链长调整，否则 none。"
        '仅返回 JSON {"choices":[每组一个从1开始的整数],"first":"none"}。组数为零时 choices 为 []。\n'
        + json.dumps(menu, separators=(",", ":"))
    )

    def validate(reply):
        if not isinstance(reply, dict) or set(reply) != {"choices", "first"}:
            return None
        order = reply["choices"]
        if not isinstance(order, list) or len(order) != len(groups):
            return None
        if not all(type(i) is int and 1 <= i <= len(g["options"]) for i, g in zip(order, groups)):
            return None
        if reply["first"] not in (*ACTIONS, "none") or (not issues and reply["first"] != "none"):
            return None
        return reply

    return request_advice(
        prompt,
        fresh,
        validate,
        correction="\n请仅按上述菜单和格式返回，勿新增候选。",
        unavailable="AI 暂不可用，已保留本机核验结果。",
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

    def check(picks):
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
                return None
            return dict(
                ids=ids,
                picks=picks,
                extras=summary["extra_count"] if summary["scope_complete"] else None,
                menu=_menu_size(plan["outcome"]["draft_scope"]),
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

    for case in cases:
        if len(groups) >= GROUP_LIMIT or visits >= MAX_VISITS or monotonic() >= deadline:
            result["limited"] = True
            break
        checkpoint()
        for o in case["options"]:
            o.update(_metrics(o, lookup, cache, evidence))
        proposals = sorted(case["options"], key=lambda o: _rank(dict(o, extras=None)))
        checked = []
        for o in proposals[:3]:
            if visits >= MAX_VISITS or monotonic() >= deadline:
                result["limited"] = True
                break
            visits += 1
            proof = verify_rows(o["picks"]) if grouped else check(o["picks"])
            if proof:
                checked.append(dict(o, extras=proof["extras"], menu=proof.get("menu")))
        if len(checked) >= 2:
            _compare_menus(checked)
            checked.sort(key=_rank)
            # Ties are comparisons only. Neither row order nor a model token
            # distinguishes two options with identical disclosed evidence.
            recommended = 1 if _unique(checked, 0) else 0
            groups.append(
                dict(ids=case["ids"], options=checked, total=len(proposals), recommended=recommended)
            )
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
    order = ACTIONS
    ranked = [g for g in groups if g["recommended"]]
    if model and (ranked or issues):
        fresh()
        reply = _advise(ranked, issues, fresh)
        fresh()
        if "choices" in reply:
            result["used_model"] = True
            for group, choice in zip(ranked, reply["choices"], strict=True):
                if _unique(group["options"], choice - 1):
                    group["recommended"] = choice
                    group["ai"] = True
            if reply["first"] in ACTIONS:
                order = tuple(sorted(ACTIONS, key=lambda a: a != reply["first"]))
        else:
            result["warning"] = reply["warning"]
    if ranked:
        picks = [p for g in ranked for p in g["options"][g["recommended"] - 1]["picks"]]
        fresh()
        result["combined"] = check(picks)
        if grouped and not result["combined"]:
            result["groups"] = []
            result["warning"] = "整批联合核对未通过，未填入建议。请按片段核对。"
    if issues:
        from markush.substituents.drawing.repair_tools import repair_options

        fresh()
        result["repairs"] = repair_options(trial, records, previous=previous, actions=order)
        if not result["repairs"]:
            result["review_needed"] = True
    return result
