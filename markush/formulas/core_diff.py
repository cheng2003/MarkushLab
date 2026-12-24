"""Conservative transfer of external ports between two edited scaffold graphs."""
from dataclasses import dataclass

from rdkit import Chem, rdBase

from markush.chemistry import (atom_variable_count, chain_length_sites, draft_attachment_atoms,
                        linked_r_layout, molecule, serialize_draft_mol)
from markush.substituents.notation import fragment_sites


def _signature(atom):
    return (atom.GetAtomicNum(), atom.GetAtomMapNum(), atom.GetIsAromatic(),
            atom.GetFormalCharge(), atom.GetIsotope(), atom.GetNumRadicalElectrons())


def _embedding(parent, child):
    """An ambiguous embedding, changed internal bond or capped search is not evidence."""
    matches = parent.GetSubstructMatches(child, uniquify=False, useChirality=True, maxMatches=257)
    if len(matches) >= 257:
        return None
    exact = {}
    for match in matches:
        if any(_signature(child.GetAtomWithIdx(i)) != _signature(parent.GetAtomWithIdx(j))
               for i, j in enumerate(match)):
            continue
        retained = set(match)
        boundaries = [b for b in parent.GetBonds()
                      if (b.GetBeginAtomIdx() in retained) != (b.GetEndAtomIdx() in retained)]
        if len(boundaries) != 1:
            continue
        if sum(b.GetBeginAtomIdx() in retained and b.GetEndAtomIdx() in retained
               for b in parent.GetBonds()) == child.GetNumBonds():
            # Flipping a remote phenyl ring (or two identical methyls) does not
            # change a cut. Different retained atoms, ports or cut anchors do.
            cut = boundaries[0]
            anchor = next(i for i in (cut.GetBeginAtomIdx(),cut.GetEndAtomIdx()) if i in retained)
            ports = tuple((i,j) for i,j in enumerate(match) if child.GetAtomWithIdx(i).GetAtomMapNum()
                          or not child.GetAtomWithIdx(i).GetAtomicNum())
            signature = frozenset(retained), cut.GetIdx(), match.index(anchor), ports
            exact.setdefault(signature, match)
            if len(exact) > 1:
                return None
    return next(iter(exact.values()), None)


@dataclass
class BridgeMove:
    core: str
    piece: str
    removed: set
    port: int

    def transfer(self, terms):
        keep = []
        combined = molecule(self.piece)
        seen = set()
        for term in terms:
            affected = set(fragment_sites(term)) & self.removed
            if not affected:
                keep.append(term)
                continue
            part = molecule(term)
            if not part or seen & affected or part.GetNumAtoms() < 2:
                return None
            combined = Chem.CombineMols(combined, part)
            seen.update(affected)
        if seen != self.removed:
            return None
        with rdBase.BlockLogs():
            result = Chem.molzip(combined)
            Chem.SanitizeMol(result)
            piece = Chem.MolToSmiles(Chem.RemoveHs(result), isomericSmiles=True)
        return [*keep, piece]


def bridge_move(before, edited):
    """Propose reconnecting a single cut. Never apply this change to the user's strict drawing."""
    previous = molecule(before["core"])
    current = molecule(edited["core"])
    if (previous.GetNumAtoms() <= current.GetNumAtoms() or atom_variable_count(before) != atom_variable_count(edited)
            or linked_r_layout(previous) or linked_r_layout(current)
            or chain_length_sites(previous) or chain_length_sites(current)):
        return None
    old_ports = set(draft_attachment_atoms(previous))
    new_ports = set(draft_attachment_atoms(current))
    removed = old_ports - new_ports
    if not removed or new_ports - old_ports:
        return None
    if not any((ports := set(fragment_sites(term))) & removed and ports & new_ports
               for parts in before["assignments"].values() for term in parts):
        return None
    retained = _embedding(previous, current)
    if retained is None:
        return None
    deleted = set(range(previous.GetNumAtoms())) - set(retained)
    edges = [b for b in previous.GetBonds() if (b.GetBeginAtomIdx() in deleted) != (b.GetEndAtomIdx() in deleted)]
    if len(edges) != 1 or edges[0].GetBondType() != Chem.BondType.SINGLE:
        return None
    port = max(old_ports) + 1
    if port > 999 or any(a.GetIsotope() == port for a in previous.GetAtoms()):
        return None
    cut = Chem.FragmentOnBonds(previous, [edges[0].GetIdx()], dummyLabels=[(port, port)])
    sides = Chem.GetMolFrags(cut, asMols=True)
    if len(sides) != 2:
        return None
    for side in sides:
        for atom in side.GetAtoms():
            if not atom.GetAtomicNum() and atom.GetIsotope() == port:
                atom.SetAtomMapNum(port)
                atom.SetIsotope(0)
    piece, core = sorted(sides, key=lambda m: not removed.issubset(draft_attachment_atoms(m)))
    if set(draft_attachment_atoms(piece)) != removed | {port} or set(draft_attachment_atoms(core)) != new_ports | {port}:
        return None
    # Preserve current display labels. A concurrent rename is a separate operation.
    for i, old_idx in enumerate(retained):
        a, b = previous.GetAtomWithIdx(old_idx), current.GetAtomWithIdx(i)
        if not a.GetAtomicNum() and (a.GetPropsAsDict().get("atomLabel") != b.GetPropsAsDict().get("atomLabel")):
            return None
    return BridgeMove(serialize_draft_mol(core), Chem.MolToSmiles(piece), removed, port)
