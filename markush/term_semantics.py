"""Shared meaning of an absent R position versus hydrogen and an unresolved slot."""
import re

from rdkit import Chem


def absent_site(term):
    match = re.fullmatch(r"\[\*:([1-9]\d*)\]", term)
    return int(match[1]) if match else None


def vacant_target(atom):
    """Use on the actual target, after removal of any dummy atom."""
    return (atom.GetAtomicNum() == 7 and atom.GetIsAromatic() and atom.GetDegree() == 2
            and atom.GetTotalNumHs() == 0 and not atom.GetFormalCharge() and not atom.GetNumRadicalElectrons())


def vacant_endpoint(core, number, atom_choices):
    """Identify a possible absent position. The chosen X and product still need checking."""
    ends = [a for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == number]
    if not atom_choices or len(ends) != 1 or ends[0].GetDegree() != 1:
        raise ValueError(f"R{number} 的缺省连接未定义。")
    neighbor = ends[0].GetNeighbors()[0]
    allowed = atom_choices.get(f"X{neighbor.GetAtomMapNum()}") if neighbor.GetAtomMapNum() else None
    nitrogen = "N" in allowed if allowed else neighbor.GetAtomicNum() == 7
    if (not nitrogen or not neighbor.GetIsAromatic() or neighbor.GetDegree() != 3
            or neighbor.GetFormalCharge() or neighbor.GetNumExplicitHs()
            or ends[0].GetBonds()[0].GetBondType() != Chem.BondType.SINGLE):
        raise ValueError(f"R{number} 仅可在已定义的芳香氮位置不存在。")
    return ends[0]


def remove_vacant(core, numbers, atom_choices):
    """Apply after X substitution, before sanitization. Never relax labels() for ordinary fragments."""
    if not numbers:
        return core
    if len(set(numbers)) != len(numbers):
        raise ValueError("同一 R 位重复声明不存在。")
    indices = [vacant_endpoint(core, n, atom_choices).GetIdx() for n in numbers]
    edited = Chem.RWMol(core)
    for index in sorted(indices, reverse=True):
        edited.RemoveAtom(index)
    return edited.GetMol()
