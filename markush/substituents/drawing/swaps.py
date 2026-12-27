"""Bounded position exchanges in ordinary two-option drawing families."""

from collections import Counter, defaultdict
from itertools import combinations
from time import monotonic

from rdkit import Chem

from markush.chemistry import ATOM_VARIABLE, LINKED_R_VALUE, molecule
from markush.revisions.mutations import combo_key
from markush.substituents.notation import fragment_sites, short_substituent_name


def _exchange(term, a, b):
    """Move only two dummy labels. Retain orientation, bond types and stereochemistry."""
    part = molecule(term)
    if part is None:
        raise ValueError("Invalid fragment")
    for atom in part.GetAtoms():
        if not atom.GetAtomicNum():
            port = atom.GetAtomMapNum()
            if port in (a, b):
                atom.SetAtomMapNum(b if port == a else a)
    return Chem.MolToSmiles(part, isomericSmiles=True)


def _anchors(options, key):
    # Require an exact exchange across both complete assignments. In particular,
    # a shared terminal fragment alone does not establish a common bridge direction.
    (first, second) = options
    left, right = (Counter(combo_key(o["assignments"][key])) for o in options)
    before, after = list((left - right).elements()), list((right - left).elements())
    if len(before) != 2 or len(after) != 2:
        return
    # Unchanged X values belong to the fixed scaffold. A different X value
    # on either side is a second decision, never a position-only exchange.
    if any(ATOM_VARIABLE.fullmatch(t) for t in (*before, *after)):
        return
    if any(LINKED_R_VALUE.fullmatch(t) for t in (*left, *right)):
        return
    sites = [fragment_sites(t) for t in before]
    ports = tuple(sorted((*sites[0], *sites[1])))
    if len(ports) not in (2, 3) or len(set(ports)) != len(ports) or any(len(s) not in (1, 2) for s in sites):
        return
    if any(set(fragment_sites(t)) & set(ports) for t in (left & right)):
        return
    for a, b in combinations(ports, 2):
        if (a in sites[0]) == (b in sites[0]):
            continue
        moved = [_exchange(t, a, b) for t in before]
        if sorted(moved) != sorted(after):
            continue
        for s, t, u in zip(sites, before, moved, strict=True):
            # Canonical anchor always on a. The option order may differ by family.
            pair = (first, second) if a in s else (second, first)
            anchor = t if a in s else u
            yield (ports, a, b, anchor), dict(inside=pair[0]["key"], outside=pair[1]["key"])


def _label(anchor, a, labels):
    fixed = [n for n in fragment_sites(anchor) if n != a]
    if fixed:
        return f"连着{labels[f'R{fixed[0]}']}的桥连片段"
    if anchor == f"[H][*:{a}]":
        return "氢"
    return short_substituent_name(anchor) or anchor.replace(f"[*:{a}]", "*")


def swap_members(trial, pending, deadline, budget):
    """Offer a shared value only across different families with the same port set."""
    if (
        trial.get("pins")
        or trial.get("positions")
        or trial.get("network", {}).get("blocked")
        or trial.get("stereo_rings")
        or trial.get("position_choices")
    ):
        return
    labels = trial["site_labels"]
    if len(set(labels.values())) != len(labels):
        return
    blocked = {
        k
        for name in ("cut_ids", "reviewed_cut_ids", "protected_ids", "undoable_ids", "excluded_ids")
        for k in trial.get(name, ())
    }
    groups = defaultdict(dict)
    for family in trial["families"]:
        options = family["options"]
        if family.get("alignments") or len(options) != 2:
            continue
        for key in family["ids"]:
            if key not in pending or key in blocked or any(key in o["suggested_ids"] for o in options):
                continue
            budget -= 2
            if budget < 0 or monotonic() >= deadline:
                return
            try:
                anchors = list(_anchors(options, key))
            except (ValueError, RuntimeError):
                continue
            for label, mapping in anchors:
                groups[label][key] = (family["key"], mapping)
    for (ports, a, b, anchor), items in sorted(groups.items(), key=lambda x: -len(x[1])):
        if len({family for family, _ in items.values()}) < 2 or any(f"R{i}" not in labels for i in ports):
            continue
        name = _label(anchor, a, labels)
        yield name, (f"R{a}", f"R{b}"), items, list(items), [], "swap"
