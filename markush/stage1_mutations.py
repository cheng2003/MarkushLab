"""Keep observed cuts and explicitly inherited limits synchronized without widening a claim."""
from collections import defaultdict
from functools import lru_cache

from rdkit import Chem

from .chemistry import ATOM_VARIABLE, LINKED_R_VALUE, atom_variable_count, molecule, rebuild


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


def _remap_ports(parts, port_map):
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
    working = {identifier: _remap_ports(parts, port_map) for identifier, parts in group["assignments"].items()}
    result = planner({**group, "assignments": working}, records)
    group["assignments"] = {**working, **result["assignments"]}
    migrate_limits(before, group, claims, claims, records, port_map=port_map, planner=planner)
    return result


def _extra_limits(before, after, inherited, port_map, planner):
    """Verify each additional allowed row against its own old product, outside the input batch."""
    observed = {combo_key(parts) for parts in before["assignments"].values()}
    extra = {}
    for combos in inherited:
        for parts in combos:
            key = combo_key(parts)
            if key not in observed:
                extra.setdefault(key, parts)
    if not extra:
        return {}
    working, records = {}, []
    for index, parts in enumerate(extra.values()):
        identifier = str(index)
        working[identifier] = _remap_ports(parts, port_map)
        try:
            product = rebuild(before["core"], parts, x_sites=atom_variable_count(before),
                              atom_choices=before.get("atom_choices"))
        except ValueError:
            continue
        records.append({"id": identifier, "key": product, "problems": []})
    result = planner({**after, "assignments": working}, records)
    working.update(result["assignments"])
    return {key: working[str(index)] for index, key in enumerate(extra)}


def migrate_limits(before, after, previous_claims, claims, records, *, port_map=None, planner=None):
    """Translate only inherited rows with one verified destination. Keep unresolved rows visible.

    Explicitly edited allowlists, additional unobserved combinations and narrower
    dependent claims must never be replaced with the union of observations.
    """
    name = after["name"]
    inherited = []
    if after.get("combinations") is not None and after["combinations"] == before.get("combinations"):
        inherited.append(after["combinations"])
    old = {c["id"]: c.get("combinations", {}).get(name) for c in previous_claims}
    for claim in claims:
        combos = claim.get("combinations", {}).get(name)
        if combos is not None and combos == old.get(claim["id"]):
            inherited.append(combos)
    if not inherited:
        return
    valid = {row["id"]: row["key"] for row in records if not row["problems"]}
    destinations = defaultdict(dict)
    unresolved = set()
    for identifier, original in before["assignments"].items():
        key = combo_key(original)
        updated = after["assignments"].get(identifier)
        if updated is None or identifier not in valid:
            unresolved.add(key)
            continue
        try:
            product = rebuild(after["core"], updated, x_sites=atom_variable_count(after),
                              atom_choices=after.get("atom_choices"))
        except ValueError:
            unresolved.add(key)
            continue
        if product != valid[identifier]:
            unresolved.add(key)
            continue
        destinations[key][combo_key(updated)] = updated
    extra = _extra_limits(before, after, inherited, port_map, planner) if planner else {}
    for combos in inherited:
        for index, combo in enumerate(combos):
            key = combo_key(combo)
            choices = destinations.get(key, {})
            if key in extra:
                combos[index] = list(extra[key])
            elif key not in unresolved and len(choices) == 1:
                combos[index] = list(next(iter(choices.values())))
            elif port_map and key in unresolved:
                # A later edit must still be able to find this row by its unchanged
                # chemical boundary, even when an added site reserved its old port.
                combos[index] = _remap_ports(combo, port_map)


def migrate_revision_limits(previous, current, records):
    groups = {g["name"]: g for g in previous["groups"]}
    for group in current["groups"]:
        old = groups.get(group["name"])
        if old and old["assignments"] != group["assignments"]:
            migrate_limits(old, group, previous.get("claims", []), current["claims"], records)
