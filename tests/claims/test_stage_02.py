import io
import json
import os

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from markush import contracts as c
from markush import review
from markush.app import create_app
from markush.chemistry import identity, import_csv, molecule
from markush.deepseek_layering import ProposedLayer, resolve_layers
from markush.export import fragment_definitions, restriction_sentence
from markush.layering import add_layers
from markush.work import calculate, page_sections, range_comparison

from tests.support.workflow import CORE, GROUP, HEADERS, PASSWORD, good, login, pdf, upload, wait_job
from tests.support.stage_02 import EXTRA, EXTRA_SMILES, OBSERVED, create_reviewed_base, layered_rule

CSV = b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n"


def test_page_sections_preserve_long_tail():
    text = "权利要求书\n1. 一种合成吡啶化合物。\n\n实施例 2：合成结构。"
    rows = page_sections(text)
    assert [(kind, label) for kind, label, _ in rows if kind != "description"] == [
        ("claim", "权利要求 1"), ("example", "实施例 2")]
    long = "Claim 7. " + "chain " * 2500 + "distinctivetoken"
    claim_chunks = [row for row in page_sections(long) if row[0] == "claim"]
    assert len(claim_chunks) > 1
    assert "".join(excerpt for _, _, excerpt in claim_chunks) == long


@pytest.mark.parametrize("choices,scope,expected,has_issue", [
    (OBSERVED, "finite", "subset", False),
    (OBSERVED + [EXTRA], "finite", "equal", True),
    ([], "finite", "empty", True),
    (OBSERVED + [["Br[*:1]", "C[*:2]"]], "finite", "outside_parent", True),
    (OBSERVED[:2] + [["Br[*:1]", "C[*:2]"]], "finite", "outside_parent", True),
    (OBSERVED, "open", "partial", True),
])
def test_stage2_dependent_range(choices, scope, expected, has_issue):
    records = import_csv(CSV)
    result = calculate(records, {
        "stage": 2, "scope": scope, "groups": [{**GROUP, "combinations": OBSERVED + [EXTRA]}],
        "claims": [{"id": "C1"}, {"id": "C2", "parent": "C1", "combinations": {"式 I": choices}}],
    }, [], lambda _: None)
    independent, dependent = result["claim_ranges"]
    assert independent["structure_count"] == 4
    expected_structures = {row["key"] for row in records}
    assert set(independent["structures"]) == expected_structures | {EXTRA_SMILES}
    assert dependent["relation"] == expected
    assert bool(result["claim_issues"]) == has_issue
    assert not result["missing_ids"] and len(result["extras"]) == 1
    if expected == "outside_parent":
        assert dependent["outside_parent_smiles"] == [identity(molecule("Brc1nccc(C)c1"))]
        assert result["claim_blockers"]
    if expected == "subset":
        assert set(dependent["structures"]) == expected_structures
        assert dependent["parent_excluded_smiles"] == [EXTRA_SMILES]
    if expected == "empty":
        assert result["claim_blockers"]


def test_equal_size_wrong_independent_set_reports_actual_loss():
    records = import_csv(CSV)
    base = {"stage": 1, "scope": "finite", "groups": [GROUP], "claims": [{"id": "C1"}]}
    before = calculate(records, base, [], lambda _: None)
    changed = {**base, "stage": 2, "groups": [{**GROUP, "combinations": [OBSERVED[0], OBSERVED[2], EXTRA]}]}
    after = calculate(records, changed, [], lambda _: None)
    diff = range_comparison(before, after, records)
    assert before["generated_count"] == after["generated_count"] == 3
    assert after["missing_ids"] == ["2"]
    assert diff["added"] == [EXTRA_SMILES]
    assert diff["removed"] == [records[1]["key"]]
    assert set(diff["retained"]) == {records[0]["key"], records[2]["key"]}


def test_nested_dependent_claim_inherits_parent_combinations():
    records = import_csv(b"no.,SMILES\n1,Fc1nccc(C)c1\n2,Fc1nccc(CC)c1\n3,Clc1nccc(C)c1\n")
    rules = {"stage": 2, "scope": "finite", "groups": [{**GROUP, "combinations": OBSERVED + [EXTRA]}],
             "claims": [{"id":"C1"}, {"id":"C2", "parent":"C1", "combinations":{"式 I": OBSERVED}},
                        {"id":"C3", "parent":"C2"}]}
    result = calculate(records, rules, [], lambda _: None)
    assert result["claim_ranges"][2]["relation"] == "equal"
    assert result["claim_ranges"][2]["structure_count"] == 3
    rules["claims"][2]["combinations"] = {"式 I": [OBSERVED[0]]}
    result = calculate(records, rules, [], lambda _: None)
    assert result["claim_ranges"][2]["relation"] == "subset"
    assert result["claim_ranges"][2]["structure_count"] == 1
    before = calculate(records, {**rules, "stage": 1, "claims": [{"id":"C1"}]}, [], lambda _: None)
    third = range_comparison(before, result, records)["claims"][2]
    assert third["before_claim_id"] == "C2"
    assert third["retained"] == [records[0]["key"]]
    assert third["added"] == [] and len(third["removed"]) == 2


def test_model_layers_use_input_ids_and_require_valid_citations_and_parent_subset():
    rules = {"claims": [{"groups": None}], "groups": [GROUP]}
    evidence = [{"id": "public", "kind": "case"}, {"id": "local", "kind": "support"}]
    first = ProposedLayer(parent=0, group=1, compound_ids=["1", "2"], evidence=[1, 2], reason="氟取代。")
    second = ProposedLayer(parent=1, group=1, compound_ids=["1"], evidence=[2], reason="进一步限定为甲基。")
    layers = resolve_layers(rules, [first, second], evidence)
    assert [layer["parent_layer"] for layer in layers] == [0, 1]
    assert layers[1]["evidence_ids"] == ["local"]
    assert layers[1]["combinations"]["式 I"] == [tuple(sorted(OBSERVED[0]))]
    reference_only = first.model_copy(update={"evidence": [1]})
    assert resolve_layers(rules, [reference_only], evidence[:1])[0]["evidence_ids"] == ["public"]
    equal = second.model_copy(update={"compound_ids": ["1", "2"]})
    nested = second.model_copy(update={"parent": 2})
    assert resolve_layers(rules, [first, equal, nested], evidence) == layers
    for change in ({"compound_ids": ["3"]}, {"evidence": [3]}):
        with pytest.raises(ValueError):
            resolve_layers(rules, [first, second.model_copy(update=change)], evidence)


