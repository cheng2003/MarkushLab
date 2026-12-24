from stage1_test_actions import confirm_change, core_edit, restore_revision
import io
import json
import re
import time
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from PIL import Image, ImageChops
from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D

from markush import candidate_comparison, routes
from markush.app import create_app
from markush.chemdraw import verify_word
from markush.chemistry import (FRAGMENT_CUT_FRACTION, atom_variable_count, draft_figure_molfile, draw_substituent,
                               fragment_endpoint_order, identity, labels, molecule, rebuild, validate_draft_structure)
from markush.export import draft_docx, stage1_claim_body, stage1_draft, stage1_formula_content
from markush.stage1_text import CHOICE_INTRO, COMBINATION_LIMIT_INTRO, audit_formula_text, read_combination_limits
from scripts import stage1_atom_benchmark
from scripts.stage1_mixed_benchmark import PANELS, panel

from test_workflow import HEADERS, PASSWORD, good, login, wait_job


FIXTURES = Path(__file__).parent / "fixtures" / "stage1"


def read_claim_paragraph(paragraph):
    return "".join((node.text or "") if node.tag.endswith("}t") else node.get("descr", "")
                   for node in paragraph._p.xpath(".//w:t | .//wp:docPr"))


@pytest.fixture
def project_client(tmp_path):
    app = create_app(tmp_path / "instance")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成 CSV 验证"}))["id"]
        yield client, project


def import_batch(client, project, filename):
    batch = good(client.post(project + "/imports",
                             files={"file": (filename, (FIXTURES / filename).read_bytes(), "text/csv")}))
    return batch["batch_id"], wait_job(client, project, batch["job_id"])["candidates"]


def save_rules(client, project, batch, groups, parent=None, *, confirm=False):
    response = client.post(project + "/revisions", json={
        "stage": 1, "batch_id": batch, "title": "合成 CSV 基础稿", "groups": groups, "parent_id": parent,
    })
    revision = good(confirm_change(client, response) if confirm else response)
    return revision["revision_id"], wait_job(client, project, revision["job_id"])


def test_import_defaults_to_original_stereo_without_a_second_batch(project_client):
    client, project = project_client
    source = b"id,SMILES\nU,CC(F)O\nR,C[C@H](O)F\nS,C[C@@H](O)F\n"
    imported = good(client.post(project + "/imports?auto_draft=true",
                                files={"file": ("original-stereo.csv", source, "text/csv")}))
    wait_job(client, project, imported["job_id"])
    state = good(client.get(project))
    assert state["batch"]["id"] == imported["batch_id"]
    assert state["batch"]["source_batch_id"] is None
    records = {row["id"]: row for row in state["batch"]["records"]}
    assert records["U"]["raw"] == "CC(F)O"
    assert records["U"]["warnings"] == ["unspecified_stereo"]
    assert all(not row["problems"] for row in records.values())
    assert len({row["key"] for row in records.values()}) == 3
    assert not records["R"].get("warnings") and not records["S"].get("warnings")
    version = good(client.get(f"{project}/revisions/{state['project']['head_id']}"))
    result = wait_job(client, project, version["job"]["id"])
    assert result["exact"] and set(result["verified_ids"]) == {"U", "R", "S"}
    assert result["unspecified_stereo_ids"] == ["U"]
    assert result["generated_count"] == 3


def test_default_stereo_warning_does_not_clear_other_import_problems(project_client):
    client, project = project_client
    imported = good(client.post(project + "/imports", files={"file": (
        "flags.csv", b"id,SMILES\nD,CC(F)O.Cl\nD,CC(F)O\n", "text/csv")}))
    records = good(client.get(f"{project}/batches/{imported['batch_id']}"))["records"]
    assert records[0]["problems"] == ["multiple_components", "duplicate_id"]
    assert records[1]["problems"] == ["duplicate_id"]
    assert all(row["warnings"] == ["unspecified_stereo"] for row in records)


def test_excel_upload_matches_csv_and_preserves_padded_identifiers(project_client):
    client, project = project_client
    workbook = Workbook()
    workbook.active.append(["说明"])
    sheet = workbook.create_sheet("分子")
    sheet.append(["备注", "SMILES", "分子编号"])
    sheet.append([None, "CC(F)O", "001"])
    sheet.append([None, "C[C@H](O)F", 2])
    sheet["C3"].number_format = "000"
    sheet.append([None, "C[C@@H](O)F", 3])
    data = io.BytesIO()
    workbook.save(data)
    imported = good(client.post(project + "/imports?auto_draft=true", files={"file": (
        "分子.XLSX", data.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}))
    wait_job(client, project, imported["job_id"])
    state = good(client.get(project))
    assert state["batch"]["filename"] == "分子.XLSX"
    view = good(client.get(f"{project}/revisions/{state['project']['head_id']}"))
    result = wait_job(client, project, view["job"]["id"])
    assert result["exact"] and result["verified_ids"] == ["001", "002", "3"]
    assert result["unspecified_stereo_ids"] == ["001"]

    source = b"id,SMILES\n001,CC(F)O\n002,C[C@H](O)F\n3,C[C@@H](O)F\n"
    csv_batch = good(client.post(project + "/imports", files={"file": ("molecules.csv", source, "text/csv")}))
    assert good(client.get(f"{project}/batches/{csv_batch['batch_id']}"))["records"] == state["batch"]["records"]


def test_molecule_template_xlsx_downloads_and_imports(project_client):
    client, project = project_client
    response = client.get("/api/templates/molecules.xlsx")
    assert response.status_code == 200
    assert "markush-molecules-template.xlsx" in response.headers.get("content-disposition", "")

    workbook = load_workbook(io.BytesIO(response.content))
    sheet = workbook["分子清单"]
    assert [sheet.cell(1, column).value for column in (1, 2)] == ["编号", "SMILES"]
    assert not any(any(value is not None for value in row) for row in sheet.iter_rows(min_row=2, values_only=True))
    assert sheet["A2"].number_format == "@"
    assert sheet.column_dimensions["A"].width == 16
    assert sheet.column_dimensions["B"].width == 42
    for row, smiles in enumerate(("Cc1ccnc(F)c1", "CCc1ccnc(F)c1", "Cc1ccnc(Cl)c1"), start=2):
        sheet.cell(row, 1, f"{row - 1:03d}")
        sheet.cell(row, 2, smiles)
    filled_template = io.BytesIO()
    workbook.save(filled_template)
    workbook.close()

    files = {"file": (
        "markush-molecules-template.xlsx", filled_template.getvalue(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )}
    checked = good(client.post(project + "/imports?start=validate_only", files=files))
    assert checked["job_id"] is None
    state = good(client.get(project))
    assert state["project"]["head_id"] is None and not state["jobs"]
    assert [row["id"] for row in state["batch"]["records"]] == ["001", "002", "003"]
    assert client.post(project + "/imports?start=validate_only", files=files).status_code == 409
    assert good(client.get(project))["batch"]["id"] == checked["batch_id"]

    # Retain coverage for clients using the existing opt-in draft endpoint.
    imported = good(client.post(project + "/imports?auto_draft=true", files=files))
    wait_job(client, project, imported["job_id"])
    state = good(client.get(project))
    assert [row["id"] for row in state["batch"]["records"]] == ["001", "002", "003"]
    view = good(client.get(f"{project}/revisions/{state['project']['head_id']}"))
    assert wait_job(client, project, view["job"]["id"])["exact"]


def test_excel_sheet_ambiguity_and_formula_leave_existing_batch_intact(project_client):
    client, project = project_client
    original, _ = import_batch(client, project, "01_correlated_sites.csv")
    workbook = Workbook()
    for sheet in (workbook.active, workbook.create_sheet("另一批")):
        sheet.append(["编号", "SMILES"])
        sheet.append(["A", "CC"])

    def upload_workbook():
        data = io.BytesIO()
        workbook.save(data)
        return client.post(project + "/imports", files={"file": (
            "molecules.xlsx", data.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})

    ambiguous = upload_workbook()
    assert ambiguous.status_code == 400 and "多张工作表" in ambiguous.json()["detail"]
    workbook["另一批"].sheet_state = "hidden"
    workbook.active["A2"] = "=ROW()"
    formula = upload_workbook()
    assert formula.status_code == 400 and "第 2 行" in formula.json()["detail"] and "公式" in formula.json()["detail"]
    corrupt = client.post(project + "/imports", files={"file": ("broken.xlsx", b"bad workbook")})
    assert corrupt.status_code == 400 and "无法读取 Excel" in corrupt.json()["detail"]
    assert good(client.get(project))["batch"]["id"] == original


def test_scaffold_progress_and_estimate_survive_polling_and_retry(tmp_path, monkeypatch):
    from markush.chemistry import propose
    app = create_app(tmp_path / "instance", run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "实际进度"}))["id"]
        imported = good(client.post(project + "/demo"))
        job_path = project + "/jobs/" + imported["job_id"]
        assert good(client.get(job_path))["timing"] is None
        observed = []

        def measured(records, *, progress):
            def checkpoint(text, **values):
                progress(text, **values)
                snapshot = good(client.get(job_path))
                assert snapshot["status"] == "running" and snapshot["result"] is None
                assert "workload" not in snapshot["timing"]
                observed.append(snapshot["timing"]["completed"])
            return propose(records, progress=checkpoint)

        monkeypatch.setattr("markush.work.propose", measured)
        assert app.state.worker.once()
        finished = good(client.get(job_path))
        timing = finished["timing"]
        assert observed == sorted(observed) and set(observed) == set(range(12))
        assert timing["completed"] == timing["total"] == 12
        assert timing["finished_at"] >= timing["started_at"]
        assert timing["elapsed_seconds"] > 0 and timing["stage_seconds"]
        assert timing["estimate_seconds"] is None and timing["estimate_samples"] == 0
        assert good(client.get(project))["jobs"][0]["timing"] == timing

        repeated = good(client.post(f"{project}/batches/{imported['batch_id']}/regenerate-scaffolds"))
        job_path = project + "/jobs/" + repeated["job_id"]

        def failed(records, *, progress):
            progress("核对桥接片段", completed=6, total=12)
            raise ValueError("合成测试：可重试失败")

        monkeypatch.setattr("markush.work.propose", failed)
        assert app.state.worker.once()
        failure = good(client.get(job_path))
        assert failure["status"] == "failed" and failure["timing"]["completed"] == 6
        assert failure["timing"]["estimate_samples"] == 1
        assert failure["timing"]["finished_at"] is None
        good(client.post(job_path + "/retry"))
        assert good(client.get(job_path))["timing"] is None
        monkeypatch.setattr("markush.work.propose", measured)
        assert app.state.worker.once()
        retried = good(client.get(job_path))
        assert retried["status"] == "done" and retried["timing"]["estimate_samples"] == 1
        low, high = retried["timing"]["estimate_seconds"]
        assert 0 < low < high


def test_auto_draft_separates_series_with_a_shared_ring(project_client):
    client, project = project_client
    data = panel(PANELS["development"]["indole"], index=1, split="development")
    imported = good(client.post(project + "/imports?auto_draft=true",
                                files={"file": ("mixed.csv", data, "text/csv")}))
    wait_job(client, project, imported["job_id"])
    state = good(client.get(project))
    head = state["project"]["head_id"]
    version = good(client.get(f"{project}/revisions/{head}"))
    result = wait_job(client, project, version["job"]["id"])
    assert result["exact"] and len(result["verified_ids"]) == 14
    groups = version["revision"]["data"]["groups"]
    assert {frozenset(group["assignments"]) for group in groups} == {
        frozenset(f"{series}{number:02}" for number in range(1, 7)) for series in "AB"
    } | {frozenset(["D01"]), frozenset(["D02"])}


def test_automatic_draft_only_uses_current_batch_and_survives_retry(tmp_path):
    app = create_app(tmp_path / "instance", run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "自动草稿"}))["id"]
        superseded = good(client.post(project + "/demo?auto_draft=true"))
        active = good(client.post(project + "/demo?auto_draft=true"))
        assert superseded["batch_id"] != active["batch_id"]
        assert app.state.worker.once()
        assert good(client.get(project))["versions"] == []
        assert app.state.worker.once()
        state = good(client.get(project))
        revision, = state["versions"]
        assert state["project"]["head_id"] == revision["id"]
        assert revision["batch_id"] == active["batch_id"]
        assert revision["reviewed_at"] is None
        assert app.state.worker.once()
        assert good(client.get(project + "/revisions/" + revision["id"]))["job"]["result"]["exact"]
        with app.state.store.connection(write=True) as db:
            db.execute("UPDATE jobs SET status='queued' WHERE id=?", (active["job_id"],))
        assert app.state.worker.once()
        assert len(good(client.get(project))["versions"]) == 1


