"""Tests for the Step 2 RDKit upper-generalization (L4 -> L3/L2) engine and integration."""

import io

from docx import Document
from fastapi.testclient import TestClient

from markush import review
from markush.app import create_app
from markush.generalization import classify_fragment, generalize_rules, generalize_variable
from tests.support.workflow import HEADERS, PASSWORD, good, login, upload, wait_job


def test_ring_counting_and_single_tier_rules():
    # Counting basis: fused/spiro/bridged shared atoms counted once.
    assert classify_fragment("C1CC2(C1)CC([*:1])C2")["measure"] == 7  # spiro[3.3]heptane
    assert classify_fragment("C1CC2CCC1([*:1])C2")["measure"] == 7   # norbornane
    assert classify_fragment("C1CC2CCC(C1[*:1])N2")["measure"] == 8  # 8-azabicyclo[3.2.1]octane

    # Single-tier rule: mixing 6-membered piperidine and 8-membered bicyclic heterocycle
    # must pick ONE tier (4-15元杂环基), never listing 4-7元 and 4-15元 side by side.
    report = generalize_variable("R1", [
        {"smiles": "C1CCNCC1[*:1]"},
        {"smiles": "C1CC2CCC(C1[*:1])N2"},
        {"smiles": "[H][*:1]"},
    ])
    names = [cat["name"] for cat in report["l3_categories"]]
    assert names == ["4-15元杂环基"]
    assert report["has_h"] is True
    assert report["coverage_pct"] == 100.0
    assert report["uncovered"] == []
    assert "4-7元杂环基" not in report["l3_sentence"]
    assert "4-15元杂环基或H" in report["l3_sentence"]


def test_benzo_fused_heterocycle_and_fused_heteroaryl_priority():
    # Tetrahydroquinoline (6-membered non-benzene heterocycle) & indoline (5-membered) -> 苯并稠合的4-7元杂环基
    thq = classify_fragment("c1ccc2c(c1)CCCN2[*:1]")
    indoline = classify_fragment("c1ccc2c(c1)CCN2[*:1]")
    assert thq["l3"] == "benzo_hetero_4_7" and thq["measure"] == 6
    assert indoline["l3"] == "benzo_hetero_4_7" and indoline["measure"] == 5

    # Fused heteroaryl (benzimidazole, indole) MUST classify as heteroaryl, NOT carboaryl (C6-C10芳基).
    benz = classify_fragment("c1ccc2[nH]c([*:1])nc2c1")
    indole = classify_fragment("c1ccc2c(c1)cc([*:1])[nH]2")
    assert benz["l2"] == "heteroaryl" and benz["l3"] == "c5_10_heteroaryl" and benz["measure"] == 9
    assert indole["l2"] == "heteroaryl" and indole["l3"] == "c5_10_heteroaryl" and indole["measure"] == 9

    report = generalize_variable("B", [
        {"smiles": "c1ccc2c(c1)CCCN2[*:1]"},
        {"smiles": "c1ccc2[nH]c([*:1])nc2c1"},
        {"smiles": "c1ccncc1[*:1]"},
    ])
    names = [cat["name"] for cat in report["l3_categories"]]
    assert "苯并稠合的4-7元杂环基" in names
    assert "5-10元杂芳基" in names
    assert "5-6元杂芳基" not in names  # Single-tier rule: pyridine + benzimidazole -> 5-10元杂芳基
    assert "C6-C10芳基" not in names   # Priority rule: fused heteroaryl must NOT trigger carboaryl


