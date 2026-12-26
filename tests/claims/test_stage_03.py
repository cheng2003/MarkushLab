import io

from docx import Document
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.chemistry import identity, molecule
from markush.work import compare_prior

from tests.support.stage_02 import EXTRA_SMILES, create_reviewed_base, layered_rule
from tests.support.workflow import HEADERS, PASSWORD, good, login, upload, wait_job


def reference(client, project, kind, text):
    doc = upload(client, project, kind, text)
    return doc, good(client.get(project + f"/documents/{doc}/evidence"))[0]["id"]


def record_structure(client, project, document, smiles, label):
    return good(client.post(project + f"/documents/{document}/evidence", json={
        "page": 1, "label": label, "section": "example", "excerpt": "人为核对的合成结构。", "smiles": smiles,
    }))["id"]


def test_prior_workbench_binds_selected_evidence_and_review(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    with TestClient(create_app(tmp_path / "data"), headers=HEADERS) as client:
        for user in ("reviewer", "editor"):
            client.app.state.store.add_user(user, PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "现有技术合成验收"}))["id"]
        data, base = create_reviewed_base(client, project)
        case = reference(client, project, "case", "Claim 1. Synthetic layering.")[1]
        support = reference(client, project, "support", "Example 1. Synthetic expansion.")[1]
        selected = reference(client, project, "prior", "Example 7. An exact synthetic structure.")[0]
        text = reference(client, project, "prior", "Claim 1. Textual genus.")[0]
        unselected = reference(client, project, "prior", "Example 9. Outside this review.")[0]
        kept = identity(molecule("Fc1nccc(C)c1"))
        first_hit = record_structure(client, project, selected, EXTRA_SMILES, "确认的实施例 7")
        record_structure(client, project, unselected, kept, "本次未指定的结构")

        endpoints = project + "/prior-art"
        # Confirmed Stage 1 base can directly preview prior art
        plan = {"base_revision_id": base, "document_ids": [selected, text]}
        stage1_preview = good(client.post(endpoints + "/preview", json=plan))
        assert {row["document_id"] for row in stage1_preview["before"]} == {selected, text}
        next_version = good(client.post(project + "/revisions", json=layered_rule(data, base, case, support)))
        layered = next_version["revision_id"]
        wait_job(client, project, next_version["job_id"])
        plan["base_revision_id"] = layered
        assert client.post(endpoints + "/preview", json=plan).status_code == 409
        good(client.post(project + f"/revisions/{layered}/review", json={"note": "合成分层稿通过核对。"}))

        original = good(client.post(endpoints + "/preview", json=plan))
        assert {row["document_id"] for row in original["before"]} == {selected, text}
        assert [hit["evidence_id"] for row in original["before"] for hit in row["matches"]] == [first_hit]
        assert all(row["status"] == "manual_required" for row in original["before"] if row["document_id"] == text)
        assert client.post(endpoints + "/preview", json={**plan, "excluded_structures": [kept]}).status_code == 400
        plan["excluded_structures"] = [EXTRA_SMILES]
        equal = good(client.post(endpoints + "/preview", json=plan))
        assert equal["ranges"][1]["relation"] == "equal" and equal["blocked"]
        reason = "依据实施例 7 排除已明确命中的结构，并保留一个优选化合物。"
        body = {"plan": plan, "preview_token": equal["preview_token"], "reason": reason}
        assert client.post(endpoints + "/revisions", json=body).status_code == 409
        empty = good(client.post(endpoints + "/preview", json={**plan, "dependent_structures": {"C2": []}}))
        assert empty["ranges"][1]["relation"] == "empty" and empty["blocked"]
        plan["dependent_structures"] = {"C2": [kept]}
        revised = good(client.post(endpoints + "/preview", json=plan))
        assert not revised["blocked"]
        assert revised["ranges"][1]["structures"] == [kept] and revised["ranges"][1]["relation"] == "subset"
        assert revised["comparison"]["removed"] == [EXTRA_SMILES]
        assert len(revised["comparison"]["retained"]) == 3 and not revised["comparison"]["added"]
        assert all(not row["matches"] for row in revised["after"])

        body["preview_token"] = revised["preview_token"]
        good(client.put(project + "/members", json={"username": "editor", "role": "editor"}))
        login(client, "editor")
        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "0")
        assert client.get(project + "/layering/rules").status_code == 403
        assert client.post(endpoints + "/revisions", json={**body, "preview_token": "0" * 64}).status_code == 409
        record_structure(client, project, selected, "Brc1nccc(CC)c1", "新增的具体证据")
        assert client.post(endpoints + "/revisions", json=body).status_code == 409
        revised = good(client.post(endpoints + "/preview", json=plan))
        body["preview_token"] = revised["preview_token"]
        revision = good(client.post(endpoints + "/revisions", json=body))["revision_id"]
        assert client.post(endpoints + "/revisions", json=body).status_code == 409
        view = project + "/revisions/" + revision
        snapshot = good(client.get(view))
        assert snapshot["revision"]["author"] == good(client.get("/api/me"))["id"]
        assert snapshot["revision"]["reviewed_at"] is None
        assert snapshot["prior_comparison"]["removed"] == [EXTRA_SMILES]
        note = "已复核合成材料中的结构及待人工核查的文字。"
        good(client.post(view + "/review", json={"note": note}))
        assert good(client.get(view))["revision"]["reviewed_by"] == good(client.get("/api/me"))["id"]
        assert client.get(project + "/layering/rules").status_code == 403
        login(client, "reviewer")
        word = Document(io.BytesIO(client.get(view + "/word").content))
        paragraphs = [p.text for p in word.paragraphs]
        assert sum(not shape._inline.docPr.get("descr") for shape in word.inline_shapes) == 1
        assert "在一些实施方案中，R1选自氟或氯。" in paragraphs
        assert "在一些实施方案中，R2选自甲基或乙基。" in paragraphs
        assert "2. 根据权利要求1所述的化合物，其结构如式（I-1）所示。" in paragraphs
        assert any("改前命中 · 确认的实施例 7 · 原件第 1 页" in p for p in paragraphs)
        assert note in paragraphs


def test_stereochemical_ambiguity_requires_review():
    def key(smiles):
        return identity(molecule(smiles))

    known = key("C[C@H](O)F")
    opposite = key("C[C@@H](O)F")
    unspecified = key("CC(O)F")
    result = {"claim_ranges": [{"claim_id": "C1", "structures": [known], "complete": True}]}
    documents = [{"id": "p", "title": "合成构型", "evidence": [
        {"id": "opposite", "page": 1, "label": "反构型", "smiles": opposite},
        {"id": "unknown", "page": 2, "label": "未指定", "smiles": unspecified},
    ]}]
    compared = compare_prior(result, documents)[0]
    assert compared["matches"] == []
    assert compared["status"] == "manual_required"
    assert [(hit["evidence_id"], hit["possible_structures"]) for hit in compared["stereo_review"]] == [("unknown", [known])]