def test_stage2_pdf_adoption_and_shared_guidance(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("case_owner", PASSWORD)
        app.state.store.add_user("case_reader", PASSWORD)
        login(client, "case_owner")
        owner = "/api/projects/" + good(client.post("/api/projects", json={"name": "案例来源"}))["id"]
        data, base = create_reviewed_base(client, owner)
        # A text claim on page 1 and a scan-equivalent blank page on page 2.
        writer = PdfWriter()
        writer.append(PdfReader(io.BytesIO(pdf("Claim 1. A pyridine layered design."))))
        writer.add_blank_page(width=600, height=800)
        out = io.BytesIO()
        writer.write(out)
        case = good(client.post(owner + "/documents",
                    files={"file": ("two-pages.pdf", out.getvalue(), "application/pdf")},
                    data={"kind": "case", "title": "吡啶合成案例", "tags": "吡啶,pyridine"}))
        case_doc = case["document_id"]
        parsed = wait_job(client, owner, case["job_id"])
        assert parsed["pages"] == 2 and parsed["pages_without_text"] == [2]
        assert client.get(owner + f"/documents/{case_doc}/original").content == out.getvalue()
        case_refs = good(client.get(owner + "/evidence", params={"q": "layered", "kind": "case", "tag": "吡啶"}))
        assert len(case_refs) == 1 and case_refs[0]["page"] == 1 and case_refs[0]["section"] == "claim"
        case_ref = case_refs[0]["id"]
        confirmed = good(client.post(owner + f"/documents/{case_doc}/evidence", json={
            "page": 2, "section": "figure", "label": "式 I", "excerpt": "IP 核对的合成图式", "smiles": "Fc1nccc(C)c1",
        }))
        assert good(client.get(owner + f"/evidence/{confirmed['id']}"))["page"] == 2

        support_doc = upload(client, owner, "support", "Example 1 - support for pyridine and the layered options.")
        support_ref = good(client.get(owner + f"/documents/{support_doc}/evidence"))[0]["id"]
        assert client.put(owner + f"/documents/{support_doc}/share?shared=true").status_code == 400
        assert client.post(owner + "/packets", json={
            "task": "layering", "revision_id": base, "evidence_ids": [support_ref],
        }).status_code == 400
        packet = good(client.post(owner + "/packets", json={
            "task": "layering", "revision_id": base, "evidence_ids": [case_ref, support_ref],
        }))
        assert {e["id"] for e in packet["payload"]["evidence"]} == {case_ref, support_ref}
        suggestions = [
            {"severity": "warning", "text": "本案支持仍需核对。", "evidence_ids": [case_ref], "claim_id": "C1"},
            {"severity": "info", "text": "独立项扩展，从属项保留原三组。", "evidence_ids": [case_ref, support_ref], "claim_id": "C1"},
        ]
        payload = {"packet_id": packet["packet_id"], "source": "human", "suggestions": suggestions}
        outside = {**suggestions[1], "evidence_ids": [confirmed["id"], support_ref]}
        assert client.post(owner + "/opinions", json={**payload, "suggestions": [outside]}).status_code == 400
        gap, advice = good(client.post(owner + "/opinions", json=payload))["ids"]
        rule = layered_rule(data, base, case_ref, support_ref)
        drafted = good(client.post(owner + "/revisions", json=rule))
        result = wait_job(client, owner, drafted["job_id"])
        revision = drafted["revision_id"]
        assert [item["structure_count"] for item in result["claim_ranges"]] == [4, 3]
        adopt = {"status": "accepted", "reason": "核对本案支持后采纳。", "applied_revision_id": revision}
        assert client.patch(owner + f"/opinions/{gap}", json=adopt).status_code == 400
        good(client.patch(owner + f"/opinions/{advice}", json=adopt))
        publish_path = owner + f"/opinions/{advice}/guidance"
        note = {"evidence_id": case_ref, "text": "将实际出现的组合保留在优选从属项。"}
        assert client.post(publish_path, json=note).status_code == 409
        good(client.post(owner + f"/revisions/{revision}/review", json={"note": "核对支持出处与母从范围。"}))
        assert client.post(publish_path, json=note).status_code == 409
        word_response = client.get(owner + f"/revisions/{revision}/word")
        assert word_response.status_code == 200
        word = Document(io.BytesIO(word_response.content))
        assert any("3 个结构 · 母项的真子集" in p.text for p in word.paragraphs)
        assert any(case_ref in p.text for p in word.paragraphs)

        login(client, "case_reader")
        reader = "/api/projects/" + good(client.post("/api/projects", json={"name": "另一申请"}))["id"]
        assert client.get(reader + f"/documents/{case_doc}/original").status_code == 404
        login(client, "case_owner")
        good(client.put(owner + f"/documents/{case_doc}/share?shared=true"))
        good(client.post(publish_path, json=note))
        # An active publication must remain bound to the reviewed application.
        next_draft = good(client.post(owner + "/revisions", json={**rule, "parent_id": revision}))
        wait_job(client, owner, next_draft["job_id"])
        good(client.patch(owner + f"/opinions/{advice}", json=adopt))
        other = {**adopt, "applied_revision_id": next_draft["revision_id"]}
        assert client.patch(owner + f"/opinions/{advice}", json=other).status_code == 409
        assert next(row for row in good(client.get(owner))["opinions"] if row["id"] == advice)["applied_revision"] == revision
        good(client.put(owner + "/members", json={"username": "case_reader", "role": "reviewer"}))
        login(client, "case_reader")
        assert client.post(publish_path, json=note).status_code == 403
        assert client.delete(publish_path).status_code == 403
        assert client.patch(owner + f"/opinions/{advice}", json=adopt).status_code == 403
        for status in ("open", "dismissed"):
            assert client.patch(owner + f"/opinions/{advice}", json={
                "status": status, "reason": "不能借处理意见撤回部门指导。",
            }).status_code == 403
        assert good(client.get(owner + f"/evidence/{case_ref}"))["guidance"][0]["text"] == note["text"]
        with app.state.store.connection(write=True) as db:
            db.execute("DELETE FROM members WHERE project_id=? AND user_id=(SELECT id FROM users WHERE username=?)",
                       (owner.rsplit("/", 1)[1], "case_reader"))
        assert client.get(owner).status_code == 404
        login(client, "case_reader")
        assert client.get(reader + f"/documents/{support_doc}/original").status_code == 404
        found = good(client.get(reader + "/evidence", params={"q": "layered", "kind": "case"}))
        assert [entry["id"] for entry in found] == [case_ref]
        assert found[0]["guidance"][0]["text"] == note["text"]

        reader_data, reader_base = create_reviewed_base(client, reader)
        reader_support = upload(client, reader, "support", "Example 1 - independently supported pyridine.")
        reader_ref = good(client.get(reader + f"/documents/{reader_support}/evidence"))[0]["id"]
        shared = good(client.post(reader + "/revisions", json=layered_rule(reader_data, reader_base, case_ref, reader_ref)))
        wait_job(client, reader, shared["job_id"])

        login(client, "case_owner")
        good(client.delete(publish_path))
        assert good(client.get(owner + f"/evidence/{case_ref}"))["guidance"] == []
        good(client.patch(owner + f"/opinions/{advice}", json=other))
        assert client.post(publish_path, json=note).status_code == 409
        good(client.post(owner + f"/revisions/{next_draft['revision_id']}/review", json={"note": "核对新稿。"}))
        good(client.post(publish_path, json=note))
        with app.state.store.connection() as db:
            assert db.execute("SELECT revision_id FROM case_guidance WHERE opinion_id=? AND withdrawn=0",
                              (advice,)).fetchone()[0] == next_draft["revision_id"]
        good(client.delete(publish_path))
        good(client.put(owner + f"/documents/{case_doc}/share?shared=false"))
        login(client, "case_reader")
        assert client.get(reader + f"/documents/{case_doc}/original").status_code == 404
        snapshot = good(client.get(reader + "/revisions/" + shared["revision_id"]))
        assert snapshot["references"][0]["id"] == case_ref and "excerpt" not in snapshot["references"][0]
        assert client.post(reader + f"/revisions/{shared['revision_id']}/review",
                           json={"note": "核对引用"}).status_code == 404


@pytest.mark.parametrize("mode", ["rules", "regeneralize"])
@pytest.mark.parametrize("change", ["demote", "disable", "unrelated"])
def test_global_rule_read_rechecks_layering_after_file_access(tmp_path, monkeypatch, mode, change):
    from markush.claims import layering

    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", lambda *_: {"suggestions": []})
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        actor = store.add_user("owner", PASSWORD, admin=True)
        login(client, "owner")
        project = good(client.post("/api/projects", json={"name": "规则读取"}))["id"]
        root = "/api/projects/" + project
        endpoint = root + "/layering/rules"
        if mode == "regeneralize":
            _, base = create_reviewed_base(client, root)
            upload(client, root, "case", "Claim 1. A pyridine compound with layered dependent claims.")
            opinion, = good(client.post(root + "/layering/upper", json={"revision_id": base}))["ids"]
            endpoint = root + "/layering/upper/" + opinion + "/regeneralize"
        load = layering.read_rule_state
        changed = []

        def update(connection):
            if not changed:
                with store.connection(write=True) as db:
                    if change == "demote":
                        db.execute("UPDATE users SET admin=0 WHERE id=?", (actor,))
                    elif change == "disable":
                        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "0")
                    else:
                        db.execute("UPDATE projects SET name='unrelated' WHERE id=?", (project,))
                    config, _ = load(db)
                    config["l3_rules"][0]["name"] = "ruleafterchange"
                    publication = layering.audit(db, project, actor, layering.RULE_PUBLICATION, "custom")
                    layering.write_rule_state(db, config, publication)
                changed.append(True)
            return load(connection)

        monkeypatch.setattr(layering, "read_rule_state", update)
        response = client.get(endpoint) if mode == "rules" else client.post(endpoint, json={})
        assert changed == [True]
        if change == "unrelated":
            assert response.status_code == 200 and "ruleafterchange" in response.text
        else:
            assert response.status_code == 403 and "ruleafterchange" not in response.text


