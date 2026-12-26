"""The diagram is indexed like the molecule actually drawn, never like another input."""
from base64 import b64decode
import xml.etree.ElementTree as ET

import pytest
from rdkit import Chem
from tests.support.fragment_choices import prepare
from tests.support.fragment_choices_api import start
from tests.support.workspace_v2 import lab, post
from tests.support.review_examples import series


def test_map_is_read_only_and_verified_against_the_import(lab):
    client, root, path, draw = start(lab)
    _, trial, menu = draw(None)
    target, = menu["fragments"]
    record = next(f for f in menu["gallery"] if f["id"] == target["id"])
    assert len(record["rows"]) == 12
    assert len(menu["gallery"]) == 13  # includes 12 completed R3 fragments
    picture = post(client, "/api/structure/cut-map", json={"smiles": target["structure"]})
    assert client.get(root).json()["project"]["head_id"] is None
    assert set(picture["ports"].values()) == {1}
    for row in record["rows"]:
        assert sorted(a for a in row["atom_map"] if a is not None) == [4, 5, 6]
        assert row["ports"][0]["anchor"] == 3
        for cut in target["cuts"]:
            bond, = cut["bonds"]
            assert picture["lines"][bond["bond"]] == bond["atoms"]
            assert [row["atom_map"][a] for a in cut["segments"][0]["atoms"]] in ([4], [4, 5], [5, 4])
            assert sorted(row["atom_map"][a] for a in bond["atoms"]) == (
                [4, 5] if len(cut["segments"][0]["atoms"]) == 1 else [5, 6])
    assert client.post("/api/structure/cut-map", json={"smiles": "?!?"}).status_code == 400


@pytest.mark.parametrize("value", [
    "[H][*:7]", "[*:2][*:1]", "[*:1]=[*:2]", "[*:9]#[*:8]", "C[C@@H](O)C[*:3]",
    "N#CC([*:2])[*:1]", "C1=CC([*:1])=NC=C1", "F/C=C/C[*:1]", "CC([*:1])([*:2])[*:3]",
])
def test_actual_atoms_bonds_ports_and_coordinates(value):
    from markush.chem_depiction import cut_map
    actual = cut_map(value)
    mol = Chem.MolFromSmiles(value)
    assert actual["lines"] == [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()]
    assert actual["elements"] == [a.GetSymbol() for a in mol.GetAtoms()]
    assert actual["orders"] == [str(b.GetBondType()) for b in mol.GetBonds()]
    assert actual["ports"] == {a.GetIdx(): a.GetAtomMapNum() for a in mol.GetAtoms() if not a.GetAtomicNum()}
    assert len(actual["points"]) == mol.GetNumAtoms()
    assert len(set(actual["points"])) == len(actual["points"])
    assert all(0 < x < 840 and 0 < y < 340 for x, y in actual["points"])
    assert actual == cut_map(value)
    svg = ET.fromstring(b64decode(actual["image"]))
    classes = [node.get("class", "").split() for node in svg.iter()]
    assert all(any(f"bond-{b}" in item for item in classes) for b in range(len(actual["lines"])))
    if value.startswith("[H]"):
        assert any("atom-0" in c for c in classes)


@pytest.mark.parametrize("name,count", [("same", 2), ("adjacent", 5), ("nonadjacent", 0)])
def test_joint_gallery_uses_verified_closed_figures_only(name, count):
    _, _, book = prepare(*series(name))
    rings = [f for f in book["gallery"] if f.get("ring")]
    assert len(rings) == count
    assert all(len(Chem.GetSymmSSSR(Chem.MolFromSmiles(f["ring"]["figure"]))) == 1 for f in rings)
    if name == "adjacent":
        assert len({f["ring"]["figure"] for f in rings}) == 5
        assert all(len(f["rows"][0]["ports"]) == 2 for f in rings)


def test_short_separate_from_absent_and_failed():
    _, _, book = prepare("NC([*:4])([*:5])C#N", ["NC(C)C#N", "FC(F)Cl"])
    assert any(f["kind"] == "hydrogen" and f["rows"][0]["ports"] for f in book["gallery"])
    assert any(r["id"] == "002" and r["reason"] for r in book["issues"])
    _, _, book = prepare("F[C0-C2]Cl", ["FCl", "FCCl"])
    assert any(f["kind"] == "direct" and f["order"] == "SINGLE" for f in book["gallery"])


def test_reopened_mixed_cuts_follow_saved_ids_and_keep_each_exception(lab):
    from tests.support.fragment_choices_api import choose, commit
    client, root, path, draw = start(lab)
    request, trial, menu = draw(None)
    fragment, = menu["fragments"]
    picked = choose(trial, fragment, 2, [f"{i:03}" for i in range(1, 12)])
    other = choose(trial, fragment, 1, ["012"])
    picked["selections"].extend(other["selections"])
    preview = post(client, path+"/preview", json=dict(request, **picked))
    revision = commit(client, path, None, preview)
    url = root+"/revisions/"+revision+"/drawing-fragments?diagrams=true&site=R1"
    gallery = client.get(url).json()["formulas"][0]["gallery"]
    item, = gallery
    assert item["id"] == fragment["id"]
    assert len(item["saved"]) == 2
    assert sorted(row["id"] for row in item["rows"]) == [f"{i:03}" for i in range(1, 13)]
    for row in item["rows"]:
        cut = item["saved"][row["saved"]]
        expected = other if row["id"] == "012" else picked
        assert cut["id"] == expected["fragment_picks"][0]["cut"]
        assert len(cut["segments"][0]["atoms"]) == (1 if row["id"] == "012" else 2)
    assert client.get(root).json()["project"]["head_id"] == revision
