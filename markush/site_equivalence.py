"""Collapse proven permutations of unbound ports, never alternative scaffold cuts."""
from collections import Counter, defaultdict
from itertools import permutations, product
from math import factorial, prod

from rdkit import Chem

from .chemistry import (atom_variable_count, chain_length_sites, custom_variable_label,
                        is_atom_variable, molecule, rebuild)
from .stage1_mutations import combo_key


def free_permutations(group):
    """Only unnamed, terminal, single-bond R sites at the very same achiral atom."""
    if group.get("combinations") is not None or any(
            group.get(k) for k in ("sub_definitions", "partial_evidence")):
        return []
    core = molecule(group["core"])
    if not core or chain_length_sites(core):
        return []
    # These pins have already been projected onto the accepted drawing by
    # structure_locks.validate. A real scaffold atom does not bind all of its
    # neighbours. A selected R port itself must keep its value in every orbit.
    pinned = set()
    for pin in group.get("pins") or ():
        if (pin.get("core") != group["core"] or not pin.get("atoms")
                or not set(pin["atoms"]) <= set(range(core.GetNumAtoms()))):
            return []
        pinned.update(pin["atoms"])
    siblings = defaultdict(list)
    sites = set()
    for atom in core.GetAtoms():
        if atom.GetAtomicNum():
            continue
        tag = atom.GetAtomMapNum()
        if (not tag or tag in sites or atom.GetDegree() != 1 or atom.GetIsotope()
                or atom.GetFormalCharge() or custom_variable_label(atom)):
            return []
        sites.add(tag)
        root = atom.GetNeighbors()[0]
        if not root.GetAtomicNum():
            return []
        if (root.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED or
                any(b.GetBondDir() != Chem.BondDir.NONE or b.GetStereo() != Chem.BondStereo.STEREONONE
                    for b in root.GetBonds())):
            continue
        if atom.GetIdx() not in pinned and atom.GetBonds()[0].GetBondType() == Chem.BondType.SINGLE:
            siblings[root.GetIdx()].append(tag)
    sets = [sorted(s) for s in siblings.values() if len(s) > 1]
    if not sets or prod(factorial(len(s)) for s in sets) > 48:
        return []
    return [{i: j for src, dest in zip(sets, order) for i, j in zip(src, dest)}
            for order in product(*(permutations(s) for s in sets))]


def _orbit(terms, maps):
    """Rename ports simultaneously, keeping ordered ring-closure ends distinct."""
    fragments, atoms, ports = [], [], Counter()
    for term in terms:
        if is_atom_variable(term):
            atoms.append(term)
            continue
        fragment = molecule(term)
        if fragment is None:
            return set()
        fragments.append(fragment)
        attached = [a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()]
        # Two ends of the same path at one root define a ring traversal, not
        # two independent substituents. Preserve the original direction choice.
        if len(attached) > 1 and any(
                any(mapping.get(i, i) != i and mapping[i] in attached for i in attached)
                for mapping in maps):
            return set()
        ports.update(attached)
    if any(ports[k] != 1 for k in maps[0]):
        return set()
    keys = set()
    for mapping in maps:
        changed = list(atoms)
        for fragment in fragments:
            copy = Chem.Mol(fragment)
            for atom in copy.GetAtoms():
                port = atom.GetAtomMapNum()
                if not atom.GetAtomicNum() and port in mapping:
                    atom.SetAtomMapNum(mapping[port])
            changed.append(Chem.MolToSmiles(copy, isomericSmiles=True))
        keys.add(tuple(sorted(changed)))
    return keys


def _projected(row, group, parts):
    from .assignment_trace import input_assignment_trace
    single = {**group, "name": "核对", "assignments": {row["id"]: parts}}
    result = input_assignment_trace(row, {"groups": [single]})
    if result["status"] != "rebuilt" or len(result["assignments"]) != 1:
        return False
    checked = result["assignments"][0]
    return not checked["missing_sites"] and all(
        t["alignment"] in ("unique", "equivalent", "not_applicable") for t in checked["terms"])


def collapse(group, records, auto, pending, *, protected=(), preferred=None, require_match=False):
    """Reduce only complete enumerations. Input options have passed solve_rows' rebuild check."""
    maps = free_permutations(group) if pending else []
    folded = []
    if not maps:
        return folded
    for row in records:
        key = row["id"]
        item = pending.get(key, {})
        opts = item.get("options", [])
        if (key in protected or row["problems"] or item.get("code") != "ambiguous_assignment"
                or len(opts) < 2 or item.get("unsplit") or item.get("candidates_truncated")):
            continue
        try:
            # Label order is fixed by the formula, never by input row or hit order.
            choices = {combo_key(parts): parts for parts in opts}
            original = (preferred or {}).get(key)
            preserved = combo_key(original) if original else None
            if require_match and preserved not in choices:
                continue
            representatives = []
            while choices:
                token = preserved if preserved in choices else min(choices)
                parts = choices[token]
                orbit = _orbit(parts, maps)
                if token not in orbit:
                    break
                representatives.append(parts)
                for variant in orbit:
                    choices.pop(variant, None)
            if choices or len(representatives) == len(opts):
                continue
            if any(rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                           atom_choices=group.get("atom_choices")) != row["key"]
                   for parts in representatives):
                continue
            if len(representatives) > 1:
                item["options"] = representatives
            elif _projected(row, group, representatives[0]):
                auto[key] = representatives[0]
                del pending[key]
                folded.append(key)
        except (ValueError, RuntimeError, OverflowError):
            # Partial evidence can never resolve a manual decision.
            continue
    return folded