@pytest.mark.parametrize("change,expected", [("unshare", 409), ("member", 404), ("layering", 403), ("other", 200)])
def test_upper_export_checks_access_and_shared_references_after_render(tmp_path, monkeypatch, change, expected):
    from markush.claims import layering

    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
    monkeypatch.setattr(review, "request_suggestions", lambda *_: {"suggestions": []})
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        store.add_user("owner", PASSWORD)
        actor = store.add_user("peer", PASSWORD)
        login(client, "owner")
        source = "/api/projects/" + good(client.post("/api/projects", json={"name": "案例来源"}))["id"]
        doc = upload(client, source, "case", "Claim 1. A pyridine compound with layered dependent claims.")
        good(client.put(source + f"/documents/{doc}/share?shared=true"))
        project = good(client.post("/api/projects", json={"name": "上位稿"}))["id"]
        root = "/api/projects/" + project
        _, base = create_reviewed_base(client, root)
        good(client.put(root + "/members", json={"username": "peer", "role": "editor"}))
        login(client, "peer")
        result = good(client.post(root + "/layering/upper", json={"revision_id": base}))
        opinion, = result["ids"]
        route = root + "/layering/upper/" + opinion
        assert good(client.get(route))["references"][0]["document_id"] == doc
        render = layering.render_word
        rendered = []

        def change_after_render(*args, **kwargs):
            data, kind = render(*args, **kwargs)
            assert data.startswith(b"PK")
            rendered.append(True)
            with store.connection(write=True) as db:
                if change == "unshare":
                    db.execute("UPDATE documents SET shared=0 WHERE id=?", (doc,))
                elif change == "member":
                    db.execute("DELETE FROM members WHERE project_id=? AND user_id=?", (project, actor))
                elif change == "layering":
                    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "0")
                else:
                    db.execute("UPDATE projects SET name='无关改动' WHERE id<>?", (project,))
            return data, kind

        monkeypatch.setattr(layering, "render_word", change_after_render)
        response = client.get(route + "/word")
        assert rendered == [True] and response.status_code == expected
        assert response.content.startswith(b"PK") == (expected == 200)
        with store.connection() as db:
            count = db.execute("SELECT count(*) FROM audit WHERE action='upper_layering.export' AND target=? AND user_id=?",
                               (opinion, actor)).fetchone()[0]
            assert count == int(expected == 200)


