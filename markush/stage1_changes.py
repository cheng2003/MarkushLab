"""The same change assessment for all edits to an existing Stage 1 draft.

Compare *which* structures each claim lists, not only counts or the presence
of additional examples from the (usually incomplete) free-combination search.
"""
from collections import Counter

from .chemistry import linked_r_layout, molecule
from markush.substituents.review.partial_evidence import clear_stale_partial_evidence
from markush.substituents.matching.site_mapping import pair_groups, verified_relabeling
from markush.substituents.review.anchors import review_anchors
from .stage1_mutations import combo_key
from .stage1_validation import clean_stage1, consistent_reference


class Stage1Conflict(Exception):
    """A rejected edit or stale basis. Only the HTTP boundary assigns a status code."""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


def normalize_evidence(rules):
    rules["groups"] = [clear_stale_partial_evidence(g) for g in rules["groups"]]


def edit_alignment(before, after, prior):
    reference = prior.get("alignment")
    if reference is None:
        return None
    # A title or text edit doesn't alter atom positions. A changed assignment
    # cannot inherit a positive alignment, nor can it discard an open issue.
    fields = ("core", "assignments", "x1", "x_sites", "atom_choices")
    def positions(groups):
        return {g["name"]: [g.get(k) for k in fields] for g in groups}
    same_batch = before.get("batch_id") == after.get("batch_id")
    old, new = positions(before["groups"]), positions(after["groups"])
    if same_batch and old == new:
        return reference
    # A bijective relabeling can carry a clean reference only after rechecking
    # the entire numbered graph, every transferred cut and its rebuilt product.
    checks = prior.get("validation", {}).get("checks", {})
    if (same_batch and before.get("batch_id") and len(old) == len(new)
            and checks.get("assignments") and checks.get("reference") and consistent_reference(reference)):
        originals = pair_groups({g["name"]:g for g in before["groups"]},
                                {g["name"]:g for g in after["groups"]})
        verified = set(prior["verified_ids"])
        if len(originals) == len(new) and all(group["assignments"].keys() <= verified and (
                old[originals[group["name"]]["name"]] == new[group["name"]]
                or verified_relabeling(originals[group["name"]], group)) for group in after["groups"]):
            return reference
    return {"status": "unchecked", "message": "结构或归属已变更，请重新核对参考连接位置。",
            "review_ids": reference.get("review_ids", []), "unassessed_ids": reference.get("unassessed_ids", [])}


def _ownership(groups):
    return {key: (g["name"], combo_key(parts)) for g in groups for key, parts in g["assignments"].items()}


def _definitions(groups):
    return {(g["name"], item["id"]): item for g in groups for item in g.get("sub_definitions", ())}


def _definition_values(definition):
    return {tuple(option.get("values") or [option.get("value")]) for option in definition["options"]}


def _restriction_changes(previous, current):
    by_id = {claim["id"]: claim for claim in current}
    for old in previous:
        key = old["id"]
        new = by_id.get(key)
        if not new:
            continue  # Report removal together with its listed structures.
        text = old.get("text", "").strip()
        if text and text != new.get("text", "").strip():
            yield f"权利要求 {key} 原有的文字限定已修改或删除。"
        if old.get("groups") and set(old["groups"]) != set(new.get("groups") or ()):
            yield f"权利要求 {key} 明确指定的适用通式发生变化。"
        if old.get("combinations", {}).keys() - new.get("combinations", {}).keys():
            yield f"权利要求 {key} 原有的组合限定已移除。"


def _only_repairs(before, after, changed, recovered, outcome):
    """Allow a clean correction of bad input rows without approving any other change."""
    if (not changed or set(changed) != recovered or len(before["claims"]) != 1
            or before["claims"] != after["claims"] or before["claims"][0].get("combinations")
            or before["scope"] != after["scope"] or not clean_stage1(outcome)):
        return False
    if any(g.get("combinations") is not None for g in before["groups"]):
        return False

    def shape(group):
        return {k: v for k, v in group.items() if k not in ("assignments", "partial_evidence")}

    return ([shape(g) for g in before["groups"]] == [shape(g) for g in after["groups"]]
            and all(a["assignments"].keys() == b["assignments"].keys()
                    for a, b in zip(before["groups"], after["groups"])))


