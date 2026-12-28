"""Only synthetic structures on a temporary, disconnected local app."""
import pytest
from fastapi.testclient import TestClient
from rdkit import Chem

from markush.app import create_app
from markush.chemistry import (chain_length_sites, core_site_labels, draft_figure_molfile,
                               draft_smiles_molecule, serialize_draft_mol)
from markush.stage1_api.selection import CanvasSelection, preview_selection


PATH = "/api/structure/selection"


def payload(smiles, **selection):
    mol = draft_smiles_molecule(smiles)
    return {"molfile": draft_figure_molfile(mol, 0), "atom_count": mol.GetNumAtoms(), **selection}


def selected(smiles, **selection):
    return preview_selection(CanvasSelection(**payload(smiles, **selection)))["options"]


def canonical(smiles):
    return serialize_draft_mol(draft_smiles_molecule(smiles))


def test_selection_api_is_private_read_only_and_rejects_bad_ids(tmp_path):
    smiles = "Fc1ccc(Cl)cc1"
    request = payload(smiles, atoms=[1, 2, 3, 4, 6, 7], reference=smiles)
    app = create_app(tmp_path / "closed", run_worker=False)
    headers = {"X-Markush-Request": "1"}
    with TestClient(app, headers=headers) as client:
        assert client.post(PATH, json=request).status_code == 401

    app = create_app(tmp_path / "canvas", run_worker=False, local_preview=True)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=headers) as client:
        before = client.get("/api/projects").json()
        response = client.post(PATH, json=request)
        assert response.status_code == 200
        assert response.json() == {
            "original": canonical(smiles),
            "options": [{"labels": ["R1", "R2"], "atoms": 6, "core": canonical("[*:1]c1ccc([*:2])cc1")}],
        }
        for change in ({"atoms": [2, 2]}, {"atoms": [0, 8]}, {"bond": [0, 1]}, {"atom_count": 7},
                       {"reference": "CC"}, {"molfile": request["molfile"].replace("M  V30 1 F", "M  V30 3 F")}):
            assert client.post(PATH, json={**request, **change}).status_code == 400
        for change in ({"atoms": []}, {"atoms": [False]}, {"atoms": [-1]}, {"project_id": "other"}):
            assert client.post(PATH, json={**request, **change}).status_code == 422
        assert client.get("/api/projects").json() == before


def test_keep_tetrahedral_stereo_isotope_and_double_bond_configuration():
    chiral = "N[C@H](F)[C@@H](Br)[C@H](Cl)[13CH2]O"
    option, = selected(chiral, atoms=[0, 1, 3, 5, 6, 7, 8], reference=chiral)
    assert option["core"] == canonical("N[C@H]([*:1])[C@@H]([*:2])[C@H](Cl)[13CH2]O")
    with pytest.raises(ValueError, match="立体"):
        selected(chiral, atoms=[0, 1, 2], reference=chiral.replace("[C@H]", "[C@@H]"))
    option, = selected("CC/C=C/CO", atoms=[1, 2, 3, 4])
    assert option["core"] == canonical("[*:1]C/C=C/C[*:2]")


def test_bond_cut_returns_alternatives_but_keeps_existing_r_and_x_sites():
    options = selected("CCN", bond=[1, 2])
    assert [o["core"] for o in options] == [canonical("CC[*:1]"), canonical("N[*:1]")]
    assert len(selected("CC", bond=[0, 1])) == 1
    option, = selected("C[CH:1](F)N[*:1]", bond=[0, 1])
    assert option["core"] == canonical("[*:2][CH:1](F)N[*:1]")
    assert option["labels"] == ["R2"]


def test_l_ring_and_carbon_contraction_preserve_real_endpoints():
    option, = selected("N[C@H](F)[C@@H](Br)[C@H](Cl)CO", atoms=[3, 4], label="L")
    assert option["core"] == canonical("N[C@H](F)[L][C@H](Cl)CO")
    option, = selected("OC1CCCN1", atoms=[1, 2, 3, 4, 5], label="环A")
    assert core_site_labels(option["core"]) == {1: "环A"}
    option, = selected("OC1CCCN1", atoms=[2, 3, 4], label="C1-C6")
    mol = draft_smiles_molecule(option["core"])
    assert chain_length_sites(mol) == {1: (1, 6, 2)}
    assert Chem.GetSSSR(mol) and option["core"] == canonical("OC1N[C1-C6]1")