def test_structured_suggestion_save_is_review_only_and_version_bound(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        app.state.store.add_user("editor", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "三分子合成分层"}))["id"]
        _, base = create_reviewed_base(client, project)
        ref_ids = []
        for kind in ("case", "support"):
            doc = upload(client, project, kind, "Example 1 - synthetic")
            ref_ids.append(good(client.get(project + f"/documents/{doc}/evidence"))[0]["id"])
        packet = good(client.post(project + "/packets", json={
            "task": "layering", "revision_id": base, "evidence_ids": ref_ids,
        }))
        suggestion = {"severity": "info", "claim_id": "C1", "text": "新增氯、乙基组合，保留优选从属项。",
                      "evidence_ids": ref_ids,
                      "layering": {"edits": [{"group": "式 I", "add": [EXTRA]}], "observed_dependent": True}}
        gap = {**suggestion, "layering": {**suggestion["layering"], "review_gap": "支持材料未给出新增组合。"}}
        wrong = {**suggestion, "layering": {"edits": [{"group": "式 I", "add": [EXTRA], "remove": [OBSERVED[1]]}]}}
        ids = good(client.post(project + "/opinions", json={
            "packet_id": packet["packet_id"], "source": "human", "suggestions": [suggestion, gap, wrong],
        }))["ids"]
        url, gap_url, wrong_url = [project + "/layering/" + identifier for identifier in ids]
        reason = {"reason": "核对原件支持和有限结构。"}
        assert good(client.get(gap_url + "/preview"))["gaps"] == ["支持材料未给出新增组合。"]
        assert client.post(gap_url + "/apply", json=reason).status_code == 409
        failed = good(client.get(wrong_url + "/preview"))
        assert failed["comparison"]["added"] == [EXTRA_SMILES]
        assert failed["comparison"]["removed"] == [import_csv(CSV)[1]["key"]]
        assert "漏覆盖基础编号 2" in " ".join(failed["gaps"])
        assert client.post(wrong_url + "/apply", json=reason).status_code == 409
        good(client.put(project + "/members", json={"username": "editor", "role": "editor"}))
        login(client, "editor")
        shown = good(client.get(url + "/preview"))
        assert shown["gaps"] == []
        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "0")
        assert client.post(url + "/apply", json=reason).status_code == 403
        resolve = project + "/opinions/" + ids[1]
        assert client.patch(resolve, json={**reason, "status": "dismissed"}).status_code == 403
        monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
        good(client.patch(resolve, json={**reason, "status": "dismissed"}))
        editor_id = good(client.get("/api/me"))["id"]
        saved = good(client.post(url + "/apply", json=reason, headers={"X-Markush-Preview": shown["preview_token"]}))
        login(client, "reviewer")
        assert client.post(url + "/apply", json=reason).status_code == 409
        data = good(client.get(project))
        assert data["project"]["head_id"] == saved["revision_id"]
        assert next(row for row in data["opinions"] if row["id"] == ids[0])["status"] == "accepted"
        assert next(row for row in data["opinions"] if row["id"] == ids[0])["resolved_by"] == editor_id
        assert next(row for row in data["opinions"] if row["id"] == ids[1])["resolved_by"] == editor_id
        version = good(client.get(project + "/revisions/" + saved["revision_id"]))
        assert version["revision"]["author"] == editor_id
        assert version["revision"]["reviewed_at"] is None
        assert version["layering_comparison"]["claims"][0]["added"] == [EXTRA_SMILES]
        assert version["job"]["result"]["claim_ranges"][1]["parent_excluded_smiles"] == [EXTRA_SMILES]
        # A different opinion's saved draft must never stand in for a failed trial.
        valid = project + "/opinions/" + ids[0]
        invalid = project + "/opinions/" + ids[2]
        adopt = {**reason, "status": "accepted", "applied_revision_id": saved["revision_id"]}
        good(client.patch(valid, json=adopt))
        good(client.patch(valid, json={**reason, "status": "dismissed"}))
        good(client.patch(valid, json=adopt))
        for status in ("dismissed", "open"):
            good(client.patch(invalid, json={**adopt, "status": status}))
            assert client.patch(invalid, json=adopt).status_code == 409
            item = next(row for row in good(client.get(project))["opinions"] if row["id"] == ids[2])
            assert item["status"] == status and item["applied_revision"] is None
        # Existing databases can contain the same misbinding. Verify the original
        # server-side application even when the old opinion row already points to it.
        good(client.post(project + f"/revisions/{saved['revision_id']}/review", json={"note": "已核对案例与本案支持。"}))
        case = good(client.get(project + "/evidence/" + ref_ids[0]))["document_id"]
        good(client.put(project + f"/documents/{case}/share?shared=true"))
        with app.state.store.connection(write=True) as db:
            db.execute("UPDATE opinions SET status='accepted',applied_revision=? WHERE id=?", (saved["revision_id"], ids[2]))
        assert client.patch(invalid, json=adopt).status_code == 409
        note = {"evidence_id": ref_ids[0], "text": "核实组合覆盖后再采用。"}
        assert client.post(invalid + "/guidance", json=note).status_code == 409
        assert good(client.get(project + "/evidence/" + ref_ids[0]))["guidance"] == []
        good(client.post(valid + "/guidance", json=note))


