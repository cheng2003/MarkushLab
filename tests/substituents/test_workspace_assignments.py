"""Synthetic pending assignments must survive saving and partial confirmation."""
import json

import pytest

from tests.support.workspace_review import apply, save_first
from tests.support import workspace_v2
from tests.support.workspace_v2 import post
from tests.support.workspace_assignments import setup

lab = workspace_v2.lab


def test_compare_partial_confirm_reopen_and_lock(lab):
    client, root, _ = lab
    base, target = setup(client, root)
    url = base+"/workspace/assignments"
    packet = post(client, url, json=target)
    a, b = packet["choices"]
    assert a["id"] != b["id"]
    one, two = a["rows"]
    assert [one["id"], two["id"]] == ["03", "04"]
    assert len(one["terms"]) == 2
    body = dict(**target, action=a["id"], lock=True, lines=[one["line"]])
    for update in [dict(action="a"*64), dict(lines=[two["line"]]), dict(lines=body["lines"]*2),
                   dict(lines=[one["line"], 9999]), dict(parts=["O"]), dict(group="other")]:
        status = client.post(url+"/preview", json={**body, **update}).status_code
        if "lines" in update:
            assert status == 400
        else:
            assert status in (409, 422)
    preview = post(client, url+"/preview", json=body)
    assert preview["strict"]["applied_ids"] == ["03"] and not preview["strict"]["lost"]
    post(client, root+"/previews/discard", json={"preview_id": preview["preview_id"]})
    assert post(client, url, json=target) == packet
    new = root+"/revisions/"+apply(client, base, post(client, url+"/preview", json=body))
    view = client.get(new+"/workspace/variables").json()
    assert view["rows"][2]["locked"] and view["rows"][2]["rebuilt"]
    assert [r["status"] for r in view["rows"][3:]] == ["ambiguous", "unassigned", "invalid"]
    assert client.post(url+"/preview", json=body).status_code == 409
    url = new+"/workspace/assignments"
    assert client.post(url, json=target).status_code == 409
    target["line"] = two["line"]
    next_action = post(client, url, json=target)["choices"][0]
    body.update(target, lines=[two["line"]])
    assert client.post(url+"/preview", json=body).status_code == 409
    body.update(action=next_action["id"])
    end = root+"/revisions/"+apply(client, new, post(client, url+"/preview", json=body))
    audit = client.get(end+"/workspace/variables").json()
    assert all(r["rebuilt"] for r in audit["rows"][:4])
    assert audit["rows"][2]["locked"] and not audit["counts"]["ambiguous"]


def test_model_scope_validation_and_no_raw_structures(lab, monkeypatch):
    client, root, _ = lab
    base, target = setup(client, root)
    calls = []
    def mock(prompt, **kwargs):
        assert kwargs["before_send"]()
        calls.append(prompt)
        return json.dumps(dict(action="A1", scope="identical" if len(calls)==1 else "family",
                               reason="比较同类取代基")), {}
    monkeypatch.setattr("markush.workspace_agent.can_advise", lambda feature: feature == "assignments")
    monkeypatch.setattr("markush.workspace_agent.workbuddy_sdk.complete", mock)
    url = base+"/workspace/assignments"
    advice = post(client, url+"/advise", json=target)
    assert len(calls) == 2 and all("Cc1" not in p and "[*:" not in p and target["group"] not in p for p in calls)
    assert advice.get("defer") or advice["scope"] == "family"
    packet = post(client, url, json=target)
    a = packet["choices"][0]
    preview = post(client, url+"/preview", json=dict(**target, action=a["id"], lines=[r["line"] for r in a["rows"]]))
    assert preview["strict"]["applied_ids"] == ["03", "04"]
    assert client.get(base+"/workspace/variables").json()["counts"]["ambiguous"] == 2