def test_automatic_x_site_drafts_use_the_listed_scope_and_upgrade_on_restart(tmp_path):
    app = create_app(tmp_path / "instance")
    _, template, scenario = stage1_atom_benchmark.CASES["development"][0]
    data = stage1_atom_benchmark.panel(template, scenario, stage1_atom_benchmark.CONTROLS["development"])
    csv_file = {"file": ("ring-variables.csv", data, "text/csv")}
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "环位点自动草稿"}))["id"]
        imported = good(client.post(project + "/imports?auto_draft=true", files=csv_file))
        wait_job(client, project, imported["job_id"])
        old_id = good(client.get(project))["project"]["head_id"]
        original = good(client.get(f"{project}/revisions/{old_id}"))
        rules = original["revision"]["data"]
        assert any(atom_variable_count(group) for group in rules["groups"])
        assert rules["scope"] == "finite" and wait_job(client, project, original["job"]["id"])["exact"]
        with app.state.store.connection(write=True) as db:
            db.execute("UPDATE revisions SET data=json_set(data,'$.scope','open') WHERE id=?", (old_id,))

        manual = "/api/projects/" + good(client.post("/api/projects", json={"name": "手工开放草稿"}))["id"]
        source = good(client.post(manual + "/imports", files=csv_file))
        saved = good(client.post(manual + "/revisions", json={
            **rules, "batch_id": source["batch_id"], "scope": "open",
        }))
        assert not wait_job(client, manual, saved["job_id"])["exact"]

    with TestClient(app, headers=HEADERS) as client:
        login(client, "reviewer")
        new_id = good(client.get(project))["project"]["head_id"]
        updated = good(client.get(f"{project}/revisions/{new_id}"))
        assert updated["revision"]["parent_id"] == old_id
        assert updated["revision"]["reviewed_at"] is None
        assert updated["revision"]["data"]["groups"] == rules["groups"]
        assert wait_job(client, project, updated["job"]["id"])["exact"]
        assert good(client.get(f"{project}/revisions/{old_id}"))["revision"]["data"]["scope"] == "open"
        assert good(client.get(manual))["project"]["head_id"] == saved["revision_id"]


def test_flash_automatically_compares_verified_demo_candidates(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    requests = []
    live_request = candidate_comparison.request_recommendation

    def respond(request):
        requests.append((str(request.url), json.loads(request.content)))
        candidate = "C1-B" if len(requests) == 1 else "unknown"
        content = json.dumps({"candidate": candidate, "reason": "便于阅读。"})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]})

    def mock_request(_, options, timeout):
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            return live_request(client, options, timeout)

    monkeypatch.setattr(candidate_comparison, "request_recommendation", mock_request)
    app = create_app(tmp_path / "instance", run_worker=False)
    work = app.state.worker
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "模型比较"}))["id"]
        demo_upload = {"file": ("合成示例.csv", candidate_comparison.DEMO_CSV, "text/csv")}
        uploaded = good(client.post(project + "/imports?comparison_model=deepseek-flash&synthetic_demo=true",
                                    files=demo_upload))
        assert work.once()
        assert "comparison" not in wait_job(client, project, uploaded["job_id"])
        regenerated = good(client.post(f"{project}/batches/{uploaded['batch_id']}/regenerate-scaffolds"))
        assert work.once()
        assert "comparison" not in wait_job(client, project, regenerated["job_id"])
        assert requests == []

        demo = good(client.post(project + "/demo?auto_draft=true"))
        assert work.once() and work.once()
        before = good(client.get(project))["project"]["head_id"]
        original = wait_job(client, project, demo["job_id"])
        assert original["comparison"]["recommendations"] == [{"series": "C1", "candidate": "C1-B", "reason": "便于阅读。"}]
        url, body = requests[0]
        assert url == "https://api.deepseek.com/chat/completions"
        assert body["model"] == "deepseek-flash" and body["thinking"] == {"type": "disabled"}
        options = json.loads(body["messages"][0]["content"].split("\n", 1)[1])
        assert [option["candidate"] for option in options] == ["C1", "C1-B"]
        assert [option["fixed_heavy_atoms"] for option in options] == [7, 6]
        assert all(set(option) == {"candidate", "core", "x_sites", "r_sites", "fixed_heavy_atoms", "observed_combinations"}
                   for option in options)

        unique, = [job for job in good(client.get(project))["jobs"] if job["kind"] == "total_formula"]
        assert work.once()
        assert wait_job(client, project, unique["id"])["status"] in {"verified", "no_candidate"}
        regenerated = good(client.post(f"{project}/batches/{demo['batch_id']}/regenerate-scaffolds"))
        assert work.once()
        result = wait_job(client, project, regenerated["job_id"])
        assert result["candidates"] == original["candidates"]
        assert result["comparison"]["status"] == "invalid"
        assert result["comparison"]["recommendations"] == []
        assert good(client.get(project))["project"]["head_id"] == before
        assert len(requests) == 2


@pytest.mark.parametrize("filename,record_count,variable_groups,fixed_groups,structure_count,pending", [
    ("01_correlated_sites.csv", 3, 1, 0, 3, []),
    ("02_shared_atom_and_stereo.csv", 4, 1, 0, 4, []),
    ("03_mixed_series.csv", 6, 2, 1, 5, []),
    ("04_import_flags.csv", 5, 0, 2, 2, [
        ("V-03", "invalid_smiles"),
        ("V-04", "multiple_components"), ("V-05", "blank_smiles"),
    ]),
    ("05_bridge_two_sites.csv", 3, 0, 3, 3, []),
    ("06_alignment_ambiguity.csv", 2, 0, 2, 2, []),
    ("07_alkene_geometry.csv", 4, 2, 0, 4, []),
    ("08_isotopes.csv", 4, 1, 0, 4, []),
    ("09_id_conflicts.csv", 6, 1, 0, 2, [
        ("Q-01", "duplicate_id"), ("Q-01", "duplicate_id"), ("", "missing_id"),
    ]),
    ("10_charges_and_query_atoms.csv", 5, 1, 0, 2, [
        ("C-03", "multiple_components"), ("C-04", "query_atom_in_input"), ("C-05", "invalid_smiles"),
    ]),
    ("11_panel_120.csv", 120, 6, 0, 120, []),
    ("12_double_bond_attachment.csv", 2, 0, 2, 2, []),
])
def test_upload_and_calculate_stage1_csv(project_client, monkeypatch, filename, record_count, variable_groups, fixed_groups,
                                         structure_count, pending):
    client, project = project_client
    batch, candidates = import_batch(client, project, filename)
    groups = [group for candidate in candidates for group in candidate["groups"]]
    assert all(not candidate["pending"] for candidate in candidates)
    assert sum(bool(labels(molecule(group["core"]))) for group in groups) == variable_groups
    assert len(groups) == variable_groups + fixed_groups

    records = good(client.get(f"{project}/batches/{batch}"))["records"]
    assert len(records) == record_count
    revision, result = save_rules(client, project, batch, groups)
    assert Counter(result["verified_ids"]) == Counter(r["id"] for r in records if not r["problems"])
    assert len(result["verified_ids"]) == record_count - len(pending)
    assert result["generated_count"] == structure_count
    assert result["missing_ids"] == result["extras"] == result["issues"] == []
    assert [(item["id"], item["reason"]) for item in result["pending"]] == pending
    assert result["exact"] is (not pending)
    if filename.startswith("03"):
        draft = good(client.get(f"{project}/revisions/{revision}"))["stage1_draft"]
        claim, = draft["claims"]
        assert [draft["structures"][name]["label"] for name in claim["formulas"]] == ["式（I-1）", "式（I-2）"]
        assert [draft["structures"][name]["label"] for name in claim["fixed"]] == ["化合物（F1）"]
        response = client.get(f"{project}/revisions/{revision}/word")
        assert response.status_code == 200
        word = Document(io.BytesIO(response.content))
        paragraphs = [p.text for p in word.paragraphs]
        assert paragraphs[0] == "权 利 要 求 书"
        assert word.core_properties.title == "基础马库什权利要求草稿"
        assert "式（I-1）" in paragraphs and "式（I-2）" in paragraphs
        assert any(table.cell(0, 0).paragraphs[0].text == "化合物（F1）" for table in word.tables)
        assert all(group["name"] not in "\n".join(paragraphs) for group in groups)
        assert len(word.inline_shapes) >= len(groups)
        with ZipFile(io.BytesIO(response.content)) as archive:
            images = [name for name in archive.namelist() if name.startswith("word/media/")]
            assert images
            for name in images:
                with Image.open(io.BytesIO(archive.read(name))) as image:
                    red, green, blue = image.convert("RGB").split()
                    assert ImageChops.difference(red, green).getbbox() is None
                    assert ImageChops.difference(red, blue).getbbox() is None

        real_embed = routes.EditableFigures.embed

        def embed(figures, template):
            skeleton = Document(io.BytesIO(template))
            assert not skeleton.inline_shapes and len(figures.files) == len(word.inline_shapes)
            fixed_cell = next(table.cell(0, 0) for table in skeleton.tables
                              if table.cell(0, 0).paragraphs[0].text == "化合物（F1）")
            assert sum(marker in fixed_cell.text for marker, _, _, _ in figures.files) == 1
            assert any(b"<b " in data for _, data, _, _ in figures.files)
            return real_embed(figures, template)

        monkeypatch.setattr(routes, "word_available", lambda: True)
        monkeypatch.setattr(routes.EditableFigures, "embed", embed)
        editable = client.get(f"{project}/revisions/{revision}/word?chemdraw=true")
        assert editable.status_code == 200, editable.text[:160]
        verify_word(editable.content, len(word.inline_shapes))
    if filename.startswith("09"):
        assert set(result["verified_ids"]) == {"0001", "0002", "组-03"}
    if filename.startswith("11"):
        scope = result["draft_scope"]
        assert scope["complete"] and not scope["work_limited"]
        assert scope["extra_count"] > len(scope["extra_examples"]) == 3
        assert all(s["checked_combinations"] == s["candidate_combinations"] for s in scope["claim_checks"])
        assert {frozenset(g["assignments"]) for g in groups} == {
            frozenset(f"P-{ring}-{a}{b}" for a in range(1, 5) for b in range(1, 6))
            for ring in range(1, 7)
        }

    confirmation = client.post(f"{project}/revisions/{revision}/review", json={})
    expected = {"01_correlated_sites.csv": "expanded", "07_alkene_geometry.csv": "expanded",
                "11_panel_120.csv": "expanded"}.get(filename, "needs_correction" if pending else "verified")
    assert result["validation"]["status"] == expected
    assert confirmation.status_code == (200 if expected == "verified" else 409)


