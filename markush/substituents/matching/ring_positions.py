"""Recognise a reflection of a single closed ring, never select one source embedding."""

from rdkit import Chem

from .local_symmetry import _mapped_smiles


def _path(source, atoms, fixed, neighbor):
    order = [fixed, neighbor]
    seen = set(order)
    while True:
        atom = source.GetAtomWithIdx(order[-1])
        if atom.GetDegree() != 2:
            return None
        (nxt,) = [a.GetIdx() for a in atom.GetNeighbors() if a.GetIdx() != order[-2]]
        if nxt == fixed:
            return order if seen == atoms else None
        if nxt in seen or nxt not in atoms:
            return None
        seen.add(nxt)
        order.append(nxt)


def _reflection(source, atoms, fixed, neighbors):
    # Only one atom may connect this cycle to the remainder of the molecule.
    # Identity outside the cycle is checked pointwise, including remote stereo.
    root = source.GetAtomWithIdx(fixed)
    if root.GetDegree() <= 2 or {a.GetIdx() for a in root.GetNeighbors() if a.GetIdx() in atoms} != neighbors:
        return False
    if source.GetStereoGroups() or any(a.GetAtomMapNum() for a in source.GetAtoms()):
        return False
    for i in atoms:
        atom = source.GetAtomWithIdx(i)
        if (
            atom.GetIsotope()
            or atom.GetFormalCharge()
            or atom.GetIsAromatic()
            or atom.GetChiralTag()
            or atom.GetNumRadicalElectrons()
        ):
            return False
        if any(
            b.GetStereo() or b.GetBondDir() or b.GetBondType() != Chem.BondType.SINGLE
            for b in atom.GetBonds()
        ):
            return False
    order = _path(source, atoms, fixed, min(neighbors))
    if not order or order[-1] != max(neighbors):
        return False
    permutation = list(range(source.GetNumAtoms()))
    for a, b in zip(order[1:], reversed(order[1:]), strict=True):
        permutation[a] = b
    return _mapped_smiles(source, range(len(permutation))) == _mapped_smiles(source, permutation)


def ring_examples(source, evidence):
    """The complete set of (interior atoms, ordered scaffold ends) must be one two-element orbit."""
    if len(evidence) != 2:
        return None
    first, second = sorted(evidence, key=lambda p: p[1])
    (a, ends), (b, other) = first, second
    if not a or len(ends) != 2 or [s for s, _ in ends] != [s for s, _ in other]:
        return None
    left, right = dict(ends), dict(other)
    if len(left) != 2 or len(set(left.values())) != 2 or len(set(right.values())) != 2:
        return None
    common = {i for s, i in ends if right[s] == i}
    ring = set(a) | set(left.values())
    if (
        len(common) != 1
        or len(ring) != len(a) + 2
        or set(b) | set(right.values()) != ring
        or len(a) != len(b)
    ):
        return None
    (fixed,) = common
    neighbors = (set(left.values()) | set(right.values())) - {fixed}
    if len(neighbors) != 2 or not _reflection(source, ring, fixed, neighbors):
        return None
    result = []
    for atoms, ordered in (first, second):
        fragment = {}
        bonds = {}
        for slot, anchor in ordered:
            candidates = [
                n.GetIdx() for n in source.GetAtomWithIdx(anchor).GetNeighbors() if n.GetIdx() in atoms
            ]
            if len(candidates) != 1:
                return None
            fragment[slot] = candidates[0]
            bonds[slot] = source.GetBondBetweenAtoms(anchor, candidates[0]).GetIdx()
        indices = {edge.GetIdx() for i in atoms for edge in source.GetAtomWithIdx(i).GetBonds()}
        result.append(
            dict(
                atom_indices=tuple(sorted(atoms)),
                bond_indices=tuple(sorted(indices)),
                attachment_atoms=tuple(sorted(dict(ordered).values())),
                attachment_by_slot=dict(ordered),
                fragment_by_slot=fragment,
                bond_by_slot=bonds,
            )
        )
    return result


def equivalent_ring(term):
    """Require both paired position records. Old ambiguous traces have no such evidence."""
    if (
        term.get("alignment") != "equivalent"
        or term.get("equivalence_reason") != "adjacent_ring"
        or term.get("mapping_count") != 2
        or len(term.get("mapping_examples", ())) != 2
    ):
        return False
    first, second = term["mapping_examples"]
    slots = set(first.get("attachment_by_slot", {}))
    if len(slots) != 2 or ("slots" in term and set(term["slots"]) != slots):
        return False
    areas = []
    for view in (first, second):
        if any(
            set(view.get(key, {})) != slots
            for key in ("attachment_by_slot", "fragment_by_slot", "bond_by_slot")
        ):
            return False
        anchors = set(view["attachment_by_slot"].values())
        atoms = set(view.get("atom_indices", ()))
        if (
            len(anchors) != 2
            or anchors != set(view.get("attachment_atoms", ()))
            or anchors & atoms
            or not set(view["fragment_by_slot"].values()) <= atoms
            or not set(view["bond_by_slot"].values()) <= set(view.get("bond_indices", ()))
        ):
            return False
        areas.append(anchors | atoms)
    return (
        areas[0] == areas[1]
        and sum(first["attachment_by_slot"][s] == second["attachment_by_slot"][s] for s in slots) == 1
    )
