"""Pick one useful demonstration without adopting it or applying any proposal."""

from collections import defaultdict
from time import monotonic

from markush.infrastructure import ai_preview
from markush.substituents.matching.cut_preferences import (
    check_preference,
    needs_separate_choices,
    site_instruction,
)
from markush.substituents.matching.cut_rules import lesson_boundary
from .lesson import demonstrated_conditions, matches_lesson, lesson_inputs
from .rules import measure_options
from .conditional import decision_shapes, length_question

MAX_OPTIONS = 2800
MAX_SECONDS = 8


def _blocks(keys, families):
    block, count, available = [], 0, MAX_OPTIONS
    seen = {}
    for key in keys:
        family = families[key]
        size = len(family["options"])
        if family.get("alignments") or size < 2 or size > available:
            continue
        available -= size
        # Reuse only an identical complete menu, including ordinary groups.
        # Rows with the same cut but different environments still need tracing.
        menu = tuple((o["key"], tuple(o["assignments"][key])) for o in family["options"])
        block.append((key, seen.setdefault(menu, key)))
        count += size
        if count >= 40:
            yield block, count
            block, count = [], 0
    if block:
        yield block, count


def _evidence(trial, keys, text, deadline):
    """Keep a row only after checking every option. Never truncate a single menu."""
    core, atoms = trial["core"], trial.get("atom_choices")
    families = {k: f for f in trial["families"] for k in f["ids"]}
    rows, evidence, cache = {}, {}, {}
    for block, count in _blocks(keys, families):
        ai_preview.checkpoint()
        if monotonic() >= deadline:
            break
        new = {key for key, source in block if key == source}
        measured = measure_options(trial, new, deadline, limit=count) if new else {}
        for key, source in block:
            if key != source:
                if source in rows:
                    rows[key] = families[key]["key"], rows[source][1]
                    evidence[key] = evidence[source]
                continue
            expected = {o["key"] for o in families[key]["options"]}
            if key not in measured or measured[key][1].keys() != expected:
                continue
            menu = {}
            for option in families[key]["options"]:
                ai_preview.checkpoint()
                if monotonic() >= deadline:
                    return rows, evidence
                parts = option["assignments"][key]
                values = tuple(parts)
                if values not in cache:
                    allowed = True
                    if text:
                        proposal = {"assignments": {key: parts}, "classes": [trial]}
                        allowed, _ = check_preference(text, core, proposal, atom_choices=atoms)
                        if allowed is None:
                            return {}, {}
                    try:
                        boundary = lesson_boundary(core, parts, atoms) if allowed else None
                    except (RuntimeError, ValueError):
                        boundary = None
                    cache[values] = allowed, boundary
                menu[option["key"]] = cache[values]
            rows[key] = measured[key]
            evidence[key] = menu
    return rows, evidence


def _projector(rows, evidence, lessons):
    # A rule is the conjunction of shared facts AND a single, unambiguous
    # chemical boundary. Index and reuse identical hypotheses across families.
    index = defaultdict(list)
    for key, menu in evidence.items():
        for option, (allowed, boundary) in menu.items():
            if allowed and boundary is not None:
                index[boundary].append((key, option, rows[key][1][option]))
    cache = {}
    references = {evidence[k][o][1] for k, o in lessons.items()}
    shared = demonstrated_conditions(rows, lessons)

    def project(key=None, option=None):
        if key is None:
            if len(references) != 1:
                return {}
            (boundary,) = references
            conditions = shared
        else:
            boundary = evidence[key][option][1]
            if references and boundary not in references:
                return {}
            # Adding one example can only remove previously shared facts.
            # Avoid rebuilding every example's fact set for every answer.
            conditions = demonstrated_conditions(rows, {key: option})
            if lessons:
                conditions = {
                    s: overlap
                    for s, words in shared.items()
                    if (overlap := words.intersection(conditions.get(s, ())))
                }
        if boundary is None or not conditions:
            return {}
        rule = boundary, frozenset((s, w) for s, words in conditions.items() for w in words)
        if rule not in cache:
            hits = {}
            for k, o, facts in index[boundary]:
                if matches_lesson(conditions, facts):
                    hits[k] = o if k not in hits else None
            cache[rule] = {k: o for k, o in hits.items() if o is not None}
        return cache[rule]

    return project


