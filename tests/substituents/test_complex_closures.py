"""Synthetic closure, negative controls, and native Word object regression tests."""
from io import BytesIO
from zipfile import ZipFile

import pytest
from rdkit import Chem

from markush.chem_input import identity, molecule
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.site_equivalence import collapse, free_permutations
from markush.stage1_candidates import solve_rows
from markush.stage1_drawing import catalog
from tests.support.feedback_1222 import CORE
from tests.support.feedback_followup import make_rows, read_joint_object
from tests.support.workspace_review import save_first
from tests.support.workspace_v2 import lab
from tests.support.complex_closures import trial


# Exterior substituents are specified independently of the decomposition.
# Positions in the display follow the normalized core, not the input SMILES.
def rejoin(ring, figure):
    external = {"N": "N", "C": "N#C"}
    ends = ".".join(external[p["element"]] + f"[*:{p['map']}]" for p in ring["outside"])
    product = Chem.molzip(Chem.CombineMols(figure, molecule(ends)))
    Chem.SanitizeMol(product)
    return identity(product)


PATHS = [
    "C[C@@H](F)CC", "C[C@H](F)CC", "[C@H](Cl)COC", "C[C@H]2CC[C@@H]2C",
    "C[C@H]2CC[C@H]2C", "CC2(COC2)C", "CC2CC3CC(C2)C3", "Cc2ncccc2C",
    "C[C@H]([2H])OCC", "C[13CH2]OCC", "C[C@@H](F)[C@H](Cl)[C@@H](Br)C",
    "CC(/C=C/F)CC", "CC(/C=C\\F)CC", "CCC/C=C/CCC", "CCC/C=C\\CCC",
]


@pytest.mark.parametrize("path", PATHS)
def test_ring_orientation_requires_full_isomeric_identity(path):
    values = [f"N{center}1({path}1)C#N" for center in ("[C@]", "[C@@]", "C")]
    result = trial(CORE, values)
    assert result["auto_ids"] == ["001", "002", "003"]
    assert not result["families"]
    for key, original in zip(result["auto_ids"], values, strict=True):
        term, = result["auto"][key]
        ring = result.get("stereo_rings", {}).get(key, {}).get(term, result["rings"][term])
        assert rejoin(ring, molecule(ring["figure"])) == identity(molecule(original))


def test_wrong_configuration_and_ambiguous_core_never_auto_fold():
    core = "N[C@](F)([*:4])O"
    assert not trial(core, ["N[C@@](F)(Cl)O"])["auto"]
    # Two placements for the spiro core, even though each assignment rebuilds.
    ambiguous = trial("O1CCC([*:4])([*:5])CC1", ["O1CCC2(C[13CH2]OCC2)CC1"])
    assert not ambiguous["auto"] and ambiguous["families"]
    # Independent branches at an unspecified centre do not form a joint value.
    independent = trial("NC([*:4])([*:5])O", ["N[C@](F)(Cl)O", "N[C@@](F)(Cl)O"])
    assert independent["auto_ids"] == ["001", "002"] and not independent["families"]
    assert independent["auto"]["001"] == independent["auto"]["002"]


def test_missing_constraints_or_wrong_stereo_cannot_authorize_collapse():
    core = normalize_markush_smiles(CORE)
    group = dict(core=core)
    rows = import_csv(make_rows(["N[C@]1(C[C@H](F)CC1)C#N"]).encode(), retain_unspecified=True)
    auto, pending = solve_rows(group, rows)
    assert len(pending["001"]["options"]) == 2
    site = next(a.GetIdx() for a in molecule(core).GetAtoms() if a.GetAtomMapNum() == 4)
    assert not free_permutations(dict(group, pins=[dict(core=core, atoms=[site])]))
    assert not collapse(dict(group, combinations=[]), rows, auto, pending)
    assert not collapse(group, rows, auto, pending, protected={"001"})
    assert not collapse(group, [dict(rows[0], key="N[C@]1(C[C@@H](F)CC1)C#N")], auto, pending)
    assert not auto


def test_saved_columns_and_word_match_each_source_after_deduplication(lab):
    client, root, _ = lab
    originals = [f"N{center}1({path}1)C#N" for path in PATHS for center in ("[C@]", "[C@@]", "C")]
    keys = [identity(molecule(value)) for value in originals]
    # Reorder atoms and repeat the same stereoisomers under new identifiers.
    originals += [Chem.MolToSmiles(molecule(s), canonical=False, rootedAtAtom=2) for s in originals[:5]]
    url = save_first(client, root, make_rows(originals), CORE) + "/workspace/"
    snapshot = client.get(url + "variables").json()
    assert all(row["rebuilt"] for row in snapshot["rows"])
    column, = snapshot["variables"]
    assert column["joint"] and len(column["values"]) == len(set(keys))
    assert sum(len(item["ids"]) for item in column["values"]) == len(originals)
    expected = [(i + 1, f"{i:03}") for i in range(1, len(originals) + 1)]
    assert sorted((row["line"], row["id"]) for row in snapshot["rows"]) == expected
    assert sorted(pair for item in column["values"] for pair in zip(item["lines"], item["ids"], strict=True)) == expected
    for actual in [False, True]:
        response = client.post(url + "variables/word", json=dict(
            digest=snapshot["digest"], variables=[column["key"]], actual=actual, editable=True))
        assert response.status_code == 200, response.text[:150] if not response.is_success else ""
        with ZipFile(BytesIO(response.content)) as archive:
            binaries = [archive.read(n) for n in archive.namelist() if n.endswith(".bin")]
        for data, item in zip(binaries, column["values"], strict=True):
            restored = rejoin(item["ring"], read_joint_object(data, item["ring"]))
            for identifier in item["ids"]:
                assert restored == identity(molecule(originals[int(identifier)-1]))
