"""Apply the same teaching history and exact assignment rules in drawings and design trials."""

from copy import deepcopy
from time import monotonic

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


def reusable_example(item):
    """Keep legacy explicit lessons, never promote a batch or an ordinary confirmation."""
    if not item.get("chosen") or any(item.get(k) for k in (
            "batch_source", "manual_confirmation", "review_only", "origin_unverified")):
        return False
    if "state" not in item:
        return True  # Early explicit drawings predate owner snapshots.
    owner = item["state"]
    try:
        return bool(owner and not owner.get("conflict") and owner.get("name")
                    and item.get("drawing") == drawing_key(owner["formula"])
                    and item["chosen"] == list(combo_key(owner["parts"])))
    except (KeyError, ValueError, TypeError, RuntimeError, AttributeError, IndexError):
        return False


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
        and reusable_example(history[key])
        and scoped[key]["chosen"] == list(combo_key(group["assignments"][key]))
    }
    return protected, taught


def confirmed_lessons(trial, initial, history, *, deadline=None):
    """Reprove each historical vote against one complete, current option. Never make a pick."""
    if not initial or not history or trial.get("pins") or trial.get("positions"):
        return {}
    eligible = set(trial["undoable_ids"]) - set(trial["excluded_ids"]) - set(trial["protected_ids"])
    requested = {}
    for pick in initial:
        for key in pick["ids"]:
            if key in eligible:
                requested[key] = (pick["family"], pick["option"]) if key not in requested else None
    if not requested:
        return {}
    signature = drawing_key(trial)
    scoped = for_drawing(history, signature)
    evidence = {}
    for key, row in scoped.items():
        if deadline is not None and monotonic() >= deadline:
            return {}
        if requested.get(key) and row["chosen"] and not row["excluded"] and reusable_example(history[key]):
            evidence[key] = row["chosen"]
    if not evidence:
        return {}
    matches = {}
    for family in trial["families"]:
        for option in family["options"]:
            for key, parts in option["assignments"].items():
                if deadline is not None and monotonic() >= deadline:
                    return {}
                if key not in evidence or list(combo_key(parts)) != evidence[key]:
                    continue
                pair = (family["key"], option["key"])
                # Two equivalent matches still leave no unique rule for this row.
                matches[key] = pair if key not in matches else None
    return {k: pair[1] for k, pair in matches.items() if pair and pair == requested[k]}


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


def _ring_sources(row, group, parts, pairs):
    """Prove the actual exterior and each ordered anchor in the original input."""
    from markush.revisions.mutations import term_key
    from markush.substituents.matching.site_equivalence import preview_terms

    required = {tuple(f"R{n}" for n in pair) for pair in pairs}
    sources = {}
    for term in preview_terms(row, group, parts):
        slots = tuple(term["slots"])
        if slots not in required:
            continue
        ordered = term.get("attachment_by_slot") or {}
        if (slots in sources or term.get("alignment") != "unique" or set(ordered) != set(slots)
                or not term.get("atom_indices") or not term.get("bond_indices")
                or len(set(ordered.values())) != 2 or set(ordered.values()) != set(term.get("attachment_atoms", ()))):
            return None
        sources[slots] = term_key(term["term"]), term["atom_indices"], term["bond_indices"], ordered
    return sources if sources.keys() == required else None


