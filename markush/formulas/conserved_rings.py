"""Propose connected ring systems when a pendant ring is optional.

These are masks for the topology search, never atom assignments. Membership
does not imply equivalence. The typed graph, full inverse and position checks
still run on every structure, including those with a discarded pendant ring.
"""

from collections import Counter, deque

from rdkit import Chem

from markush.chemistry import ring_atom_systems


def _distances(mol, root):
    """Multi-source breadth-first paths from one intact system."""
    queue = deque(sorted(root))
    parent = dict.fromkeys(root)
    distance = dict.fromkeys(root, 0)
    while queue:
        at = queue.popleft()
        for atom in mol.GetAtomWithIdx(at).GetNeighbors():
            other = atom.GetIdx()
            if other not in parent:
                parent[other] = at
                distance[other] = distance[at] + 1
                queue.append(other)
    return distance, parent


def _connect(mol, systems, keep, parents):
    # The graph contracted at each whole ring system is a tree. If the path
    # crosses another system, include it in full, even for a spiro junction.
    joined = set(keep)
    for index in keep:
        while (index := parents[index]) is not None:
            joined.add(index)
    for system in systems:
        if joined & system:
            joined.update(system)
    # Keep exocyclic multiple bonds with the scaffold. Reject a boundary that
    # would cut an additional cycle rather than dropping a single substituent.
    joined.update(
        {
            bond.GetOtherAtomIdx(i)
            for i in joined
            for bond in mol.GetAtomWithIdx(i).GetBonds()
            if bond.GetBondType() != Chem.BondType.SINGLE
        }
    )
    if any(
        (b.GetBeginAtomIdx() in joined) != (b.GetEndAtomIdx() in joined)
        and (b.IsInRing() or b.GetBondType() != Chem.BondType.SINGLE)
        for b in mol.GetBonds()
    ):
        return None
    return joined


def conserved_backbone(mols, tick):
    """Keep common ring families and the intervening paths, in one bounded pass."""
    rings = {}
    for mol in mols:
        tick()
        rings[mol] = sorted(ring_atom_systems(mol), key=len, reverse=True)
    if max(map(len, rings.values())) == 1:
        return None
    # A uniquely dominant ring system can vary in size across homologues.
    # Otherwise compare whole systems without privileging a particular ring.
    anchored = all(len(s[0]) >= 8 and (len(s) == 1 or len(s[0]) > len(s[1])) for s in rings.values())
    profiles = {}
    for mol, systems in rings.items():
        tick()
        distance = _distances(mol, systems[0])[0] if anchored else None
        keys = []
        for system in systems:
            if anchored and system is systems[0]:
                keys.append((0, 0, 0))
                continue
            depth = min(distance[i] for i in system) if distance else -1
            aromatic = sum(mol.GetAtomWithIdx(i).GetIsAromatic() for i in system)
            keys.append((depth, len(system), aromatic))
        profiles[mol] = keys
    # If a duplicate ring appears only in some rows, do not arbitrarily pick
    # one of the interchangeable copies. Other hypotheses can still be tried.
    counts = Counter(profiles[mols[0]])
    for keys in profiles.values():
        if not counts:
            return None
        current = Counter(keys)
        counts = Counter({k: n for k, n in counts.items() if current[k] == n})
    if not counts or all(len(keys) == counts.total() for keys in profiles.values()):
        return None

    retained = {}
    for mol in mols:
        tick()
        selected = [s for s, k in zip(rings[mol], profiles[mol], strict=True) if k in counts]
        if len(selected) == 1 and len(selected[0]) < 8:
            return None
        _, parents = _distances(mol, selected[0])
        keep = _connect(mol, rings[mol], set.union(*selected), parents)
        if not keep:
            return None
        retained[mol] = keep
    return retained