def _score(key, rows, project, baseline, pending, shapes):
    choices, effects = [], defaultdict(set)
    for option in sorted(rows[key][1]):
        ai_preview.checkpoint()
        hits = project(key, option)
        # Adding a demonstration can weaken the conjunction. Recheck the
        # answers including the new example, and preserve existing decisions.
        ids = []
        if hits.get(key) == option and baseline.items() <= hits.items():
            ids = sorted(pending.intersection(hits) - {key})
            for other in ids:
                effects[other].add(hits[other])
        choices.append(dict(option=option, count=len(ids), ids=ids))
    if not effects:
        return None
    counts = [c["count"] for c in choices]
    # Prefer coverage guaranteed by every answer, then the number of rows
    # whose actual option changes between hypotheses (not merely family size).
    distinct = sum(len(options) > 1 for options in effects.values())
    if not distinct and min(counts) == len(effects):
        return None  # No answer changes another row's eligibility or cut.
    menus = [len({shapes[k] for k in c["ids"]}) for c in choices]
    score = min(menus), min(counts), distinct, max(menus), max(counts), -len(choices)
    reason = f"不同回答会改变其他 {distinct} 条的建议切法。" if distinct else "不同回答能推广到的编号不同。"
    return score, dict(
        id=key,
        family=rows[key][0],
        low=min(counts),
        high=max(counts),
        affected=sorted(effects),
        choices=choices,
        menu_count=max(menus),
        reason=reason + "范围为本机估算，仍需核验。",
    )


def guide(batch, previous, records, prior, history, decisions, trial, body):
    """Read-only estimate. Only explicit manual examples influence the baseline."""
    ai_preview.checkpoint()
    started = monotonic()
    targets, lessons = lesson_inputs(trial, body, history)
    result = dict(question=None, remaining=len(targets), checked=0, partial=bool(targets))
    text = body.instruction.strip()
    resolved = site_instruction(text, trial["site_labels"])
    eligible = set(trial["cut_ids"]) | set(trial.get("reviewed_cut_ids", ()))
    if not targets or not lessons.keys() <= eligible or resolved is None or needs_separate_choices(resolved):
        return result
    # Process all examples first. A partial pass may narrow the comparison
    # pool, but it must not silently remove any constraint from the question.
    keys = [*sorted(lessons), *sorted(targets & eligible)]
    rows, evidence = _evidence(trial, keys, text, started + MAX_SECONDS * 0.9)
    if not lessons.keys() <= rows.keys():
        return result

    project = _projector(rows, evidence, lessons)
    baseline = {}
    if lessons:
        baseline = project()
        if not lessons.items() <= baseline.items():
            return result
    elif text:
        for key, menu in evidence.items():
            valid = [o for o, (allowed, _) in menu.items() if allowed]
            if len(valid) == 1:
                baseline[key] = valid[0]
    measured = targets.intersection(rows)
    pending = measured - baseline.keys()
    result["checked"] = len(measured)
    result["partial"] = len(measured) < len(targets)
    shapes = decision_shapes(rows)
    best_score = None
    for key in sorted(pending):
        ai_preview.checkpoint()
        if monotonic() >= started + MAX_SECONDS:
            result["partial"] = True
            break
        candidate = _score(key, rows, project, baseline, pending, shapes)
        if candidate and (best_score is None or candidate[0] > best_score):
            best_score, result["question"] = candidate
    if not best_score and not lessons and not text and not result["partial"] and rows:
        hint = length_question(rows, shapes, trial["site_labels"])
        if hint and monotonic() < started + MAX_SECONDS:
            result["length_question"] = hint
    return result
