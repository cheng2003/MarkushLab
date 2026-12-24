"""Keep observed cuts and explicitly inherited limits synchronized without widening a claim."""
from collections import defaultdict
from functools import lru_cache

from rdkit import Chem

from markush.chemistry import (ATOM_VARIABLE, LINKED_R_VALUE, MAX_COMBINATIONS, MAX_ROWS, atom_variable_count,
                        chain_length_sites, decompose, draft_attachment_atoms, linked_r_layout, molecule, rebuild)


@lru_cache(maxsize=4096)
def term_key(term):
    """Normalize traversal order, retaining the variable, orientation, stereochemistry and ports."""
    if ATOM_VARIABLE.fullmatch(term):
        return term
    linked = LINKED_R_VALUE.fullmatch(term)
    part = molecule(linked[2] if linked else term)
    if part is None:
        return term
    return (linked[1] + "=" if linked else "") + Chem.MolToSmiles(part, isomericSmiles=True)


def combo_key(parts):
    return tuple(sorted(term_key(term) for term in parts))


def remap_ports(parts, port_map):
    """Rename internal ports simultaneously, leaving the variable and scaffold labels intact."""
    if not port_map:
        return parts
    updated = []
    for part in parts:
        match = LINKED_R_VALUE.fullmatch(part)
        if match and (mol := molecule(match[2])) is not None:
            changed = False
            for atom in mol.GetAtoms():
                port = atom.GetAtomMapNum()
                if not atom.GetAtomicNum() and port in port_map:
                    atom.SetAtomMapNum(port_map[port])
                    changed = True
            if changed:
                part = f"{match[1]}={Chem.MolToSmiles(mol)}"
        updated.append(part)
    return updated


def apply_linked_edit(before, group, claims, records, port_map, planner):
    """Apply validated cuts to inputs, then translate inherited limits using the same planner."""
    working = {identifier: remap_ports(parts, port_map) for identifier, parts in group["assignments"].items()}
    result = planner({**group, "assignments": working}, records)
    group["assignments"] = {**working, **result["assignments"]}
    migrate_limits(before, group, claims, claims, records, port_map=port_map, planner=planner)
    return result


def _products(group):
    """Use a request-local cache shared by clauses, including unsuccessful reconstructions."""
    @lru_cache(maxsize=MAX_COMBINATIONS)
    def product(parts):
        try:
            return rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                           atom_choices=group.get("atom_choices"))
        except (ValueError, RuntimeError):
            return None
    return product


def _limits(group, claims):
    if group.get("combinations") is not None:
        yield None, group["combinations"]
    for claim in claims:
        combos = claim.get("combinations", {}).get(group["name"])
        if combos is not None:
            yield claim["id"], combos


def inherited_limit_owners(before, after, previous_claims, claims):
    """Freeze this before migration: None identifies a group limit, a claim ID its local restriction."""
    old = dict(_limits(before, previous_claims))
    return frozenset(owner for owner, combos in _limits(after, claims) if combos == old.get(owner))


def unresolved_limits(before, after, previous_claims, claims, *, owners=None):
    """Compare the selected restrictions by product set. Owners are captured before migration."""
    if owners is not None and not owners:
        return []
    old_product, new_product = _products(before), _products(after)
    current = dict(_limits(after, claims))
    issues = []
    for owner, combos in _limits(before, previous_claims):
        if owners is not None and owner not in owners:
            continue
        old = [old_product(tuple(parts)) for parts in combos]
        new = [new_product(tuple(parts)) for parts in current.get(owner, ())]
        left, right = set(old) - {None}, set(new) - {None}
        lost, gained = len(left - right), len(right - left)
        invalid_before, invalid_after = old.count(None), new.count(None)
        if owner not in current:
            reason = "原有的组合限定未保留。"
        elif invalid_before or invalid_after:
            reason = f"原组合有 {invalid_before} 条、新组合有 {invalid_after} 条无法回拼，不能确认限定已保留。"
        elif lost or gained:
            reason = f"原组合限定的结构减少 {lost} 个，新增 {gained} 个。"
        else:
            continue
        issues.append(dict(group=before["name"], claim_id=owner, reason=reason, lost=lost, gained=gained,
                           invalid_before=invalid_before, invalid_after=invalid_after))
    return issues


def _decompose_extras(group, rows):
    """Only use decomposers that identify ambiguity. Never accept the first of several choices."""
    core = molecule(group["core"])
    if not core or atom_variable_count(group) or chain_length_sites(core):
        return {}
    layout = linked_r_layout(core)
    if any(port["atom_index"] is None for ports in layout.values() for port in ports):
        return {}  # Linked edits need their own cut planner.
    sites = draft_attachment_atoms(core)
    anchors = [(a.GetNeighbors()[0].GetIdx(), a.GetBonds()[0].GetBondType())
               for a in sites.values() if a.GetDegree() == 1]
    if len(anchors) != len(set(anchors)):
        return {}  # A single anchor cannot distinguish two same-bond R sites.
    split = decompose(rows, group["core"])
    blocked = {item["id"] for item in split["pending"]}
    destinations = {}
    for candidate in split["groups"]:
        for key, parts in candidate["assignments"].items():
            if key in destinations and combo_key(destinations[key]) != combo_key(parts):
                blocked.add(key)
            destinations[key] = parts
    return {key: parts for key, parts in destinations.items() if key not in blocked}


