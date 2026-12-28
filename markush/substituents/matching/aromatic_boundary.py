"""Prove a common single-bond cut form for a fused aromatic boundary."""
from rdkit import Chem, rdBase

from markush.chem.inputs import identity


def cut_form(mol, cuts, kind=Chem.BondType.SINGLE):
    """Pin only these aromatic bonds. The complete isomer must survive sanitization."""
    work = Chem.Mol(mol)
    for index in cuts:
        bond = work.GetBondWithIdx(index)
        if not bond.GetIsAromatic():
            return None
        bond.SetBondType(kind)
        bond.SetIsAromatic(False)
    with rdBase.BlockLogs():
        try:
            Chem.Kekulize(work, clearAromaticFlags=True)
            check = Chem.Mol(work)
            if Chem.SanitizeMol(check, catchErrors=True) or identity(check) != identity(mol):
                return None
        except (Chem.AtomValenceException, Chem.KekulizeException, Chem.AtomKekulizeException):
            return None
    return work


def fused_boundary(mol, matched, actual, available):
    """Recognize two aromatic exits from adjacent anchors with single R ports."""
    anchors = [index for (index, kind), count in actual.items()
               if kind == Chem.BondType.AROMATIC for _ in range(count)]
    if len(anchors) != 2 or anchors[0] == anchors[1]:
        return None
    shared = mol.GetBondBetweenAtoms(*anchors)
    if not shared or not shared.GetIsAromatic():
        return None
    needs = actual.copy()
    cuts = []
    for index in anchors:
        needs[index, Chem.BondType.AROMATIC] -= 1
        needs[index, Chem.BondType.SINGLE] += 1
        cuts.extend(b.GetIdx() for b in mol.GetAtomWithIdx(index).GetBonds()
                    if b.GetIsAromatic() and b.GetOtherAtomIdx(index) not in matched)
    if needs - available:
        return None
    return cut_form(mol, cuts)


def single_cut_form(mol, cuts):
    return cut_form(mol, cuts, Chem.BondType.SINGLE)
