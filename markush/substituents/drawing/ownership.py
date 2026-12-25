"""Apply the same teaching history and exact assignment rules in drawings and design trials."""

from copy import deepcopy

from markush.contracts import Group
from markush.revisions.conflicts import Stage1Conflict
from markush.revisions.mutations import combo_key
from .identity import canonical_formula, drawing_key


def eligible(group):
    return group.get("combinations") is None and not group.get("sub_definitions")


def excluded_drawings(item):
    """Read both the first release's single exception and per-drawing exceptions."""
    excluded = set(item.get("excluded_drawings", ()))
    if item.get("excluded") and item.get("drawing"):
        excluded.add(item["drawing"])
    return excluded


def for_drawing(history, signature):
    """A row has one current lesson, but can be excluded from several other drawings."""
    scoped = {}
    for key, item in history.items():
        chosen = item.get("chosen") if item.get("drawing") == signature else None
        excluded = signature in excluded_drawings(item)
        if chosen or excluded:
            scoped[key] = {"chosen": chosen, "excluded": excluded}
    return scoped


def history_protection(group, history):
    """Return protected and reusable taught rows for this group only, before hard locks."""
    if not history:
        return set(), set()
    scoped = for_drawing(history, drawing_key(group))
    protected = group["assignments"].keys() & scoped.keys()
    taught = {
        key
        for key in protected
        if not scoped[key]["excluded"]
        and scoped[key]["chosen"]
        and not history[key].get("batch_source")
        and scoped[key]["chosen"] == list(combo_key(group["assignments"][key]))
    }
    return protected, taught


def same_formula(left, right):
    """Equivalent SMILES traversal alone must not create a fresh group.

    An identical canonical drawing can hide a different ordering of the
    internal joins. Reusing its *raw* assignments requires identical ports.
    """
    if canonical_formula(left) == canonical_formula(right):
        return True
    try:
        if drawing_key(left) != drawing_key(right):
            return False
    except (ValueError, RuntimeError, OverflowError):
        return False
    from markush.substituents.matching.site_mapping import LinkedMapping, site_map

    mapping = site_map(left, right, allow_linked=True)
    if mapping is None or any(n != m for n, m in mapping.items()):
        return False
    return not isinstance(mapping, LinkedMapping) or all(n == m for n, m in mapping.ports.items())


def matching_assignments(formula, groups, context):
    """Only a single unchanged destination can preserve the old port numbering."""
    from markush.substituents.matching.site_equivalence import free_permutations

    permutations = free_permutations(formula)
    if not permutations:
        return {}
    # An unrelated or expanded drawing must prove its own assignments. Never
    # transfer old values without a map, or treat absence of a map as a lock.
    previous = {k: None for g in groups if g.get("pins") for k in g["assignments"]}
    candidates = [g for g in groups if eligible(g) and not g.get("pins")]
    matches = [g for g in candidates if same_formula(g, formula)]
    blocked = set(context.get("protected", ())) | previous.keys()
    if matches:
        # Multiple identical destinations do not establish a unique owner.
        for group in matches:
            for key, parts in group["assignments"].items():
                if key not in blocked:
                    previous[key] = parts if len(matches) == 1 and parts else None
        return previous

    # Other R numbers can change without invalidating an independent pair.
    # Keep every interchangeable port fixed. Never infer a correspondence
    # between two differently numbered sets of interchangeable siblings.
    from markush.substituents.matching.site_mapping import remap_terms, site_map

    fixed = frozenset(permutations[0])
    mapped = []
    for group in candidates:
        old = free_permutations(dict(group, partial_evidence={}))
        if old and old[0].keys() == fixed and (mapping := site_map(group, formula, fixed=fixed)):
            mapped.append((group, mapping))
    for source, mapping in mapped:
        for key, parts in source["assignments"].items():
            if key not in blocked:
                previous[key] = remap_terms(parts, mapping) if len(mapped) == 1 and parts else None
    return previous


def fold_assignments(group, rows, auto, pending, *, existing, preferred, protected, trace=None):
    """Use the same ownership proof for a representative trial and its drawing."""
    from markush.substituents.matching.site_equivalence import collapse

    # A previous revision can contain other formulas or only part of this batch.
    # Preserve known assignments, but new rows still qualify on their own evidence.
    return collapse(
        group,
        rows,
        auto,
        pending,
        protected=protected,
        preferred=preferred,
        require_match=existing,
        trace=trace,
    )


def merge_assignments(previous, formula, applied, undo, history, *, targets=None):
    groups = deepcopy(previous["groups"]) if previous else []
    existing = {g["name"]: g for g in groups}
    reserved = {item["before"]["name"] for item in history.values() if item.get("before")}
    unavailable = existing.keys() | reserved
    destinations = {}
    for key, parts in applied.items():
        concrete = targets[key] if targets is not None else formula
        token = concrete["core"]
        if token not in destinations:
            # Identity includes X domains and the rule, not just the SMILES.
            matches = [
                g
                for g in groups
                if eligible(g)
                and g.get("attachment") == concrete.get("attachment")
                and same_formula(g, concrete)
            ]
            if len(matches) == 1:
                target = matches[0]
            else:
                prefix = "连接位置分式" if targets is not None else "手绘通式"
                name = next(
                    f"{prefix} {n}"
                    for n in range(1, len(unavailable) + 2)
                    if f"{prefix} {n}" not in unavailable
                )
                unavailable.add(name)
                target = Group(name=name, **concrete, assignments={}).model_dump()
                groups.append(target)
            destinations[token] = target
    affected = set(applied) | undo
    touched = set()
    for group in groups:
        for key in affected.intersection(group["assignments"]):
            touched.add(group["name"])
            del group["assignments"][key]
    for key, parts in applied.items():
        token = targets[key]["core"] if targets is not None else formula["core"]
        destinations[token]["assignments"][key] = parts
    for key in sorted(undo):
        old = history[key]["before"]
        if not old:
            continue
        name = old["name"]
        if name not in existing:
            restored = Group(name=name, **old["formula"], assignments={}).model_dump()
            groups.append(restored)
            existing[name] = restored
        destination = existing[name]
        if not eligible(destination) or not same_formula(destination, old["formula"]):
            raise Stage1Conflict("原通式已改变，不能直接撤回拆分示例，请先核对当前拆分结果。")
        destination["assignments"][key] = old["parts"]
    groups = [g for g in groups if g["assignments"] or g["name"] not in touched]
    if not groups or len(groups) > 1000:
        raise Stage1Conflict("撤回或拆分后需保留至少一套通式，且不超过 1000 套。")
    return groups
