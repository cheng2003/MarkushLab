from fastapi.testclient import TestClient

from markush.app import create_app
from markush.chemistry import decompose, draft_smiles_molecule, molecule, normalize_markush_smiles
from test_workflow import HEADERS, PASSWORD, good, login, wait_job


def test_draft_smiles_molecule_accepts_diverse_markush_notations():
    cases = [
        ("[R1]c1ccc([R2])cc1", {1, 2}),
        ("R1c1ccc(R2)cc1", {1, 2}),
        ("CCR1", {1}),
        ("CBr.R1CCl", {1}),
        ("Brc1ccc(R1)cc1", {1}),
        ("*c1ccc(*)cc1", {1, 2}),
        ("[*]c1ccc([*])cc1", {1, 2}),
        ("[1*]c1ccc([2*])cc1", {1, 2}),
        ("c1ccc(*)cc1* |$;;;;_R1;;_R2$|", {1, 2}),
        (" ［R1］c1ccc（R2）cc1 \n", {1, 2}),
    ]
    for text, expected_sites in cases:
        mol = draft_smiles_molecule(text, auto_number=True)
        assert mol is not None, f"failed to parse {text}"
        sites = {a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomicNum() == 0}
        assert sites == expected_sites, f"{text} -> {sites}"
        norm = normalize_markush_smiles(text)
        assert molecule(norm) is not None

    # Bromine must stay bromine (atomic num 35), not mangled by R1 regex.
    br_mol = draft_smiles_molecule("Brc1ccc(R1)cc1", auto_number=True)
    assert any(a.GetAtomicNum() == 35 for a in br_mol.GetAtoms())
    attached = draft_smiles_molecule("BrCCR1")
    assert any(a.GetAtomicNum() == 35 for a in attached.GetAtoms())
    bracketed = draft_smiles_molecule("[13CH2:9]R1")
    assert any(a.GetIsotope() == 13 and a.GetAtomMapNum() == 9 for a in bracketed.GetAtoms())

    # Custom bracketed variables preserve their label while getting unique numeric ports.
    custom = draft_smiles_molecule("[X1]c1ccc([R1a])cc1", auto_number=True)
    assert custom is not None
    labels = {a.GetProp("atomLabel") for a in custom.GetAtoms() if a.GetAtomicNum() == 0 and a.HasProp("atomLabel")}
    assert labels == {"X1", "R1a"}


def test_decompose_and_api_accept_chemdraw_and_handtyped_markush_smiles(tmp_path):
    csv_data = b"id,SMILES\nM1,Fc1nccc(C)c1\nM2,Clc1nccc(CC)c1\n"
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "Markush SMILES 兼容测试"}))["id"]
        imported = good(client.post(project + "/imports", files={"file": ("m.csv", csv_data, "text/csv")}))
        batch_id = imported["batch_id"]

        for smiles in (
            "[R1]c1nccc([R2])c1",
            "R1c1nccc(R2)c1",
            "R1c1nccc(c1)R2",
            "*c1nccc(*)c1",
            "[1*]c1nccc([2*])c1",
            "*c1nccc(*)c1 |$_R1;;;;;;_R2;$|",
        ):
            res = good(client.post(f"{project}/batches/{batch_id}/decompose", json={
                "core": smiles, "input_ids": ["M1", "M2"],
            }))
            outcome = wait_job(client, project, res["job_id"])
            assert outcome["coverage"]["exact"], f"failed for {smiles}: {outcome}"
            assert not outcome["pending"]

            # SVG and molfile endpoints also accept these notations cleanly.
            assert client.get("/api/structure", params={"smiles": smiles}).status_code == 200
            assert client.get("/api/structure/molfile", params={"smiles": smiles}).status_code == 200

        # Invalid SMILES returns immediate 400 with clear message.
        bad = client.post(f"{project}/batches/{batch_id}/decompose", json={"core": "c1ccc((("})
        assert bad.status_code == 400
        assert "无法解析通式 SMILES" in bad.json()["detail"]

        # Saving a revision with [R1]/[R2] in core normalizes cleanly.
        saved = good(client.post(f"{project}/revisions", json={
            "stage": 1, "batch_id": batch_id, "title": "手输 R1R2",
            "groups": [{
                "name": "式 I",
                "core": "[R1]c1nccc([R2])c1",
                "assignments": {"M1": ["F[*:1]", "C[*:2]"], "M2": ["Cl[*:1]", "CC[*:2]"]},
            }],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