def custom_groups(client, project, batch, core):
    response = good(client.post(f"{project}/batches/{batch}/decompose", json={"core": core}))
    return wait_job(client, project, response["job_id"])


def test_correlated_csv_detects_equal_count_scope_error_and_exports_word(project_client):
    client, project = project_client
    drawing = client.get("/api/structure", params={"smiles": "NC(F)O", "monochrome": True})
    assert drawing.is_success
    colors = set(re.findall(r"#[0-9A-F]{6}", drawing.text))
    assert "#000000" in colors and colors <= {"#000000", "#FFFFFF"}
    aligned = client.get("/api/structure", params={"smiles": "NC(F)O", "monochrome": True, "highlight": "0,1"})
    assert aligned.is_success
    assert set(re.findall(r"#[0-9A-F]{6}", aligned.text)) - {"#000000", "#FFFFFF"}
    batch, _ = import_batch(client, project, "01_correlated_sites.csv")
    result = custom_groups(client, project, batch, "[*:1]c1ncc([*:2])cc1")
    group, = result["groups"]
    assert not result["pending"]
    baseline, coverage = save_rules(client, project, batch, [group])
    assert coverage["exact"]
    response = client.get(f"{project}/revisions/{baseline}/word")
    assert response.status_code == 200
    exported = Document(io.BytesIO(response.content))
    assert exported.inline_shapes
    paragraphs = [p.text for p in exported.paragraphs]
    preview = good(client.get(f"{project}/revisions/{baseline}"))["stage1_draft"]
    assert "结构核对记录" not in paragraphs
    body = exported.paragraphs[paragraphs.index("1. 一种式（I-1）所示的化合物。"):]
    assert CHOICE_INTRO not in [p.text for p in body]
    assert "CSV" not in "\n".join(p.text for p in body)
    site_rows = [p for p in body if p.text.startswith("在一些实施方案中，")]
    assert [p.text for p in site_rows] == ["在一些实施方案中，R1选自氟或氯。", "在一些实施方案中，R2选自甲氧基或乙氧基。"]
    assert [len(p._p.xpath(".//w:drawing")) for p in site_rows] == [0, 0]
    assert [read_claim_paragraph(p) for p in site_rows] == [
        b["text"] for b in preview["body"] if b.get("role") == "limit"
    ]
    assert [row[-1] for row in preview["structure_review"]["inputs"]] == ["R-01、R-02", "R-03"]

    changed = {**group, "combinations": [
        group["assignments"]["R-01"], group["assignments"]["R-03"], ["Cl[*:1]", "CCO[*:2]"],
    ]}
    revision, after = save_rules(client, project, batch, [changed], parent=baseline, confirm=True)
    assert coverage["generated_count"] == after["generated_count"] == 3
    assert after["missing_ids"] == ["R-02"]
    extra, = after["extras"]
    assert extra["smiles"] == identity(molecule("Clc1ncc(OCC)cc1"))
    assert client.post(f"{project}/revisions/{revision}/review", json={}).status_code == 409

    restricted = client.post(project + "/revisions", json={
        "stage": 1, "batch_id": batch, "title": "条款组合改变", "groups": [group], "parent_id": revision,
        "claims": [{"id": "C1", "combinations": {group["name"]: changed["combinations"]}}],
    })
    assert restricted.status_code == 422


def test_csv_with_multiple_sites_on_same_atom_keeps_chiral_identity(project_client):
    client, project = project_client
    batch, _ = import_batch(client, project, "02_shared_atom_and_stereo.csv")
    result = custom_groups(client, project, batch, "Cc1nccs1")
    assert not result["pending"]
    assert all(len(labels(molecule(group["core"]))) == 3 for group in result["groups"])
    assert len({group["core"] for group in result["groups"] if {"S-03", "S-04"} & group["assignments"].keys()}) == 2
    _, coverage = save_rules(client, project, batch, result["groups"])
    assert coverage["exact"] and set(coverage["verified_ids"]) == {"S-01", "S-02", "S-03", "S-04"}


def test_fragment_molfile_keeps_absolute_stereochemistry_and_attachment_labels():
    original = "F[C@@H]([*:2])C[C@H](O)[*:11]"
    block = draft_figure_molfile(molecule(original), 0, substituent=True)
    assert Chem.MolFromMolBlock(block).GetIntProp("_MolFileChiralFlag") == 1
    with pytest.raises(ValueError, match="修改前后是同一个结构"):
        validate_draft_structure(original, block, replacement_format="molfile")


def test_added_and_linked_r_sites_can_be_saved_without_claiming_coverage(project_client):
    client, project = project_client
    imported = good(client.post(project + "/imports", files={"file": (
        "sites.csv", b"id,SMILES\nA,CCC\nB,CCO\n", "text/csv")}))
    batch = imported["batch_id"]
    group = {"name": "series", "core": "CC[*:3]", "combinations": None,
             "assignments": {"A": ["C[*:3]"], "B": ["O[*:3]"]}}
    revision, result = save_rules(client, project, batch, [group])
    assert result["exact"]

    # Both substituents can occupy either of the two sites on the same carbon.
    molfile = client.get("/api/structure/molfile", params={"smiles": "CC([R3])[R6]"})
    assert molfile.status_code == 200
    route = f"{project}/revisions/{revision}"
    edit = {"group": "series", "format": "molfile", "replacement": molfile.text}
    response = client.post(route + "/core", json=edit)
    assert response.status_code == 409
    plan = response.json()["detail"]
    assert plan["strict"]["ambiguous_ids"] == ["A", "B"]
    assert good(client.get(project))["project"]["head_id"] == revision
    added = good(client.post(route + "/core/apply", json={"preview_id": plan["preview_id"],
                                                         "choice": "strict", "confirmed": True}))
    result = wait_job(client, project, added["job_id"])
    assert result["exact"]
    added_route = f"{project}/revisions/{added['revision_id']}"
    saved = good(client.get(added_route))
    assert saved["stage1_draft"]["text_audit"]["ok"]

    # Linking R6 onto R3 immediately auto-splits and rewrites the claim draft with both R3 and R6.
    molfile = client.get("/api/structure/molfile", params={"smiles": "CC** |$;;_R3;_R6$|"})
    assert molfile.status_code == 200
    linked = good(core_edit(client, f"{project}/revisions/{added['revision_id']}/core", json={
        "group": "series", "format": "molfile", "replacement": molfile.text}))
    result = wait_job(client, project, linked["job_id"])
    assert result["exact"]
    detail = good(client.get(f"{project}/revisions/{linked['revision_id']}"))
    core = detail["revision"]["data"]["groups"][0]["core"]
    assert core == "CC[*:3][*:6]"
    assert detail["stage1_draft"]["text_audit"]["ok"]
    drawing = client.get("/api/structure/cdxml", params={"smiles": core})
    assert drawing.status_code == 200
    assert {"R3", "R6"} <= {node.text for node in ElementTree.fromstring(drawing.content).iter("s")}