def test_deleted_guidance_source_cannot_publish_through_an_active_case(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("owner", PASSWORD)
        login(client, "owner")
        source = "/api/projects/" + good(client.post("/api/projects", json={"name": "共享案例"}))["id"]
        case = upload(client, source, "case", "Claim 1. Reference.")
        ref = good(client.get(source + f"/documents/{case}/evidence"))[0]["id"]
        good(client.put(source + f"/documents/{case}/share?shared=true"))
        project = good(client.post("/api/projects", json={"name": "指导来源"}))["id"]
        root = "/api/projects/" + project
        data, base = create_reviewed_base(client, root)
        support = upload(client, root, "support", "Example 1. Example support.")
        local = good(client.get(root + f"/documents/{support}/evidence"))[0]["id"]
        packet = good(client.post(root + "/packets", json={
            "task": "layering", "revision_id": base, "evidence_ids": [ref, local],
        }))
        opinion, = good(client.post(root + "/opinions", json={
            "packet_id": packet["packet_id"], "source": "human",
            "suggestions": [{"severity": "info", "text": "合成意见", "claim_id": "C1", "evidence_ids": [ref, local]}],
        }))["ids"]
        saved = good(client.post(root + "/revisions", json=layered_rule(data, base, ref, local)))
        wait_job(client, root, saved["job_id"])
        good(client.patch(root + "/opinions/" + opinion, json={
            "status": "accepted", "reason": "已核对", "applied_revision_id": saved["revision_id"],
        }))
        good(client.post(root + "/revisions/" + saved["revision_id"] + "/review", json={"note": "已核对依据。"}))
        good(client.post(root + "/opinions/" + opinion + "/guidance", json={"evidence_id": ref, "text": "合成指导。"}))
        url = source + "/evidence/" + ref
        assert good(client.get(url))["guidance"][0]["text"] == "合成指导。"
        with app.state.store.connection(write=True) as db:
            db.execute("UPDATE projects SET deleted_at=1 WHERE id=?", (project,))
        assert good(client.get(url))["guidance"] == []


def test_reference_only_can_save_observed_layers_but_blocks_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "参考案例分层"}))["id"]
        _, base = create_reviewed_base(client, project)
        doc = upload(client, project, "case", "Claim 1. Dependent claim structure.")
        ref = good(client.get(project + f"/documents/{doc}/evidence"))[0]["id"]
        packet = good(client.post(project + "/packets", json={"task": "layering", "revision_id": base,
                                                               "evidence_ids": [ref]}))
        suggestion = {"severity": "info", "text": "已观察结构分层。", "claim_id": "C1", "evidence_ids": [ref],
                      "layering": {"layers": [{"parent_layer": 0, "restrict": {"R1": ["F[*:1]"]},
                                               "text": "限定为观察到的氟取代结构。", "evidence_ids": [ref]}]}}
        expansion = {**suggestion, "layering": {"edits": [{"group": "式 I", "add": [EXTRA]}]}}
        with app.state.store.connection() as db:
            checksum = db.execute("SELECT sha256 FROM documents WHERE id=?", (doc,)).fetchone()[0]
        monkeypatch.setattr(review, "approved_documents", lambda *_: {"case": checksum})

        def generate(_batch, _rules, refs, hashes, _root):
            assert [row["id"] for row in refs] == [ref]
            assert hashes == {doc: checksum}
            return suggestion

        monkeypatch.setattr(review, "generate_deepseek_layering", generate)
        narrow, = good(client.post(project + "/layering/generate", json={"task": "layering", "revision_id": base}))["ids"]
        wide, = good(client.post(project + "/opinions", json={"packet_id": packet["packet_id"], "source": "human",
                                                              "suggestions": [expansion]}))["ids"]
        endpoint = project + "/layering/"
        reason = {"reason": "核对了基础组合范围。"}
        assert "缺本案支持页" in good(client.get(endpoint + wide + "/preview"))["gaps"][0]
        assert client.post(endpoint + wide + "/apply", json=reason).status_code == 409
        shown = good(client.get(endpoint + narrow + "/preview"))
        assert shown["gaps"] == []
        saved = good(client.post(endpoint + narrow + "/apply", json=reason,
                                 headers={"X-Markush-Preview": shown["preview_token"]}))
        version = project + "/revisions/" + saved["revision_id"]
        snapshot = good(client.get(version))
        assert snapshot["revision"]["data"]["support_evidence_ids"] == []
        assert [row["structure_count"] for row in snapshot["job"]["result"]["claim_ranges"]] == [3, 2]
        good(client.post(version + "/review", json={}))


def test_open_word_identifies_the_checked_structures_and_free_text(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    with TestClient(create_app(tmp_path / "data"), headers=HEADERS) as client:
        client.app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "开放限定"}))["id"]
        base_rule, base = create_reviewed_base(client, project)
        refs = []
        for kind in ("case", "support"):
            doc = upload(client, project, kind, "Example 1 - synthetic")
            refs.append(good(client.get(project + f"/documents/{doc}/evidence"))[0]["id"])
        rule = layered_rule(base_rule, base, *refs)
        rule["scope"] = "open"
        rule["claims"][1]["text"] = "所述化合物还满足另行说明的用途限定。"
        created = good(client.post(project + "/revisions", json=rule))
        result = wait_job(client, project, created["job_id"])
        assert result["claim_ranges"][1]["relation"] == "partial"
        assert not result["claim_blockers"]
        version = project + "/revisions/" + created["revision_id"]
        file = Document(io.BytesIO(client.get(version + "/word").content))
        assert any("仅核算列明的通式及整组取代基组合" in p.text for p in file.paragraphs)
        assert any(rule["claims"][1]["text"] in p.text for p in file.paragraphs)
        comparison = good(client.get(version))["layering_comparison"]
        assert not comparison["complete"] and comparison["added"] == [EXTRA_SMILES]


