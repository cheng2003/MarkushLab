import io
import json

import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient
from rdkit import Chem

from tests.support.stage1_test_actions import confirm_change
from markush import review
from markush.app import create_app
from markush.chemistry import molecule, substituent_variable_label
from markush.contracts import UpperLayeringChoice
from markush.pdf_quality import PDF_TEXT_VERSION, ocr_needs_vision_review, usable_body
from markush.storage import add_evidence
from markush.upper_layering import case_claim_links, case_image_pages, select_definitions, upper_case_ids
from markush.work import reindex_case_documents
from tests.support.workflow import HEADERS, PASSWORD, good, login, pdf, upload, wait_job


def test_deepseek_upper_request_explicitly_requests_json(monkeypatch):
    def respond(request):
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        assert any("json" in message["content"].lower() for message in body["messages"])
        output = {"suggestions": [{"candidate_id": "U1", "case_ids": ["case-1"], "reason": "借鉴子变量写法。"}]}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": json.dumps(output)}}]})

    client_class = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **options: client_class(transport=httpx.MockTransport(respond), **options))
    monkeypatch.delenv("MARKUSH_LOCAL_ONLY", raising=False)  # MockTransport only
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unit-test-key")
    choice, = review.upper_model_choices("deepseek", '返回 {"suggestions":[]}。', None, None, [])
    assert choice.candidate_id == "U1"
    assert choice.case_ids == ["case-1"]


