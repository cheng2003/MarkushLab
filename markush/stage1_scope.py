import time
from collections import defaultdict
from itertools import product

from .chemistry import ATOM_VARIABLE, LINKED_R_VALUE, labels, linked_r_layout, linked_r_outer_bonds, molecule, rebuild
from .export import stage1_claim_body, stage1_draft
from .fragment_split import rejoin_template
from .upper_layering import canonical, option_values

MAX_SCOPE_COMBINATIONS = 2400
MAX_SCOPE_EXAMPLES = 3
SCOPE_SECONDS = 5


def _scope_slots(definition, additional=()):
    core = molecule(definition["core"])
    if core is None:
        raise ValueError("通式骨架无法解析。")
    layout = linked_r_layout(core)
    outer = linked_r_outer_bonds(core, layout)
    required = {*layout, *(f"R{number}" for number in outer),
                *(f"X{number}" for number in range(1, definition["x_sites"] + 1))}
    options = {}
    for term in (*definition["terms"], *additional):
        if atom := ATOM_VARIABLE.fullmatch(term):
            slots = {f"X{atom[1]}"}
        else:
            linked = LINKED_R_VALUE.fullmatch(term)
            fragment = molecule(linked[2] if linked else term)
            if fragment is None:
                raise ValueError("成文取代基无法解析。")
            ports = labels(fragment)
            slots = ({linked[1], *(f"R{port}" for port in ports if port in outer)} if linked
                     else {f"R{port}" for port in ports})
        if not slots or not slots <= required:
            raise ValueError("成文取值与通式连接位不一致。")
        options[term] = frozenset(slots)
    if set().union(*options.values()) != required:
        raise ValueError("成文未列齐通式的所有取值位置。")
    return frozenset(required), options


def _independent_children(definition, stop):
    """Restore concrete parent terms implied by freely combined child columns.

    Nested paragraphs enumerate actual rows. Explicit parent combination limits
    also constrain the whole fragment, including any of its child positions.
    """
    if definition["combination_limits"] is not None or definition["partial"]:
        return
    for child in definition.get("children", ()):
        if child.get("parent_id") or child.get("display_mode") != "independent":
            continue
        rows = {tuple(option_values(option)) for option in child["options"]}
        columns = [sorted(set(col), key=lambda v: v or "") for col in zip(*rows, strict=True)]
        for values in product(*columns):
            if values in rows:
                continue
            if stop():
                return
            try:
                fragment = molecule(rejoin_template(child["scaffold"], values))
            except (ValueError, RuntimeError, KeyError, IndexError) as error:
                raise ValueError("子变量独立组合不能完整还原，请核对实际配对。") from error
            marks = [a for a in fragment.GetAtoms() if not a.GetAtomicNum()] if fragment is not None else []
            if len(marks) != 1 or marks[0].GetAtomMapNum() != 1:
                raise ValueError("子变量独立组合的连接端点不完整，请核对实际配对。")
            marks[0].SetAtomMapNum(child["site"])
            yield canonical(fragment)


def _compatible_combinations(required, options, stop):
    by_slot = defaultdict(list)
    for term, slots in options.items():
        for slot in slots:
            by_slot[slot].append((term, slots))

    def visit(unused, chosen):
        if stop():
            return
        if not unused:
            yield tuple(sorted(chosen))
            return
        first = min(unused, key=lambda slot: (len(by_slot[slot]), slot))
        for term, slots in by_slot[first]:
            if stop():
                break
            if slots <= unused:
                yield from visit(unused - slots, (*chosen, term))

    return visit(required, ())


def _has_all_slots(parts, required, options):
    unused = required
    for term in parts:
        slots = options.get(term)
        if slots is None or not slots <= unused:
            return False
        unused = unused - slots
    return not unused


