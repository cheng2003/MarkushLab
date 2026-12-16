"""Constraints checked on a concrete assignment, before and after the final join."""
import re

from rdkit import Chem


class ChemicalExclusion(ValueError):
    """The tested tuple contradicts a specific element, valence or attachment rule."""


class ReconstructionUncertain(ValueError):
    """The computation failed without proving that the tuple is impossible."""


class CandidateSearchLimit(ValueError):
    """The search stopped before it could enumerate all competing placements."""


# Atom indices can change while cutting linked placeholders or removing absent
# positions. The property belongs to the atom and is removed after validation.
CH_SITE = "_markush_ch_site"


def validate_ch_sites(product, expected):
    """CH requires exactly one ordinary H on the final carbon. C is element-only."""
    if not expected:
        return
    remaining = set(expected)
    for atom in product.GetAtoms():
        if not atom.HasProp(CH_SITE):
            continue
        site = atom.GetIntProp(CH_SITE)
        atom.ClearProp(CH_SITE)
        if site not in remaining or atom.GetAtomicNum() != 6:
            raise ReconstructionUncertain("回拼后无法唯一定位 CH 对应的原子，请核对 X 位。")
        remaining.remove(site)
        # Include an explicit terminal H supplied by an R group. D/T have to
        # remain explicit isotope terms, and must not be represented as CH.
        if any(a.GetAtomicNum() == 1 and a.GetIsotope() for a in atom.GetNeighbors()):
            raise ChemicalExclusion(f"X{site} 为 CH，但该碳连接了同位素标记的氢，请核对取值。")
        hydrogens = atom.GetTotalNumHs(includeNeighbors=True)
        if hydrogens != 1:
            raise ChemicalExclusion(f"X{site} 为 CH 时该碳须带 1 个氢，回拼后实际为 {hydrogens} 个。")
    if remaining:
        raise ReconstructionUncertain("回拼后未能定位全部 CH 对应的原子，请核对 X 位。")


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
        raise ChemicalExclusion(f"R{number} 仅可在已定义的芳香氮位置不存在。")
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