def test_site_restriction_layer_keeps_parent_combinations_only():
    records = import_csv(CSV)
    rules = {"batch_id": "batch", "stage": 2, "title": "分层稿", "scope": "finite",
             "groups": [{**GROUP, "combinations": OBSERVED + [EXTRA]}], "claims": [c.Claim(id="C1").model_dump()]}
    refs = [{"id": "reference"}]
    notes = add_layers(rules, rules["claims"][0], [{
        "parent_layer": 0, "restrict": {"R1": ["F[*:1]"]}, "text": "限定为氟代。", "evidence_ids": ["reference"],
    }], refs)
    dependent = rules["claims"][1]
    assert dependent["combinations"] == {"式 I": [OBSERVED[0], OBSERVED[1]]}
    assert notes == [{"claim_id": dependent["id"], "text": "限定为氟代。", "evidence_ids": ["reference"]}]
    result = calculate(records, rules, [], lambda _: None)
    assert result["claim_ranges"][1]["structure_count"] == 2
    assert result["claim_ranges"][1]["relation"] == "subset"
    assert sorted(result["claim_ranges"][1]["parent_excluded_smiles"]) == sorted(
        [EXTRA_SMILES, records[2]["key"]])

    outside = {"groups": [{**GROUP, "combinations": OBSERVED}], "claims": [c.Claim(id="C1").model_dump()]}
    with pytest.raises(ValueError, match="不在直接母项"):
        add_layers(outside, outside["claims"][0], [{
            "parent_layer": 0, "restrict": {"R1": ["Br[*:1]"]}, "text": "无依据。", "evidence_ids": ["reference"],
        }], refs)

    bivalent = {"groups": [{"name": "式 II", "core": "[*:1]c1ccc([*:2])c1",
                            "assignments": {"1": ["FC[*:1]c1ccccc1[*:2]"]},
                            "combinations": [["FC[*:1]c1ccccc1[*:2]"]]}],
                "claims": [c.Claim(id="C1").model_dump()]}
    with pytest.raises(ValueError, match="双价"):
        add_layers(bivalent, bivalent["claims"][0], [{
            "parent_layer": 0, "restrict": {"R1": ["FC[*:1]c1ccccc1[*:2]"]}, "text": "无依据。",
            "evidence_ids": ["reference"],
        }], refs)


def test_dependent_layer_accepts_one_restriction_style():
    with pytest.raises(ValueError):
        c.DependentLayer(parent_layer=0, text="同时给出两种限定。", evidence_ids=["reference"],
                         combinations={"式 I": [["F[*:1]"]]}, restrict={"R1": ["F[*:1]"]})
    with pytest.raises(ValueError):
        c.DependentLayer(parent_layer=0, text="没有限定。", evidence_ids=["reference"])
    layer = c.DependentLayer(parent_layer=0, text="按位点。", evidence_ids=["reference"], restrict={"R1": ["F[*:1]"]})
    assert layer.combinations == {} and layer.restrict == {"R1": ["F[*:1]"]}


def test_dependent_claim_reads_as_site_restriction_of_parent():
    parent = {"name": "式 I", "core": CORE,
              "assignments": {"1": ["F[*:1]", "C[*:2]"], "2": ["Cl[*:1]", "CC[*:2]"]},
              "combinations": [["F[*:1]", "C[*:2]"], ["F[*:1]", "CC[*:2]"],
                               ["Cl[*:1]", "C[*:2]"], ["Cl[*:1]", "CC[*:2]"]]}
    child = {**parent, "combinations": [["F[*:1]", "C[*:2]"], ["F[*:1]", "CC[*:2]"]]}
    fragments, _ = fragment_definitions(child["combinations"])
    assert restriction_sentence(child, parent, 1, fragments) == "其中，R1为氟，其余限定沿用权利要求 1。"
    assert restriction_sentence(parent, parent, 1, fragments) is None
    crossed = {**parent, "combinations": [["F[*:1]", "C[*:2]"], ["Cl[*:1]", "CC[*:2]"]]}
    crossed_fragments, _ = fragment_definitions(crossed["combinations"])
    assert restriction_sentence(crossed, parent, 1, crossed_fragments) is None


def test_layered_word_lists_each_site_for_the_dependent_claim(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    with TestClient(create_app(tmp_path / "data"), headers=HEADERS) as client:
        client.app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "位点限定稿"}))["id"]
        data, base = create_reviewed_base(client, project)
        refs = []
        for kind in ("case", "support"):
            document = upload(client, project, kind, "Example 1 - synthetic")
            refs.append(good(client.get(project + f"/documents/{document}/evidence"))[0]["id"])
        rule = layered_rule(data, base, *refs)
        rule["claims"][1]["combinations"] = {"式 I": OBSERVED[:2]}
        created = good(client.post(project + "/revisions", json=rule))
        result = wait_job(client, project, created["job_id"])
        assert [item["structure_count"] for item in result["claim_ranges"]] == [4, 2]
        path = project + "/revisions/" + created["revision_id"]
        draft = good(client.get(path))["layering_draft"]
        assert draft["text_audit"]["ok"]
        file = Document(io.BytesIO(client.get(path + "/word").content))
        paragraphs = [paragraph.text for paragraph in file.paragraphs]
        child_heading = "2. 根据权利要求1所述的化合物，其结构如式（I-1）所示。"
        child = file.paragraphs[paragraphs.index(child_heading):paragraphs.index("分层修改与结构核对记录")]
        child_definitions = [p for p in child if p.text.startswith("在一些实施方案中，")]
        assert [p.text for p in child_definitions] == [
            "在一些实施方案中，R1选自氟。", "在一些实施方案中，R2选自甲基或乙基。",
        ]
        assert not any(p._p.xpath(".//w:drawing") for p in child_definitions)
        assert any("或其药学上可接受的盐、立体异构体" in paragraph for paragraph in paragraphs)


def test_auto_layering_picks_evidence_and_creates_one_draft(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "一键分层"}))["id"]
        _, base = create_reviewed_base(client, project)
        upload(client, project, "case", "Claim 1. A pyridine compound with layered dependent claims.")
        upload(client, project, "support", "Example 1 - support for the pyridine series.")
        packet = good(client.post(project + "/packets", json={"task": "layering", "revision_id": base}))
        assert packet["auto_evidence_ids"]
        assert packet["payload"]["rule_groups"][0]["sites"]["R1"]
        assert {row["kind"] for row in packet["payload"]["evidence"]} == {"case", "support"}
        assert client.post(project + "/layering/auto", json={"task": "layering", "revision_id": base}).status_code == 409
        monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
        monkeypatch.setattr(review, "request_suggestions", lambda prompt, root: {"suggestions": [
            {"severity": "info", "text": "按参考案例的写法分层。", "claim_id": "C1"}]})
        created = good(client.post(project + "/layering/auto", json={"task": "layering", "revision_id": base}))
        assert len(created["ids"]) == 1 and created["evidence_ids"]
        assert good(client.get(project))["opinions"][0]["source"] in {"workbuddy_api", "program"}