def _extra_limits(after, extras, old_product, new_product, port_map, planner):
    """Transform each unseen combination against its own target, never a batch representative."""
    translated, working, rows, keys = {}, {}, [], {}
    for key, parts in extras.items():
        if len(rows) >= MAX_ROWS:
            break  # Leave excess combinations unchanged for the product-difference check.
        target = old_product(tuple(parts))
        if target is None:
            continue
        identifier = str(len(rows))
        keys[identifier] = key
        working[identifier] = remap_ports(parts, port_map)
        rows.append({"id": identifier, "key": target, "problems": []})
    if not rows:
        return translated
    try:
        if planner:
            result = planner({**after, "assignments": working}, rows)
            blocked = {k for item in result.get("pending_groups", ()) for k in item["ids"]}
            candidates = {k: v for k, v in {**working, **result["assignments"]}.items() if k not in blocked}
        else:
            candidates = _decompose_extras(after, rows)
    except (ValueError, RuntimeError):
        return translated
    for row in rows:
        candidate = candidates.get(row["id"])
        if candidate is not None and new_product(tuple(candidate)) == row["key"]:
            translated[keys[row["id"]]] = candidate
    return translated


def migrate_limits(before, after, previous_claims, claims, records, *, port_map=None, planner=None, site_mapping=None):
    """Translate only inherited rows with one verified destination. Keep unresolved rows visible.

    Explicitly edited allowlists, additional unobserved combinations and narrower
    dependent claims must never be replaced with the union of observations.
    """
    owners = inherited_limit_owners(before, after, previous_claims, claims)
    if not owners:
        return
    inherited = {owner: combos for owner, combos in _limits(after, claims) if owner in owners}
    old_product, new_product = _products(before), _products(after)
    listed = {combo_key(parts): parts for combos in inherited.values() for parts in combos}
    translated = {}
    if site_mapping is not None and before["core"] != after["core"]:
        # A proven relabeling applies to the written rows independently of CSV coverage,
        # including an allowed row whose associated input is currently under review.
        from markush.substituents.matching.site_mapping import remap_terms
        for key, parts in listed.items():
            candidate = remap_terms(parts, site_mapping)
            target = old_product(tuple(parts))
            if candidate is not None and target is not None and new_product(tuple(candidate)) == target:
                translated[key] = candidate
    if len(translated) < len(listed):
        translated.update(_match_limits(before, after, records, old_product, new_product,
                                        {key: value for key, value in listed.items() if key not in translated},
                                        port_map, planner))

    def translate(parts):
        return list(translated.get(combo_key(parts), parts))

    if None in inherited:
        after["combinations"] = [translate(parts) for parts in inherited[None]]
    for claim in claims:
        if claim["id"] in inherited:
            updated = [translate(parts) for parts in inherited[claim["id"]]]
            claim["combinations"] = {**claim["combinations"], after["name"]: updated}


def _match_limits(before, after, records, old_product, new_product, listed, port_map, planner):
    """Migrate remaining rows from verified observed cuts, then solve truly unobserved rows."""
    extra = dict(listed)
    valid = {row["id"]: row["key"] for row in records if not row["problems"]}
    destinations = defaultdict(dict)
    unresolved = set()
    for identifier, original in before["assignments"].items():
        key = combo_key(original)
        if key not in listed:
            continue
        extra.pop(key, None)
        updated = after["assignments"].get(identifier)
        if updated is None or identifier not in valid:
            unresolved.add(key)
            continue
        source = old_product(tuple(original))
        # An incomplete observed cut may later be repaired on the very same scaffold.
        # A valid old combination, however, must never be retargeted to a different input.
        repair = source is None and before["core"] == after["core"]
        if ((not repair and source != valid[identifier]) or new_product(tuple(updated)) != valid[identifier]):
            unresolved.add(key)
            continue
        destinations[key][combo_key(updated)] = updated
    translated = {}
    if extra and before["core"] != after["core"]:
        translated = _extra_limits(after, extra, old_product, new_product, port_map, planner)
    for key, choices in destinations.items():
        if key not in unresolved and len(choices) == 1:
            translated[key] = next(iter(choices.values()))
    if port_map:
        for key in unresolved:
            # Preserve the pending boundary for a later repair, without producing a different molecule.
            parts = listed[key]
            pending = remap_ports(parts, port_map)
            if new_product(tuple(pending)) in (None, old_product(tuple(parts))):
                translated[key] = pending
    return translated


def migrate_revision_limits(previous, current, records):
    from markush.substituents.matching.site_mapping import site_map
    groups = {g["name"]: g for g in previous["groups"]}
    for group in current["groups"]:
        old = groups.get(group["name"])
        if old and (old["assignments"] != group["assignments"] or old["core"] != group["core"]):
            mapping = site_map(old, group) if old["core"] != group["core"] else None
            migrate_limits(old, group, previous.get("claims", []), current["claims"], records, site_mapping=mapping)
