"""Collapse proven permutations of unbound ports, never alternative scaffold cuts."""
from collections import Counter, defaultdict
from itertools import permutations, product
from math import factorial, prod

from rdkit import Chem

from .chemistry import (LINKED_R_VALUE, atom_variable_count, chain_length_sites, custom_variable_label,
                        is_atom_variable, molecule, rebuild)
from .stage1_mutations import combo_key, term_key


def free_permutations(group):
    """Only unnamed, terminal, single-bond R sites at the very same achiral atom."""
    if group.get("combinations") is not None or any(
            group.get(k) for k in ("sub_definitions", "partial_evidence", "attachment", "positions")):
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
        if (not tag or tag in sites or atom.GetIsotope()
                or atom.GetFormalCharge() or custom_variable_label(atom)):
            return []
        sites.add(tag)
        # A bridge elsewhere does not bind two free siblings. Its ordered
        # internal ports belong to a different namespace (R13=...).
        if atom.GetDegree() != 1:
            continue
        root = atom.GetNeighbors()[0]
        if not root.GetAtomicNum():
            continue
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


def _fragments(terms, maps):
    fixed, fragments, ports = [], [], Counter()
    for term in terms:
        if is_atom_variable(term) or LINKED_R_VALUE.fullmatch(term):
            fixed.append(term_key(term))
            continue
        fragment = molecule(term)
        if fragment is None:
            return None
        attached = [a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()]
        if not set(attached).intersection(maps[0]):
            fixed.append(term_key(term))
            continue
        if len(attached) != 1:
            # Only the two ends of one connected path at the same free
            # pair. Never reverse a bridge between distinct scaffold atoms.
            if (len(attached) != 2 or len(Chem.GetMolFrags(fragment)) != 1
                    or {m[attached[0]] for m in maps if attached[0] in m} != set(attached)):
                return None
        fragments.append(fragment)
        ports.update(attached)
    if any(ports[k] != 1 for k in maps[0]):
        return None
    return fixed, fragments


def _renumber(fragments, mapping):
    fixed, varying = fragments
    changed = list(fixed)
    for fragment in varying:
        copy = Chem.Mol(fragment)
        for atom in copy.GetAtoms():
            port = atom.GetAtomMapNum()
            if not atom.GetAtomicNum() and port in mapping:
                atom.SetAtomMapNum(mapping[port])
        changed.append(Chem.MolToSmiles(copy, isomericSmiles=True))
    return tuple(sorted(changed))


def _rank(terms, maps):
    # Compare by numeric site order. Dummy atoms and hydrogen add no size.
    # Equal sizes use a rooted isomeric key independent of the input label.
    parsed = _fragments(terms, maps)
    keys = {}
    if parsed:
        for mol in parsed[1]:
            ends = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
            if len(ends) == 1:
                tag = ends[0].GetAtomMapNum()
                ends[0].SetAtomMapNum(1)
                keys[tag] = (mol.GetNumHeavyAtoms(), Chem.MolToSmiles(mol, isomericSmiles=True))
    return tuple(sorted(keys.items())), combo_key(terms)


def _orbit(terms, maps):
    fragments = _fragments(terms, maps)
    return {_renumber(fragments, m) for m in maps} if fragments else set()


def exchange_targets(group, parts, maps=None, *, include_closures=False):
    """Swap independent branches or the two ends of a single proven closure."""
    if group.get("attachment") or group.get("positions"):
        return {}
    maps = free_permutations(group) if maps is None else maps
    parsed = _fragments(parts, maps) if maps else None
    if not parsed:
        return {}
    terminals, closures = set(), set()
    for fragment in parsed[1]:
        ports = [a.GetAtomMapNum() for a in fragment.GetAtoms() if not a.GetAtomicNum()]
        if len(ports) == 1:
            terminals.update(ports)
        elif include_closures:
            closures.add(tuple(sorted(ports)))
    result = {}
    for mapping in maps:
        pair = sorted(i for i, j in mapping.items() if i != j)
        if len(pair) == 2 and (set(pair) <= terminals or tuple(pair) in closures):
            changed = _renumber(parsed, mapping)
            if changed != combo_key(parts):
                result[tuple(pair)] = changed
    return result