def test_multicut_piperidine_carbonyl_recut_and_analogues(lab, monkeypatch):
    client, root, _ = lab
    series = ("ID,SMILES\nP01,CC(=O)N1CCC(COc2ccc(F)cc2)CC1\n"
              "P02,CCC(=O)N1CCC(COc2ccc(F)cc2)CC1\nP03,CCOc1ccc(F)cc1\n")
    base = save_first(client, root, series, "[*:1]Oc1ccc(F)cc1")
    request = dict(line=2, slot="R1", group="手绘通式 1")
    url = base+"/workspace/cuts"
    packet = post(client, url, json=request)
    before = next(c for c in packet["choices"] if not c["left"]["rings"] and c["right"]["rings"])
    after = next(c for c in packet["choices"] if c["left"]["rings"] and c["right"]["carbonyl"])
    assert before["right"]["carbonyl"] == 1 and not after["left"]["carbonyl"]
    target = dict(**request, bond=after["bond"], additional=[before["bond"]], scope="proximal", basis=packet["basis"])
    for update in ({"basis":"stale"}, {"additional":[after["bond"]]}, {"additional":[999]}):
        status = client.post(url+"/preview", json={**target, **update}).status_code
        assert status == (400 if "additional" in update else 409)
    monkeypatch.setattr("markush.workspace_agent.can_advise", lambda feature: feature == "assignments")
    def mock(prompt, **kwargs):
        assert "carbonyl" in prompt and "P01" not in prompt and "c2ccc" not in prompt
        return json.dumps(dict(action="A1", scope="one", reason="按羰基的位置核对。")), {}
    monkeypatch.setattr("markush.workspace_agent.workbuddy_sdk.complete", mock)
    advice = post(client, url+"/advise", json=request)
    assert advice["action"] == packet["choices"][0]["bond"] and advice["count"] == 1
    restricted = post(client, url+"/advise", json=dict(**request, goal="split"))
    assert restricted["action"] == after["bond"]
    assert "warning" in post(client, url+"/advise", json=dict(**request, goal="reverse"))
    assert client.post(url+"/advise", json=dict(**request, goal="raw instruction")).status_code == 422
    preview = post(client, url+"/preview", json=target)
    assert [c["id"] for c in preview["changes"]] == ["P01", "P02"]
    assert [c["id"] for c in preview["skipped"]] == ["P03"]
    assert [item["label"] for item in preview["split"]] == ["R1","R2","R3"]
    assert [item["features"]["rings"] for item in preview["split"]] == [0,1,0]
    assert [item["features"]["carbonyl"] for item in preview["split"]] == [0,0,1]
    assert not preview["strict"]["lost"]
    saved = root+"/revisions/"+apply(client, base, preview)
    snapshot = client.get(saved+"/workspace/variables").json()
    assert all(row["rebuilt"] for row in snapshot["rows"])
    assert len(snapshot["rows"][0]["cells"]) == 3
    request["group"] = snapshot["variables"][-1]["group"]
    packet = post(client, saved+"/workspace/cuts", json=request)
    assert packet["minimum"] == 2
    assert client.post(saved+"/workspace/cuts/preview", json=dict(**request,bond=0,scope="one")).status_code >= 400


def test_audit_export_distinguishes_ambiguity_and_rejects_new_terms(lab):
    from io import BytesIO
    from docx import Document
    client, root, _ = lab
    base, _ = setup(client, root)
    url = base + "/workspace/manuscript"
    view = client.get(url).json()
    req = dict(digest=view["digest"], variables=[c["key"] for c in view["variables"]], sections=["audit"])
    response = client.post(url+"/word", json=req)
    assert response.status_code == 200, response.text[:300]
    rows = Document(BytesIO(response.content)).tables[0].rows
    assert rows[3].cells[1].text == "03" and rows[4].cells[1].text == "04"
    for row in rows[3:5]:
        assert "多种归属待确认" in row.cells[2].text and "未匹配" not in row.cells[2].text
    assert "未匹配" in rows[5].cells[2].text
    block = next(b for b in view["blocks"] if b["section"] == "definition" and "选自" in b["text"])
    for wrong in [block["text"]+"，另有 R99", block["text"].replace("选自", "不选自"), block["text"]+"，另设X⁹⁹"]:
        edit = dict(digest=view["digest"], action="write", key=block["key"], text=wrong)
        assert client.post(url+"/edit", json=edit).status_code == 400


