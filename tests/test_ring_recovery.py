"""Regression challenges with competing pendant rings and variable ring atoms."""
from itertools import product
from time import monotonic

import pytest
from rdkit import Chem

from markush import ai_preview, ring_recovery as rr
from markush.chemistry import import_csv, molecule
from markush.total_formula import propose_total_formula


TAILS = ("N3CCCC3", "C3CCCCC3", "OC3CCOCC3")
MACRO = "O=C(N1CCCCC{X}CCCCCCC1)c1cc(F)c({Y})cc1"


def records(smiles):
    data = "id,SMILES\n"+"".join(f"M{i},{s}\n" for i, s in enumerate(smiles))
    rows = import_csv(data.encode(), retain_unspecified=True)
    assert not any(r["problems"] for r in rows)
    return rows


def series(pattern):
    return [pattern.format(X=x, Y=y) for x, y in product("ONS", TAILS)]


@pytest.mark.parametrize("pattern,ring_atoms", [
    (MACRO, 20),
    ("NC1C{X}CC2(C1)CC(C(=O){Y})CC2", 10),
    ("Fc1ccc2c(c1)CC1CC{X}CC1C2C(=O){Y}", 14),
    ("N#Cc1cc2c(cc1Cl)C{X}CC2C(=O){Y}", 10),
    ("Fc1ccc({X}C(=O)c2nc({Y})ccc2)cc1", 12),
])
def test_keep_common_ring_systems_with_different_pendant_topologies(pattern, ring_atoms):
    rows = records(series(pattern))
    result = propose_total_formula(rows)
    group = result["group"]
    assert result["search"]["rescue"]["refitted"] == len(rows)
    assert result["summary"]["clean"] and result["summary"]["extra"] == 0
    assert result["summary"]["verified"] == len(rows)
    assert result["alignment"]["status"] == "consistent"
    assert sum(atom.IsInRing() for atom in molecule(group["core"]).GetAtoms()) == ring_atoms
    assert list(group["atom_choices"].values()) == [["N", "O", "S"]]
    assert group["assignments"].keys() == {r["id"] for r in rows}


def test_sampled_topologies_are_proposals_and_duplicate_inputs_keep_their_ids():
    smiles = ["COc1cc2c(cc1)C"+x+"CC2C(=O)Nc1nc("+y+")cc"+z+"1" for x,y,z in product("ONS", TAILS, "cn")]
    rows = records(smiles+smiles[:1])
    groups = []
    for data in (rows, rows[::-1]):
        trace = {}
        group, alignment = rr.recover_core(data, [], monotonic()+10, deep=False, trace=trace)
        assert trace["seeds"] <= 12 and trace["refitted"] == 19
        assert alignment["status"] == "consistent"
        assert len(group["atom_choices"]) == 2
        assert group["assignments"]["M0"] == group["assignments"]["M18"]
        groups.append(group)
    assert groups[0] == groups[1]


def test_incompatible_input_outside_proposal_cannot_be_dropped(monkeypatch):
    rows = records(series(MACRO)+["C1CCCCCC1C1CCCCCCC1"])
    monkeypatch.setattr(rr, "_diverse_seeds", lambda graphs, *_: graphs[:-1])
    trace = {}
    assert rr.recover_core(rows, [], monotonic()+10, deep=False, trace=trace) is None
    assert trace.get("incompatible") and "refitted" not in trace


def test_temporary_labels_preserve_isotopes_charge_and_protected_centres():
    mol = molecule("[13CH3][C@H](O)C[NH2+]C")
    before = Chem.MolToSmiles(mol)
    copy = rr._typed(mol, {})
    assert Chem.MolToSmiles(mol) == before
    labels = [atom.GetIsotope() for atom in copy.GetAtoms()]
    assert len({labels[i] for i in (0, 1, 3, 4)}) == 4
    assert labels[3] == labels[5]


def test_deadlines_cancellation_and_duplicate_identifiers():
    rows = records(series(MACRO))
    trace = {}
    assert rr.recover_core(rows, [], monotonic()-1, deep=False, trace=trace) is None
    assert trace["timeout"]
    signal = ai_preview.Preview()
    with ai_preview.bind(signal):
        signal.stopped.set()
        with pytest.raises(ai_preview.PreviewCancelled):
            rr.recover_core(rows, [], monotonic()+1, deep=False, trace={})
    assert rr.recover_core(rows+[rows[0]], [], monotonic()+1, deep=True, trace={}) is None