def test_linked_r_values_are_saved_checked_and_exported_as_whole_combos(project_client, monkeypatch):
    client, project = project_client
    data = b"id,SMILES\nA,CCc1ccccc1\nB,CCOc1ccccc1\n"
    imported = good(client.post(project + "/imports", files={"file": ("linked.csv", data, "text/csv")}))
    batch = imported["batch_id"]
    core = "c1ccccc1[*:3][*:6]"
    group = {"name": "series", "core": core, "combinations": None,
             "assignments": {"A": ["CC[*:3]"], "B": ["CCO[*:3]"]}}
    draft, result = save_rules(client, project, batch, [group])
    assert not result["exact"]

    sites = good(client.get("/api/structure/linked-r", params={"smiles": core}))["sites"]
    assert len(sites["R3"]) == 2 and len(sites["R6"]) == 1
    join = sites["R6"][0]["port"]
    assert {item["port"]: item["target"] for item in sites["R3"]} == {3: "骨架", join: "R6"}
    first = [f"R3=[*:3]C[*:{join}]", f"R6=C[*:{join}]"]
    second = [f"R3=[*:3]O[*:{join}]", f"R6=CC[*:{join}]"]
    group["assignments"] = {"A": first, "B": second}
    version, result = save_rules(client, project, batch, [group], parent=draft, confirm=True)
    assert result["exact"] and result["verified_ids"] == ["A", "B"]
    path = f"{project}/revisions/{version}"
    preview = good(client.get(path))["stage1_draft"]
    assert preview["text_audit"]["ok"]
    assert [block["smiles"] for block in preview["body"] if block["kind"] == "formula"] == [core]
    text_frags = [entry for block in preview["body"] for entry in (block.get("text_fragments") or {}).values()]
    assert all(entry["linked_value"] and entry["input_ids"] for entry in text_frags)
    assert len(text_frags) == 4 and not preview["fragments"]
    response = client.get(path + "/word")
    assert response.status_code == 200, response.text
    exported = Document(io.BytesIO(response.content))
    # One formula and two observed whole fragments, each followed by its two parts.
    assert len(exported.inline_shapes) == 7
    with pytest.raises(ValueError, match="缺少可编辑 ChemDraw 对象"):
        verify_word(response.content, len(exported.inline_shapes))
    paragraphs = [read_claim_paragraph(paragraph) for paragraph in exported.paragraphs]
    assert any("在一些实施方案中，R3选自亚甲基或-O-。" in p for p in paragraphs)
    assert any("在一些实施方案中，R6选自甲基或乙基。" in p for p in paragraphs)

    monkeypatch.setattr(routes, "word_available", lambda: False)
    editable_path = path + "/word?chemdraw=true"
    unavailable = client.get(editable_path)
    assert unavailable.status_code == 409 and "ChemDraw 对象" in unavailable.json()["detail"]
    assert client.get(path + "/word").status_code == 200

    real_embed = routes.EditableFigures.embed

    def embed(figures, template):
        assert len(figures.files) == len(exported.inline_shapes)
        template_text = "\n".join(p.text for p in Document(io.BytesIO(template)).paragraphs)
        assert all(marker in template_text for marker, _, _, _ in figures.files)
        return real_embed(figures, template)

    monkeypatch.setattr(routes, "word_available", lambda: True)
    monkeypatch.setattr(routes.EditableFigures, "embed", embed)
    editable = client.get(editable_path)
    assert editable.status_code == 200, editable.text[:160]
    verify_word(editable.content, len(exported.inline_shapes))
    assert "-chemdraw.docx" in editable.headers["Content-Disposition"]

    with monkeypatch.context() as patch:
        def fail_formula(*args, **kwargs):
            raise ValueError("结构无法转换成 ChemDraw 图。")

        patch.setattr(routes.EditableFigures, "draw", fail_formula)
        failed = client.get(editable_path)
        assert failed.status_code == 409 and "通式图" in failed.json()["detail"]

    group["combinations"] = [first, second, [first[0], second[1]]]
    _, result = save_rules(client, project, batch, [group], parent=version, confirm=True)
    assert not result["exact"] and len(result["extras"]) == 1 and not result["missing_ids"]


def test_linked_r_batch_preview_accepts_hydrogen_and_keeps_bridge_anchors(project_client):
    client, project = project_client
    original_core = "C([*:2])C[*:3]"
    original = {"A": ["C[*:2]", "C[*:3]"], "B": ["[*:2]CC[*:3]"],
                "C": ["C[*:2]", "O[*:3]"], "D": ["C[*:2]", "CCC[*:3]"]}
    csv = "id,SMILES\n" + "".join(f"{identifier},{rebuild(original_core, parts)}\n" for identifier, parts in original.items())
    batch = good(client.post(project + "/imports", files={"file": ("split.csv", csv.encode(), "text/csv")}))["batch_id"]
    core = "C([*:2])C[*:3][*:6]"
    assignments = {**original, "D": ["C[*:2]", "R3=[*:3]C[*:1]", "R6=CC[*:1]"]}
    group = {"name": "split", "core": core, "combinations": None, "assignments": assignments}
    revision, result = save_rules(client, project, batch, [group])
    assert result["verified_ids"] == ["D"]
    path = f"{project}/revisions/{revision}/linked-r-splits"
    choices = good(client.post(path, json={"group": "split"}))
    choice = choices["options"][0]
    assert choice["matching"] == 2 and choice["hydrogen"] == 1 and choice["other_sites"] == ["R2"]
    preview = good(client.post(path, json={"group": "split", "retained_fragment": choice["retained_fragment"]}))
    assert set(preview["assignments"]) == {"A", "B"} and preview["preserved"] == 1
    assert [row["id"] for row in preview["pending"]] == ["C"]
    assert good(client.get(project))["project"]["head_id"] == revision
    group["assignments"] = {**assignments, **preview["assignments"]}
    version, result = save_rules(client, project, batch, [group], parent=revision)
    assert set(result["verified_ids"]) == {"A", "B", "D"} and result["missing_ids"] == ["C"] and not result["extras"]
    path = f"{project}/revisions/{version}"
    word = client.get(path + "/word")
    assert word.status_code == 200
    paragraphs = [read_claim_paragraph(p) for p in Document(io.BytesIO(word.content)).paragraphs]
    assert any("R6" in paragraph and "H" in paragraph and "乙基" in paragraph for paragraph in paragraphs)
    assert any("连接R2、R6" in paragraph for paragraph in paragraphs)


@pytest.mark.parametrize(("core", "parts", "expected"), [
    ("c1ccccc1[*:3][*:6][*:7]", ["R3=[*:3]C[*:1]", "R6=[*:1]O[*:2]", "R7=C[*:2]"], "COCc1ccccc1"),
    ("c1ccccc1[*:3]([*:6])[*:7]", ["R3=[*:3]C([*:1])[*:2]", "R6=F[*:1]", "R7=F[*:2]"], "FC(F)c1ccccc1"),
    ("C[*:3]C", ["R3=[*:1]O[*:2]"], "COC"),
    ("C[*:3]=[*:6]", ["R3=[*:3]C=[*:1]", "R6=C=[*:1]"], "C=CC"),
])
def test_linked_r_rebuild_preserves_all_connection_ends(core, parts, expected):
    assert rebuild(core, parts) == identity(molecule(expected))


def test_linked_r_rebuild_reports_mislabeled_connection():
    with pytest.raises(ValueError, match=r"R6 的片段须各有一个 \[\*:1\]"):
        rebuild("CC[*:3][*:6]", ["R3=[*:3]C[*:1]", "R6=F[*:6]"])
    with pytest.raises(ValueError, match="键型与通式不一致"):
        rebuild("C[*:3]=[*:6]", ["R3=[*:3]C[*:1]", "R6=C=[*:1]"])


def test_linked_r_can_rebuild_alongside_x_sites_and_keep_stereochemistry():
    assert rebuild("[cH:1]1cccc([*:3][*:6])c1", ["X1=CH", "R3=[*:3]C[*:2]", "R6=C[*:2]"], x_sites=1) == "CCc1ccccc1"
    expected = rebuild("F[C@H](Cl)[*:3]", ["CC[*:3]"])
    assert rebuild("F[C@H](Cl)[*:3][*:6]", ["R3=[*:3]C[*:1]", "R6=C[*:1]"]) == expected


def test_r4_claim_fragment_shows_a_cut_without_a_variable_label(monkeypatch):
    group = {"name": "R4片段", "core": "c1ccc([*:4])cc1", "combinations": None,
             "assignments": {"sample": ["COC[*:4]"]}}
    rules = {"groups": [group], "claims": [{"id": "C1"}]}
    content = stage1_claim_body(rules, stage1_draft(rules))
    figure, = content["fragments"]
    assert figure["sites"] == (4,) and figure["input_ids"] == ["sample"]
    assert any(block.get("text") == "在一些实施方案中，R4选自片段 A1。" for block in content["body"])

    drawer = rdMolDraw2D.MolDraw2DSVG(340, 205, -1, -1, True)
    draw_wavy_line = drawer.DrawWavyLine
    cut_marks = []

    def record_cut_mark(*args):
        cut_marks.append(args[:2])
        return draw_wavy_line(*args)

    monkeypatch.setattr(drawer, "DrawWavyLine", record_cut_mark)
    draw_substituent(drawer, molecule(figure["smiles"]))
    drawer.FinishDrawing()
    diagram = ElementTree.fromstring(drawer.GetDrawingText())
    text = "".join(node.text or "" for node in diagram if node.tag.endswith("}text"))
    assert "R4" not in text
    assert len(cut_marks) == 1


def test_bridge_diagram_cut_order_matches_the_written_directions():
    fragments = ("[*:11]CCO[*:2]", "[*:8]N(C([*:4])C)[*:11]")
    for smiles in fragments:
        mol = molecule(smiles)
        drawer = rdMolDraw2D.MolDraw2DSVG(340, 205, -1, -1, True)
        draw_substituent(drawer, mol)
        cuts = []
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0:
                end = drawer.GetDrawCoords(atom.GetIdx())
                start = drawer.GetDrawCoords(atom.GetNeighbors()[0].GetIdx())
                cuts.append((start.x + FRAGMENT_CUT_FRACTION * (end.x - start.x), atom.GetAtomMapNum()))
        order = tuple(site for _, site in sorted(cuts))
        assert order == fragment_endpoint_order(smiles)
        assert len({round(position, 1) for position, _ in cuts}) == len(cuts)
        drawer.FinishDrawing()
        text = "".join(node.text or "" for node in ElementTree.fromstring(drawer.GetDrawingText())
                       if node.tag.endswith("}text"))
        assert not re.search(r"a\d", text)
    assert fragment_endpoint_order(fragments[0]) == (2, 11)
    bridge = fragments[1]
    group = {"name": "三端桥接", "core": "c1c([*:4])c([*:8])cc([*:11])c1",
             "x_sites": 0, "combinations": None, "assignments": {"A": [bridge]}}
    rules = {"groups": [group], "claims": [{"id": "C1"}]}
    draft = stage1_draft(rules)
    content = stage1_claim_body(rules, draft)
    assert content["text_audit"]["ok"]
    figure, = content["fragments"]
    directions = [f"R{site}" for site in figure["end_order"]]
    definitions, combos, paragraphs = stage1_formula_content(group, {})
    paragraph, = paragraphs
    order = "、".join(directions)
    assert f"自左至右依次连接 {order}" in paragraph["text"]
    paragraph["text"] = paragraph["text"].replace(f"连接 {order}", f"连接 {'、'.join(reversed(directions))}")
    with pytest.raises(ValueError, match="端点顺序"):
        audit_formula_text(draft["structures"][group["name"]]["sites"], definitions, combos, paragraphs,
                           {figure["label"]: figure})


def test_draft_gives_complex_fragment_more_room_in_word():
    compact = "[*:1]C1CC1"
    complex_fragment = "[*:1]C(=O)NCC[C@H](O)c1ccc(-c2ccncc2)cc1"
    group = {"name": "取代基", "core": "c1c([*:1])cccc1", "x_sites": 0,
             "combinations": None, "assignments": {"A": [compact], "B": [complex_fragment]}}
    rules = {"groups": [group], "claims": [{"id": "C1"}], "title": "基础稿"}
    body = stage1_claim_body(rules, stage1_draft(rules))
    simple, detailed = body["fragments"]
    assert body["text_audit"]["ok"]
    assert simple["size"] == "compact" and detailed["size"] == "large"
    word = Document(io.BytesIO(draft_docx({"name": "样例"}, {"id": "1", "stage": 1}, rules, {}, [])))
    pictures = {shape._inline.docPr.get("descr"): shape for shape in word.inline_shapes}
    small, large = pictures[simple["label"]], pictures[detailed["label"]]
    # The compact structure now occupies its ink bounds at the common scale.
    from markush.export import render_structure_png
    _, pixels, _ = render_structure_png(molecule(compact), 680, 360, monochrome=True,
                                        substituent=True, inline_fragment=True)
    assert 0.25 < small.width.inches < 0.92
    assert small.width.inches == pytest.approx(pixels / 300, abs=0.001)
    assert large.width.inches > 1.5 * small.width.inches
    assert large.height.inches > small.height.inches