@pytest.mark.parametrize("smiles,selection,message", [
    ("CC1CCCCC1", {"atoms": [0, 1, 2]}, "完整环系"),
    ("C1CCCCC1", {"bond": [0, 1]}, "环外单键"),
    ("C=O", {"atoms": [0]}, "单键"),
    ("NCCO", {"atoms": [0, 3]}, "连续的母核"),
    ("CCN[*:1]", {"atoms": [0, 1]}, "现有变量"),
    ("C[CH:1](O)N", {"atoms": [0]}, "现有变量"),
    ("CCN", {"atoms": [0, 1, 2]}, "部分骨架"),
    ("CC.N", {"atoms": [0]}, "连通"),
    ("CCC", {"bond": [0, 2]}, "环外单键"),
    ("CCC", {"atoms": [0, 1], "label": "环A"}, "完整的环系"),
    ("CCN", {"atoms": [0, 1], "label": "C3-C5"}, "当前选中碳数"),
    ("CCN", {"atoms": [1, 2], "label": "C1-C6"}, "单键碳链"),
    ("CCC", {"atoms": [0, 2], "label": "L"}, "连续片段"),
    ("CCO", {"atoms": [0, 1], "label": "X1"}, "片段名称"),
    ("CCO", {"atoms": [0, 1], "label": "L|*"}, "片段名称"),
])
def test_refuse_ambiguous_or_invalid_selection(smiles, selection, message):
    with pytest.raises(ValueError, match=message):
        selected(smiles, **selection)


@pytest.mark.parametrize("source,atoms,result,merged,label", [
    ("NCc1ccc(C([*:1])[*:2])cc1", [6, 7, 8], "NCc1ccc([*:3])cc1", ["R1", "R2"], "R3"),
    ("OCC[*:1][*:2]", [2, 3, 4], "OC[*:3]", ["R1", "R2"], "R3"),
    ("N[C:1](=O)CC([*:3])C([*:2])O[*:9]", [4, 5, 6, 7], "N[C:1](=O)C[*:4]O[*:9]", ["R2", "R3"], "R4"),
    ("N[C@H](F)C([*:3])C([*:4])Cl", [3, 4, 5, 6], "N[C@H](F)[*:1]Cl", ["R3", "R4"], "R1"),
])
def test_explicit_merge_replaces_only_selected_r_sites(source, atoms, result, merged, label):
    option, = selected(source, atoms=atoms, merge=True)
    assert option["core"] == canonical(result)
    assert option["labels"] == [label]
    assert option["merged"] == merged


@pytest.mark.parametrize("source,selection,error", [
    ("NCC([*:1])C([*:2])O", {"atoms": [0, 1]}, "移除现有变量"),
    ("NCC([*:1])C([*:2])O", {"atoms": [2, 3, 4, 5], "label": "L"}, "移除现有变量"),
    ("NCC([*:1])C([*:2])O", {"atoms": [2, 3, 4, 5], "merge": True, "label": "L"}, "单独框选"),
    ("NCC([*:1])C([*:2])O", {"bond": [1, 2], "merge": True}, "单独框选"),
    ("NCC([*:1])C([*:2])O", {"atoms": [2, 3], "merge": True}, "至少两个"),
    ("NCC([*:1])C([*:2])O", {"atoms": [3, 5], "merge": True}, "相连的骨架"),
    ("NCC([*:1])C([*:2])O", {"atoms": [3, 4, 5], "merge": True}, "切口不能经过变量"),
    ("OC([*:1])([*:2])[*:3]", {"atoms": [1, 2, 3], "merge": True}, "切口不能经过变量"),
    ("N[C:1](=O)CC([*:3])C([*:2])O[*:9]", {"atoms": [1, 2, 3, 4, 5, 6, 7], "merge": True}, "骨架 X 位"),
    ("NC[C@H]([*:3])C([*:4])Cl", {"atoms": [2, 3, 4, 5], "merge": True}, "立体标记"),
    ("C([*:1])CCC([*:2])O", {"atoms": [0, 1, 4, 5], "merge": True}, "连续片段"),
    ("OC(C)([*:1])C([*:2])N", {"atoms": [1, 3, 4, 5], "merge": True}, "两条连接键"),
    ("OC1C([*:1])C([*:2])CC1", {"atoms": [2, 3, 4, 5], "merge": True}, "切断了环"),
])
def test_merge_requires_an_unambiguous_explicit_selection(source, selection, error):
    with pytest.raises(ValueError, match=error):
        selected(source, **selection)

def test_internal_selection_failure_is_not_reported_as_bad_input(monkeypatch):
    from markush.errors import InvalidInput

    def broken(*args, **kwargs):
        raise ValueError("private internal details")

    monkeypatch.setattr("markush.formulas.selection.selection_candidate", broken)
    with pytest.raises(ValueError) as exc:
        selected("CCN", bond=[1, 2])
    assert not isinstance(exc.value, InvalidInput)
