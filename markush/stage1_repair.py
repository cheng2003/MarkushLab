"""Evaluate linked-variable suggestions against a complete, isolated copy of the saved draft."""
from collections import Counter, defaultdict
from copy import deepcopy

from .stage1_mutations import combo_key, migrate_limits
from .stage1_validation import check_repair
from .work import calculate


class RepairFeedback:
    """Explicit allowlist for model input. Project, record and claim names stay local."""

    def __init__(self, group, records, outcome, include_structures=False):
        self.group = group
        self.include_structures = include_structures
        self.products = {r["id"]: r["key"] for r in records if not r["problems"]}
        self.verified = set(outcome["verified_ids"])
        self.issues = defaultdict(list)
        for issue in outcome["validation"]["issues"]:
            if issue["group"] == group["name"]:
                self.issues[issue.get("id")].append((issue["code"], tuple(issue["sites"])))
        self.scope = outcome["draft_scope"]

    def summary(self):
        scope = self.scope
        result = {
            "inputs": len(self.products), "rebuilt": len(self.verified),
            "coverage_checked": scope["complete"], "covered": len(scope["covered_ids"]),
            "missing": len(scope["missing_ids"]), "unverified": len(scope["unverified_ids"]),
            "extra_examples": len(scope["extra_examples"]),
        }
        if self.include_structures:
            result["core"] = self.group["core"]
            good = [key for key in self.group["assignments"]
                    if key in self.verified and key in self.products and not self.issues.get(key)]
            result["verified_examples"] = self._examples(good, 2)
        return result

    def _examples(self, identifiers, limit):
        examples = []
        for key in identifiers:
            if key not in self.products:
                continue
            example = {"molecule": self.products[key], "parts": self.group["assignments"][key]}
            if example not in examples:
                examples.append(example)
                if len(examples) == limit:
                    break
        return examples

    def diagnostics(self, identifiers):
        issues = Counter(item for key in identifiers for item in set(self.issues.get(key, ())))
        result = {
            "rebuilt": sum(key in self.verified for key in identifiers),
            "issues": [{"code": code, "sites": sites, "count": count}
                       for (code, sites), count in sorted(issues.items())[:12]],
        }
        if self.include_structures:
            result["affected_examples"] = self._examples(identifiers, 2)
        return result


def repair_group(rules, name):
    group = next((g for g in rules["groups"] if g["name"] == name), None)
    if group is None:
        raise ValueError("当前草稿中没有该通式，请刷新后核对。")
    return group


class _RejectedRows(ValueError):
    def __init__(self, reason, identifiers):
        super().__init__(reason)
        self.identifiers = set(identifiers)


def evaluate_repair(rules, records, previous, name, assignments, selected):
    """Rebuild the entire batch. User edits accompanying a suggestion undergo the same checks."""
    original = repair_group(rules, name)
    old = original["assignments"]
    if old.keys() != assignments.keys() or len(selected) != len(set(selected)) or not set(selected) <= old.keys():
        raise ValueError("建议中的编号缺失、重复或与当前通式不符。")
    changed = {key for key in old if combo_key(old[key]) != combo_key(assignments[key])}
    if not selected or not set(selected) <= changed:
        raise _RejectedRows("所选编号已处理或取值未变化，请刷新后核对。", set(selected) - changed)
    protected = changed.intersection(previous["verified_ids"])
    if protected:
        raise _RejectedRows("修正会改动已回拼的编号，请保留原有结果，或单独进行人工调整。", protected)

    draft = deepcopy(rules)
    group = repair_group(draft, name)
    for identifier in changed:
        group["assignments"][identifier] = assignments[identifier]
    migrate_limits(original, group, rules["claims"], draft["claims"], records)
    # Keep nested definitions intact. A repair that invalidates them needs human review.
    outcome = calculate(records, draft, [], lambda _: None)
    try:
        check_repair(previous, outcome, changed)
    except ValueError as error:
        failed = changed.difference(outcome["verified_ids"])
        failed.update(changed.intersection(outcome["draft_scope"]["missing_ids"]))
        failed.update(changed.intersection(i.get("id") for i in outcome["validation"]["issues"]))
        raise _RejectedRows(str(error), failed) from error
    return draft, outcome


def _exclude_failed_groups(proposal, failed):
    """Drop whole review groups, preserving the common cut and examples of every remaining class."""
    groups = proposal.get("classes", proposal["recommendations"])
    excluded = {key for item in groups if failed.intersection(item["ids"]) for key in item["ids"]}
    kept = {key: parts for key, parts in proposal["assignments"].items() if key not in excluded}
    if not excluded or not kept:
        return None
    remaining = [r for r in proposal["recommendations"] if excluded.isdisjoint(r["ids"])]
    count = len(proposal["recommendations"]) - len(remaining)
    reduced = {**proposal, "assignments": kept, "recommendations": remaining,
               "remaining_groups": proposal["remaining_groups"] + count}
    if "classes" in proposal:
        reduced["classes"] = [item for item in groups if excluded.isdisjoint(item["ids"])]
    return reduced


def preview_repair(rules, records, previous, working, proposal):
    """Never persist trial results. The saved selection is checked again under the same policy."""
    selected = proposal["assignments"]
    original = repair_group(rules, working["name"])
    outcome = previous
    reason = ""
    withheld = []
    if selected:
        # At most one local retry, with no second model call. A batch-wide failure
        # cannot be attributed to a specific group and must block the proposal.
        for attempt in range(2):
            updated = {**original["assignments"], **working["assignments"], **selected}
            try:
                _, outcome = evaluate_repair(rules, records, previous, working["name"], updated, list(selected))
                break
            except ValueError as error:
                if not attempt and isinstance(error, _RejectedRows) and error.identifiers:
                    reduced = _exclude_failed_groups(proposal, error.identifiers)
                    if reduced:
                        withheld = [key for key in selected if key not in reduced["assignments"]]
                        proposal, selected = reduced, reduced["assignments"]
                        continue
                reason = str(error)
                break
    else:
        reason = "本次没有得到可校验的修正建议，原取值已保留。"
    scope = outcome["draft_scope"]
    count = len(outcome["verified_ids"])
    return {**proposal, "repair_preview": {
        "before": len(previous["verified_ids"]), "after": count, "total": len(records),
        "protected": len(previous["verified_ids"]), "remaining": len(records) - count,
        "selected": len(selected), "can_apply": not reason, "withheld_ids": withheld,
        "reason": reason or (f"已保留 {len(withheld)} 条待人工核对的原取值。" if withheld else ""),
        "status": outcome["validation"]["status"], "scope_complete": scope["complete"],
        "extra_count": len(scope["extra_examples"]),
    }}
