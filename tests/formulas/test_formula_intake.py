"""Same confirmed sites must survive text intake, graphical editing and drawing."""
import json

import pytest

from markush.chemistry import molecule, normalize_markush_smiles
from markush.workspace_formula import inspect_formula
from markush.workspace_sites import ResolveFormula, resolve_sites
from tests.support.workspace_v2 import lab, post, upload, wait


EXPLICIT = "[R1]c1cnc([R2])[cH:1]c1C=[O:2]"
DOMAINS = {"X1": ["CH", "N"], "X2": ["O", "S"]}


def test_explicit_x_and_labelled_sites_converge_and_match(lab):
    client, root, _ = lab
    endpoint = "/api/workspace/formula"
    explicit = post(client, endpoint, files={"file": ("p.smi", EXPLICIT)},
                    data={"atom_choices": json.dumps(DOMAINS)})
    assert explicit["core"] == normalize_markush_smiles(EXPLICIT)
    assert explicit["atom_choices"] == DOMAINS and explicit["x_sites"] == 2
    assert not explicit["ignored_maps"]
    original = post(client, endpoint, files={"file": ("p.smi", "[R1]c1cnc([R2])[X1]c1C=[X2]")})
    sites = {s["label"]: s for s in original["sites"]}
    assert sites["X2"]["terminal"] and not sites["X1"]["terminal"]
    chosen = [dict(port=sites["X2"]["port"], mode="terminal"),
              dict(port=sites["X1"]["port"], mode="aromatic")]
    resolved = post(client, endpoint + "/resolve", json={"core": original["core"], "sites": chosen})
    assert resolved["core"] == explicit["core"] and resolved["atom_choices"] == DOMAINS
    table = "id,SMILES\n1,Clc1cnc(F)cc1C=O\n10,Clc1cnc(F)nc1C=S\n"
    batch = upload(client, root, table).json()["batch_id"]
    for source in (explicit, resolved):
        job = post(client, root + "/batches/" + batch + "/drawing", json={
            "expected_head": None, "core": source["core"], "atom_choices": source["atom_choices"]})
        result = wait(client, root + "/jobs/" + job["job_id"])
        resume = root + "/batches/" + batch + "/drawing/draft"
        info = client.get(resume, params={"candidate": job["job_id"]}).json()["candidate"]
        assert set(info) == {"id", "status", "created"} and info["status"] == "done"
        assert client.get(resume, params={"candidate": "missing"}).json()["candidate"] is None
        assert set(result["auto"]) == {"1", "10"}
        assert {"X1=N", "X2=S"} <= set(result["auto"]["10"])
        assert {"X1=CH", "X2=O"} <= set(result["auto"]["1"])
    assert client.get(root).json()["project"]["head_id"] is None


def test_ordinary_maps_never_infer_x_and_renaming_preserves_explicit_sites():
    raw = EXPLICIT.encode()
    packet = inspect_formula("source.smi", raw)
    assert packet["ignored_maps"] == [1, 2] and not packet["atom_choices"]
    assert all(not a.GetAtomMapNum() for a in molecule(packet["core"]).GetAtoms() if a.GetAtomicNum())
    packet = inspect_formula("source.smi", raw, DOMAINS)
    edit = ResolveFormula(core=packet["core"], atom_choices=DOMAINS,
                          sites=[dict(port=1, mode="rename", label="Ra")])
    result = resolve_sites(edit)
    assert result["atom_choices"] == DOMAINS and "Ra" in result["core"]
    with pytest.raises(ValueError):
        resolve_sites(edit.model_copy(update={"atom_choices": None}))


@pytest.mark.parametrize("raw, domains", [
    (EXPLICIT, {"X1": ["CH", "N"]}),
    (EXPLICIT, {"X2": ["O", "S"]}),
    (EXPLICIT, {"X1": ["CH", "N"], "X2": ["N"]}),
    ("[O:1](C)C[O:1]C[R1]", {"X1": ["O", "S"]}),
    ("[X1]C[O:1]C[R1]", {"X1": ["O", "S"]}),
])
def test_incomplete_duplicate_or_incompatible_x_definitions_fail(raw, domains):
    with pytest.raises(ValueError):
        inspect_formula("source.smi", raw.encode(), domains)


def test_wrong_bond_kind_cannot_turn_into_oxygen():
    for raw, mode in [(b"CC(=[X])N[R1]", "hetero"), (b"C[X]N[R1]", "terminal")]:
        data = inspect_formula("p.smi", raw)
        site = next(s for s in data["sites"] if s["kind"] == "atom")
        with pytest.raises(ValueError):
            resolve_sites(ResolveFormula(core=data["core"], sites=[dict(port=site["port"], mode=mode)]))


def test_label_numbers_survive_reverse_atom_order():
    data = inspect_formula("a.smi", b"[X2]=Cc1[X1]c([R2])ncc1[R1]")
    sites = [dict(port=s["port"], mode="terminal" if s["terminal"] else "aromatic")
             for s in data["sites"] if s["kind"] == "atom"]
    result = resolve_sites(ResolveFormula(core=data["core"], sites=sites))
    assert result["atom_choices"] == DOMAINS
    assert all(m["original"] == m["label"] for m in result["mapped"])
    assert result["core"] == normalize_markush_smiles(EXPLICIT)


def test_advanced_segmented_smiles_requires_ports_on_both_parts():
    data = inspect_formula("a.smi", b"CC[R1].N[R2]")
    assert len(data["sites"]) == 2 and any("分段骨架" in w for w in data["warnings"])
    for raw in (b"CC.N[R2]", b"CC[R1].N[R2].C[R3]"):
        with pytest.raises(ValueError):
            inspect_formula("a.smi", raw)


def test_ring_oxygen_with_two_single_bonds_and_explicit_x_only():
    data = inspect_formula("a.smi", b"C1CC[X1]C1")
    site, = data["sites"]
    assert site["ring"] and site["two_singles"] and not site["terminal"]
    resolved = resolve_sites(ResolveFormula(core=data["core"], sites=[dict(port=site["port"], mode="hetero")]))
    with pytest.raises(ValueError, match="高级设置"):
        inspect_formula("a.smi", b"C1CC[O:1]C1")
    explicit = inspect_formula("a.smi", b"C1CC[O:1]C1", {"X1":["O", "S"]})
    assert explicit["core"] == resolved["core"] and explicit["atom_choices"] == resolved["atom_choices"]