def _projected(row, group, parts):
    from .assignment_trace import input_assignment_trace
    single = {**group, "name": "核对", "assignments": {row["id"]: parts}}
    result = input_assignment_trace(row, {"groups": [single]})
    if result["status"] != "rebuilt" or len(result["assignments"]) != 1:
        return False
    checked = result["assignments"][0]
    return not checked["missing_sites"] and all(
        t["alignment"] in ("unique", "equivalent", "not_applicable") for t in checked["terms"])


def _hydrogen_pair(core, root, parts, maps):
    """One ordinary hydrogen and one independent substituent at an unlabelled carbon."""
    anchor = core.GetAtomWithIdx(root)
    ports = {a.GetAtomMapNum() for a in anchor.GetNeighbors()
             if not a.GetAtomicNum() and a.GetAtomMapNum() in maps[0]}
    if anchor.GetAtomicNum() != 6 or len(ports) != 2:
        return False
    parsed = _fragments(parts, maps)
    if not parsed:
        return False
    sizes = []
    for mol in parsed[1]:
        ends = [a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()]
        if not ports.intersection(ends):
            continue
        if len(ends) != 1 or len(Chem.GetMolFrags(mol)) != 1:
            return False
        if not mol.GetNumHeavyAtoms() and Chem.MolToSmiles(mol) != f"[H][*:{ends[0]}]":
            return False
        sizes.append(mol.GetNumHeavyAtoms())
    return len(sizes) == 2 and min(sizes) == 0 < max(sizes)


def _consistent_stereo(group, row, options, maps):
    """A row-level tetrahedron is not evidence of two interchangeable branches.

    A closure is one observed value. Both orientations must yield the same
    labelled isomeric ring and the original product, including internal stereo.
    """
    from .joint_values import verified_closures

    core = molecule(group["core"])
    roots = {a.GetNeighbors()[0].GetIdx() for a in core.GetAtoms()
             if not a.GetAtomicNum() and a.GetAtomMapNum() in maps[0]}
    first = None
    for parts in options:
        rings, centers = verified_closures(group, parts, row["id"], row["key"])
        closed = {ring["anchor"] for ring in rings.values()}
        # Only a numbering convention for H / substituent. Each orientation
        # must independently reproduce this row with its own parity proof.
        independent = (centers & roots) - closed
        if any(not _hydrogen_pair(core, i, parts, maps) for i in independent):
            return False
        signature = independent, sorted((r["anchor"], r["slots"], r["figure"], r.get("stereo", ""))
                                        for r in rings.values())
        if first is not None and first != signature:
            return False
        first = signature
    return True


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
                or len(opts) < 2 or len(item.get("alignments") or []) > 1 or item.get("candidates_truncated")):
            continue
        if item.get("unsplit"):
            # Every X choice and ordered bridge port must survive unchanged.
            # Never fold an unresolved cut or a partial assignment into an orbit.
            def fixed_terms(parts):
                return combo_key(t for t in parts if is_atom_variable(t) or LINKED_R_VALUE.fullmatch(t))
            fixed = fixed_terms(item["unsplit"])
            if (not fixed or fixed != combo_key(item["unsplit"])
                    or any(fixed_terms(option) != fixed for option in opts)):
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
                token = preserved if preserved in choices else min(choices, key=lambda k: _rank(k, maps))
                parts = choices[token]
                orbit = _orbit(parts, maps)
                if token not in orbit:
                    break
                representatives.append(parts)
                for variant in orbit:
                    choices.pop(variant, None)
            if choices or len(representatives) == len(opts):
                continue
            if any(ch in row["key"] for ch in ("@", "/", "\\")):
                if len(representatives) != 1 or not _consistent_stereo(group, row, opts, maps):
                    continue
            elif any(rebuild(group["core"], parts, x_sites=atom_variable_count(group),
                             atom_choices=group.get("atom_choices")) != row["key"]
                     for parts in representatives):
                continue
            if len(representatives) > 1:
                if item.get("unsplit"):
                    continue
                item["options"] = representatives
            elif _projected(row, group, representatives[0]):
                auto[key] = representatives[0]
                del pending[key]
                folded.append(key)
        except (ValueError, RuntimeError, OverflowError):
            # Partial evidence can never resolve a manual decision.
            continue
    return folded