def test_word_rejects_actual_picture_and_table_swaps(monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile
    from docx import Document
    from docx.document import Document as DocumentClass
    import pytest
    from markush.workspace_word_audit import save_checked
    from markush.export import add_structure_image
    from markush.chemistry import molecule
    doc = Document()
    for i, smiles in enumerate(["CCC", "CCF"]):
        add_structure_image(doc, molecule(smiles), 680, 360, 2.0, description=str(i))
    doc.add_table(rows=1, cols=1).cell(0,0).text = "P01 · R2"
    original = save_checked(doc)
    with ZipFile(BytesIO(original)) as archive:
        parts = {name:archive.read(name) for name in archive.namelist()}
    a, b = [key for key in parts if key.startswith("word/media/")]
    xml = "word/document.xml"
    for damage in [{a:parts[b], b:parts[a]}, {xml:parts[xml].replace(b"R2",b"R9")},
                   {xml:parts[xml].replace(b"P01",b"P02")}]:
        def corrupted(self, out):
            with ZipFile(out, "w") as archive:
                for name, data in {**parts, **damage}.items():
                    archive.writestr(name, data)
        monkeypatch.setattr(DocumentClass, "save", corrupted)
        with pytest.raises(ValueError, match="Word"):
            save_checked(doc)


def test_existing_formula_length_advice_preserves_old_r_and_zero(lab):
    from tests.support.workspace_v2 import upload, wait
    client, root, _ = lab
    series = "ID,SMILES\nA,COc1ccc(CN)cc1\nB,CCOc1ccc(CCN)cc1\nC,COc1ccc(N)cc1\n"
    batch = upload(client,root,series).json()["batch_id"]
    path = root+"/batches/"+batch+"/drawing"
    req = dict(expected_head=None)
    draft = post(client, path, json=dict(**req,core="[*:1]Oc1ccc(CN)cc1"))
    wait(client,root+"/jobs/"+draft["job_id"])
    report = post(client,path+"/assist",json=dict(**req,job_id=draft["job_id"]))
    change = report["missing_site"]
    assert change and change["kind"] == "length" and change["label"] == "C0-C2"
    assert change["lengths"] == dict(A=1,B=2,C=0) and change["recovered_ids"] == ["B","C"]
    assert not client.get(root).json()["project"]["head_id"]
    retry = post(client,path,json=dict(**req,core=change["core"]))
    trial = wait(client,root+"/jobs/"+retry["job_id"])
    assert len(trial["auto"]) == 3 and "C[*:1]" in trial["auto"]["A"]


def test_conditional_absence_records_actual_parent():
    from markush.assignment_trace import input_assignment_trace
    from markush.chemistry import import_csv
    from markush.workspace_review import value_text
    row, = import_csv(b"id,SMILES\nB,CN1CCN(C(=S)c2c(Cl)n3ccccc3n2)CC1\n")
    group = dict(name="test", core="CN1CCN(C(=[O:2])c2c([*:2])[c:1]3ccccc3n2[*:1])CC1", x_sites=2,
                 atom_choices={"X1":["C","N"],"X2":["O","S"]},
                 assignments={"B":["X1=N","X2=S","[*:1]","Cl[*:2]"]})
    trace = input_assignment_trace(row, dict(groups=[group]))
    assert trace["status"] == "rebuilt"
    absent, = [t for t in trace["assignments"][0]["terms"] if t["kind"]=="absent"]
    assert value_text(absent) == "条件性不存在（连接位为芳香氮）"
    row, = import_csv(b"id,SMILES\nA,c1ccncc1\n")
    group = dict(name="ring", core="c1cc[c:1]([*:1])cc1", x_sites=1,
                 atom_choices={"X1":["C","N"]}, assignments={"A":["X1=N","[*:1]"]})
    trace = input_assignment_trace(row, dict(groups=[group]))
    assert trace["status"] == "rebuilt"
    absent, = [t for t in trace["assignments"][0]["terms"] if t["kind"]=="absent"]
    assert value_text(absent) == "条件性不存在（X1 为芳香氮）"


def test_confirmed_cut_kept_on_later_propagation(lab):
    client,root,_ = lab
    base = save_first(client,root)
    target = dict(line=2, group="手绘通式 1", slot="R1")
    url = base+"/workspace/cuts"
    first, second = post(client,url,json=target)["choices"]
    plan = post(client,url+"/preview",json=dict(**target,bond=first["bond"],scope="identical"))
    next_base = root+"/revisions/"+apply(client,base,plan)
    url = next_base+"/workspace/cuts"
    report = client.get(next_base+"/workspace/variables").json()
    target.update(group=report["variables"][-1]["group"])
    packet = post(client,url,json=target)
    recut = next(c for c in packet["choices"] if c["left"]["heavy"] != first["left"]["heavy"])
    preview = post(client,url+"/preview",json=dict(**target,bond=recut["bond"],scope="identical"))
    assert [c["id"] for c in preview["changes"]] == ["001"]
    assert any(item["id"]=="002" and "人工确认" in item["reason"] for item in preview["skipped"])


def test_bounded_advice_drops_invalid_or_stale_reply(monkeypatch):
    from markush import workspace_agent as agent
    monkeypatch.setattr(agent, "can_advise", lambda feature: feature == "assignments")
    options = [dict(id="local", facts=dict(rings=1), scopes=dict(one=1))]
    calls = []
    def bad(*args, **kwargs):
        calls.append(True)
        return '{"action":"A1","scope":"one","reason":"bad","smiles":"C"}', {}
    monkeypatch.setattr(agent.workbuddy_sdk,"complete",bad)
    assert "warning" in agent.advise(options,lambda:True,feature="assignments", task="test")
    assert len(calls) == 2
    def ok(*args,**kwargs):
        return '{"action":"A1","scope":"one","reason":"test"}', {}
    monkeypatch.setattr(agent.workbuddy_sdk,"complete",ok)
    checks = iter((True,False))
    result = agent.advise(options,lambda:next(checks),feature="assignments", task="test")
    assert "warning" in result and "action" not in result


def test_restore_original_pending_counts_and_unlocked_rows(lab):
    from tests.support.workspace_v2 import wait
    client, root, _ = lab
    base, target = setup(client, root)
    url = base+"/workspace/assignments"
    action = post(client, url, json=target)["choices"][0]
    plan = post(client, url+"/preview", json=dict(**target, action=action["id"], lines=[target["line"]]))
    saved = apply(client, base, plan)
    restored = post(client, base+"/restore?expected_head="+saved)
    wait(client, root+"/jobs/"+restored["job_id"])
    restored_base = root+"/revisions/"+restored["revision_id"]
    assert client.get(restored_base+"/workspace/variables").json()["counts"]["ambiguous"] == 2
    assert len(post(client, restored_base+"/workspace/assignments", json=target)["choices"]) == 2


def _check_review_choice(client, root, rev, selected, followers):
    from markush.substituents.drawing.catalog import history_for, history_protection

    with client.app.state.store.connection() as db:
        history = history_for(db, rev)
    rules = client.get(root + "/revisions/" + rev).json()["revision"]["data"]
    assert history[selected]["manual_confirmation"]["revision"] == rev
    for key in followers:
        assert history[key]["batch_source"] and not history[key].get("manual_confirmation")
    for group in rules["groups"]:
        protected, taught = history_protection(group, history)
        keys = {selected, *followers}.intersection(group["assignments"])
        assert keys <= protected and not keys.intersection(taught)


def test_pending_assignment_confirmation_is_not_a_reusable_example(lab):
    client, root, _ = lab
    base, target = setup(client, root)
    url = base + "/workspace/assignments"
    first = post(client, url, json=target)["choices"][0]
    lines = [r["line"] for r in first["rows"]]
    preview = post(client, url + "/preview", json=dict(**target, action=first["id"], lines=lines))
    assert preview["strict"]["drawing_summary"]["batch_sources"] == {"04": "按核对页同类归属批量调整"}
    _check_review_choice(client, root, apply(client, base, preview), "03", ["04"])


@pytest.mark.parametrize("scope", ["one", "identical", "group", "all"])
def test_cut_preview_confirmations_protect_but_do_not_teach(lab, scope):
    client, root, _ = lab
    base = save_first(client, root)
    target = dict(line=2, group="手绘通式 1", slot="R1")
    url = base + "/workspace/cuts"
    option = post(client, url, json=target)["choices"][0]
    preview = post(client, url + "/preview", json=dict(**target, bond=option["bond"], scope=scope))
    changed = [row["id"] for row in preview["changes"]]
    if scope in {"identical", "one"}:
        assert changed == (["001", "002"] if scope == "identical" else ["001"])
    else:
        assert {"001", "002"} <= set(changed)
    _check_review_choice(client, root, apply(client, base, preview), "001", set(changed) - {"001"})
