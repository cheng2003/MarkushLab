from rdkit import Chem

from markush import assignment_trace
from markush.chemistry import ASSIGNMENT_TERM


def test_three_trifluoromethyl_groups_have_multiple_permutations_but_one_ownership(monkeypatch):
    raw = "O=C(N1CCCCCCOCCCCCC1)c1nc(C(F)(F)F)c(C(F)(F)F)cc1-c1ccc(C(F)(F)F)cc1"
    mol = Chem.MolFromSmiles(raw)
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 9:
            atom.SetProp(ASSIGNMENT_TERM, str(atom.GetNeighbors()[0].GetIdx()))
    projections, state = assignment_trace._take_ownership(Chem.Mol(mol), raw)
    assert state == "mapped" and len(projections) == 3
    assert all(len(locations) == 1 for locations in projections.values())
    monkeypatch.setattr(assignment_trace, "MAX_ALIGNMENTS", 128)
    assert assignment_trace._take_ownership(Chem.Mol(mol), raw) == ({}, "limit")


def test_distinct_ownership_must_remain_distinct():
    raw = "CC(C)C"
    mol = Chem.MolFromSmiles(raw)
    mol.GetAtomWithIdx(0).SetProp(ASSIGNMENT_TERM, "first")
    projections, state = assignment_trace._take_ownership(mol, raw)
    assert state == "mapped" and len(projections["first"]) == 3