def test_case_preview_checks_exact_values_and_visible_documents(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "案例预览"}))["id"]
        other = "/api/projects/" + good(client.post("/api/projects", json={"name": "独立项目"}))["id"]
        _, base = create_reviewed_base(client, project)
        case = upload(client, project, "case", "1. A compound, wherein X1 is N or CH. "
                      "2. A compound of claim 1, wherein X1 is N. "
                      "3. A compound of claim 1, wherein X1 is CH. "
                      "4. A compound of claim 1, wherein X1 is N, and/or O.")
        upload(client, project, "support", "4. A compound of claim 1, wherein X1 is N.")
        shared = upload(client, other, "case", "8. The compound according toclaim 1, wherein X1is N.")
        endpoint = project + "/layering/case-preview"

        def preview(guidance):
            return good(client.post(endpoint, json={"revision_id": base, "guidance": guidance}))

        def labels(result):
            return [(item["document_id"], item["label"], item["page"]) for item in result["matches"]]

        assert preview("")["mode"] == "default"
        assert labels(preview("找 X1 固定成 N 的从属项")) == [(case, "权利要求 2", 1)]
        assert labels(preview("找 X1 固定成 CH 的从属项")) == [(case, "权利要求 3", 1)]
        assert preview("找 X1 固定成 O 的从属项")["matches"] == []
        assert preview("找 X1 固定成 N 或 CH 的从属项")["mode"] == "clarify"
        good(client.put(other + f"/documents/{shared}/share?shared=true"))
        assert set(labels(preview("找 X1=N 的从属项"))) == {
            (case, "权利要求 2", 1), (shared, "权利要求 8", 1),
        }
        assert good(client.get(project))["opinions"] == []
        with app.state.store.connection() as db:
            assert db.execute("SELECT COUNT(*) FROM packets").fetchone()[0] == 0


def test_auto_layering_builds_a_program_draft_when_the_model_has_no_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "程序兜底"}))["id"]
        _, base = create_reviewed_base(client, project)
        upload(client, project, "case", "Claim 1. A pyridine compound with layered dependent claims.")
        monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: True)
        monkeypatch.setattr(review, "request_suggestions", lambda prompt, root: {"suggestions": [
            {"severity": "info", "text": "本次仅能给出写法建议。", "claim_id": "C1",
             "layering": {"review_gap": "参考案例没有给出可映射的位点取值。"}}]})
        created = good(client.post(project + "/layering/auto", json={"task": "layering", "revision_id": base}))
        opinion = good(client.get(project))["opinions"][0]
        assert opinion["source"] == "program"
        assert opinion["body"]["fallback"] == {
            "model": None,
            "notes": ["参考案例没有给出可映射的位点取值。", "本次仅能给出写法建议。"],
        }
        assert "位点与本案不对应" not in opinion["body"]["text"]
        assert all(layer["evidence_ids"] == [] for layer in opinion["body"]["layering"]["layers"])
        preview = good(client.get(project + "/layering/" + created["ids"][0] + "/preview"))
        assert preview["gaps"] == []
        assert len(preview["result"]["claim_ranges"]) >= 2
        assert preview["comparison"]["claims"]


def test_duplicate_pdf_is_skipped_and_reports_the_existing_document(tmp_path):
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "重复材料"}))["id"]
        body = {"kind": "case", "title": "参考案例"}
        first = good(client.post(project + "/documents", data=body, files={
            "file": ("a.pdf", pdf("Claim 1. Duplicate detection."), "application/pdf")}))
        second = good(client.post(project + "/documents", data={**body, "title": "参考案例（重传）"}, files={
            "file": ("b.pdf", pdf("Claim 1. Duplicate detection."), "application/pdf")}))
        assert second["duplicate"] is True
        assert second["document_id"] == first["document_id"]
        assert len(good(client.get(project))["documents"]) == 1


def test_same_pdf_in_another_project_reuses_the_stored_file(tmp_path):
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        for name in ("owner_a", "owner_b", "owner_c"):
            app.state.store.add_user(name, PASSWORD)
        login(client, "owner_a")
        first = "/api/projects/" + good(client.post("/api/projects", json={"name": "甲"}))["id"]
        document_a = upload(client, first, "case", "Claim 1. A shared reference patent.")
        good(client.post(first + f"/documents/{document_a}/evidence", json={
            "page": 1, "section": "figure", "label": "式 I", "excerpt": "IP 核对的图式",
            "smiles": "Fc1nccc(C)c1"}))
        rows_a = good(client.get(first + f"/documents/{document_a}/evidence"))
        manual_smiles = next(row["smiles"] for row in rows_a if row["text_source"] == "manual")
        text_rows = [row for row in rows_a if row["text_source"] != "manual"]
        login(client, "owner_b")
        second = "/api/projects/" + good(client.post("/api/projects", json={"name": "乙"}))["id"]
        response = good(client.post(second + "/documents", data={"kind": "case", "title": "同一份参考"},
                                    files={"file": ("same.pdf", pdf("Claim 1. A shared reference patent."),
                                                    "application/pdf")}))
        assert response.get("reused") is True and "job_id" not in response
        evidence_b = good(client.get(second + f"/documents/{response['document_id']}/evidence"))
        assert [(row["page"], row["section"], row["excerpt"]) for row in evidence_b] == \
               [(row["page"], row["section"], row["excerpt"]) for row in text_rows]
        assert all(row["smiles"] is None for row in evidence_b)
        originals = tmp_path / "data" / "originals"
        assert os.stat(originals / (document_a + ".pdf")).st_ino == \
               os.stat(originals / (response["document_id"] + ".pdf")).st_ino

        login(client, "owner_a")
        good(client.put(first + f"/documents/{document_a}/share?shared=true"))
        login(client, "owner_c")
        third = "/api/projects/" + good(client.post("/api/projects", json={"name": "丙"}))["id"]
        shared = good(client.post(third + "/documents", data={"kind": "case", "title": "共享参考"},
                                  files={"file": ("same.pdf", pdf("Claim 1. A shared reference patent."),
                                                  "application/pdf")}))
        evidence_c = good(client.get(third + f"/documents/{shared['document_id']}/evidence"))
        assert any(row["smiles"] == manual_smiles for row in evidence_c)
        with app.state.store.connection() as db:
            assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == 3