@pytest.mark.parametrize("ocr_kind", [None, "case", "support"])
def test_upper_draft_selects_verified_position_and_exports_without_adoption(tmp_path, monkeypatch, ocr_kind):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    def propose(prompt, _):
        payload = json.loads(prompt.split("\n", 1)[1])
        candidate, = payload["candidates"]
        assert candidate["site"] == "R3"
        assert candidate["child_values"] == ["H", "N#C[*:2]"]
        assert "optionally substituted" in payload["case_pages"][0]["text"]
        case_ids = [payload["case_pages"][0]["id"]]
        suggestions = []
        if ocr_kind is None:
            link, = payload["case_claim_links"]
            assert link == {"parent_id": case_ids[0], "child_id": dependent_id}
            assert "methoxy" in payload["case_pages"][1]["text"]
            suggestions.append({"candidate_id": candidate["id"], "case_ids": case_ids.copy(),
                                "reason": "漏引从属项的模拟建议。"})
            case_ids.append(dependent_id)
        suggestions.append({"candidate_id": candidate["id"], "case_ids": case_ids,
                            "support_ids": [payload["support_pages"][0]["id"]],
                            "reason": "未经核实的模拟说明。", "category_max": 3})
        return {"suggestions": suggestions}

    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", propose)
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "上位草稿技术验收"}))["id"]
        imported = good(client.post(project + "/imports", files={
            "file": ("test.csv", b"id,SMILES\n1,COc1ccccc1\n2,N#CCOc1ccccc1\n3,COCc1ccccc1\n", "text/csv"),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "c1ccccc1[*:3]", "assignments": {
                "1": ["CO[*:3]"], "2": ["N#CCO[*:3]"], "3": ["COC[*:3]"],
            }}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        wait_job(client, project, imported["job_id"])
        base = saved["revision_id"]
        good(client.post(project + f"/revisions/{base}/review", json={}))
        case_doc = upload(client, project, "case", "Claim 1. R3 is selected from C1-C3 alkoxy, optionally substituted by cyano.")
        upload(client, project, "support", "Example 1 - Cyano-substituted methoxy at the test position.")
        if ocr_kind:
            # Simulate a plausible OCR transcription without supplying an original page image to the model.
            with app.state.store.connection(write=True) as db:
                db.execute("UPDATE evidence SET text_source='ocr' WHERE document_id IN "
                           "(SELECT id FROM documents WHERE kind=?)", (ocr_kind,))
        else:
            with app.state.store.connection(write=True) as db:
                dependent_id = add_evidence(db, case_doc, 1, "claim", "权利要求 2",
                                            "2. A compound of claim 1, wherein R3 is methoxy.", text_source="pdf")

        upper = project + "/layering/upper"
        result = good(client.post(upper, json={"revision_id": base}))
        path = upper + "/" + result["ids"][0]
        preview = good(client.get(path))
        definition, = preview["upper"]["definitions"]
        assert definition["category_max"] == (0 if ocr_kind else 3)
        assert bool(definition["range_source_warning"]) == bool(ocr_kind)
        assert set(definition["case_ids"] + definition["support_ids"]) == set(result["evidence_ids"])
        case_only = UpperLayeringChoice(candidate_id=definition["id"], case_ids=definition["case_ids"],
                                        reason="借鉴案例写法。", category_max=3)
        limited, = select_definitions([definition], [case_only], set(definition["case_ids"]), set(),
                                      original_ids=set(definition["case_ids"]))
        assert limited["category_max"] == 0
        assert {key for option in definition["options"] for fragment in option["fragments"]
                for key in fragment["input_ids"]} == {"1", "2"}
        assert any(atom.HasProp("atomLabel") and atom.GetProp("atomLabel") == "R3a"
                   for atom in molecule(definition["figure"]).GetAtoms())
        assert any(figure["smiles"] == "COC[*:3]" for figure in preview["draft"]["fragments"])
        document = client.get(path + "/word")
        assert document.is_success
        docx = Document(io.BytesIO(document.content))
        paragraphs = [paragraph.text for paragraph in docx.paragraphs]
        parent = next(index for index, text in enumerate(paragraphs) if "其中 R3a 选自" in text)
        assert "氰基" in paragraphs[parent]
        assert len(docx.paragraphs[parent]._p.xpath(".//w:drawing")) == 1
        assert "上述含R3a的R3基团具体选自" in paragraphs[parent + 1]
        assert "在另一些实施方案中，R3选自" in paragraphs[parent + 2]
        if ocr_kind:
            assert not any("C1–C3 烷氧基" in text for text in paragraphs)
            assert definition["range_source_warning"] in paragraphs
        else:
            assert "C1–C3 烷氧基" in paragraphs[parent - 1]
            assert any("待核对本案支持" in text for text in paragraphs)
        assert "甲氧基" in paragraphs[parent + 1]
        group_smiles = {entry["label"]: entry["smiles"] for entry in preview["draft"]["fragments"]}
        for index, expected in ((parent + 1, {"N#CCO[*:3]"}), (parent + 2, {"COC[*:3]"})):
            shapes = docx.paragraphs[index]._p.xpath(".//wp:docPr")
            assert {group_smiles[shape.get("descr")] for shape in shapes} == expected
        assert good(client.get(project))["project"]["head_id"] == base
        if ocr_kind is None:
            assert dependent_id in definition["case_ids"]
            assert "权利要求 2引用权利要求 1" in definition["reason"]
            assert not any("未经核实的模拟说明" in text for text in paragraphs)
            assert any("权利要求 2" in text for text in paragraphs)
            alternate = {**definition, "id": "U24", "variables": ["R3a", "R3b"]}
            case_pair = tuple(definition["case_ids"])
            paired_choice = UpperLayeringChoice(candidate_id="U24", case_ids=list(case_pair), reason="模拟双变量建议。")
            simpler, = select_definitions([alternate, definition], [paired_choice], set(case_pair), set(),
                                         original_ids=set(case_pair), claim_reasons={case_pair: "借鉴从属写法。"},
                                         paired_case_ids=set(case_pair))
            assert simpler["id"] == definition["id"]

            def unavailable(*_):
                raise review.WorkBuddyAPIError("分层模型暂时不可用。")

            monkeypatch.setattr(review, "request_suggestions", unavailable)
            fallback_id, = good(client.post(upper, json={"revision_id": base}))["ids"]
            fallback_url = upper + "/" + fallback_id
            fallback_preview = good(client.get(fallback_url))
            fallback = fallback_preview["upper"]
            assert fallback["source"] == "program"
            assert "分层模型调用失败" in fallback["notice"]
            assert fallback["definitions"] and all(not item["case_ids"] for item in fallback["definitions"])
            assert dependent_id in {ref["id"] for ref in fallback_preview["references"]}
            assert fallback["case_claim_links"][0]["child_id"] == dependent_id
            fallback_word = Document(io.BytesIO(client.get(fallback_url + "/word").content))
            assert any("母项 权利要求 1" in paragraph.text and "从属项 权利要求 2" in paragraph.text
                       for paragraph in fallback_word.paragraphs)


def test_parallel_upper_definitions_keep_only_observed_pairs_and_distinct_word_figures(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    aromatic = [
        "COc1ccc([*:3])cc1F", "CCOc1ccc([*:3])cc1Cl", "COc1ccc([*:3])cc1",
        "c1ccc([*:3])cc1Cl", "c1ccc([*:3])cc1",
    ]
    heterocyclic = ["Cc1ncccc1[*:3]", "CCc1ncccc1[*:3]"]
    fragments = aromatic + heterocyclic + ["Br[*:3]"]
    core = molecule("c1ccccc1[*:3]")
    assignments = {str(index): [fragment] for index, fragment in enumerate(fragments, 1)}
    input_rows = ["id,SMILES"]
    for key, (fragment,) in assignments.items():
        mol = Chem.molzip(core, molecule(fragment))
        Chem.SanitizeMol(mol)
        input_rows.append(f"{key},{Chem.MolToSmiles(mol)}")

    def propose(prompt, _):
        payload = json.loads(prompt.split("\n", 1)[1])
        candidate = payload["candidates"][0]
        assert len(candidate["child_values"]) == 5
        assert all(len(pair) == 2 for pair in candidate["child_values"])
        assert ["H", "H"] in candidate["child_values"]
        return {"suggestions": [{
            "candidate_id": candidate["id"], "case_ids": [payload["case_pages"][0]["id"]],
            "reason": "案例按两个子变量的组合写实施方案。",
        }]}

    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", propose)
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "并列上位技术测试"}))["id"]
        imported = good(client.post(project + "/imports", files={
            "file": ("test.csv", "\n".join(input_rows).encode(), "text/csv"),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "c1ccccc1[*:3]", "assignments": assignments}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        base = saved["revision_id"]
        assert client.post(project + f"/revisions/{base}/review", json={}).status_code == 409
        good(client.post(project + f"/revisions/{base}/review", json={"acknowledge_differences": True}))
        # This case checks Word content after the initial import, not a changing job snapshot.
        wait_job(client, project, imported["job_id"])
        upload(client, project, "case", "Claim 1. R is aryl, wherein R10a and R10b are selected in pairs.")
        upper = project + "/layering/upper"
        result = good(client.post(upper, json={"revision_id": base}))
        path = upper + "/" + result["ids"][0]
        preview = good(client.get(path))
        first, second = preview["upper"]["definitions"]
        assert first["case_ids"] and not second["case_ids"]
        assert first["variables"] == ["R3a", "R3b"]
        assert second["variables"] == ["R3c"]
        assert {label for atom in molecule(first["figure"]).GetAtoms()
                if (label := substituent_variable_label(atom))} == {"R3a", "R3b"}
        assert len({tuple(option["values"]) for option in first["options"]}) == 5

        response = client.get(path + "/word")
        assert response.is_success
        docx = Document(io.BytesIO(response.content))
        assert any("R3a" in p.text and "R3b" in p.text and "选自" in p.text and "依次按以下组合取值" not in p.text
                   for p in docx.paragraphs)
        labels = {figure["label"]: figure["smiles"] for figure in preview["draft"]["fragments"]}
        for prefix, expected in (
            ("上述含R3a和R3b的R3基团具体选自", aromatic),
            ("上述含R3c的R3基团具体选自", heterocyclic),
        ):
            paragraph, = [p for p in docx.paragraphs if prefix in p.text]
            assert {labels[node.get("descr")] for node in paragraph._p.xpath(".//wp:docPr")} == set(expected)
        assert any("在另一些实施方案中，R3选自溴。" in p.text for p in docx.paragraphs)


def test_upper_retrieval_keeps_definition_adjacent_figure_and_standalone_figure(tmp_path):
    app = create_app(tmp_path, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = good(client.post("/api/projects", json={"name": "参考页定位技术测试"}))["id"]
        root = "/api/projects/" + project
        docs = []
        for name in ("case", "other"):
            docs.append(good(client.post(root + "/documents", data={"kind": "case", "title": name},
                                         files={"file": (name + ".pdf", pdf(f"Claim 1. X is selected from H. {name}"),
                                                         "application/pdf")})))
            assert app.state.worker.once()
        with store.connection(write=True) as db:
            case, other = (doc["document_id"] for doc in docs)
            anchor = add_evidence(db, case, 5, "description", "上位定义",
                                  "在一些实施方案中，芳基任选被 R⁴ᵃ 取代，R⁴ᵃ 选自下述基团。", text_source="pdf")
            adjacent = add_evidence(db, case, 6, "description", "后续结构图", "原件结构图", text_source="page_image")
            standalone = add_evidence(db, other, 12, "description", "图页", "原件结构图", text_source="page_image")
            variable_claim = add_evidence(db, other, 13, "claim", "权利要求 2",
                                          "Claim 2. R1 is H or C1-3alkyl.", text_source="llm_ocr")
            for doc, page in zip(docs, (6, 12)):
                db.execute("UPDATE jobs SET result=json_set(result, '$.figure_pages', json_array(?),"
                           " '$.parser_version', ?) WHERE id=?", (page, PDF_TEXT_VERSION, doc["job_id"]))
            ids = upper_case_ids(db, project, candidates=[{
                "scaffold": "c1cc([*:2])ccc1[*:1]", "category": None,
            }])
            assert ids[0] == anchor
            assert ids[1] == variable_claim
            assert {adjacent, standalone} <= set(ids)
            refs = review.evidence_rows(db, project, ids, kind="case")
            assert {ref["id"] for ref in case_image_pages(db, refs)} == {adjacent, standalone}
            ocr_refs = [{**refs[0], "id": f"ocr-{page}", "page": page, "text_source": "ocr"}
                        for page in (1, 2, 3)]
            assert {ref["id"] for ref in case_image_pages(db, ocr_refs + refs)} == {
                ocr_refs[0]["id"], adjacent, standalone,
            }
            dependent = add_evidence(db, other, 14, "claim", "权利要求 3",
                                     "3. A compound ofclaim 2, wherein R1 is H.", text_source="ocr")
            add_evidence(db, other, 14, "claim", "权利要求 4",
                         "4. A compound of claims 2-3, wherein R1 is H.", text_source="ocr")
            add_evidence(db, case, 6, "claim", "权利要求 4",
                         "4. A compound of claim 2, wherein R1 is H.", text_source="ocr")
            add_evidence(db, other, 14, "claim", "权利要求 5",
                         "5. A composition of claim 2, wherein R1 is H.", text_source="ocr")
            assert case_claim_links(db, refs) == [{"parent_id": variable_claim, "child_id": dependent}]
            for page in (16, 18, 20, 22, 24):
                add_evidence(db, case, page, "description", "上位定义",
                             "在一些实施方案中，式（I）的芳基任选被 R4a 取代，R4a 选自下述基团。", text_source="pdf")
            ranked = upper_case_ids(db, project, candidates=[{"scaffold": "CC([*:2])[*:1]",
                                                             "category": {"name": "烷基"}}])
            assert variable_claim in ranked[:4]


def test_body_quality_flags_folios_and_unmapped_text_without_dropping_terms():
    assert not usable_body("权　利　要　求　书 8/23 页\n9\nCN 121991061 A\n9")
    assert not usable_body("Claim 1. \ufffd\ufffd\ue002")
    assert usable_body("CN 121991061 A\n在 一 些 实 施 方 案 中，R3 选 自 C1-C3 烷 氧 基。") == (
        "在一些实施方案中，R3 选自 C1-C3 烷氧基。"
    )
    assert ocr_needs_vision_review("R1 is H, C,_,alkyl, CN, or Hal.")
    assert not ocr_needs_vision_review("R1 is H, C1-4 alkyl, CN, or Hal.")


def test_reindex_hides_old_ocr_from_search_and_keeps_historical_citation(tmp_path):
    app = create_app(tmp_path, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = good(client.post("/api/projects", json={"name": "旧案例重建索引"}))["id"]
        root = "/api/projects/" + project
        uploaded = good(client.post(root + "/documents", data={"kind": "case", "title": "旧材料"},
                                    files={"file": ("old.pdf", pdf("Claim 1. A readable reference."), "application/pdf")}))
        assert app.state.worker.once()
        document = uploaded["document_id"]
        with store.connection(write=True) as db:
            historical = add_evidence(db, document, 1, "claim", "历史引用", "wrongtoken", text_source="ocr")
            manual = add_evidence(db, document, 1, "description", "人工补录", "handchecked", text_source="manual")
            db.execute("UPDATE jobs SET result=json_set(result,'$.parser_version',0) WHERE id=?", (uploaded["job_id"],))
            reindex_case_documents(db)
        assert good(client.get(root))["documents"][0]["indexing"]
        assert app.state.worker.once()
        rows = good(client.get(root + f"/documents/{document}/evidence"))
        assert len(rows) == 2 and manual in {row["id"] for row in rows}
        assert not good(client.get(root + "/evidence", params={"q": "wrongtoken"}))
        assert good(client.get(root + "/evidence/" + historical))["excerpt"] == "wrongtoken"


def test_core_r_removal_acknowledged_review_and_linked_r_upper_layering(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", lambda prompt, _: {"suggestions": []})
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "护栏与相连R位上位测试"}))["id"]
        # 1) Removing an R-site directly on the formula core re-decomposes cleanly
        imported = good(client.post(project + "/imports", files={
            "file": ("mols.csv", b"id,SMILES\n1,Fc1ccc(OC)cc1\n2,Fc1ccc(OCC#N)cc1\n3,Fc1ccc(COC)cc1\n", "text/csv"),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "[*:1]c1ccc([*:3])cc1", "assignments": {
                "1": ["F[*:1]", "CO[*:3]"], "2": ["F[*:1]", "N#CCO[*:3]"], "3": ["F[*:1]", "COC[*:3]"],
            }}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        wait_job(client, project, imported["job_id"])
        edited = good(client.post(project + f"/revisions/{saved['revision_id']}/core", json={
            "group": "式 I", "replacement": "Fc1ccc([*:3])cc1", "format": "smiles",
        }))
        cov = wait_job(client, project, edited["job_id"])
        assert cov["exact"] and set(cov["verified_ids"]) == {"1", "2", "3"}

        # 2) Linked R-site (R1-R6) + independent R3 still allows upper layering on R3,
        #    and partial Stage 1 draft can be confirmed with acknowledge_differences=True
        linked_saved = good(confirm_change(client, client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "parent_id": edited["revision_id"], "title": "含相连R位",
            "groups": [{"name": "式 I", "core": "[*:6][*:1]c1ccc([*:3])cc1", "assignments": {
                "1": ["R1=[*:1]C[*:2]", "R6=[H][*:2]", "CO[*:3]"],
                "2": ["R1=[*:1]C[*:2]", "R6=[H][*:2]", "N#CCO[*:3]"],
                "3": ["R1=[*:1]C[*:2]", "R6=[H][*:2]", "COC[*:3]"],
            }}],
        })))
        partial_cov = wait_job(client, project, linked_saved["job_id"])
        assert not partial_cov["exact"]
        rev_id = linked_saved["revision_id"]
        assert client.post(project + f"/revisions/{rev_id}/review", json={}).status_code == 409
        good(client.post(project + f"/revisions/{rev_id}/review", json={"acknowledge_differences": True, "note": "已知悉差异"}))

        upload(client, project, "case", "Claim 1. R3 is selected from C1-C3 alkoxy optionally substituted by R3a.")
        upper = project + "/layering/upper"
        created = good(client.post(upper, json={"revision_id": rev_id}))
        preview = good(client.get(upper + "/" + created["ids"][0]))
        assert len(preview["upper"]["definitions"]) == 1
        assert preview["upper"]["definitions"][0]["site"] == 3
        assert "覆盖差异" in preview["upper"]["notice"]
        word = client.get(upper + "/" + created["ids"][0] + "/word")
        assert word.is_success
        assert word.headers.get("X-Markush-Word-Format") in {"chemdraw", "images"}
        docx = Document(io.BytesIO(word.content))
        assert any("其中 R3a 选自" in p.text for p in docx.paragraphs)
        assert any("上述含R3a的R3基团具体选自" in p.text for p in docx.paragraphs)


def test_cycloalkyl_category_and_min_carbon_range():
    from markush.export import upper_definition_paragraphs
    from markush.upper_layering import category_for

    assert category_for("[*:1]C1CCC1") == {"name": "环烷基", "carbons": 4, "min_carbons": 3}
    assert category_for("[*:1]C1CC1") == {"name": "环烷基", "carbons": 3, "min_carbons": 3}
    assert category_for("[*:1]C1CCCCC1") == {"name": "环烷基", "carbons": 6, "min_carbons": 3}
    assert category_for("[*:1]c1ccccc1") is None
    lines = upper_definition_paragraphs(
        {
            "site": 4, "variables": ["R4a"], "figure": "[*:1]C1CCC([*:2])C1 |$;;;;;_R4a;$|",
            "category": {"name": "环烷基", "carbons": 4, "min_carbons": 3}, "category_max": 6,
            "options": [{"value": "F[*:2]", "fragments": [{"smiles": "FC1CCC([*:4])C1", "input_ids": ["1"]}]}],
        },
        labels={"[*:1]C1CCC([*:2])C1 |$;;;;;_R4a;$|": "片段 A1"},
    )
    assert any("C3–C6 环烷基" in item["text"] for item in lines)


def test_admin_only_layering_mode_gates_ui_and_api(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    app = create_app(tmp_path, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("boss", PASSWORD, admin=True)
        app.state.store.add_user("colleague", PASSWORD, admin=False)

        login(client, "boss")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "仅管理员分层测试"}))["id"]
        assert good(client.get(project))["layering_enabled"] is True

        good(client.post("/api/logout"))
        login(client, "colleague")
        p2 = "/api/projects/" + good(client.post("/api/projects", json={"name": "普通同事项目"}))["id"]
        assert good(client.get(p2))["layering_enabled"] is False
        denied = client.post(p2 + "/layering/upper", json={"revision_id": "missing"})
        assert denied.status_code == 403

        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
        assert good(client.get(p2))["layering_enabled"] is True
        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "0")
        good(client.post("/api/logout"))
        login(client, "boss")
        assert good(client.get(project))["layering_enabled"] is False