def _claim_changes(before, after):
    old = {c["claim_id"]: c for c in before["claim_ranges"]}
    new = {c["claim_id"]: c for c in after["claim_ranges"]}
    previously_listed = set(before["generated_smiles"])
    for key in sorted(old.keys() | new.keys()):
        previous = old.get(key, {})
        current = new.get(key, {})
        left = set(previous.get("structures", ()))
        right = set(current.get("structures", ()))
        if left != right or previous.get("parent") != current.get("parent") or key not in old or key not in new:
            yield dict(claim_id=key, lost=len(left-right), gained=len(right-left),
                       transferred=len((right-left) & previously_listed),
                       complete=bool(previous.get("complete", True) and current.get("complete", True)),
                       removed=key not in new, added=key not in old,
                       parent_changed=previous.get("parent") != current.get("parent"))


def _linked(core):
    mol = molecule(core)
    return bool(mol and linked_r_layout(mol))


def summarize_change(before, after, prior, outcome, total, *, pending=(), force=False, migration=None, records=()):
    old_ids, new_ids = set(prior["verified_ids"]), set(outcome["verified_ids"])
    lost = sorted(old_ids - new_ids)
    old_terms, new_terms = _ownership(before["groups"]), _ownership(after["groups"])
    changed = sorted(key for key in old_terms.keys() | new_terms.keys()
                     if old_terms.get(key) != new_terms.get(key))
    scope, previous_scope = outcome["draft_scope"], prior["draft_scope"]
    scope_lost = sorted(set(previous_scope["covered_ids"]) - set(scope["covered_ids"]))
    reasons = Counter(item["reason"] for item in pending)
    if lost and not reasons:
        reasons["新连接位置或取值仍需确认。"] = len(lost)

    checks = outcome["validation"]["checks"]
    regressions = [key for key, ok in prior["validation"]["checks"].items() if ok and checks.get(key) is False]
    risks = list(_restriction_changes(before["claims"], after["claims"]))
    check_names = {"inputs":"输入", "variables":"变量定义", "reconstruction":"回拼",
                   "assignments":"归属", "fragments":"正文片段", "scope":"成文范围", "reference":"参考位置"}
    if regressions:
        risks.append("原已通过的核对项需要复核：" + "、".join(check_names.get(k,k) for k in regressions) + "。")
    old_defs, new_defs = _definitions(before["groups"]), _definitions(after["groups"])
    removed = old_defs.keys() - new_defs.keys()
    if removed:
        risks.append(f"原有的子变量拆分定义减少了 {len(removed)} 条，请核对人工拆分。")
    for key in old_defs.keys() & new_defs.keys():
        if migration and key in migration.definitions:
            continue
        past, current = old_defs[key], new_defs[key]
        if (not _definition_values(past) <= _definition_values(current)
                or any(past.get(k) != current.get(k) for k in (
                    "site", "variables", "scaffold", "parent_id", "parent_index", "custom_variables"))
                or past.get("display_mode", "independent") != current.get("display_mode", "independent")):
            risks.append("原有子变量的取值、名称或位置发生变化。")
            break
    old_groups = {g["name"]:g for g in before["groups"]}
    new_groups = {g["name"]:g for g in after["groups"]}
    if any(g.get("combinations") is not None and new_groups.get(k, {}).get("combinations") is None
           for k,g in old_groups.items()):
        risks.append("原有限定的允许组合已移除，请核对每个受影响的通式。")
    if before.get("write_combination_limits") and not after.get("write_combination_limits"):
        risks.append("将不再把允许组合写入正文，请核对能否自由搭配。")
    if before["scope"] == "finite" and after["scope"] != "finite":
        risks.append("新增的文字限定只能部分核算。")
    if previous_scope["complete"] and not scope["complete"] and "scope" not in regressions:
        risks.append("原已核完的成文范围本次未能核完。")
    # Compare the audited set per claim, not the three display samples. Their
    # order can change after reordering rows with no change to the actual set.
    if not all("extra_digest" in c for c in scope.get("claim_checks",())) or not scope.get("claim_checks"):
        previously_seen = {i["smiles"] for i in previous_scope["extra_examples"]}
        if any(i["smiles"] not in previously_seen for i in scope["extra_examples"]):
            risks.append("本次发现此前未列出的额外结构示例，请核对成文范围。")
    previous_extras = {c["claim_id"]:c.get("extra_digest") for c in previous_scope.get("claim_checks",())}
    for item in scope.get("claim_checks",()):
        if item.get("extra_digest") and item["extra_digest"]!=previous_extras.get(item["claim_id"]):
            extent = "共" if item["complete"] else "至少"
            risks.append(f"权利要求 {item['number']} 的额外结构核对结果发生变化，本次{extent}发现 {item['extra_count']} 个。")

    deltas = list(_claim_changes(prior, outcome))
    repair_only = _only_repairs(before, after, changed, new_ids - old_ids, outcome)
    new_extras = {item["smiles"] for item in outcome["extras"]} - set(prior["generated_smiles"])
    for delta in deltas:
        key = delta["claim_id"]
        if delta["removed"]:
            risks.append(f"权利要求 {key} 已移除。")
        elif not delta["added"]:
            if delta["parent_changed"]:
                risks.append(f"权利要求 {key} 的引用关系已变化。")
            if delta["lost"] or delta["gained"]:
                # Recovery of missing inputs alone is expected. A different listed product,
                # or an explicit dependent restriction changing, needs a decision.
                dependent = any(c["id"] == key and c.get("parent") for c in before["claims"])
                if (delta["lost"] and not repair_only) or dependent or delta["transferred"] or new_extras:
                    label = "已列结构" if delta["complete"] else "当前已算出的结构（未核完）"
                    risks.append(f"权利要求 {key} 的{label}减少 {delta['lost']} 个，新增 {delta['gained']} 个。")
    anchors = review_anchors(old_groups, new_groups, prior, outcome, records)
    # A group title or a renumbered join is not a changed cut. Only remove
    # rows for which both the complete graph and every port agree.
    changed_verified = set(changed).intersection(old_ids, new_ids, old_terms, new_terms) - anchors.equivalent
    groups_changed = {new_terms[key][0] for key in changed_verified}
    if any(old_terms[key][0] != new_terms[key][0] for key in changed_verified):
        risks.append("有已回拼的编号转入其它通式，请确认归组。")
    if any(k in old_groups and (old_groups[k]["core"] == new_groups[k]["core"]
                                or _linked(old_groups[k]["core"]) or _linked(new_groups[k]["core"]))
           for k in groups_changed):
        risks.append("部分分子的拆分方式改变，仍能还原原结构，请核对拆分位置。")

    risks.extend(anchors.warnings())
    summary = dict(before=len(old_ids), after=len(new_ids), total=total, lost=lost,
                **anchors.summary(),
                gained=sorted(new_ids-old_ids), changed=changed, scope_lost=scope_lost,
                reasons=[dict(reason=reason, count=n) for reason,n in reasons.most_common(5)],
                scope_covered=len(scope["covered_ids"]), scope_complete=scope["complete"],
                extras=len(scope["extra_examples"]), extra_count=scope.get("extra_count",len(scope["extra_examples"])),
                checks=checks, risks=risks, claim_deltas=deltas,
                requires_confirmation=bool(force or risks or lost or scope_lost or pending))
    return migration.annotate(summary) if migration else summary
