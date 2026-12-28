"""Canonical fragment identities shared by matching, claims and revisions."""
from functools import lru_cache

from rdkit import Chem

from .inputs import molecule
from .sites import ATOM_VARIABLE, LINKED_R_VALUE


@lru_cache(maxsize=4096)
def term_key(term):
    """Normalize traversal order, retaining the variable, orientation, stereochemistry and ports."""
    if ATOM_VARIABLE.fullmatch(term):
        return term
    linked = LINKED_R_VALUE.fullmatch(term)
    part = molecule(linked[2] if linked else term)
    if part is None:
        return term
    return (linked[1] + "=" if linked else "") + Chem.MolToSmiles(part, isomericSmiles=True)


def combo_key(parts):
    return tuple(sorted(term_key(term) for term in parts))
