"""Explicit length tuples and separate chemical environments, confined to one preview."""

import re
from collections import defaultdict

from markush.substituents.matching.cut_preferences import site_instruction

_NUMBER = re.compile(r"重原子数([1-9][0-9]*)")
_SITES = r"(R[1-9][0-9]*(?:、R[1-9][0-9]*)*)"
_LENGTH = re.compile(
    _SITES + r"(?:各?(?:留|保留|取)([一二两三四五六七八九]|[1-9][0-9]?)个重原子|按示范的重原子数)"
)
_VETO = re.compile(r"(R[1-9][0-9]*)(?:(?:排除|不含)([氧氮硫碳氟氯溴碘磷])|不取(甲基|乙基|醚氧|亚甲基))")


def lengths(sites, facts):
    result = []
    for site in sites:
        counts = [int(m[1]) for w in facts.get(site, ()) if (m := _NUMBER.fullmatch(w))]
        if len(counts) != 1:
            return None
        result.append(counts[0])
    return tuple(result)


def parse_request(text):
    # Try this grammar only on an explicit request. Do not soften a rejected
    # qualifier or feed a partial rule to the single-conjunction interpreter.
    compact = re.sub(r"[ \t　]+", "", text).removesuffix("。").removeprefix("请")
    first, *tail = re.split("[,，;；]", compact)
    match = _LENGTH.fullmatch(first)
    grouped = first == "按示范分组"
    if not (match or grouped):
        return None
    if re.search(r"(?<=[R0-9])\s+(?=[0-9])", text):
        raise ValueError("请连续填写位置编号和重原子个数。")
    guards = []
    for word in tail:
        veto = _VETO.fullmatch(word)
        if not veto:
            raise ValueError("排除条件无法逐项核实，请写明位置和排除的元素，或注明该位置不取的整个片段。")
        guards.append((veto[1], "含" + veto[2] if veto[2] else "仅" + veto[3]))
    if grouped:
        return (), None, guards
    sites = tuple(match[1].split("、"))
    if len(set(sites)) != len(sites):
        raise ValueError("指定的位置重复。")
    count = match[2]
    if count and len(sites) > 1 and "各" not in first:
        raise ValueError("请明确每个位置各保留几个重原子。")
    if count:
        count = int(count) if count.isdigit() else "一二三四五六七八九".index(count.replace("两", "二")) + 1
    return sites, count, guards


def compile_rule(request, rows, examples, labels, signature, common, matches):
    sites, count, guards = request
    required = set(sites) | {s for s, _ in guards}
    if not required <= labels.keys() or any(
        not required <= facts.keys() for _, menu in rows.values() for facts in menu.values()
    ):
        raise ValueError("请核对各位置名称。只能指定可完整测量的相连变量。")
    if not count and len(examples) < 2:
        raise ValueError("请先明确勾选至少两条手选示范。")
    by_boundary = defaultdict(dict)
    if not sites:
        for key, option in examples.items():
            boundary = signature(key, option)
            if boundary is None:
                raise ValueError("有示范无法唯一定位切口环境，不能按环境推广。")
            by_boundary[boundary][key] = option
        conditions = {b: common(rows, block) for b, block in by_boundary.items()}
        if not all(conditions.values()):
            raise ValueError("同组示范缺少共同的切口依据。")
        description = f"仅匹配示范中的 {len(conditions)} 种切口环境，逐组核对共同条件。"
    else:
        patterns = (
            {(count,) * len(sites)}
            if count
            else {lengths(sites, rows[key][1][option]) for key, option in examples.items()}
        )
        if None in patterns or len(patterns) > 12:
            raise ValueError("无法完整核实示范的重原子数，或示范组合超过 12 种。")
        display = "、".join(labels[s] for s in sites)
        tuples = " 或 ".join("（" + "、".join(map(str, t)) + "）" for t in sorted(patterns))
        description = f"{display} 的重原子数按整组匹配 {tuples}。仅核对列出的长度和排除条件。"
    for site, term in guards:
        description += (
            labels[site] + (" 不含 " + term[1:] if term.startswith("含") else " 不单取 " + term[1:]) + "。"
        )

    def accepts(key, option, facts):
        if any(term in facts[site] for site, term in guards):
            return False
        if sites:
            return lengths(sites, facts) in patterns
        criteria = conditions.get(signature(key, option))
        return bool(criteria and matches(criteria, facts))

    return accepts, description


def decision_shapes(rows):
    """One proxy for different decision menus. Never infer chemical equivalence."""
    result = {}
    for key, (_, menu) in rows.items():
        changing = {
            s for s in next(iter(menu.values())) if len({frozenset(facts[s]) for facts in menu.values()}) > 1
        }
        result[key] = frozenset(
            frozenset((s, frozenset(terms[s])) for s in changing) for terms in menu.values()
        )
    return result


def length_question(rows, shapes, labels):
    """Ask about a compact, testable rule when an environment cannot be projected.
    Do not return choices or infer this preference from statistical prevalence.
    """
    varied = set()
    for _, menu in rows.values():
        for site in next(iter(menu.values())):
            if len({lengths((site,), f) for f in menu.values()}) > 1:
                varied.add(site)
        if len(varied) > 6:
            return None
    if len(varied) < 3 or not varied <= labels.keys():
        return None
    best = None
    for omitted in sorted(varied):
        sites = sorted(varied - {omitted}, key=lambda s: int(s[1:]))
        ids = [
            k
            for k, (_, menu) in rows.items()
            if sum(all("重原子数1" in f.get(s, ()) for s in sites) for f in menu.values()) == 1
        ]
        score = len({shapes[k] for k in ids}), len(ids)
        if score[0] < 2 or (best and score <= best[0]):
            continue
        text = "、".join(labels[s] for s in sites) + "各留一个重原子"
        expected = "、".join(sites) + "各留一个重原子"
        if site_instruction(text, labels) != expected:
            continue
        best = score, dict(first=min(ids), count=len(ids), instruction=text)
    return best[1] if best else None
