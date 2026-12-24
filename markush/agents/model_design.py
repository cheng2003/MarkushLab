"""Bounded, local comparison of alternative drawings suggested in one WorkBuddy turn."""
from time import monotonic

from markush.formulas.total_formula import same_formula

STRATEGY = {
    "rings": "保留环系", "linker": "改变桥接位置", "boundary": "调整切分边界",
    "compact": "减少变量", "position": "统一连接位置",
}
CAUTION = {
    "scope": "复核自由组合范围", "direction": "确认两个端点的连接方向",
    "size": "检查大取代基是否需要继续拆分", "stereo": "核对原始立体标记",
}


def model_comparison(summary):
    """Positive list of scalar counts. No labels, raw drawings, failed rows or free text."""
    if not isinstance(summary, dict):
        return None
    fields = ("ring_min", "fixed", "variables")
    count = summary.get("group_count")
    if type(count) is not int or not 0 < count <= 100000:
        return None
    drawings = []
    for item in summary.get("drawings", [])[:4]:
        if isinstance(item, dict) and all(type(item.get(k)) is int and 0 <= item[k] <= 100000 for k in fields):
            drawings.append({k: item[k] for k in fields})
    return {"group_count": count, "drawings": drawings}


def refinement_context(rules, local):
    # Context lives in the job snapshot. A later local calculation cannot change the prompt.
    drawings = []
    for item in [local, *local.get("designs", [])[:3]]:
        stats = item.get("summary") or {}
        if stats.get("fixed_atoms"):
            drawings.append({"ring_min": stats.get("largest_ring"), "fixed": sum(stats["fixed_atoms"]),
                             "variables": stats.get("variables")})
    return {"comparison": model_comparison({"group_count": len(rules["groups"]), "drawings": drawings}),
            "limits": rules.get("write_combination_limits", False)}


def _comparison(response, comparison):
    index = response.local_choice
    if not index or not comparison or not response.focus or index > len(comparison["drawings"]):
        return None
    values = comparison["drawings"][index - 1]
    return {"focus": STRATEGY[response.focus], **values}


def evaluate(records, candidates, response, context, comparison, invalid, deadline):
    from markush.formulas.design import assess, check_ownership

    options = []
    equivalent = 0
    for candidate, strategy, caution in candidates:
        if monotonic() >= deadline:
            break
        group = candidate["group"]
        try:
            if (any(same_formula(old["group"], group) for old, _ in options)
                    or any(same_formula(old, group) for old in context.get("existing", []))):
                equivalent += 1
                continue
            alignment = check_ownership(records, group, candidate["alignment"])
            option = assess(records, [group], alignment, "variable", bool(context.get("limits")))
        except (ValueError, TypeError, RuntimeError, KeyError):
            option = None
        if not option:
            invalid += 1
            continue
        option["id"] = "model-" + option["id"]
        stats = option["summary"]
        stats.update(strategy=STRATEGY.get(strategy), caution=CAUTION.get(caution),
                     max_fragment=candidate["metrics"]["max_fragment_atoms"])
        if (stats["validation"] == "expanded" and stats["complete"] and stats["extra"]
                and not context.get("limits") and monotonic() < deadline):
            # This is a local change in claim scope, not a fourth AI drawing.
            # Keep the wider verdict. Offer a separate, explicit preview only
            # when the measured combinations pass all checks independently.
            try:
                limited = assess(records, [group], alignment, "variable", True)
            except (ValueError, TypeError, RuntimeError, KeyError):
                limited = None
            if limited and limited["summary"]["clean"]:
                stats["observed_preview"] = option["id"] + "-observed"
        options.append(({**candidate, "alignment": alignment}, option))
    comparison_note = _comparison(response, comparison)
    if not options:
        if equivalent and not invalid:
            return {"status": "equivalent", "message": "模型给出的通式与已有方案等价。"}
        return {"status": "no_candidate", "message": "模型画法未通过本机整批复核，请保留原稿。"}
    # Preserve user-preference ordering within a verdict, never promote an
    # unchecked drawing over one whose ownership and scope have been proved.
    options.sort(key=lambda pair: not pair[1]["summary"]["clean"])
    for number, (_, option) in enumerate(options, 1):
        option["summary"]["title"] = f"模型方案 {number}"
    return {**options[0][0], "designs": [option for _, option in options],
            "assessment": {"local": comparison_note, "rejected": invalid, "equivalent": equivalent}}
