"""Read-only partitions of a submitted batch, shared across drawing and design tasks."""

from collections import Counter, defaultdict
from markush.revisions.mutations import combo_key

_LABELS = {
    "matched": "本机已匹配",
    "protected": "保留原有决定",
    "ambiguous": "有多种归属",
    "unfinished": "核算未完成",
    "mismatch": "当前通式不匹配",
    "stereo": "需核对立体信息",
    "invalid": "输入需修正",
    "other": "需单独核对",
}
_ACTIONS = {
    "retry": "先补算未完成的编号，暂不据此调整通式。",
    "choose": "先核对有多种归属的编号，再考虑将相同规则用于其他编号。",
    "compare": "可比较局部调整或另列通式，原图仍保留。",
    "verify": "请先检查输入、连接或立体信息。",
    "retain": "已保留现有决定。",
}


def batch_review(records, *, matched, ambiguous, pending, protected=(), limited=False):
    """Partition by original ID. Unknown or conflicting evidence is never a positive."""
    matches, choices, held = map(set, (matched, ambiguous, protected))
    reasons = {item["id"]: item.get("code") for item in pending}
    groups = defaultdict(list)
    counts = Counter(r["id"] for r in records)
    for row in records:
        key = row["id"]
        code = reasons.get(key)
        if row.get("problems") or code == "invalid_input" or counts[key] != 1:
            kind = "invalid"
        elif key in held:
            kind = "protected"
        elif code in ("calculation_failed", "search_limited", "ownership_pending"):
            kind = "unfinished"
        elif key in choices:
            kind = "ambiguous"
        elif key in matches and key not in reasons:
            kind = "matched"
        elif code in ("stereo_missing", "stereo_conflict"):
            kind = "stereo"
        elif code == "template_mismatch" and key not in matches:
            kind = "mismatch"
        else:
            kind = "other"
        groups[kind].append(key)
    action = "retain"
    if limited or groups.get("unfinished"):
        action = "retry"
    elif groups.get("ambiguous"):
        action = "choose"
    elif groups.get("mismatch"):
        action = "compare"
    elif any(groups.get(k) for k in ("invalid", "stereo", "other")):
        action = "verify"
    return dict(
        total=len(records),
        complete=bool(records) and action == "retain" and not groups.get("protected"),
        next=action,
        summary=_ACTIONS[action],
        limited=bool(limited),
        groups=[dict(kind=k, label=label, ids=groups[k]) for k, label in _LABELS.items() if groups.get(k)],
    )


def compare_outcomes(before, after):
    """An added variable alone is not proof an old term moved. Report lost old terms."""
    gained = sorted(after.keys() - before.keys())
    lost = sorted(before.keys() - after.keys())
    changed = sorted(
        k
        for k in before.keys() & after.keys()
        if Counter(combo_key(before[k])) - Counter(combo_key(after[k]))
    )
    return dict(gained=gained, lost=lost, changed=changed, preserved=not lost and not changed)