def test_claim_audit_rejects_a_fragment_swapped_during_inline_layout(monkeypatch):
    from markush import export

    group = {"name": "连接位", "core": "c1c([*:1])cccc1", "combinations": None,
             "assignments": {"A": ["c1ccccc1[*:1]"], "B": ["COC[*:1]"]}}
    rules = {"groups": [group], "claims": [{"id": "C1"}]}
    resolve = export.claim_display_parts

    def swap_figures(text, figures):
        parts = resolve(text, figures)
        for part in parts:
            if len(part.get("structures", [])) == 2:
                first, second = part["structures"]
                first["label"], second["label"] = second["label"], first["label"]
        return parts

    monkeypatch.setattr(export, "claim_display_parts", swap_figures)
    content = stage1_claim_body(rules, stage1_draft(rules))
    assert not content["text_audit"]["ok"]
    assert "片段插图或顺序" in content["text_audit"]["issues"][0]


def test_word_export_fails_if_an_inline_fragment_picture_is_lost(project_client, monkeypatch):
    from markush.stage1_word import WordCheck

    client, project = project_client
    batch, _ = import_batch(client, project, "05_bridge_two_sites.csv")
    groups = custom_groups(client, project, batch, "[*:1]c1ccccc1[*:2]")["groups"]
    revision, outcome = save_rules(client, project, batch, groups)
    assert outcome["exact"]
    draw = WordCheck.draw
    removed = []

    def remove_picture(self, *args, **kwargs):
        paragraph = draw(self, *args, **kwargs)
        tag = kwargs.get("description", "")
        if tag.startswith("definition/0/R1+R2#") and not removed:
            picture, = paragraph._p.xpath(".//w:drawing")
            picture.getparent().remove(picture)
            removed.append(tag)
        return paragraph

    monkeypatch.setattr(WordCheck, "draw", remove_picture)
    response = client.get(f"{project}/revisions/{revision}/word")
    assert len(removed) == 1
    assert response.status_code == 409 and "Word 正文的片段图" in response.json()["detail"]


def test_empty_dependent_claim_cannot_make_an_exact_stage1_draft(project_client):
    client, project = project_client
    batch, _ = import_batch(client, project, "05_bridge_two_sites.csv")
    groups = custom_groups(client, project, batch, "[*:1]c1ccccc1[*:2]")["groups"]
    name = groups[0]["name"]
    created = good(client.post(project+"/revisions", json={
        "stage": 1, "batch_id": batch, "title": "含空从属项的草稿", "groups": groups,
        "claims": [{"id": "C1"}, {"id": "C2", "parent": "C1", "combinations": {name: []}}],
    }))
    result = wait_job(client, project, created["job_id"])
    assert len(result["verified_ids"]) == 3 and not result["exact"]
    assert result["claim_issues"][0]["claim_id"] == "C2"
    path = f"{project}/revisions/{created['revision_id']}"
    response = client.get(path+"/word")
    assert response.is_success
    exported = Document(io.BytesIO(response.content))
    paragraphs = [p.text for p in exported.paragraphs]
    assert paragraphs[1] == "待核对稿"
    assert "待核对。请在 MarkushLab 查看本方案的核对详情。" in paragraphs[2]
    assert "结构核对记录" not in paragraphs
    assert client.post(path+"/review", json={}).status_code == 409


def test_csv_bridge_spans_two_r_sites_as_one_fragment(project_client):
    client, project = project_client
    batch, _ = import_batch(client, project, "05_bridge_two_sites.csv")
    result = custom_groups(client, project, batch, "[*:1]c1ccccc1[*:2]")
    group, = result["groups"]
    assert not result["pending"]
    for identifier in ("B-01", "B-02"):
        fragment, = group["assignments"][identifier]
        assert labels(molecule(fragment)) == {1: 1, 2: 1}
    assert len(group["assignments"]["B-03"]) == 2
    revision, coverage = save_rules(client, project, batch, [group])
    exported = Document(io.BytesIO(client.get(f"{project}/revisions/{revision}/word").content))
    body = [p.text for p in exported.paragraphs]
    bridge, = [t for t in body if "连接R1、R2的基团" in t]
    assert "共同成环" in bridge and "完整环图" in bridge
    assert [t.split("编号 ")[-1] for t in body if "共同成环 · 1 次" in t] == ["B-01", "B-02"]
    assert sum("含相邻的两个母核原子及原键" in t for t in body) == 2
    assert sum("甲氧基 · 1 次 · 编号 B-03" in t for t in body) == 2
    assert not any("片段 A" in text for text in body)
    assert all(any(text == f"在一些实施方案中，R{site}选自甲氧基。" for text in body) for site in (1, 2))
    assert len(exported.inline_shapes) == 5
    assert all(shape.width.inches < 1.5 for shape in exported.inline_shapes if shape._inline.docPr.get("descr"))
    from test_feedback_followup import read_joint_object
    from rdkit import Chem
    editable = client.get(f"{project}/revisions/{revision}/word?chemdraw=true")
    assert editable.status_code == 200
    verify_word(editable.content, 5)
    with ZipFile(io.BytesIO(editable.content)) as package:
        for n, chain in enumerate(("OCO", "OCCO"), 4):
            ring = read_joint_object(package.read(f"word/embeddings/oleObject{n}.bin"),
                                     {"figure": "C1"+chain+"C(=[*:1])C1=[*:2]"})
            assert ring.GetRingInfo().NumRings() == 1
            product = Chem.molzip(Chem.CombineMols(ring, molecule("[*:1]=CC=CC=[*:2]")))
            Chem.SanitizeMol(product)
            assert Chem.MolToSmiles(product) == Chem.MolToSmiles(molecule("c1ccc2c(c1)"+chain+"2"))
    assert "结构核对记录" not in body
    assert exported.sections[0].footer._element.xpath('.//w:fldSimple/@w:instr') == ["PAGE"]
    assert coverage["exact"]


def test_csv_alignment_points_to_both_sites_and_accepts_anchored_core(project_client):
    client, project = project_client
    batch, _ = import_batch(client, project, "06_alignment_ambiguity.csv")
    ambiguous = custom_groups(client, project, batch, "c1ccccc1")
    item, = ambiguous["pending"]
    assert item["id"] == "A-01"
    first, second = item["atoms"]
    assert len(first) == len(second) == 6 and set(first).isdisjoint(second)

    corrected = custom_groups(client, project, batch, "Brc1ccc([*:1])cc1")
    assert not corrected["pending"] and len(corrected["groups"]) == 1
    _, coverage = save_rules(client, project, batch, corrected["groups"])
    assert coverage["exact"]


def test_csv_double_bond_attachment_reports_wrong_bond_by_id(project_client):
    client, project = project_client
    batch, _ = import_batch(client, project, "12_double_bond_attachment.csv")
    result = custom_groups(client, project, batch, "[*:1]=C1CCCCC1")
    group, = result["groups"]
    assert not result["pending"]
    revision, baseline = save_rules(client, project, batch, [group])
    assert baseline["exact"]

    bad = {**group, "assignments": {**group["assignments"], "D-01": ["O[*:1]"]}}
    _, outcome = save_rules(client, project, batch, [bad], parent=revision, confirm=True)
    assert not outcome["exact"]
    assert outcome["missing_ids"] == ["D-01"]
    assert any(item.get("id") == "D-01" and "R1" in item["reason"] for item in outcome["issues"])


def test_stage1_decompose_selection_only_checks_requested_valid_ids(project_client):
    client, project = project_client
    batch, _ = import_batch(client, project, "03_mixed_series.csv")
    route = f"{project}/batches/{batch}/decompose"
    body = {"core": "Nc1ccc([*:1])cc1", "input_ids": ["M-02", "M-01"]}
    job = good(client.post(route, json=body))["job_id"]
    result = wait_job(client, project, job)
    assert result["coverage"] == {"exact": True, "verified_ids": ["M-01", "M-02"], "missing_ids": [], "extras": []}
    assert good(client.get(f"{project}/jobs/{job}"))["kind"] == "decompose_selection"
    assert good(client.post(route, json={**body, "input_ids": ["M-01", "M-02"]}))["job_id"] == job
    assert client.post(route, json={**body, "input_ids": []}).status_code == 422
    assert client.post(route, json={**body, "input_ids": ["M-01", "M-01"]}).status_code == 400
    assert client.post(route, json={**body, "input_ids": ["other-batch"]}).status_code == 400

    invalid_batch, _ = import_batch(client, project, "04_import_flags.csv")
    assert client.post(f"{project}/batches/{invalid_batch}/decompose",
                       json={**body, "input_ids": ["V-03"]}).status_code == 400


