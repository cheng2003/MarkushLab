"""Only the matched input may supply omitted tetrahedra on fixed scaffold atoms."""
from copy import deepcopy
import json
import pytest
from rdkit import Chem

from markush.chemistry import coverage, identity, import_csv, molecule, normalize_markush_smiles, rebuild, rebuild_molecule
from markush.contracts import Revision
from markush.input_chirality import apply_centers, input_center_labels
from markush.stage1_candidates import solve_rows
from markush.work import calculate


def run(core, targets, **extra):
    group = dict(name="A", core=normalize_markush_smiles(core), **extra)
    rows = import_csv(("id,smiles\n" + "".join(f"{i},{t}\n" for i, t in enumerate(targets))).encode(),
                      retain_unspecified=True)
    assert all(not r["problems"] for r in rows)
    before = deepcopy((group, rows))
    auto, pending = solve_rows(group, rows)
    assert (group, rows) == before
    assert not pending and len(auto) == len(rows)
    group["assignments"] = auto
    return group, rows


@pytest.mark.parametrize("core,targets", [
    ("CC([*:12])C#N", ["C[C@H](Br)C#N", "C[C@@H](Br)C#N"]),
    ("C[*:3]N[C@@H](Br)CC([*:12])C#N", ["CON[C@@H](Br)C[C@H](Cl)C#N", "CON[C@@H](Br)C[C@@H](Cl)C#N"]),
    ("NC(C)C[*:1][*:2]", ["N[C@H](C)CCO", "N[C@@H](C)CCO"]),
    ("CC([*:1])C#N", ["C[C@H]([2H])C#N", "C[C@@H]([2H])C#N"]),
    ("NC([*:1])C([*:2])Br", ["N[C@H](Cl)[C@@H](F)Br", "N[C@@H](Cl)[C@H](F)Br"]),
    ("CC([*:1])C1=[*:4]C=C([*:2])[*:7]=C1", ["C[C@H](Cl)c1ncc(F)nc1", "C[C@@H](Cl)c1ncc(F)nc1"]),
])
def test_replay_saved_centers_without_input_and_keep_identical_r_values(core, targets):
    group, rows = run(core, targets)
    assert group["assignments"]["0"] == group["assignments"]["1"]
    result = coverage(rows, [group])
    assert result["exact"] and result["generated_count"] == 2
    assert set(result["generated_smiles"]) == {r["key"] for r in rows}
    assert result["checked"] == 1
    stored = json.loads(json.dumps(result["input_chirality"]))
    for row in rows:
        proof = stored[row["id"]]
        product = rebuild_molecule(group["core"], group["assignments"][row["id"]], trace=True)
        assert identity(product) == proof["base"] != row["key"]
        assert identity(apply_centers(product, proof["centers"])) == row["key"]
    assert input_center_labels(rows[0]) != input_center_labels(rows[1])


def test_nonchiral_input_stays_unspecified_and_new_combinations_have_no_inherited_centers():
    group, rows = run("CC([*:12])C#N", ["C[C@H](Br)C#N", "C[C@@H](Br)C#N", "CC(Br)C#N"])
    result = coverage(rows, [group])
    assert result["generated_count"] == 3 and result["unspecified_stereo_ids"] == ["2"]
    assert set(result["input_chirality"]) == {"0", "1"}
    group["combinations"] = [["Cl[*:12]"]]
    limited = coverage(rows, [group])
    assert limited["missing_ids"] == ["0", "1", "2"]
    assert limited["generated_smiles"] == [identity(molecule("CC(Cl)C#N"))]


def test_duplicate_input_and_reordered_smiles_do_not_double_count():
    group, rows = run("CC([*:12])C#N", ["C[C@H](Br)C#N", "Br[C@@H](C)C#N"])
    check = coverage(rows, [group])
    assert check["verified_ids"] == ["0", "1"] and check["generated_count"] == 1


def test_reconstructing_one_isomer_does_not_prove_the_clause_is_exhaustive():
    g, rows = run("CC([*:12])C#N", ["C[C@H](Br)C#N"])
    draft = Revision(batch_id="sample", stage=1, title="手性", groups=[g]).model_dump()
    check = calculate(rows, draft, [], lambda _: None)
    assert check["verified_ids"] == check["draft_scope"]["covered_ids"] == ["0"]
    assert not check["draft_scope"]["complete"]
    assert any("其他构型" in line for line in check["draft_scope"]["review"])


def test_no_implicit_repair_for_missing_fragment_chirality_wrong_element_or_alkene_geometry():
    key = identity(molecule("CCN[C@H](Br)F"))
    assert rebuild("CCN[*:1]", ["FC(Br)[*:1]"], input_key=key) != key
    assert rebuild("CCNC([*:1])F", ["Cl[*:1]"], input_key=key) != key
    stereo = identity(molecule("C[C@H](Br)/C=C/Cl"))
    assert rebuild("CC([*:1])C=CCl", ["Br[*:1]"], input_key=stereo) != stereo
    assert rebuild("CC([*:1])/C=C/Cl", ["Br[*:1]"], input_key=stereo) == stereo


def test_exhausted_mapping_budget_never_chooses_first(monkeypatch):
    from markush import input_chirality
    monkeypatch.setattr(input_chirality, "_LIMIT", 1)
    key = identity(molecule("CC(C)C[C@H](Br)F"))
    assert rebuild("CC(C)CC([*:1])F", ["Br[*:1]"], input_key=key) != key


def test_explicit_hydrogen_and_mixed_x_reconstruct_with_input_order():
    g, rows = run("FC1=CC=CC=C1C([*:7])[CH:1]=O", ["Fc1ccccc1[C@H](Cl)C=O","Fc1ccccc1[C@@H](Cl)C=O"],
                  x_sites=1, atom_choices={"X1": ["CH", "N"]})
    assert coverage(rows, [g])["generated_count"] == 2
    key = identity(molecule("N[C@H](Br)F"))
    assert rebuild("NC(Br)(F)[*:1]", ["[H][*:1]"], input_key=key) == key
