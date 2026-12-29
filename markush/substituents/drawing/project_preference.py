"""Replay a narrow lesson on current menus, without retaining the examples.

These digests identify features, not permissions or verified picks. A browser
can supply any value. Recheck every menu, example and draft on every use.
"""

from collections import defaultdict

from pydantic import ValidationError

from markush.contracts import ProjectPreference
from .conditional import lengths
from .identity import drawing_key, value_digest


def _context(scope, trial):
    return value_digest(("cut-preference-v1", scope, drawing_key(trial), trial["site_labels"]))


def _terms(context, facts):
    return {
        value_digest((context, site, word)): (site, word) for site, words in facts.items() for word in words
    }


def issue(scope, trial, rows, lessons, signature, common, explicit):
    """Only default environment, grouped environment or complete length tuples."""
    sites, count, guards = explicit or ((), None, ())
    if not scope or count or guards or len(lessons) < 2:
        return None
    context = _context(scope, trial)
    if sites:
        patterns = {lengths(sites, rows[k][1][o]) for k, o in lessons.items()}
        if None in patterns:
            return None
        groups = [[value_digest((context, sites, pattern))] for pattern in sorted(patterns)]
    else:
        blocks = defaultdict(dict)
        for key, option in lessons.items():
            boundary = signature(key, option)
            if boundary is None:
                return None
            blocks[boundary][key] = option
        groups = []
        for boundary, block in blocks.items():
            required = _terms(context, common(rows, block))
            if not required:
                return None
            groups.append([value_digest((context, boundary)), *sorted(required)])
    groups.sort()
    try:
        rule = ProjectPreference(
            basis=value_digest((context, sites, groups)), sites=list(sites), groups=groups
        )
    except ValidationError:
        return None
    return rule.model_dump()


def replay(scope, trial, rule, rows, signature):
    context = _context(scope, trial)
    sites, groups = rule.sites, rule.groups
    if not scope or rule.basis != value_digest((context, sites, groups)):
        raise ValueError("项目规则与当前账号、项目或通式不匹配。")
    labels = trial["site_labels"]
    if sites:
        if (
            not set(sites) <= labels.keys()
            or len(set(sites)) != len(sites)
            or any(len(group) != 1 for group in groups)
            or any(not set(sites) <= facts.keys() for _, menu in rows.values() for facts in menu.values())
        ):
            raise ValueError("当前切口不能完整核对项目规则中的位置。")
        patterns = {key for (key,) in groups}

        def length_match(key, option, facts):
            measured = lengths(sites, facts)
            return measured is not None and value_digest((context, sites, measured)) in patterns

        names = "、".join(labels[s] for s in sites)
        return length_match, f"按项目规则核对 {names} 的整组重原子数。相同长度不保证元素相同。"

    blocks = {key: set(terms) for key, *terms in groups}
    if len(blocks) != len(groups) or not all(blocks.values()):
        raise ValueError("项目切口规则不完整。")

    def environment_match(key, option, facts):
        boundary = signature(key, option)
        if boundary is None:
            return False
        required = blocks.get(value_digest((context, boundary)))
        return bool(required and required <= _terms(context, facts).keys())

    return environment_match, f"按项目规则核对 {len(groups)} 种切口环境和各组的全部共同条件。"