def test_draft_scope_checks_emitted_values_independently_of_listed_combinations(project_client):
    client, project = project_client
    core = "c1nc([*:1])ccc1[*:2]"
    combinations = {
        "A": ["F[*:1]", "C[*:2]"],
        "B": ["Cl[*:1]", "O[*:2]"],
        "C": ["F[*:1]", "O[*:2]"],
        "D": ["Br[*:1]", "C[*:2]"],
    }
    csv_data = "id,SMILES\n" + "".join(f"{identifier},{rebuild(core, parts)}\n"
                                       for identifier, parts in combinations.items())
    upload = good(client.post(project + "/imports", files={"file": ("scope.csv", csv_data.encode())}))
    revision, outcome = save_rules(client, project, upload["batch_id"], [{
        "name": "式 I", "core": core, "assignments": {identifier: combinations[identifier] for identifier in ("A", "B")},
    }])
    assert outcome["verified_ids"] == ["A", "B"] and outcome["missing_ids"] == ["C", "D"]
    scope = outcome["draft_scope"]
    assert scope["complete"] and scope["covered_ids"] == ["A", "B", "C"] and scope["missing_ids"] == ["D"]
    assert {example["smiles"] for example in scope["extra_examples"]} == {
        rebuild(core, combinations["C"]), rebuild(core, ["Cl[*:1]", "C[*:2]"]),
    }
    trace = good(client.get(f"{project}/revisions/{revision}/input-traces/4"))
    assert trace["listed_coverage"] == "not_listed" and trace["draft_coverage"] == "covered"
    response = client.get(f"{project}/revisions/{revision}/word")
    assert response.status_code == 200
    document = Document(io.BytesIO(response.content))
    assert any("已列组合之外的结构" in paragraph.text for paragraph in document.paragraphs)
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=json_remove(result, '$.draft_scope') WHERE target=? AND kind='coverage'",
                   (revision,))
    legacy = Document(io.BytesIO(client.get(f"{project}/revisions/{revision}/word").content))
    assert any("已列组合之外的结构" in paragraph.text for paragraph in legacy.paragraphs)

    current = good(client.get(f"{project}/revisions/{revision}"))["revision"]["data"]
    group = current["groups"][0]
    group["assignments"]["C"] = combinations["C"]
    group["combinations"] = [combinations["A"], combinations["B"]]
    changed = good(confirm_change(client, client.post(project + "/revisions", json={
        **current, "parent_id": revision, "write_combination_limits": True,
    })))
    updated = wait_job(client, project, changed["job_id"])
    strict = updated["draft_scope"]
    assert strict["complete"] and strict["limited_groups"] == ["式 I"]
    assert strict["covered_ids"] == ["A", "B"] and strict["missing_ids"] == ["C", "D"]
    assert not strict["extra_examples"]
    assert updated["verified_ids"] == ["A", "B", "C"]
    path = f"{project}/revisions/{changed['revision_id']}"
    trace = good(client.get(path + "/input-traces/4"))
    assert trace["status"] == "rebuilt" and trace["listed_coverage"] == "not_listed"
    assert trace["draft_coverage"] == "missing"
    detail = good(client.get(path))
    assert detail["revision"]["data"]["write_combination_limits"]
    assert detail["stage1_draft"]["text_audit"]["ok"]
    paragraphs = [paragraph.text for paragraph in Document(io.BytesIO(client.get(path + "/word").content)).paragraphs]
    assert "本式各变量的取值须符合下列任一组限定。每组内各项同时满足。" in paragraphs
    assert "1）R1为氟，R2为甲基。" in paragraphs and "2）R1为氯，R2为羟基。" in paragraphs
    assert not any("已列组合之外的结构" in paragraph for paragraph in paragraphs)


def test_combination_limit_reader_rejects_a_cross_product_in_the_written_condition():
    terms = {"R1": {"氟": "F[*:1]", "氯": "Cl[*:1]"}, "R2": {"甲基": "C[*:2]", "羟基": "O[*:2]"}}
    allowed = [("C[*:2]", "F[*:1]"), ("Cl[*:1]", "O[*:2]")]
    paragraphs = [{"text": COMBINATION_LIMIT_INTRO}, {"text": "1）R1选自氟或氯，R2选自甲基或羟基。"}]
    with pytest.raises(ValueError, match="额外或重复"):
        read_combination_limits(paragraphs, terms, allowed)


def test_input_trace_retains_duplicate_rows_and_checks_listed_coverage_separately(project_client):
    client, project = project_client
    upload = good(client.post(project + "/imports", files={
        "file": ("trace.csv", b"id,SMILES\nA,CO\nB,CO\nD,CF\n,CC\nQ,CC\nQ,CCC\n"),
    }))
    rules = {"batch_id": upload["batch_id"], "stage": 1, "title": "逐行追溯",
             "groups": [{"name": "式 I", "core": "C[*:1]", "assignments": {"A": ["O[*:1]"]}}]}
    base = good(client.post(project + "/revisions", json=rules))
    wait_job(client, project, base["job_id"])
    path = f"{project}/revisions/{base['revision_id']}/input-traces/"
    same_structure = good(client.get(path + "3"))
    assert same_structure["source"]["id"] == "B"
    assert same_structure["status"] == "unassigned" and same_structure["listed_coverage"] == "covered"
    assert good(client.get(path + "4"))["listed_coverage"] == "not_listed"
    assert good(client.get(path + "5"))["problems"] == ["missing_id"]
    for line, smiles in ((6, "CC"), (7, "CCC")):
        trace = good(client.get(path + str(line)))
        assert trace["status"] == "input_issue" and trace["problems"] == ["duplicate_id"]
        assert trace["source"]["raw"] == smiles and trace["source"]["line"] == line

    rules["groups"][0]["assignments"]["A"] = ["F[*:1]"]
    edited = base
    for step in range(2):
        rules["parent_id"] = edited["revision_id"]
        response = client.post(project + "/revisions", json=rules)
        edited = good(confirm_change(client, response) if step == 0 else response)
        wait_job(client, project, edited["job_id"])
    trace = good(client.get(f"{project}/revisions/{edited['revision_id']}/input-traces/2"))
    assert trace["status"] == "rebuild_mismatch"
    assert trace["previous_assignment"]["revision_id"] == base["revision_id"]
    assert trace["previous_assignment"]["version_distance"] == 2
    term, = trace["previous_assignment"]["terms"]
    assert term["atom_indices"] == [1] and term["attachment_atoms"] == [0]


def test_keep_unspecified_stereo_keeps_source_and_other_flags(project_client):
    client, project = project_client
    batch, _ = import_batch(client, project, "04_import_flags.csv")
    # Simulate a batch saved before imports retained unspecified stereo by default.
    from markush.chemistry import import_csv
    from markush.storage import encode
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE batches SET records=? WHERE id=?",
                   (encode(import_csv((FIXTURES / "04_import_flags.csv").read_bytes())), batch))
    source = good(client.get(f"{project}/batches/{batch}"))
    action = f"{project}/batches/{batch}/keep-unspecified-stereo"
    opted = good(client.post(action))
    assert good(client.post(action)) == opted
    assert opted["batch_id"] != batch
    assert good(client.get(f"{project}/batches/{batch}")) == source
    revised = good(client.get(f"{project}/batches/{opted['batch_id']}"))
    assert revised["source_batch_id"] == batch and revised["sha256"] == source["sha256"]
    records = {row["id"]: row for row in revised["records"]}
    original = source["records"][1]
    assert records["V-02"] == {**original, "problems": [], "warnings": ["unspecified_stereo"]}
    candidates = wait_job(client, project, opted["job_id"])["candidates"]
    revision, result = save_rules(client, project, opted["batch_id"], [g for c in candidates for g in c["groups"]])
    assert set(result["verified_ids"]) == {"V-01", "V-02"}
    assert result["unspecified_stereo_ids"] == ["V-02"]
    assert [row["id"] for row in result["pending"]] == ["V-03", "V-04", "V-05"]
    assert client.post(f"{project}/revisions/{revision}/review", json={}).status_code == 409


def test_stage1_regenerate_candidates_keeps_old_job_and_batch(project_client):
    client, project = project_client
    imported = good(client.post(project + "/demo"))
    original = wait_job(client, project, imported["job_id"])
    result = good(client.post(f"{project}/batches/{imported['batch_id']}/regenerate-scaffolds"))
    assert result["job_id"] != imported["job_id"]
    assert wait_job(client, project, result["job_id"]) == original
    state = good(client.get(project))
    assert state["batch"]["id"] == imported["batch_id"]
    assert [job["id"] for job in state["jobs"]] == [result["job_id"], imported["job_id"]]


def test_total_formula_is_exact_and_separate_until_saved(project_client, monkeypatch):
    client, project = project_client
    data = (b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\n"
            b"C,Fc1ccc(COCc2ccccn2)cc1\n")
    batch = good(client.post(project+"/imports", files={"file": ("linked-rings.csv", data, "text/csv")}))["batch_id"]
    records = good(client.get(f"{project}/batches/{batch}"))["records"]
    groups = [{"name": row["id"], "core": row["key"], "assignments": {row["id"]: []}, "combinations": None}
              for row in records]
    version, base = save_rules(client, project, batch, groups)
    route = f"{project}/revisions/{version}/total-formula"
    assert client.get(route+"/word").status_code == 409
    assert client.get(route).status_code == 409
    job = good(client.post(route))["job_id"]
    candidate = wait_job(client, project, job)
    assert good(client.post(route)) == {"job_id": job}
    assert candidate["status"] == "verified"
    assert candidate["metrics"]["formulas"] == 1 and candidate["metrics"]["fixed_parts"] == 2
    assert candidate["check"] == {"verified": 3, "missing": 0, "extra": 0, "stereo_warnings": 0}
    assert candidate["alignment"]["reference_id"] in {"A", "B", "C"}
    from markush.stage1_api import formulas
    from unittest.mock import Mock

    check = Mock(wraps=formulas._check_preview)
    monkeypatch.setattr(formulas, "_check_preview", check)
    summary = good(client.get(f"{project}/revisions/{version}"))["total_formula_job"]
    assert summary["result"] is None and summary["thumbnail"]["core"] == candidate["group"]["core"]
    assert set(summary["thumbnail"]) == {"name", "core", "x1", "x_sites"}
    assert check.call_count == 0
    response = good(client.get(route))
    assert response["job_id"] == job
    assert good(client.get(route)) == response
    assert check.call_count == 1
    with monkeypatch.context() as context:
        context.setattr(formulas.structure_locks, "for_revision", lambda *args: [object()])
        context.setattr(formulas.structure_locks, "conflict", lambda *args: "locked")
        locked = good(client.get(route))
        assert locked["blocked"] == "locked" and not locked["preferred"]
    assert good(client.get(route)) == response and check.call_count == 1
    preview = response["draft"]
    assert preview["text_audit"] == {"ok": True, "issues": []}
    assert sorted(identifier for fragment in preview["fragments"] for identifier in fragment["input_ids"]) == ["A", "B", "C"]
    formula, = [block for block in preview["body"] if block["kind"] == "formula"]
    assert formula["smiles"] == candidate["group"]["core"]
    assert good(client.get(project))["project"]["head_id"] == version
    download = client.get(route+"/word")
    assert download.is_success and "total-formula.docx" in download.headers["Content-Disposition"]
    word = Document(io.BytesIO(download.content))
    assert {block["text"] for block in preview["body"] if block["kind"] == "text"} <= {read_claim_paragraph(p) for p in word.paragraphs}
    assert len(preview["structure_review"]["groups"]) == 1
    assert preview["structure_review"]["groups"][0][1] == "A、B、C"
    assert not [t for t in word.tables if t.cell(0, 0).text == "结构编号"]
    paragraphs = [p.text for p in word.paragraphs]
    assert "结构核对记录" not in paragraphs and "本版修改理由" not in paragraphs
    assert candidate["alignment"]["message"] not in paragraphs
    assert good(client.get(project))["project"]["head_id"] == version

    legacy = {key: value for key, value in candidate.items() if key not in {"alignment", "algorithm_version"}}
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET request_key=?,result=? WHERE id=?",
                   ("total_formula:"+version, json.dumps(legacy), job))
    assert good(client.get(route))["needs_update"]
    assert check.call_count == 2
    upgraded = good(client.post(route))["job_id"]
    assert upgraded != job
    latest = wait_job(client, project, upgraded)
    assert latest["alignment"]["reference_id"] in {"A", "B", "C"}
    assert good(client.post(route))["job_id"] == upgraded
    assert good(client.get(f"{project}/revisions/{version}"))["total_formula_job"]["id"] == upgraded
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=? WHERE id=?",
                   (json.dumps({"status": "search_limited", "message": "本次搜索达到时间上限"}), upgraded))
    retried = good(client.post(route+"?refresh=true"))["job_id"]
    assert retried != upgraded
    assert wait_job(client, project, retried)["status"] == "verified"
    assert good(client.post(route))["job_id"] == retried

    saved = good(client.post(route+"/save"))
    after = wait_job(client, project, saved["job_id"])
    assert after["exact"] and set(after["generated_smiles"]) == set(base["generated_smiles"])
    view = good(client.get(f"{project}/revisions/{saved['revision_id']}"))
    saved_version = view["revision"]
    assert saved_version["parent_id"] == version and saved_version["reviewed_at"] is None
    assert view["stage1_schemes"]["active"] == "unique"
    assert view["stage1_schemes"]["grouped"]["revision_id"] == version
    # Once another revision becomes head, viewing the historical unique revision exposes grouped_stage1_reference.
    switched = good(client.post(f"{project}/stage1-scheme/switch", json={"scheme": "grouped"}))
    assert switched["revision_id"] == version
    historical_view = good(client.get(f"{project}/revisions/{saved['revision_id']}"))
    grouped = historical_view["grouped_stage1_reference"]
    assert grouped["revision"]["id"] == version
    assert grouped["revision"]["data"]["groups"] == good(client.get(f"{project}/revisions/{version}"))["revision"]["data"]["groups"]
    assert grouped["job"]["result"] == {
        "exact": True, "verified_ids": base["verified_ids"], "draft_scope": base["draft_scope"],
        "validation": {key: value for key, value in base["validation"].items() if key != "rows"},
    }
    good(client.post(f"{project}/stage1-scheme/switch", json={"scheme": "unique"}))
    assert len(good(client.get(f"{project}/revisions/{version}"))["revision"]["data"]["groups"]) == 3
    assert client.post(route+"/save").status_code == 409