def test_layered_word_records_the_generation_model(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "模型记录稿"}))["id"]
        data, base = create_reviewed_base(client, project)
        refs = []
        for kind in ("case", "support"):
            document = upload(client, project, kind, "Example 1 - synthetic")
            refs.append(good(client.get(project + f"/documents/{document}/evidence"))[0]["id"])
        rule = layered_rule(data, base, *refs)
        created = good(client.post(project + "/revisions", json=rule))
        wait_job(client, project, created["job_id"])
        with app.state.store.connection(write=True) as db:
            row = db.execute("SELECT data FROM revisions WHERE id=?", (created["revision_id"],)).fetchone()
            stored = json.loads(row["data"])
            stored["layering_application"] = {"opinion_id": "opinion", "text": "按参考案例分层。",
                                              "claim_id": "C1", "site": "R1", "source": "workbuddy_sdk",
                                              "model": "glm-5.3", "layers": []}
            db.execute("UPDATE revisions SET data=? WHERE id=?",
                       (json.dumps(stored, ensure_ascii=False, separators=(",", ":")), created["revision_id"]))
        file = Document(io.BytesIO(client.get(project + "/revisions/" + created["revision_id"] + "/word").content))
        assert any("生成模型 glm-5.3" in paragraph.text for paragraph in file.paragraphs)


def test_auto_layering_falls_back_to_the_sdk_key(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "SDK 分层"}))["id"]
        _, base = create_reviewed_base(client, project)
        upload(client, project, "case", "Claim 1. A pyridine compound with layered dependent claims.")
        monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: False)
        monkeypatch.setattr(review.workbuddy_sdk, "available", lambda: True)
        monkeypatch.setattr(review.workbuddy_sdk, "complete", lambda prompt, **_: (
            '{"suggestions":[{"severity":"info","text":"按参考案例分层。","claim_id":"C1"}]}', {}))
        created = good(client.post(project + "/layering/auto", json={"task": "layering", "revision_id": base}))
        assert len(created["ids"]) == 1


def test_layering_model_catalog_and_resolution():
    from markush import layering_models
    from fastapi import HTTPException

    assert layering_models.allowed(layering_models.DEFAULT_MODEL)
    assert len(layering_models.options()) >= 10
    assert review.resolve_layering_model("workbuddy_sdk", None) == layering_models.DEFAULT_MODEL
    assert review.resolve_layering_model("workbuddy_sdk", "glm-5.3") == "glm-5.3"
    with pytest.raises(HTTPException) as error:
        review.resolve_layering_model("workbuddy_sdk", "not-a-model")
    assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        review.resolve_layering_model("workbuddy_api", "glm-5.3")
    assert error.value.status_code == 400


def test_auto_layering_uses_the_selected_workbuddy_model(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path / "data")
    with TestClient(app, headers=HEADERS) as client:
        app.state.store.add_user("reviewer", PASSWORD)
        login(client, "reviewer")
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "模型选择"}))["id"]
        _, base = create_reviewed_base(client, project)
        document = upload(client, project, "case", "Claim 1. A pyridine compound with layered dependent claims.")
        reference = good(client.get(project + f"/documents/{document}/evidence"))[0]["id"]
        monkeypatch.setattr(review, "workbuddy_api_available", lambda *_: False)
        monkeypatch.setattr("markush.routes.workbuddy_api_available", lambda *_: False)
        monkeypatch.setattr(review.workbuddy_sdk, "available", lambda: True)
        seen = {}
        guidance = "请重点解释 R1 的从属项，并引用英文原件。"

        def complete(prompt, **options):
            seen["model"] = options.get("model")
            seen["question"] = json.loads(prompt.split("\n", 1)[1])["question"]
            suggestion = {"severity": "info", "text": "按参考案例分层。", "claim_id": "C1",
                          "evidence_ids": [reference],
                          "layering": {"layers": [{"parent_layer": 0, "restrict": {"R1": ["F[*:1]"]},
                                                   "text": "限定为氟代。", "evidence_ids": [reference]}]}}
            return json.dumps({"suggestions": [suggestion]}, ensure_ascii=False), {"model": options.get("model")}

        monkeypatch.setattr(review.workbuddy_sdk, "complete", complete)
        detail = good(client.get(project))
        assert detail["layering_provider"] == "workbuddy_sdk"
        assert any(row["id"] == "glm-5.3" for row in detail["layering_models"])
        created = good(client.post(project + "/layering/auto", json={
            "task": "layering", "revision_id": base, "model": "glm-5.3", "question": guidance}))
        assert seen["model"] == "glm-5.3"
        assert seen["question"] == guidance
        opinion = next(row for row in good(client.get(project))["opinions"] if row["id"] == created["ids"][0])
        assert opinion["source"] == "workbuddy_sdk"
        assert opinion["body"]["model"] == "glm-5.3"
        rejected = client.post(project + "/layering/auto", json={
            "task": "layering", "revision_id": base, "model": "not-a-model"})
        assert rejected.status_code == 400


def test_workbuddy_sdk_sends_the_requested_model(monkeypatch):
    from markush import workbuddy_sdk

    captured = {}

    class Reply:
        returncode = 0
        stdout = '{"model":"glm-5.3","output":"{\\"ok\\":true}"}'

    def fake_run(*args, **kwargs):
        captured.update(json.loads(kwargs["input"]))
        return Reply()

    monkeypatch.setenv("WORKBUDDY_API_KEY", "test-key")
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk.subprocess, "run", fake_run)
    monkeypatch.delenv("MARKUSH_LOCAL_ONLY", raising=False)  # subprocess is stubbed above
    output, metadata = workbuddy_sdk.complete("prompt", model="glm-5.3")
    assert captured["model"] == "glm-5.3"
    assert metadata["model"] == "glm-5.3"
    assert output == '{"ok":true}'
