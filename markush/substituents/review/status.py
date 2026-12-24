"""Review status and summaries for both stages of a saved assignment.

A row can pass chemical verification but still need its fragment mapping checked.
The first digest precedes that check. Recompute its summaries from the final
rows without rewriting the input or treating a stereo skip as approval.
"""
from collections import Counter


INCOMPLETE_CODES = frozenset({
    "search_limited", "calculation_failed", "prior_unresolved", "mapping_limit", "timeout",
    "ambiguous_assignment", "stereo_missing", "ambiguous_chain_length",
})

# The serialized order is part of the digest used by existing clients.
STATUS_ORDER = (
    "verified", "skipped", "ambiguous", "unconfirmed", "review", "unverified",
    "invalid", "unassigned", "incomplete", "excluded",
)


def is_confirmed(row):
    """Only for review counts. Never use this as authority to modify or approve a draft."""
    return row["status"] in ("verified", "skipped")


def pending_count(rows):
    return sum(not is_confirmed(row) for row in rows)


def initial_status(record, trace, info, code, reasons, *, verified):
    """Return the row's initial disposition and ordered explanations before checking cells."""
    errors = list(reasons)
    disposition = info.get("disposition")
    if info.get("reason"):
        errors.append(info["reason"])
    if record["problems"]:
        status = "invalid"
    elif disposition == "undecided":
        status = "ambiguous" if info.get("choices", 0) > 1 else "unconfirmed"
        if not info.get("reason"):
            errors.append("有多种可还原的变量归属，请比较切口后确认。" if status == "ambiguous" else "仍需确认切分位置。")
    elif disposition in ("excluded", "undo"):
        status = "excluded"
        errors.append("已手动排除，未参与本次提取。" if disposition == "excluded" else "已撤回之前的拆分选择。")
    elif not trace["assignments"] and code in INCOMPLETE_CODES:
        status = "incomplete"
    elif not trace["assignments"]:
        status = "unassigned" if disposition == "unmatched" else "incomplete"
        if not errors:
            errors.append("尚无匹配结论，请重新试算。" if status == "incomplete" else "当前通式无法匹配。")
    elif trace["status"] != "rebuilt" or not verified:
        status = "unverified"
    elif errors or record.get("warnings"):
        status = "review"
    else:
        status = "verified"
    return status, list(dict.fromkeys(errors))


def finish_row(row, record, preference):
    """Cell issues take precedence over the preference to skip an unspecified stereo warning."""
    if row["status"] == "verified" and row["reasons"]:
        return dict(row, status="review")
    if (row["status"] == "review" and row["rebuilt"] and not row["reasons"]
            and record.get("warnings") == ["unspecified_stereo"]):
        skip = preference.get("records", {}).get(str(row["line"]), preference["skip"])
        return dict(row, status="skipped" if skip else "review", stereo_only=True)
    return row


def missing_fragment(row):
    """Preserve the lock. Only a previously verified assignment can qualify for manual re-cutting."""
    reason = "完整片段或切口缺少唯一的来源映射，请对照原分子核查。"
    updated = dict(row, reasons=[*row["reasons"], reason])
    if is_confirmed(row):
        updated["fragment_review_only"] = row["status"] == "verified"
        updated["status"] = "review"
        updated.pop("stereo_only", None)
    return updated


def summarize(rows, columns, formulas):
    """Derive every pending occurrence and count from one set of rows, without mutating inputs."""
    by_line = {}
    counts, assigned, confirmed = Counter(), Counter(), Counter()
    for row in rows:
        by_line[row["line"]] = row
        counts[row["status"]] += 1
        # A source contributes at most once to each formula, even with repeated assignments.
        for name in set(row["groups"]):
            assigned[name] += 1
            if is_confirmed(row):
                confirmed[name] += 1

    def with_pending(value):
        pending = [by_line[n]["id"] for n in value["lines"] if not is_confirmed(by_line[n])]
        return dict(value, pending=pending)

    variables = [dict(c, values=[with_pending(v) for v in c["values"]]) for c in columns]
    diagrams = [dict(name=name, assigned=assigned[name], confirmed=confirmed[name], fixed=fixed)
                for name, fixed in formulas]
    return dict(variables=variables, counts={s: counts[s] for s in STATUS_ORDER}, diagrams=diagrams)
