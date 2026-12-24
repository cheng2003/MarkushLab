"""Check multi-site clauses, local import corrections, consent and concurrent edits."""
from io import BytesIO

from docx import Document

from markush.workspace_formula import inspect_formula
from markush.workspace_sites import resolve_sites, ResolveFormula
from tests.support.workspace_review import save_first
from tests.support.workspace_v2 import lab, post


def test_one_representative_mark_core_match_whole_series_and_export(lab):
    from tests.support.workspace_compare import comparison
    from tests.support.workspace_v2 import wait

    rows = "ID,SMILES\nA,COc1ccc(F)cc1\nB,CCOc1ccc(F)cc1\nC,CCCOc1ccc(F)cc1\n"
    client, root, url, body, scene = comparison(lab, rows, size=1)
    single, = scene["views"]
    core = [a["i"] for a in single["atoms"] if a["h"] != 3]
    option = post(client, url + "/try", json=dict(body, selected=core, operation="keep"))["proposals"][0]
    assert set(option["matched"]) == {"A", "B", "C"}
    path = url.removesuffix("/representatives") + "/drawing"
    job = post(client, path, json=dict(core=option["group"]["core"], expected_head=None))
    wait(client, root + "/jobs/" + job["job_id"])
    plan = post(client, path + "/preview", json=dict(job_id=job["job_id"], expected_head=None))
    assert not client.get(root + "/workspace").json()["project"]["head_id"]
    saved = post(client, path + "/apply", json=dict(expected_head=None, preview_id=plan["preview_id"], confirmed=True))
    url = root + "/revisions/" + saved["revision_id"] + "/workspace/manuscript"
    view = client.get(url).json()
    column, = view["variables"]
    assert view["check"]["restored"] == 3 and len(column["values"]) == 3
    result = client.post(url + "/word", json=dict(digest=view["digest"], sections=["actual", "audit"],
                                                 variables=[column["key"]]))
    assert result.status_code == 200
    assert [r.cells[1].text for r in Document(BytesIO(result.content)).tables[-1].rows[1:]] == ["A", "B", "C"]


def test_two_site_joint_definition_preserves_direction_and_row_ids(lab):
    client,root,_=lab
    base=save_first(client,root,"ID,SMILES\nA,O1CC(=O)NCC1\nB,O1CC(=O)NCCC1\n","[*:1]OCC(=O)N[*:2]")
    url=base+"/workspace/manuscript"
    view=client.get(url).json()
    joint,=[b for b in view["blocks"] if b.get("joint")]
    assert joint["joint"]==[2,3] and joint["columns"]==["0/R1","0/R2"]
    reply=client.post(url+"/word",json=dict(digest=view["digest"],sections=["actual","preferred","audit"],
                                          variables=joint["columns"]))
    assert reply.status_code==200,reply.text[:250]
    doc=Document(BytesIO(reply.content))
    text="".join(p.text for p in doc.paragraphs)
    assert text.count("双连接点片段")==1 and "连接R1、R2" in text
    assert [r.cells[1].text for r in doc.tables[-1].rows[1:]]==["A","B"]


def test_changed_text_invalidates_outstanding_structural_ticket(lab):
    client,root,_=lab
    base=save_first(client,root,"ID,SMILES\nA,COc1ccc(F)cc1\nB,CCOc1ccc(F)cc1\n")
    url=base+"/workspace/manuscript"
    view=client.get(url).json()
    target=next(b for b in view["blocks"] if b["section"]=="maximum")
    first=post(client,url+"/edit",json=dict(digest=view["digest"],action="write",key=target["key"],text="甲稿"+target["text"]))
    preview=post(client,base+"/workspace/variables/rename",json=dict(group="手绘通式 1",slot="R1",label="Ra"))
    assert preview["strict"]["manuscript"]["affected"][0]["previous"].startswith("甲稿")
    post(client,url+"/edit",json=dict(digest=first["digest"],action="write",key=target["key"],text="乙稿"+target["text"]))
    stale=client.post(base+"/changes/apply",json=dict(preview_id=preview["preview_id"],choice="strict",confirmed=True))
    assert stale.status_code==409 and "正文" in stale.text
    assert client.get(root).json()["project"]["head_id"]==base.rsplit("/",1)[-1]


def test_second_model_turn_uses_only_verified_parent(lab,monkeypatch):
    import json
    from tests.support.workspace_compare import comparison
    from markush import workspace_proposals as actions
    data="ID,SMILES\n"+"".join(f"sample{i},{s}\n" for i,s in enumerate([
        "COc1ccc(F)cc1","CCOc1ccc(F)cc1","COc1cnc(F)cc1","CSc1ccc(F)cc1",
        "CCOc1cnc(F)cc1","CSc1cnc(F)cc1","CCSc1cnc(F)cc1","CCSc1ccc(F)cc1"]))
    client,root,url,body,_=comparison(lab,data,4)
    monkeypatch.setattr(actions,"can_advise",lambda feature: feature == "representatives")
    calls=[]
    def complete(prompt,**options):
        assert options["before_send"]() and "sample" not in prompt and "Oc1" not in prompt
        facts,_=json.JSONDecoder().raw_decode(prompt.split("候选数据 ")[1])
        if calls:
            assert len(facts)==1 and facts[0]["unique"]==4
        selected=next(f for f in facts if f["operation"] in {"R","refine"} and
                      sum(m["operation"]=="X" for m in f["next"])==2-len(calls))
        chosen=next(m for m in selected["next"] if m["operation"]=="X")
        calls.append(selected)
        return json.dumps(dict(action=selected["action"],reason="沿用上一轮切口",next=chosen["id"])),{}
    monkeypatch.setattr(actions.workbuddy_sdk,"complete",complete)
    result=post(client,url+"/try",json=dict(body,use_model=True,rounds=3))
    assert len(calls)==2
    trace=result["agent"]["trace"]
    assert [t["remaining"] for t in trace]==[4,0]
    assert trace[0]["action"]==trace[1]["previous"]
    assert not client.get(root+"/workspace").json()["project"]["head_id"]


def test_import_rename_at_site_keeps_neighbor_and_drawing():
    packet=inspect_formula("sample.smi",b"CC[Ra][R1]")
    names={s["label"]:s for s in packet["sites"]}
    assert names["R1"]["neighbors"]==["Ra"] and packet["diagram"]
    assert all(0<s["x"]<100 and 0<s["y"]<100 for s in packet["sites"])
    updated=resolve_sites(ResolveFormula(core=packet["core"],sites=[
        dict(port=names["Ra"]["port"],mode="rename",label="L1")]))
    assert updated["mapped"]==[dict(original="Ra",label="L1",mode="rename")]