def test_direction_sensitive_groups_and_deuteration_and_suggest_exclusion():
    # Sulfonyl via S -> C1-C6烷基磺酰基 / C3-C6环烷基磺酰基
    assert classify_fragment("CS(=O)(=O)[*:1]")["l3"] == "c1_6_alkylsulfonyl"
    assert classify_fragment("O=S(=O)([*:1])C1CC1")["l3"] == "c3_6_cycloalkylsulfonyl"

    # Non-default-table direction-sensitive groups MUST be flagged, never misclassified
    amido = classify_fragment("CC(=O)N[*:1]")
    acyl = classify_fragment("CC(=O)[*:1]")
    sulfox_n = classify_fragment("CS(=O)(C)=N[*:1]")
    sulfox_s = classify_fragment("CS(=O)(=N)[*:1]")
    assert amido["covered"] is False and amido["special_group"] == "amido" and "不得写成酰基" in amido["reason"]
    assert acyl["covered"] is False and acyl["special_group"] == "acyl" and acyl["measure"] == 2
    assert sulfox_n["covered"] is False and sulfox_n["special_group"] == "sulfoximine"
    assert sulfox_s["covered"] is False and sulfox_s["special_group"] == "sulfoximine"

    # Deuterated alkyl -> C1-C6烷基 + "任选地被1个或多个D取代" sentence; suggest NEVER enters sentence.
    report = generalize_variable("R2", [
        {"smiles": "C[*:1]"},
        {"smiles": "[2H]C([2H])([2H])[*:1]"},
        {"smiles": "F[*:1]"},
    ])
    assert "C1-C6烷基" in report["l3_sentence"]
    assert "任选地被1个或多个D取代" in report["l3_sentence"]
    assert "正丁基" not in report["l3_sentence"]
    assert "叔丁基" not in report["l3_sentence"]
    # Suggest is still available for UI reference only
    alkyl_cat = next(cat for cat in report["l3_categories"] if cat["id"] == "c1_6_alkyl")
    assert "异丙基" in alkyl_cat["suggest"]


def test_split_variable_signal_triggers_when_top1_under_half_and_mixed_modes():
    report = generalize_variable("R1", [
        {"smiles": "c1ccccc1[*:1]"},          # ring_C
        {"smiles": "C([*:1])c1ccccc1"},       # linker_ring
        {"smiles": "CO[*:1]"},                # O
        {"smiles": "CN[*:1]"},                # N
    ])
    assert report["split_signal"] is not None
    assert report["split_signal"]["top1_share"] < 50.0
    assert "拆变量" in report["split_signal"]["message"]


