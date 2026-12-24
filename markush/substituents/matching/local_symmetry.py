"""Conservative proofs of local branch equivalence in joint ownership views."""

from collections import deque

from rdkit import Chem


def _atom_key(atom):
    return (atom.GetAtomicNum(), atom.GetIsotope(), atom.GetFormalCharge(),
            atom.GetNumRadicalElectrons(), atom.GetIsAromatic(),
            atom.GetTotalNumHs(), atom.GetAtomMapNum())


def _branch(source, anchor, neighbor, core):
    """Return a component with exactly one bond to the fixed anchor."""
    found, pending = set(), [neighbor]
    while pending:
        index = pending.pop()
        if index == anchor or index in found:
            continue
        if index in core:
            return None
        found.add(index)
        pending.extend(a.GetIdx() for a in source.GetAtomWithIdx(index).GetNeighbors()
                       if a.GetIdx() != anchor)
    boundary = [a.GetIdx() for index in found
                for a in source.GetAtomWithIdx(index).GetNeighbors() if a.GetIdx() not in found]
    return found if boundary == [anchor] else None


def _mapped_smiles(source, permutation):
    # Unique atom maps make the full molecular graph and specified stereo observable.
    copy = Chem.Mol(source)
    for atom in copy.GetAtoms():
        atom.SetAtomMapNum(permutation[atom.GetIdx()] + 1)
    return Chem.MolToSmiles(copy, canonical=True, isomericSmiles=True)


def equivalent_hydrogen_anchors(source, matches, anchor):
    """Prove each location of a single implicit H by full, stereo-aware graph symmetry."""
    if source.GetStereoGroups() or any(a.GetAtomMapNum() for a in source.GetAtoms()):
        return False
    initial = matches[0]
    reference = _mapped_smiles(source, range(len(initial)))
    seen = {initial[anchor]}
    for match in matches[1:]:
        if match[anchor] in seen:
            continue
        permutation = [None] * len(initial)
        for old, new in zip(initial, match, strict=True):
            permutation[old] = new
        if _mapped_smiles(source, permutation) != reference:
            return False
        seen.add(match[anchor])
    return len(seen) > 1


def _branch_swap(source, anchor, left, right, reference):
    """Find a full-molecule stereochemistry-preserving swap, or fail closed."""
    if len(left) != len(right) or left & right:
        return None
    root_left = next(i for i in left if source.GetBondBetweenAtoms(i, anchor))
    root_right = next(i for i in right if source.GetBondBetweenAtoms(i, anchor))
    keys = [_atom_key(a) for a in source.GetAtoms()]
    if keys[root_left] != keys[root_right]:
        return None

    def bond_key(a, b):
        bond = source.GetBondBetweenAtoms(a, b)
        return (bond.GetBondType(), bond.GetIsAromatic()) if bond else None

    if bond_key(root_left, anchor) != bond_key(root_right, anchor):
        return None
    pairing = {root_left: root_right}
    used = {root_right}
    budget = 4096

    def search():
        nonlocal budget
        budget -= 1
        if budget < 0:
            return None
        if len(pairing) == len(left):
            permutation = list(range(source.GetNumAtoms()))
            for a, b in pairing.items():
                permutation[a], permutation[b] = b, a
            return permutation if _mapped_smiles(source, permutation) == reference else None
        remaining = left - pairing.keys()
        # Prefer atoms adjacent to already paired atoms.
        a = max(remaining, key=lambda i: sum(source.GetBondBetweenAtoms(i, j) is not None
                                             for j in pairing))
        for b in right - used:
            if budget <= 0:
                break
            if keys[a] != keys[b] or any(bond_key(a, x) != bond_key(b, y)
                                         for x, y in pairing.items()):
                continue
            pairing[a] = b
            used.add(b)
            answer = search()
            if answer is not None:
                return answer
            used.remove(b)
            del pairing[a]
        return None

    return search()


def _view_key(view):
    return tuple(sorted(view.items()))


def equivalent_local_terms(source, views, core_locations, limit):
    """Prove every joint view reachable by swaps of pendant branches at one anchor.

    Core atoms cannot move. A core automorphism that leaves the core set and
    ownership views unchanged needs no swap. No proof is made for partial matches.
    """
    if not views or len(views) != len(core_locations):
        return set()
    core = core_locations[0]
    if any(locations != core for locations in core_locations):
        return set()
    targets = {_view_key(view) for view in views}
    if len(targets) < 2:
        return set()
    changed = set()
    first = views[0]
    for view in views[1:]:
        for term in first.keys() | view.keys():
            a = first.get(term, ((), (), ()))
            b = view.get(term, ((), (), ()))
            changed.update(set(a[0]) ^ set(b[0]))
            changed.update(set(a[2]) ^ set(b[2]))
            for index in set(a[1]) ^ set(b[1]):
                bond = source.GetBondWithIdx(index)
                changed.update((bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()))
    if not changed:
        return set()
    reference = _mapped_smiles(source, list(range(source.GetNumAtoms())))
    swaps = []
    for atom in source.GetAtoms():
        if atom.GetDegree() < 2:
            continue
        anchor = atom.GetIdx()
        branches = []
        for neighbor in atom.GetNeighbors():
            branch = _branch(source, anchor, neighbor.GetIdx(), core)
            if branch:
                branches.append(branch)
        for i, left in enumerate(branches):
            for right in branches[i + 1:]:
                if len(left) != len(right) or left & right:
                    continue
                if not (left | right) & changed:
                    continue
                permutation = _branch_swap(source, anchor, left, right, reference)
                if permutation is not None:
                    swaps.append(permutation)
                    if len(swaps) > limit:
                        return set()
    if not swaps:
        return set()

    bond_maps = []
    for permutation in swaps:
        bond_maps.append([source.GetBondBetweenAtoms(permutation[b.GetBeginAtomIdx()],
                                                     permutation[b.GetEndAtomIdx()]).GetIdx()
                          for b in source.GetBonds()])

    def transform(key, permutation, bond_map):
        return tuple((term, (tuple(sorted(permutation[i] for i in atoms)),
                             tuple(sorted(bond_map[i] for i in bonds)),
                             tuple(sorted(permutation[i] for i in anchors))))
                     for term, (atoms, bonds, anchors) in key)

    initial = _view_key(views[0])
    seen, pending = {initial}, deque([initial])
    while pending and not targets <= seen:
        current = pending.popleft()
        for permutation, bond_map in zip(swaps, bond_maps, strict=True):
            candidate = transform(current, permutation, bond_map)
            if candidate not in seen:
                if len(seen) >= limit:
                    return set()
                seen.add(candidate)
                pending.append(candidate)
    if not targets <= seen:
        return set()
    return {term for term in views[0]
            if len({view.get(term) for view in views}) > 1
            and all(term in view for view in views)}