def audit_stage1_scope(records, rules, listed_structures, *, limit=MAX_SCOPE_COMBINATIONS, content=None):
    """Check molecules against the values used to render the independent claims."""
    if content is None:
        content = stage1_claim_body(rules, stage1_draft(rules), include_scope=True)
    expected = {row["id"]: row["key"] for row in records if not row["problems"]}
    listed = set(listed_structures)
    covered, new_keys = set(), set()
    examples, review, prepared = [], [], []
    checked = 0
    work_limited = False
    examples_limited = False
    deadline = time.monotonic() + SCOPE_SECONDS
    if not content["text_audit"]["ok"]:
        review.append("成文有限片段或图示引用存在待核对项。")
    if rules["scope"] != "finite":
        review.append("当前为部分核算，需确认完整范围。")
    child_attempts = 0

    def child_stop():
        nonlocal child_attempts, work_limited
        if checked + child_attempts >= limit or time.monotonic() >= deadline:
            work_limited = True
            return True
        child_attempts += 1
        return False

    for definition in content["scope_definitions"]:
        if definition["open_text"]:
            review.append("存在自由文字限定，需要核对其完整范围。")
            continue
        try:
            required, options = _scope_slots(definition)
        except ValueError as error:
            review.append(str(error))
            continue
        if definition["partial"]:
            review.append("存在未能完整核算的子定义或连接，已列具体取值可单独核对。")
        prepared.append((definition, required, options, set()))

    def stop():
        nonlocal work_limited
        if checked + child_attempts >= limit or time.monotonic() >= deadline:
            work_limited = True
        return work_limited

    def check(definition, parts, seen):
        nonlocal checked
        if parts in seen or stop():
            return
        seen.add(parts)
        checked += 1
        try:
            key = rebuild(definition["core"], parts, x_sites=definition["x_sites"],
                          atom_choices=definition["atom_choices"])
        except ValueError:
            if definition["combination_limits"] is not None:
                review.append("正文列出一组无法按通式回拼的关联取值。")
            return
        covered.add(key)
        if not definition["partial"] and key not in listed and key not in new_keys:
            new_keys.add(key)
            examples.append({"smiles": key, "claim_id": definition["claim_id"], "group": definition["name"],
                             "fragments": parts})

    # Try listed combinations first, checking each against the emitted values.
    # This finds witnesses even when the full cross-product is very large.
    for definition, required, options, seen in prepared:
        limits = definition["combination_limits"]
        candidates = definition["witness_candidates"] if limits is None else limits
        for parts in candidates:
            if work_limited:
                break
            parts = tuple(sorted(parts))
            if _has_all_slots(parts, required, options):
                check(definition, parts, seen)
            elif limits is not None:
                review.append("正文有一组关联取值缺少连接位或引用的片段。")
    for definition, required, options, seen in prepared:
        if definition["partial"] or definition["combination_limits"] is not None:
            continue
        try:
            additional = sorted(set(_independent_children(definition, child_stop)))
            if additional:
                required, options = _scope_slots(definition, additional)
        except ValueError as error:
            review.append(str(error))
        for parts in _compatible_combinations(required, options, stop):
            if work_limited or len(examples) >= MAX_SCOPE_EXAMPLES:
                examples_limited = not work_limited
                break
            check(definition, parts, seen)
    complete = bool(prepared) and not (review or work_limited or examples_limited)
    covered_ids = [identifier for identifier, key in expected.items() if key in covered]
    remaining_ids = [identifier for identifier, key in expected.items() if key not in covered]
    return {
        "complete": complete,
        "covered_ids": covered_ids,
        "missing_ids": remaining_ids if complete else [],
        "unverified_ids": remaining_ids if not complete else [],
        "input_issue_count": len(records) - len(expected),
        "extra_examples": examples[:MAX_SCOPE_EXAMPLES],
        "limited_groups": list(dict.fromkeys(definition["name"] for definition, *_ in prepared
                                             if definition["combination_limits"] is not None)),
        "checked_combinations": checked,
        "child_combinations": child_attempts,
        "work_limited": work_limited,
        "examples_limited": examples_limited,
        "review": list(dict.fromkeys(review)),
    }