def test_generalize_rules_preserves_substitution_permission_and_word_export(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", lambda prompt, _: {"suggestions": []})
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "上位概括集成测试"}))["id"]
        imported = good(client.post(project + "/imports", files={
            "file": (
                "test.csv",
                b"id,SMILES\n1,COc1ccccc1\n2,N#CCOc1ccccc1\n3,Cc1ccccc1\n4,CC(=O)Nc1ccccc1\n",
                "text/csv",
            ),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "c1ccccc1[*:3]", "assignments": {
                "1": ["CO[*:3]"], "2": ["N#CCO[*:3]"], "3": ["C[*:3]"], "4": ["CC(=O)N[*:3]"],
            }}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        wait_job(client, project, imported["job_id"])
        base = saved["revision_id"]
        good(client.post(project + f"/revisions/{base}/review", json={}))
        upload(client, project, "case", "Claim 1. R3 is C1-C6 alkoxy optionally substituted by R3a.")

        upper = project + "/layering/upper"
        result = good(client.post(upper, json={"revision_id": base}))
        path = upper + "/" + result["ids"][0]
        preview = good(client.get(path))

        gen = preview["upper"]["generalization"]
        assert gen["summary"]["total_fragments"] >= 4
        r3_report = gen["groups"][0]["variables"][0]
        assert r3_report["variable"] == "R3"
        # Nested CO + N#CCO -> C1-C6烷氧基 with R3a substitution permission; C -> C1-C6烷基; amido -> uncovered
        cat_by_id = {cat["id"]: cat for cat in r3_report["l3_categories"]}
        assert "c1_6_alkoxy" in cat_by_id
        assert "R3a" in cat_by_id["c1_6_alkoxy"]["substituted_by"]
        assert "c1_6_alkyl" in cat_by_id
        assert any(item["special_group"] == "amido" for item in r3_report["uncovered"])
        assert "任选地被R3a取代" in r3_report["l3_sentence"]

        # Draft body includes clean per-variable L1 summary + per-site L3 + sub-variable L3, never leaking suggest
        texts = [block["text"] for block in preview["draft"]["body"] if block["kind"] == "text"]
        assert "其中，" in texts
        assert any("R3" in text and "C1-C6烷氧基" in text and "任选地被R3a取代" in text for text in texts)
        assert any("R3a" in text and "氰基" in text for text in texts)
        assert not any("待审核草案" in text for text in texts)
        assert not any("正丁基" in text or "叔丁基" in text for text in texts)

        # Word export succeeds and includes generalization audit table without leaking suggest into claim body
        word_resp = client.get(path + "/word")
        assert word_resp.is_success
        docx = Document(io.BytesIO(word_resp.content))
        all_paragraphs = [p.text for p in docx.paragraphs]
        assert any("上位概括规则核对" in text for text in all_paragraphs)
        assert "其中，" in all_paragraphs
        assert any("R3" in text and "任选地被R3a取代" in text for text in all_paragraphs)


def test_multilevel_recursive_peeling_and_patent_guidance_with_multiple_pdfs(tmp_path, monkeypatch):
    """Verify R1 -> R1a -> R1b -> R1c recursive peeling + multi-PDF patent_guidance + anti-hallucination."""
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    def propose(prompt, _):
        payload = __import__("json").loads(prompt.split("\n", 1)[1])
        case_ids = [page["id"] for page in payload["case_pages"]]
        assert len(case_ids) >= 2
        return {
            "suggestions": [],
            "patent_guidance": {
                "style_notes": [
                    {"case_ids": [case_ids[0]], "note": "借鉴参考专利先给总其中定义、再按杂环基优选收窄的分层写法。"}
                ],
                "site_plans": [
                    {
                        "group": "式 I",
                        "site": "R1",
                        "case_ids": [case_ids[0], case_ids[1]],
                        # Mix valid supported L3 + hallucinated unsupported L3 ("C2-C6炔基") to test hard filtering
                        "preferred_l3": ["4-15元杂环基", "C2-C6炔基"],
                        "note": "参考专利在优选方案中将氮位取代基收窄为杂环基。",
                    }
                ],
            },
        }

    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", propose)
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "三级嵌套与多专利测试"}))["id"]
        # 4 molecules: iPr, 8-azabicyclo[3.2.1]octan-3-yl, 1-(1-(3-methyloxetan-3-yl)piperidin-4-yl)piperidin-1-yl, F-cPr-CH2-O
        frags = {
            "1": "CC(C)[*:1]",
            "2": "C1CC2CCC(C1[*:1])N2",
            "3": "CC1(C2CCN(C3CCN([*:1])CC3)CC2)COC1",
            "4": "FC1(CO[*:1])CC1",
        }
        from rdkit import Chem
        core = Chem.MolFromSmiles("c1ccccc1[*:1]")
        rows = ["id,SMILES"]
        for ident, frag in frags.items():
            mol = Chem.molzip(core, Chem.MolFromSmiles(frag))
            Chem.SanitizeMol(mol)
            rows.append(f"{ident},{Chem.MolToSmiles(mol)}")
        imported = good(client.post(project + "/imports", files={
            "file": ("mols.csv", "\n".join(rows).encode(), "text/csv"),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "c1ccccc1[*:1]", "assignments": {k: [v] for k, v in frags.items()}}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        wait_job(client, project, imported["job_id"])
        base = saved["revision_id"]
        good(client.post(project + f"/revisions/{base}/review", json={}))
        # Upload TWO reference patent PDFs (no support PDF!)
        upload(client, project, "case", "Claim 1. R1 is C1-C6 alkyl, C1-C6 alkoxy or 4-15 membered heterocyclyl optionally substituted by R1a.")
        upload(client, project, "case", "Claim 2. Preferred embodiments wherein R1 is 4-15 membered heterocyclyl optionally substituted by R1a.")

        upper = project + "/layering/upper"
        result = good(client.post(upper, json={"revision_id": base}))
        path = upper + "/" + result["ids"][0]
        preview = good(client.get(path))

        # Check 3-level nested hierarchy R1 -> R1a -> R1b -> R1c
        gen = preview["upper"]["generalization"]
        r1 = gen["groups"][0]["variables"][0]
        assert r1["coverage_pct"] == 100.0
        assert {cat["name"] for cat in r1["l3_categories"]} == {"C1-C6烷基", "C1-C6烷氧基", "4-15元杂环基"}
        sub_names = [sub["variable"] for sub in r1["sub_variables"]]
        assert sub_names == ["R1a", "R1b", "R1c"]
        assert all(sub["coverage_pct"] == 100.0 for sub in r1["sub_variables"])

        # Check patent_guidance validation: valid preferred_l3 kept, hallucinated C2-C6炔基 stripped!
        guidance = preview["upper"]["patent_guidance"]
        assert len(guidance["style_notes"]) == 1
        assert len(guidance["site_plans"]) == 1
        assert guidance["site_plans"][0]["preferred_l3"] == ["4-15元杂环基"]

        # Check progressive patent draft text (L1 summary + L3 + preferred narrowing + mid-layer + R1a/R1b/R1c + L4)
        texts = [block["text"] for block in preview["draft"]["body"] if block["kind"] == "text"]
        assert "其中，" in texts
        assert any("R1a" in text for text in texts) and any("R1b" in text for text in texts) and any("R1c" in text for text in texts)
        assert any("优选为4-15元杂环基" in text and "任选地被R1a取代" in text for text in texts)
        assert not any("C2-C6炔基" in text for text in texts)
        assert any("R1a" in text and "任选地被R1b取代" in text for text in texts)
        assert any("R1b" in text and "任选地被R1c取代" in text for text in texts)
        assert any("R1c为C1-C6烷基" in text for text in texts)

        # Check Word export succeeds and includes both patent guidance and generalization audit
        word_resp = client.get(path + "/word")
        assert word_resp.is_success
        docx = Document(io.BytesIO(word_resp.content))
        all_paragraphs = [p.text for p in docx.paragraphs]
        assert any("参考专利写法借鉴" in text for text in all_paragraphs)
        assert any("上位概括规则核对" in text for text in all_paragraphs)
        assert any("优选为4-15元杂环基" in text for text in all_paragraphs)


def test_divalent_ya_naming_and_ring_heteroatom_notes():
    # Divalent / bridging groups use '亚'系 naming
    rep = generalize_variable("连接R1、R2的基团", [
        {"smiles": "[*:1]CC[*:2]"},
        {"smiles": "[*:1]C1CC1[*:2]"},
        {"smiles": "[*:1]c1ccc([*:2])cc1"},
        {"smiles": "[*:1]C1CCN([*:2])CC1"},
        {"smiles": "[*:1]c1ccnc([*:2])c1"},
    ])
    names = {cat["name"] for cat in rep["l3_categories"]}
    assert names == {"C1-C6亚烷基", "C3-C6亚环烷基", "C6-C10亚芳基", "4-7元亚杂环基", "5-6元亚杂芳基"}
    assert rep["coverage_pct"] == 100.0
    assert rep["l3_without_support"] and "C1-C6烷氧基" in rep["l3_without_support"]

    # Heteroatom count & type note for heteroaryl (e.g., pyridine + pyrazole -> 含1或2个环氮原子)
    het = generalize_variable("A", [
        {"smiles": "c1ccncc1[*:1]"},
        {"smiles": "c1cn[nH]c1[*:1]"},
    ])
    assert het["l3_categories"][0]["name"] == "5-6元杂芳基"
    assert het["l3_categories"][0]["heteroatom_note"] == "含1或2个环氮原子"


def test_editable_rules_json_regeneralize_and_split_by_mode_api(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", lambda prompt, _: {"suggestions": []})
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "规则重跑与分句测试"}))["id"]
        # 4 molecules with mixed connection modes + a C7 alkyl (out of default C1-C6) + amido
        frags = {
            "1": "CCCCCCC[*:1]",   # C7 alkyl (uncovered under default C1-C6)
            "2": "c1ccccc1[*:1]",  # ring_C
            "3": "CO[*:1]",        # O
            "4": "CC(=O)N[*:1]",   # amido (uncovered until custom SMARTS rule added)
        }
        from rdkit import Chem
        core = Chem.MolFromSmiles("c1ccccc1[*:1]")
        rows = ["id,SMILES"]
        for ident, frag in frags.items():
            mol = Chem.molzip(core, Chem.MolFromSmiles(frag))
            Chem.SanitizeMol(mol)
            rows.append(f"{ident},{Chem.MolToSmiles(mol)}")
        imported = good(client.post(project + "/imports", files={
            "file": ("mols.csv", "\n".join(rows).encode(), "text/csv"),
        }))
        saved = good(client.post(project + "/revisions", json={
            "stage": 1, "batch_id": imported["batch_id"], "title": "基础稿",
            "groups": [{"name": "式 I", "core": "c1ccccc1[*:1]", "assignments": {k: [v] for k, v in frags.items()}}],
        }))
        assert wait_job(client, project, saved["job_id"])["exact"]
        wait_job(client, project, imported["job_id"])
        base = saved["revision_id"]
        # The biphenyl input allows exchanging the scaffold with the substituent.
        assert client.post(project + f"/revisions/{base}/review", json={}).status_code == 409
        good(client.post(project + f"/revisions/{base}/review", json={"acknowledge_differences": True}))
        upload(client, project, "case", "Claim 1. R1 is alkyl, aryl, alkoxy or amido.")

        upper = project + "/layering/upper"
        opinion_id = good(client.post(upper, json={"revision_id": base}))["ids"][0]
        preview = good(client.get(f"{upper}/{opinion_id}"))
        r1 = preview["upper"]["generalization"]["groups"][0]["variables"][0]
        assert len(r1["uncovered"]) == 2  # C7 alkyl + amido
        assert r1["split_signal"] is not None

        # 1) Fetch editable rules, relax c1_6_alkyl to C1-C8 & add custom amido SMARTS rule, then regeneralize
        rules_data = good(client.get(project + "/layering/rules"))
        custom_cfg = rules_data["rules"]
        for rule in custom_cfg["l3_rules"]:
            if rule["id"] == "c1_6_alkyl":
                rule["name"] = "C1-C8烷基"
                rule["constraint"]["max_carbons"] = 8
        custom_cfg["custom_rules"].append({
            "id": "custom_amido", "name": "C1-C6酰氨基", "smarts": "[#0][NX3]C(=O)", "order": 70, "substitutable": True,
        })

        # Invalid SMARTS should be rejected cleanly with 400
        bad = client.post(f"{upper}/{opinion_id}/regeneralize", json={
            "rules": {**custom_cfg, "custom_rules": [{"id": "bad", "name": "坏规则", "smarts": "[INVALID(("}]}
        })
        assert bad.status_code == 400

        path = f"{upper}/{opinion_id}/regeneralize"
        shared = tmp_path / "generalization-rules.json"
        assert client.put(project + "/layering/rules", json={"rules": custom_cfg}).status_code == 403
        assert client.post(f"{upper}/missing/regeneralize", json={"rules": custom_cfg, "save_rules": True}).status_code == 404
        trial = good(client.post(path, json={"rules": custom_cfg}))
        assert trial["applied"] is False and not trial["published"]
        assert good(client.get(f"{upper}/{opinion_id}")) == preview
        assert not shared.exists()

        # Valid rules + enable split_by_mode for 式 I:R1
        regen = good(client.post(f"{upper}/{opinion_id}/regeneralize", json={
            "rules": custom_cfg,
            "save_rules": True,
            "split_variables": [r1["split_key"]],
        }))
        assert regen["applied"] and not shared.exists()
        stale = {"apply": True, "opinion_token": preview["upper"]["opinion_token"]}
        assert client.post(path, json=stale).status_code == 409
        assert good(client.get(f"{upper}/{opinion_id}"))["upper"] == regen["upper"]
        r1_after = regen["upper"]["generalization"]["groups"][0]["variables"][0]
        assert r1_after["coverage_pct"] == 100.0
        assert r1_after["uncovered"] == []
        l3_names = {cat["name"] for cat in r1_after["l3_categories"]}
        assert "C1-C8烷基" in l3_names and "C1-C6酰氨基" in l3_names
        assert r1_after["split_signal"]["active"] is True
        assert len(r1_after["split_clauses"]) >= 2

        # Draft body and Word export reflect the split clauses & custom rule names
        texts = [b["text"] for b in regen["draft"]["body"] if b["kind"] == "text"]
        assert any("当R1经" in text for text in texts)
        assert any("C1-C8烷基" in text and "C1-C6酰氨基" in text for text in texts)
        download = f"{upper}/{opinion_id}/word"
        current_token = regen["upper"]["opinion_token"]
        for edit in (False, True):
            for suffix in ("", "&opinion_token=" + stale["opinion_token"],
                           f"&opinion_token=other&opinion_token={current_token}"):
                expired = client.get(f"{download}?chemdraw={edit}{suffix}")
                assert expired.status_code == 409 and "刷新" in expired.json()["detail"]
                assert "content-disposition" not in expired.headers
        row = next(row for row in good(client.get(project))["opinions"] if row["id"] == opinion_id)
        assert row["opinion_token"] == current_token
        docx = Document(io.BytesIO(client.get(download, params={"opinion_token": current_token}).content))
        assert any("当R1经" in p.text for p in docx.paragraphs)

        app.state.store.add_user("outsider", PASSWORD)
        login(client, "outsider")
        request = {"apply": True, "rules": rules_data["default_rules"]}
        assert client.post(path, json=request).status_code == 404
        login(client, "reviewer")
        with app.state.store.connection(write=True) as db:
            db.execute("UPDATE opinions SET status='rejected' WHERE id=?", (opinion_id,))
        assert client.post(path, json=request).status_code == 409
        with app.state.store.connection(write=True) as db:
            db.execute("UPDATE opinions SET status='open' WHERE id=?", (opinion_id,))
            db.execute("UPDATE projects SET head_id=NULL WHERE id=?", (project.rsplit("/", 1)[-1],))
        assert client.post(path, json=request).status_code == 409
        assert not shared.exists()
        assert good(client.get(f"{upper}/{opinion_id}"))["upper"] == regen["upper"]


def test_only_admin_can_publish_current_rules(tmp_path, monkeypatch):
    monkeypatch.delenv("MARKUSH_ENABLE_LAYERING", raising=False)
    app = create_app(tmp_path, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("member", PASSWORD)
        app.state.store.add_user("admin", PASSWORD, admin=True)
        login(client, "member")
        path = "/api/projects/" + good(client.post("/api/projects", json={"name": "规则权限"}))["id"] + "/layering/rules"
        assert client.get(path).status_code == 403
        good(client.post("/api/logout"))
        login(client, "admin")
        current = good(client.get(path))
        config = current["rules"]
        config["l3_rules"][0]["name"] = "测试规则"
        assert client.put(path, json={"rules": config}).status_code == 409
        body = {"rules": config, "rules_token": current["rules_token"]}
        assert client.put(path, json={**body, "rules": {}}).status_code == 400
        shared = tmp_path / "generalization-rules.json"
        assert not shared.exists()
        saved = good(client.put(path, json=body))
        before = good(client.get(path))
        assert client.put(path, json={**body, "reset": True}).status_code == 409
        assert good(client.get(path)) == before
        assert before["rules"] == saved["rules"] == config
        assert before["rules_token"] == saved["rules_token"]
        assert not shared.exists()
