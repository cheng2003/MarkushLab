"""Mixed drawings must be solvable without a model, including hidden non-equivalent solutions."""
import pytest
from rdkit import Chem

from markush.chemistry import (decompose, draft_formula_molfile_to_smiles, identity, import_csv,
                              linked_r_layout, molecule, normalize_markush_smiles, rebuild, split_linked_r_values)
from markush.stage1_drawing import catalog


MIX = "[*:1]c1nc([*:7][*:13])c(Cl)cc1[*:2]c2ccncc2"
SAMPLES = [hal + "c1nc(CO)c(Cl)cc1Oc2ccncc2" for hal in ("F", "Br", "I")]


def rows(values):
    data = "id,smiles\n" + "".join(f"{i},{v}\n" for i, v in enumerate(values, 1))
    return import_csv(data.encode(), retain_unspecified=True)


def match(core, values, **kwargs):
    core = normalize_markush_smiles(core)
    rec = rows(values)
    assert all(not r["problems"] for r in rec)
    response = catalog(dict(formula=dict(core=core, **kwargs), records=rec, protected=[], history={}))
    for key, parts in response["auto"].items():
        assert rebuild(core, parts, **kwargs) == rec[int(key)-1]["key"]
    return response


def bare(value):
    return identity(Chem.DeleteSubstructs(molecule(value), Chem.MolFromSmarts("[#0]")))


def test_mixed_known_answer_and_wrong_ring():
    core = draft_formula_molfile_to_smiles(Chem.MolToMolBlock(molecule(MIX), forceV3000=True))
    response = match(core, SAMPLES + ["Fc1nc(CO)c(Cl)cc1Oc2ccccc2"])
    assert response["auto_ids"] == ["1", "2", "3"]
    assert [p["id"] for p in response["pending"]] == ["4"]
    for key, parts in response["auto"].items():
        linked, ordinary = split_linked_r_values(parts)
        assert {site:bare(value) for site,value in linked.items()} == {"R2":"O","R7":"C","R13":"O"}
        assert ordinary == [("F","Br","I")[int(key)-1] + "[*:1]"]


@pytest.mark.parametrize("core,target,expected", [
    ("FC[*:29]C(Cl)C[*:7][*:13]", "FCOC(Cl)CCO", {"R29":"O","R7":"C","R13":"O"}),
    ("Fc1ccc2c(c1[*:7][*:13])[*:2]2", "Fc1ccc2c(c1CO)COC2", {"R2":"COC","R7":"C","R13":"O"}),
    ("FC1=C(Cl)[*:11]=[*:9][*:10]=[*:12]1", "Fc1c(Cl)cccc1", dict.fromkeys(["R9","R10","R11","R12"],"C")),
    ("FC1=C(Cl)[*:11]=[*:9][*:10]=[*:12]1", "Fc1c(Cl)nccc1", {"R11":"N","R9":"C","R10":"C","R12":"C"}),
    ("FC1CCCCC[*:24]CCCC(C[*:5][*:8])C1", "FC1CCCCCOCCCC(CCO)C1", {"R24":"O","R5":"C","R8":"O"}),
    ("Clc1nc([*:4][*:5])ccc1[*:27](c2ccncc2)c3ccoc3", "Clc1nc(CO)ccc1N(c2ccncc2)c3ccoc3",
     {"R27":"N","R4":"C","R5":"O"}),
])
def test_joint_modes(core, target, expected):
    response = match(core, [target])
    assert response["auto_ids"] == ["1"], response["pending"]
    fragments, _ = split_linked_r_values(response["auto"]["1"])
    assert {site:bare(value) for site,value in fragments.items()} == expected


def test_joint_x_and_direct():
    response = match(MIX.replace("nc(", "[n:1]c("), [SAMPLES[0], "Fc1cc(CO)c(Cl)cc1-c2ccncc2"],
                     x_sites=1, atom_choices={"X1":["CH","N"]})
    assert response["auto_ids"] == ["1","2"]
    assert "X1=N" in response["auto"]["1"] and "X1=CH" in response["auto"]["2"]
    assert not molecule(split_linked_r_values(response["auto"]["2"])[0]["R2"]).GetNumHeavyAtoms()