def matching_assignments(formula, groups, context, *, records=()):
    """Use saved values only to rank verified choices, never as new candidates."""
    from collections import Counter
    from markush.chemistry import identity, molecule
    from markush.substituents.matching.adjacent_rings import has_reversible_ports
    from markush.substituents.matching.site_equivalence import exchange_targets, preview_terms

    previous = _sibling_assignments(formula, groups, context)
    if not records or not groups or not has_reversible_ports(formula, molecule(formula["core"])):
        return previous
    signature = drawing_key(formula)
    protected = set(context.get("protected", ()))
    rows = {r["id"]: r for r in records if not r["problems"] and r["id"] not in protected}
    owners = Counter(key for group in groups for key in group["assignments"])
    for group in groups:
        if not eligible(group) or drawing_key(group) != signature:
            continue
        for key, parts in group["assignments"].items():
            if key not in rows:
                continue
            row = rows[key]
            source = molecule(row.get("raw"))
            if (not parts or group.get("pins") or owners[key] != 1 or key in group.get("partial_evidence", {})
                    or source is None or identity(source) != row["key"]):
                previous[key] = None
                continue
            # A labelled symmetric graph can have several unlabelled site maps.
            # Compare the two actual projections instead of guessing a permutation
            # or copying the old fragment into the trial.
            pairs = exchange_targets(group, parts, maps=[], include_closures=True)
            if not pairs:
                # Independent groups and a ring identical under reversal have
                # no direction to prefer. A broken old cut still needs review.
                if not preview_terms(row, group, parts):
                    previous[key] = None
                continue
            previous[key] = None
            before = _ring_sources(row, group, parts, pairs)
            if before and before == _ring_sources(row, formula, combo_key(parts), pairs):
                previous[key] = parts
    return previous


def _sibling_assignments(formula, groups, context):
    """A row must have a unique source, even when several groups share its formula."""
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
        # Destination naming is decided later, independently of the source row.
        for group in matches:
            for key, parts in group["assignments"].items():
                if key not in blocked:
                    previous[key] = parts if key not in previous and parts else None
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
                previous[key] = remap_terms(parts, mapping) if key not in previous and parts else None
    return previous


def compare_candidates(group, rows, families, preferred):
    """Show the actual source atoms of competing cuts, never a canonical SMILES index."""
    if not preferred:
        return
    from markush.substituents.matching.site_equivalence import preview_terms

    records = {row["id"]: row for row in rows}
    for family in families:
        for key in family["ids"]:
            prior = preferred.get(key)
            if not prior:
                continue
            original = combo_key(prior)
            before = None
            for option in family["options"]:
                parts = option["assignments"][key]
                if combo_key(parts) == original:
                    option.setdefault("retained_ids", []).append(key)
                    continue
                if before is None:
                    before = preview_terms(records[key], group, prior)
                after = preview_terms(records[key], group, parts)
                option.setdefault("ownership_changes", {})[key] = dict(before=before, after=after)


def adjacent_redraw_changes(groups, formula, rows, automatic):
    """Compare adjacent endpoints without changing the choice of symmetry representative."""
    from markush.chemistry import molecule
    from markush.substituents.matching.adjacent_rings import adjacent_pair
    from markush.substituents.matching.site_equivalence import preview_terms

    if not groups or not automatic:
        return []
    core = molecule(formula["core"])
    relevant = {key for key, parts in automatic.items() if any(adjacent_pair(core, part) for part in parts)}
    if not relevant:
        return []
    owners = {}
    signature = drawing_key(formula)
    for group in groups:
        keys = group["assignments"].keys() & relevant
        if not keys:
            continue
        prior = group if drawing_key(group) == signature else None
        for key in keys:
            owners[key] = prior if key not in owners else None

    changes = []
    for key, current in automatic.items():
        prior = owners.get(key)
        if not prior:
            continue
        original = prior["assignments"][key]
        if combo_key(original) == combo_key(current):
            continue
        changes.append(dict(id=key, before=preview_terms(rows[key], prior, original),
                            after=preview_terms(rows[key], formula, current)))
    return changes


def changed_selections(trial, selections):
    """Report only the selected changes, including when a row moves between groups."""
    choices = {(f["key"], o["key"]): o for f in trial["families"] for o in f["options"]}
    changes = []
    for selection in selections:
        option = choices[selection.family, selection.option]
        for key in selection.ids:
            if delta := option.get("ownership_changes", {}).get(key):
                changes.append(dict(id=key, **delta))
    return changes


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
    reserved = {old["name"] for item in history.values()
                if (old := item.get("before")) and old.get("name")}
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
        if old is None:
            continue
        if (old.get("conflict") or not old.get("name") or not (old.get("formula") or {}).get("core")
                or not isinstance(old.get("parts"), list)):
            raise Stage1Conflict(f"编号 {key} 的原归属无法唯一核实，不能撤回，请核对历史稿。")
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
