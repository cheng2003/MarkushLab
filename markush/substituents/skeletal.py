"""Lossless short labels for one backbone atom in an extracted term."""

from collections import Counter
from functools import lru_cache

from rdkit import Chem

from markush.chemistry import LINKED_R_VALUE, is_atom_variable, molecule


def _count(n):
    return str(n).translate(str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")) if n > 1 else ""


def _atom_text(atom):
    # Read hydrogens before any drawing projection, including bracket-specified H.
    n = atom.GetTotalNumHs()
    return atom.GetSymbol() + ("H" + _count(n) if n else "")


_SINGLE = Chem.BondType.SINGLE
_DOUBLE = Chem.BondType.DOUBLE
_HALOGENS = {9, 17, 35, 53}


def _branch(parent, atom, depth=1):
    """Allow short chains, terminal oxo groups and unambiguous haloalkyls."""
    bond = parent.GetOwningMol().GetBondBetweenAtoms(parent.GetIdx(), atom.GetIdx())
    if bond.GetBondType() != _SINGLE:
        if (
            depth == 1
            and bond.GetBondType() == _DOUBLE
            and atom.GetAtomicNum() == 8
            and atom.GetDegree() == 1
        ):
            return "=O"
        return None
    if depth > 3 or atom.GetAtomicNum() not in {6, 7, 8, 16, *_HALOGENS}:
        return None
    text = _atom_text(atom)
    children = [a for a in atom.GetNeighbors() if a.GetIdx() != parent.GetIdx()]
    if not children:
        return text
    if len(children) == 1:
        tail = _branch(atom, children[0], depth + 1)
        return text + tail if tail else None
    if atom.GetAtomicNum() == 6 and all(
        a.GetAtomicNum() in _HALOGENS and a.GetDegree() == 1 for a in children
    ):
        counts = Counter(a.GetSymbol() for a in children)
        return text + "".join(key + _count(n) for key, n in sorted(counts.items()))
    return None


@lru_cache(maxsize=2048)
def short_skeletal_name(smiles):
    """A branch does not lengthen the path. Both cuts must meet the very same atom."""
    if not smiles or smiles.count("*") != 2:
        return None
    mol = molecule(smiles)
    if mol is None or mol.GetNumAtoms() > 11 or len(Chem.GetMolFrags(mol)) != 1:
        return None
    ends = [a for a in mol.GetAtoms() if not a.GetAtomicNum()]
    if len(ends) != 2 or any(
        not a.GetAtomMapNum()
        or a.GetDegree() != 1
        or a.GetBonds()[0].GetBondType() not in (_SINGLE, _DOUBLE, Chem.BondType.TRIPLE)
        for a in ends
    ):
        return None
    first, second = ends
    center = first.GetNeighbors()[0]
    if (
        center.GetIdx() != second.GetNeighbors()[0].GetIdx()
        or first.GetAtomMapNum() == second.GetAtomMapNum()
        or center.GetAtomicNum() not in (6, 7, 8, 16)
    ):
        return None
    if (
        mol.GetRingInfo().NumRings()
        or any(
            a.GetChiralTag()
            or a.GetIsotope()
            or a.GetFormalCharge()
            or a.GetNumRadicalElectrons()
            or a.HasProp("atomLabel")
            or (a.GetAtomicNum() and a.GetAtomMapNum())
            for a in mol.GetAtoms()
        )
        or any(b.GetStereo() or b.GetBondDir() for b in mol.GetBonds())
    ):
        return None
    arms = Counter()
    for atom in center.GetNeighbors():
        if atom.GetAtomicNum():
            name = _branch(center, atom)
            if not name:
                return None
            arms[name] += 1
    label = _atom_text(center) + "".join(f"({arm})" + _count(n) for arm, n in sorted(arms.items()))
    return label if len(label) <= 14 else None


def bridge_label(part, core):
    """Keep a joint adjacent ring intact even for a one-atom exterior path."""
    text = short_skeletal_name(part)
    if not text or core is None:
        return None
    from .matching.adjacent_rings import adjacent_pair

    return None if adjacent_pair(core, part) else text


def term_label(part, core):
    if is_atom_variable(part):
        return None
    link = LINKED_R_VALUE.fullmatch(part)
    if not link:
        return bridge_label(part, core)
    text = short_skeletal_name(link[2])
    if not text or core is None:
        return None
    # A port shared with another position is not a free end of this variable.
    indices = [a for a in core.GetAtoms() if not a.GetAtomicNum() and a.GetAtomMapNum() == int(link[1][1:])]
    return text if len(indices) == 1 and indices[0].GetDegree() == 2 else None


def display_terms(combinations, core, rings=()):
    """Keys always remain the entire stored term, including every port and prefix."""
    terms = dict.fromkeys(part for parts in combinations for part in parts)
    return {part: label for part in terms if part not in rings and (label := term_label(part, core))}


def trial_labels(trial):
    combinations = list(trial.get("auto", {}).values())
    for family in trial.get("families", ()):
        for option in family["options"]:
            combinations.extend(option["assignments"].values())
    return display_terms(combinations, molecule(trial.get("core")), trial.get("rings", {}))