def test_historical_grouped_preview_automatically_covers_all_inputs_and_exports_same_rules(project_client):
    client, project = project_client
    data = (b"id,SMILES\nA,Cc1ccc(F)c(-c2ccccn2)c1\nB,CCc1ccc(F)c(-c2ccccn2)c1\nC,Cc1ccc(Br)c(-c2ccccn2)c1\n"
            b"D,Cc1ccc(Cl)c(-c2ccccn2)c1\nE,CCc1ccc(Cl)c(-c2ccccn2)c1\n")
    batch = good(client.post(project+"/imports", files={"file": ("series.csv", data, "text/csv")}))["batch_id"]
    rows = good(client.get(f"{project}/batches/{batch}"))["records"]
    groups = [
        {"name": "main", "core": "Fc1ccc([*:1])cc1-c1ccccn1", "assignments": {"A": ["C[*:1]"], "B": ["CC[*:1]"]}},
        {"name": "second", "core": "Clc1ccc([*:1])cc1-c1ccccn1", "assignments": {"D": ["C[*:1]"], "E": ["CC[*:1]"]}},
        {"name": "separate", "core": rows[2]["key"], "assignments": {"C": []}},
    ]
    original, covered = save_rules(client, project, batch, groups)
    assert covered["exact"]
    total = f"{project}/revisions/{original}/total-formula"
    status = good(client.post(total))
    assert wait_job(client, project, status["job_id"])["status"] == "verified"
    saved = good(client.post(total+"/save"))
    assert wait_job(client, project, saved["job_id"])["exact"]
    base = saved["revision_id"]
    head_view = good(client.get(f"{project}/revisions/{base}"))
    assert head_view["stage1_schemes"]["grouped"]["revision_id"] == original
    # Switch back so `base` is viewed as a historical revision with grouped_stage1_reference.
    good(client.post(f"{project}/stage1-scheme/switch", json={"scheme": "grouped"}))
    view = good(client.get(f"{project}/revisions/{base}"))["grouped_stage1_reference"]
    assert view["automatic_grouping"] and view["revision"]["id"] == original
    assert sorted(len(group["assignments"]) for group in view["revision"]["data"]["groups"]) == [2,3]
    assert view["job"]["result"]["exact"] and len(view["job"]["result"]["verified_ids"]) == len(rows)
    draft = view["stage1_draft"]
    assert draft["text_audit"]["ok"] and all(item["kind"] == "formula" for item in draft["structures"].values())
    exported = client.get(f"{project}/revisions/{original}/word", params={"grouped_preview": True})
    assert exported.is_success and "-grouped.docx" in exported.headers["Content-Disposition"]
    paragraphs = {read_claim_paragraph(p) for p in Document(io.BytesIO(exported.content)).paragraphs}
    assert {block["text"] for block in draft["body"] if block["kind"] == "text"} <= paragraphs
    assert len(good(client.get(f"{project}/revisions/{original}"))["revision"]["data"]["groups"]) == len(groups)
    good(client.post(f"{project}/stage1-scheme/switch", json={"scheme": "unique"}))
    assert good(client.get(project))["project"]["head_id"] == base


@pytest.mark.parametrize("filename,status", [
    ("01_correlated_sites.csv", "verified"),
    ("03_mixed_series.csv", "no_candidate"),
])
def test_auto_draft_queues_unique_formula_and_keeps_the_grouped_version(project_client, filename, status):
    client, project = project_client
    imported = good(client.post(project + "/imports?auto_draft=true",
                                files={"file": (filename, (FIXTURES / filename).read_bytes(), "text/csv")}))
    wait_job(client, project, imported["job_id"])
    state = good(client.get(project))
    version = state["project"]["head_id"]
    coverage_job = next(job for job in state["jobs"] if job["target"] == version and job["kind"] == "coverage")
    assert wait_job(client, project, coverage_job["id"])["exact"]
    unique, = [job for job in good(client.get(project))["jobs"] if job["kind"] == "total_formula"]
    route = f"{project}/revisions/{version}/total-formula"
    result = wait_job(client, project, unique["id"])
    assert result["status"] == status
    preview = good(client.get(route))
    assert preview["job_id"] == unique["id"]
    if status == "verified":
        assert preview["equivalent"] and not preview["preferred"]
        assert preview["check"]["validation"]["status"] == "expanded"
        assert client.post(route + "/save?confirm=true").status_code == 409
        assert good(client.get(project))["project"]["head_id"] == version
    assert good(client.post(route))["job_id"] == unique["id"]
    assert good(client.get(project))["project"]["head_id"] == version


def test_same_account_reuses_checked_formula_for_same_uploaded_input(project_client, monkeypatch):
    client, first_project = project_client
    data = (b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\n"
            b"C,Fc1ccc(COCc2ccccn2)cc1\n")

    def submit(project):
        batch = good(client.post(project+"/imports", files={"file": ("linked.csv", data, "text/csv")}))["batch_id"]
        records = good(client.get(f"{project}/batches/{batch}"))["records"]
        groups = [{"name": row["id"], "core": row["key"], "assignments": {row["id"]: []}} for row in records]
        revision, _ = save_rules(client, project, batch, groups)
        route = f"{project}/revisions/{revision}/total-formula"
        return wait_job(client, project, good(client.post(route))["job_id"])

    original = submit(first_project)
    assert original["alignment"]["status"] == "consistent"
    second_project = "/api/projects/" + good(client.post("/api/projects", json={"name": "相同输入重传"}))["id"]

    def fail_if_searched(*args):
        raise AssertionError("An already checked formula for the same file should be checked again before searching.")

    monkeypatch.setattr("markush.work.propose_total_formula", fail_if_searched)
    repeated = submit(second_project)
    assert repeated["group"] == original["group"]
    assert repeated["check"] == original["check"]
    assert repeated["alignment"] == original["alignment"]


