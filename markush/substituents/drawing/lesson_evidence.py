"""Explain locally measured alternatives. Nothing in this module is model input."""


def mismatch(options, conditions, labels, valid):
    if valid:
        sites = [labels[s] for s in labels if len({frozenset(options[o].get(s, ())) for o in valid}) > 1]
        return "仍有多种切法" + ("，请比较 " + "、".join(sites) if sites else "，请逐一核对连接方向")
    # A single site may be satisfiable in isolation but impossible when both
    # neighbouring cuts are fixed. Describe an observed witness, not a proof
    # that every possible cut in the original molecule shares that property.
    witnesses = []
    boundary = False
    for facts in options.values():
        missing = {
            s: words - facts.get(s, set())
            for s, words in conditions.items()
            if not words <= facts.get(s, set())
        }
        if not missing:
            boundary = True
        else:
            witnesses.append((len(missing), sum(map(len, missing.values())), missing, facts))
    prefix = "切口环境或文字要求未通过。" if boundary else ""
    for n, _, missing, facts in sorted(witnesses, key=lambda x: x[:2]):
        if n != 1:
            break
        (s,) = missing
        found = facts.get(s, set())
        if "从醚氧起" in missing[s] and "从氮起" in found:
            return prefix + f"相近切法中 {labels[s]} 从氮起，与要求的醚氧不符"
        if "直链亚烷基" in missing[s] and "含氧" in found:
            return prefix + f"相近切法中 {labels[s]} 含氧，不符合直链亚烷基要求"
    if boundary:
        return "片段条件不足以通过要求或示范切口环境核对"
    missing = min(witnesses, key=lambda x: x[:2])[2]
    return "相近切法中 " + "、".join(labels[s] for s in labels if s in missing) + " 不满足全部片段条件"


def choices(report):
    return {key: (pick["family"], pick["option"]) for pick in report.get("picks", ()) for key in pick["ids"]}


def step(title, before, after):
    old, new = choices(before), choices(after)
    gained = sorted(new.keys() - old.keys())
    changed = sorted(
        {k for k in old.keys() & new.keys() if old[k] != new[k]} | set(after.get("ownership_changes", ()))
    )
    lost = sorted(old.keys() - new.keys())
    detail = f"新增 {len(gained)} 条，丢失 {len(lost)} 条，归属变化 {len(changed)} 条，待核对 {after['remaining']} 条。"
    if "extra_count" in after:
        complete = after["scope_complete"]
        detail += (
            "范围已核完，" if complete else "范围未核完，至少有 "
        ) + f"清单外组合 {after['extra_count']} 个。"
    if lost:
        detail += "丢失编号 " + "、".join(lost) + "。"
    if changed:
        detail += "变化编号 " + "、".join(changed) + "。"
    return dict(title=title, detail=detail, gained=gained, lost=lost, changed=changed)


def local_report(report, groups):
    summary = (
        "本机已核对切口和回拼，请确认编号和范围再填入。"
        if report["ids"]
        else "暂未找到唯一符合的切法，请核对下方原因。"
    )
    report["analysis"] = dict(
        summary=summary,
        steps=[step("本机核对", {}, report)],
        turns=0,
        groups=[dict(reason=r, ids=ids) for r, ids in groups.items()],
    )
    return report
