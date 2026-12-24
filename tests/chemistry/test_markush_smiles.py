from tests.support.stage1_test_actions import core_edit
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from markush import workbuddy_sdk
from markush.app import create_app
from markush.chemistry import decompose, draft_smiles_molecule, molecule, normalize_markush_smiles
from tests.support.workflow import HEADERS, PASSWORD, good, login, wait_job


@pytest.mark.parametrize("model_fails", [False, True])
def test_formula_image_import_retains_r_custom_and_backbone_variables(tmp_path, monkeypatch, model_fails):
    image = io.BytesIO()
    Image.new("RGB", (100, 80), "white").save(image, "PNG")
    calls = []

    def complete(prompt, **kwargs):
        calls.append((kwargs["model"], kwargs["timeout"], kwargs.get("thinking")))
        assert kwargs["profile"] == "image" and kwargs["retries"] == 0 and kwargs["deadline"] > 0
        assert kwargs["images"][0]["data"].startswith("iVBOR")
        assert "X1 到 X1" in prompt
        if model_fails:
            raise workbuddy_sdk.WorkBuddySDKError("WorkBuddy 模型调用超时。")
        return '{"smiles":"[R1]c1[cH:1]cc([Y2])cc1","uncertainties":["复核 Y2"]}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        path = "/api/structure/image-to-formula?x_sites=1"
        assert client.post(path, files={"file": ("bad.png", b"invalid", "image/png")}).status_code == 400
        assert not calls
        response = client.post(path, files={"file": ("formula.png", image.getvalue(), "image/png")})
        assert calls == [("deepseek-v4.1-flash", 90, "disabled")]
        if model_fails:
            assert response.status_code == 400
            assert response.json()["detail"] == "WorkBuddy 模型调用超时。"
            return
        result = good(response)
        assert set(result["variables"]) == {"R1", "X1", "Y2"}
        assert result["warnings"] == ["复核 Y2"]
        mol = client.get("/api/structure/molfile", params={"smiles": result["smiles"], "x_sites": 1})
        assert mol.status_code == 200 and "Y2" in mol.headers["X-Custom-Labels"]


def test_formula_image_normalizes_x_site_shorthand_from_model(monkeypatch):
    from markush.formula_image import recognize_formula_image

    image = io.BytesIO()
    Image.new("RGB", (100, 80), "white").save(image, "PNG")
    reply = '{"smiles":"[R3b][*:5][*:3]c1nc2c([*:2])c(C#C[R1])c(=[X2])n([R4])c2c([X1])n1","uncertainties":[]}'
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **kw: (reply, {}))
    result = recognize_formula_image(image.getvalue(), x_sites=2)
    assert set(result["variables"]) >= {"X1", "X2", "R1", "R2", "R3", "R4", "R5", "R3b"}


def test_formula_image_allows_loading_without_x_sites_with_warning(tmp_path, monkeypatch):
    image = io.BytesIO()
    Image.new("RGB", (100, 80), "white").save(image, "PNG")
    reply = '{"smiles":"O=C(N[C@@H]1CC[C@](O)([*:3][*:4])C1)c1cc([Y1])c2c([*:2])nn([*:1])c2c1F","uncertainties":[]}'
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *a, **kw: (reply, {}))
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        res = good(client.post("/api/structure/image-to-formula?x_sites=2",
                               files={"file": ("no-x.png", image.getvalue(), "image/png")}))
        assert set(res["variables"]) == {"Y1", "R1", "R2", "R3", "R4"}
        assert any("X1、X2" in warning for warning in res["warnings"])
        mol = client.get("/api/structure/molfile", params={"smiles": res["smiles"], "x_sites": 2})
        assert mol.status_code == 200 and "Y1" in mol.headers["X-Custom-Labels"]


def test_replace_core_can_drop_x_sites_and_redecompose(tmp_path):
    csv_data = b"id,SMILES\nM1,Fc1ccccc1\nM2,Clc1ccccc1\nM3,Fc1ccncc1\n"
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("editor", PASSWORD)
        login(client, "editor")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "去 X 位重拆"}))["id"]
        batch_id = good(client.post(project + "/imports", files={"file": ("x.csv", csv_data, "text/csv")}))["batch_id"]
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": batch_id, "title": "含 X1",
            "groups": [{
                "name": "式 I",
                "core": "[*:1]c1cc[cH:1]cc1",
                "x_sites": 1,
                "atom_choices": {"X1": ["CH", "N"]},
                "assignments": {
                    "M1": ["X1=CH", "F[*:1]"],
                    "M2": ["X1=CH", "Cl[*:1]"],
                    "M3": ["X1=N", "F[*:1]"],
                },
            }],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]

        # Replacing with a plain formula (no X1) drops X metadata and re-decomposes cleanly.
        edited = good(core_edit(client, f"{project}/revisions/{saved['revision_id']}/core", json={
            "group": "式 I", "replacement": "[*:1]c1ccccc1",
        }))
        outcome = wait_job(client, project, edited["job_id"])
        assert sorted(outcome["verified_ids"]) == ["M1", "M2"]
        assert outcome["missing_ids"] == ["M3"]
        detail = good(client.get(f"{project}/revisions/{edited['revision_id']}"))
        group = detail["revision"]["data"]["groups"][0]
        assert group["x_sites"] is None and not group["x1"] and group["atom_choices"] is None
        assert all(not p.startswith("X1=") for combo in group["assignments"].values() for p in combo)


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