def test_total_formula_reports_ring_role_changes_despite_exact_reconstruction():
    from time import monotonic

    from markush.chemistry import coverage, import_csv
    from markush.total_formula import fit_explicit_layout, reference_alignment

    rows = import_csv(b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1cnc(Cc2ccccc2)cc1\n")
    mols = [molecule(row["key"]) for row in rows]
    deadline = monotonic() + 10
    alignment = reference_alignment(rows, mols, deadline)
    group, summary = fit_explicit_layout(rows, mols, molecule("c1ccccc1.c1ccncc1"), deadline, alignment)
    assert coverage(rows, [group])["exact"]
    assert summary["status"] == "review"
    assert summary["reference_id"] == "A" and summary["review_ids"] == ["B"]


def test_total_formula_element_changes_round_trip_through_api_word_and_drawing(project_client, monkeypatch):
    client, project = project_client
    data = (b"id,SMILES\nA,CN1CCN(C(=O)c2c(Cl)c3ccccc3n2C)CC1\n"
            b"B,CN1CCN(C(=S)c2c(Cl)n3ccccc3n2)CC1\n")
    batch = good(client.post(project+"/imports", files={"file": ("element-changes.csv", data, "text/csv")}))["batch_id"]
    rows = good(client.get(f"{project}/batches/{batch}"))["records"]
    groups = [{"name": row["id"], "core": row["key"], "assignments": {row["id"]: []}, "combinations": None} for row in rows]
    version, _ = save_rules(client, project, batch, groups)
    route = f"{project}/revisions/{version}/total-formula"
    job = good(client.post(route))["job_id"]
    result = wait_job(client, project, job)
    assert result["alignment"]["status"] == "consistent" and result["check"]["verified"] == 2
    assert result["metrics"]["fixed_parts"] == 1 and result["group"]["atom_choices"]
    draft = good(client.get(route))["draft"]
    assert draft["text_audit"]["ok"]
    assert any("不存在" in block.get("text", "") for block in draft["body"])
    response = client.get("/api/structure", params={"smiles": result["group"]["core"], "x_sites": result["group"]["x_sites"]})
    assert response.status_code == 200 and "<svg" in response.text
    cdxml = client.get("/api/structure/cdxml", params={"smiles": result["group"]["core"], "x_sites": result["group"]["x_sites"]})
    assert cdxml.status_code == 200 and "X1" in cdxml.text
    word = Document(io.BytesIO(client.get(route+"/word").content))
    assert {block["text"] for block in draft["body"] if block["kind"] == "text"} <= {read_claim_paragraph(p) for p in word.paragraphs}

    real_embed = routes.EditableFigures.embed

    def embed(figures, template):
        assert len(figures.files) == len(word.inline_shapes)
        assert b"X1" in figures.files[0][1]
        skeleton = Document(io.BytesIO(template))
        assert not skeleton.inline_shapes
        return real_embed(figures, template)

    monkeypatch.setattr(routes, "word_available", lambda: True)
    monkeypatch.setattr(routes.EditableFigures, "embed", embed)
    editable = client.get(route + "/word?chemdraw=true")
    assert editable.status_code == 200, editable.text[:160]
    verify_word(editable.content, len(word.inline_shapes))
    assert "-total-formula-chemdraw.docx" in editable.headers["Content-Disposition"]

    core = result["group"]["core"]
    assert "Cl" in core
    change = {"group": result["group"]["name"], "replacement": core.replace("Cl", "F", 1)}
    core_path = f"{project}/revisions/{version}/core"
    assert client.post(core_path+"?total_job=old-job", json=change).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == version
    saved = good(core_edit(client, core_path+"?total_job="+job, json=change))
    updated = wait_job(client, project, saved["job_id"])
    assert sorted(updated["missing_ids"]) == ["A", "B"] and len(updated["extras"]) == 2
    rules = good(client.get(f"{project}/revisions/{saved['revision_id']}"))["revision"]["data"]
    assert rules["groups"][0]["atom_choices"] == result["group"]["atom_choices"]


def test_stage1_text_shares_terms_without_crossing_atom_and_fragment_choices():
    bridge = "[*:2]CCCC[*:3]"
    group = {"name": "组合", "core": "[cH:1]1c([*:1])c([*:2])c([*:3])c([*:4])c1[*:5]",
             "x_sites": 1, "combinations": None, "assignments": {
                 "A": ["X1=CH", "F[*:1]", bridge, "C[*:4]", "CO[*:5]"],
                 "B": ["X1=N", "Cl[*:1]", bridge, "C[*:4]", "CO[*:5]"],
             }}
    rules = {"groups": [group], "claims": [{"id": "C1"}]}
    draft = stage1_draft(rules)
    content = stage1_claim_body(rules, draft)
    site_rows = [row["text"] for row in content["body"] if row.get("role") == "limit"]
    assert "在一些实施方案中，X1为CH或N。" in site_rows
    assert any(row.startswith("在一些实施方案中，R1选自") for row in site_rows)
    assert any(row.startswith("在一些实施方案中，连接R2、R3的基团选自") for row in site_rows)
    assert [row[-2:] for row in content["inputs"]] == [("1.1", "A"), ("1.2", "B")]
    figure, = [item for item in content["fragments"] if item["smiles"] == bridge]
    assert figure["sites"] == (2, 3) and figure["input_ids"] == ["A", "B"]
    fragments, combinations, paragraphs = stage1_formula_content(group, {})
    sites = draft["structures"]["组合"]["sites"]
    with pytest.raises(ValueError, match="结构图"):
        audit_formula_text(sites, fragments, combinations, paragraphs, {})
    with pytest.raises(ValueError, match="端点顺序"):
        audit_formula_text(sites, fragments, combinations, paragraphs[1:], {"片段 A1": figure})
    paragraphs[-1]["text"] = paragraphs[-1]["text"].replace("X1为N", "X1为CH或N")
    with pytest.raises(ValueError, match="额外"):
        audit_formula_text(sites, fragments, combinations, paragraphs, {"片段 A1": figure})


def test_dissimilar_batch_does_not_offer_a_trivial_total_formula():
    from markush.chemistry import import_csv
    from markush.total_formula import propose_total_formula

    rows = import_csv(b"id,SMILES\nA,Fc1ccccc1\nB,Clc1ccccc1\nC,CCO\n")
    result = propose_total_formula(rows)
    assert result["status"] == "no_candidate" and "group" not in result


def test_assisted_formula_is_skipped_when_local_formula_is_usable(project_client):
    client, project = project_client
    imported = good(client.post(project + "/demo?auto_draft=true"))
    wait_job(client, project, imported["job_id"])
    deadline = time.monotonic() + 20
    job = None
    while time.monotonic() < deadline:
        state = good(client.get(project))
        job = next((row for row in state["jobs"] if row["kind"] == "total_formula"), None)
        if job and job["status"] in {"done", "failed"}:
            break
        time.sleep(.05)
    assert job and job["status"] == "done", job
    revision = good(client.get(project))["project"]["head_id"]
    assert good(client.get(f"{project}/revisions/{revision}/total-formula"))["model_reason"] is None
    response = client.post(f"{project}/revisions/{revision}/total-formula/assist")
    assert response.status_code == 409
    assert "无需再调用模型" in response.json()["detail"]


@pytest.mark.parametrize("alignment", ["review", "incomplete"])
def test_assisted_formula_can_compare_an_exact_result_with_unresolved_positions(project_client, monkeypatch, alignment):
    from markush import stage1_assist

    client, project = project_client
    data = (b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\n"
            b"C,Fc1ccc(COCc2ccccn2)cc1\n")
    batch = good(client.post(project+"/imports", files={"file": ("bridge.csv", data, "text/csv")}))["batch_id"]
    records = good(client.get(f"{project}/batches/{batch}"))["records"]
    groups = [{"name": row["id"], "core": row["key"], "assignments": {row["id"]: []}} for row in records]
    revision, _ = save_rules(client, project, batch, groups)
    route = f"{project}/revisions/{revision}/total-formula"
    local_job = good(client.post(route))["job_id"]
    local = wait_job(client, project, local_job)
    assert local["status"] == "verified"
    original_alignment = local["alignment"]
    local["alignment"] = {**original_alignment, "status": alignment}
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(local), local_job))
    preview = good(client.get(route))
    assert preview["model_reason"] == "position_review"
    assert not preview["preferred"] and preview["check"]["verified"] == 3
    pending_word = client.get(route+"/word")
    assert pending_word.is_success
    assert "待核对稿" in {p.text for p in Document(io.BytesIO(pending_word.content)).paragraphs}
    assert client.post(route+"/save").status_code == 409

    monkeypatch.setattr(stage1_assist, "available", lambda: True)
    requests = []

    def return_same_formula(records, *, on_wait=None, before_send=None):
        assert before_send and before_send()
        requests.append([row["id"] for row in records])
        group = local["group"]
        candidate = stage1_assist.CandidateLayout(core=group["core"], x_sites=group.get("x_sites", 0),
                                                   atom_choices=group.get("atom_choices"))
        return candidate, {"model": stage1_assist.MODEL}

    monkeypatch.setattr(stage1_assist, "request_layout", return_same_formula)
    assert client.post(route+"/assist").status_code == 409
    assert requests == []
    assisted_job = good(client.post(route+"/assist?confirm_full_batch=true"))["job_id"]
    assert good(client.post(route+"/assist?confirm_full_batch=true")) == {"job_id": assisted_job}
    client.app.state.worker.once(assisted=True)
    result = wait_job(client, project, assisted_job)
    assert requests == [["A", "B", "C"]]
    assert result["status"] == "equivalent" and "draft" not in good(client.get(route+"?assisted=true"))
    assert good(client.get(route))["alignment"]["status"] == alignment
    assert good(client.get(project))["project"]["head_id"] == revision

    local["alignment"] = original_alignment
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(local), local_job))
        db.execute("UPDATE jobs SET status='failed' WHERE id=?", (assisted_job,))
    retry = client.post(f"{project}/jobs/{assisted_job}/retry")
    assert retry.status_code == 409 and "无需再调用模型" in retry.json()["detail"]


def test_restore_historical_revision_creates_new_head_and_rejects_current(project_client):
    client, project = project_client
    batch, candidates = import_batch(client, project, "01_correlated_sites.csv")
    group = candidates[0]["groups"][0]
    first_rev, first_result = save_rules(client, project, batch, [group])
    assert first_result["exact"]

    # Current head cannot be restored onto itself.
    same = restore_revision(client, f"{project}/revisions/{first_rev}/restore")
    assert same.status_code == 409

    # Edit the formula core to create a second revision with a different core.
    edited_core = group["core"].replace("[*:2]", "C")
    edited = good(core_edit(client, f"{project}/revisions/{first_rev}/core",
                              json={"group": group["name"], "replacement": edited_core}))
    wait_job(client, project, edited["job_id"])
    second_rev = edited["revision_id"]
    assert good(client.get(project))["project"]["head_id"] == second_rev

    # Restore the first revision -> creates a third head revision preserving history.
    restored = good(restore_revision(client, f"{project}/revisions/{first_rev}/restore"))
    restored_result = wait_job(client, project, restored["job_id"])
    third_rev = restored["revision_id"]
    assert third_rev not in {first_rev, second_rev}
    assert restored_result["exact"]

    state = good(client.get(project))
    assert state["project"]["head_id"] == third_rev
    assert len(state["versions"]) == 3

    view = good(client.get(f"{project}/revisions/{third_rev}"))
    assert view["revision"]["parent_id"] == second_rev
    assert view["revision"]["reviewed_at"] is None
    assert view["revision"]["data"]["groups"][0]["core"] == group["core"]
    assert f"恢复至版本 {first_rev[:8]}" in view["revision"]["data"]["reason"]


@pytest.mark.parametrize("manual", [False, True])
def test_save_total_formula_with_confirm_marks_done_and_reviewed(project_client, manual):
    client, project = project_client
    data = (b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\n"
            b"C,Fc1ccc(COCc2ccccn2)cc1\n")
    batch = good(client.post(project + "/imports", files={"file": ("linked-rings.csv", data, "text/csv")}))["batch_id"]
    records = good(client.get(f"{project}/batches/{batch}"))["records"]
    groups = [{"name": row["id"], "core": row["key"], "assignments": {row["id"]: []}, "combinations": None}
              for row in records]
    version, _ = save_rules(client, project, batch, groups)
    route = f"{project}/revisions/{version}/total-formula"
    job = good(client.post(route))["job_id"]
    assert wait_job(client, project, job)["status"] == "verified"

    if manual:
        with client.app.state.store.connection(write=True) as db:
            db.execute("""INSERT INTO workspace_manuscripts(project_id,batch_id,revision_id,actor,created,edits)
                          SELECT project_id,batch_id,id,author,created,? FROM revisions WHERE id=?""",
                       (json.dumps({"p1": "人工段落"}), version))
        blocked = client.post(route + "/save?confirm=true")
        assert blocked.status_code == 409 and "人工正文" in blocked.json()["detail"]
        assert good(client.get(project))["project"]["head_id"] == version
        saved = good(client.post(route + "/save"))
        view = good(client.get(f"{project}/revisions/{saved['revision_id']}"))
        assert view["manuscript"]["edits"] == 1 and not view["revision"]["reviewed_at"]
        return
    saved = good(client.post(route + "/save?confirm=true"))
    assert saved["confirmed"] is True
    view = good(client.get(f"{project}/revisions/{saved['revision_id']}"))
    assert view["job"]["status"] == "done" and view["job"]["result"]["exact"] is True
    assert view["revision"]["reviewed_at"] is not None

