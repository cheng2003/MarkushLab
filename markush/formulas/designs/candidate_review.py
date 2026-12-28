"""Read-only evidence for representative and automatic alternatives.

Keep term lists inside this calculation. A forward reconstruction, a unique
inverse assignment and approval to replace an existing decision are distinct.
"""

from collections import Counter

from markush.infrastructure.ai_preview import checkpoint
from .review import batch_review, compare_outcomes


def grouped_review(records, groups):
    """An automatic grouping is not an inverse check of one common drawing."""
    hits = Counter(key for group in groups for key in group["assignments"])
    report = batch_review(
        records,
        matched=[key for key, n in hits.items() if n == 1],
        ambiguous=[key for key, n in hits.items() if n > 1],
        pending=[],
    )
    for item in report["groups"]:
        if item["kind"] == "matched":
            item["label"] = "已分到一组"
        elif item["kind"] == "ambiguous":
            item["label"] = "出现在多个分组"
        elif item["kind"] == "other":
            item["label"] = "尚未分组"
    report["summary"] = "先核对分组与异常输入，取值和范围需另行确认。"
    return report


def _changes(records, current, other, reference, prior, fresh):
    # Exclude manual/locked or conflicting rows on *either* side of this pair.
    counts = Counter(r["id"] for r in records)
    valid = {r["id"] for r in records if not r.get("problems") and counts[r["id"]] == 1}
    valid.difference_update(current.get("held", ()), other.get("held", ()))

    def certain(item):
        return (
            valid.intersection(item["matched"])
            - set(item.get("ambiguous", ()))
            - {p["id"] for p in item.get("unresolved", ())}
        )

    before, after = certain(other), certain(current)
    overlap = before & after
    # A resumed or transferred shortlist can lack raw inverse terms. Never
    # equate two cuts on the strength of IDs, counts or matching formulas.
    prior, fresh = prior or {}, fresh or {}
    known = overlap.intersection(prior, fresh)
    changes = compare_outcomes({k: prior[k] for k in known}, {k: fresh[k] for k in known})
    return dict(
        reference=reference,
        gained=sorted(after - before),
        lost=sorted(before - after),
        changed=changes["changed"],
        unverified=sorted(overlap - known),
    )


def candidate_review(
    records, option, *, limited=False, other=None, reference=None, prior=None, fresh=None, read_only=False
):
    report = batch_review(
        records,
        matched=option["matched"],
        ambiguous=option["ambiguous"],
        pending=option["unresolved"],
        protected=option.get("held", ()),
        limited=limited,
    )
    groups = {item["kind"]: item["ids"] for item in report["groups"]}
    if limited and not groups.get("unfinished"):
        report["summary"] = "候选搜索未完成。下面只列当前方案的核对结果。"
    elif report["complete"]:
        report["summary"] = "本项已匹配整批，仍需核对取值和组合范围。"
    if read_only:
        report["summary"] = "仅供对照原始输入，不能改动当前稿。"

    change = {}
    if other is not None:
        change = _changes(records, option, other, reference, prior, fresh)
        if any(change[key] for key in ("lost", "gained", "changed", "unverified")):
            report["comparison"] = change
    # Do not reorder the server's candidates or override an explicit choice.
    for keys, reason in (
        (groups.get("unfinished"), "归属还没有算完，先补算再判断。"),
        (change.get("lost"), "对照方案可直接匹配，这里仍需核对。"),
        (change.get("changed"), "两种切分的取值记录不同，请核对连接位置。"),
        (groups.get("ambiguous"), "有多种归属，请先核对切分。"),
        (groups.get("stereo"), "请核对原始立体信息。"),
        (change.get("unverified"), "缺少逐位对照依据，暂不能确认两种归属相同。"),
        (change.get("gained"), "本项新增匹配，组合范围请在保存预览中核对。"),
        (groups.get("mismatch"), "当前通式未能匹配，可对照其他候选或分组。"),
    ):
        if keys:
            report["focus"] = f"先看 {keys[0]}。{reason}"
            break
    return report


def review_candidates(records, options, evidence, *, limited, read_only=False):
    """Attach summaries only after local validation and any ranking request."""
    by_id = {o["id"]: o for o in options if o.get("id")}
    for item in options:
        checkpoint()
        prior = by_id.get(item.get("parent"))
        if prior is not None:
            label = "上一步候选"
        else:
            prior = next((o for o in options if o is not item), None)
            label = (prior or {}).get("name") or (
                "初始单图"
                if prior is not None and "id" not in prior
                else "原始试算第 2 项"
                if item is options[0]
                else "原始试算首项"
            )
        item["review"] = candidate_review(
            records,
            item,
            limited=limited,
            other=prior,
            reference=label,
            prior=evidence.get((prior or {}).get("id")),
            fresh=evidence.get(item.get("id")),
            read_only=read_only,
        )
