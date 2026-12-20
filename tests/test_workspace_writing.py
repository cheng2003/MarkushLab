"""Synthetic examples for branch ownership, graduated merges and final-document checks."""
from io import BytesIO

from docx import Document
from test_workspace_review import apply, save_first
from test_workspace_v2 import lab, post, upload, wait


def test_branch_split_backtrace_and_ambiguous_children(lab):
    client, root, _ = lab
    text = "ID,SMILES\nA,CC(C)COc1ccc(F)cc1\nB,CC(C)COc1ccc(F)cc1\nC,CCC(C)COc1ccc(F)cc1\n"
    base = save_first(client, root, text, "[*:1]Oc1ccc(F)cc1")
    path = base + "/workspace/cuts"
    target = dict(group="手绘通式 1", line=2, slot="R1")
    catalog = post(client, path, json=target)
    a, b = [c["bond"] for c in catalog["choices"] if c["right"]["heavy"] == 1]
    request = dict(**target, bond=b, additional=[a], scope="proximal", basis=catalog["basis"])
    plan = post(client, path+"/preview", json=request)
    assert [s["parent"] for s in plan["split"]] == ["母核", "R1", "R1"]
    assert [c["id"] for c in plan["changes"]] == ["A", "B"]
    assert plan["skipped"][0]["id"] == "C" and "多种" in plan["skipped"][0]["reason"]
    saved = root+"/revisions/"+apply(client,base,plan)
    audit = client.get(saved+"/workspace/variables").json()
    assert all(r["rebuilt"] for r in audit["rows"])
    assert len(audit["rows"][0]["cells"]) == 3
    column = next(c for c in audit["variables"] if c["slot"] == "R1" and c["values"][0]["ids"] == ["A","B"])
    note = column["values"][0]["direction"]
    assert all(n in note for n in ("骨架", "R2", "R3"))
    new = post(client, saved+"/workspace/cuts", json=dict(target,group=column["group"]))
    assert new["minimum"] == 2


def fixed(client, root):
    molecules = ["Fc1ccc(OC)cc1", "Clc1ccc(OC)cc1", "Brc1ccc(OC)cc1", "CCO"]
    text = "ID,SMILES\n"+"".join(f"S{i},{mol}\n" for i,mol in enumerate(molecules))
    batch = upload(client,root,text).json()["batch_id"]
    groups = [dict(name=f"group-{i}",core=mol,assignments={f"S{i}":[]}) for i,mol in enumerate(molecules)]
    saved = post(client, root+"/revisions", json=dict(stage=1,title="synthetic",batch_id=batch,groups=groups))
    wait(client,root+"/jobs/"+saved["job_id"])
    return root+"/revisions/"+saved["revision_id"]


def test_merge_keeps_locked_exception_and_requires_confirmation(lab,monkeypatch):
    import json
    client,root,_ = lab
    base = fixed(client,root)
    locked = post(client,base+"/assignment-decisions",json=dict(action="lock",lines=[5]))
    base = root+"/revisions/"+locked["revision_id"]
    calls = []
    def model(prompt, **kwargs):
        assert "group-" not in prompt and "S0" not in prompt and "c1ccc" not in prompt
        calls.append(prompt)
        return json.dumps(dict(action="A1",scope="one",reason="保留共同环系")), {}
    monkeypatch.setattr("markush.workspace_agent.can_advise",lambda feature: feature == "merge")
    monkeypatch.setattr("markush.workspace_agent.workbuddy_sdk.complete",model)
    assert client.post(base+"/workspace/merge",json=dict(use_model="true")).status_code == 422
    assert not calls
    packet = post(client,base+"/workspace/merge",json=dict(use_model=True))
    assert packet["skipped"][0]["ids"] == ["S3"]
    assert packet["choices"],packet
    option = packet["choices"][0]
    assert calls and packet["advice"]["action"] == option["id"]
    assert option["ids"] == ["S0","S1","S2"] and not option["strict"]["lost"]
    assert client.get(root).json()["project"]["head_id"] == locked["revision_id"]
    assert client.post(base+"/workspace/merge",json=dict(core="C")).status_code == 422
    saved = root+"/revisions/"+apply(client,base,option)
    report = client.get(saved+"/workspace/variables").json()
    assert len(report["diagrams"]) == 2 and report["rows"][-1]["locked"]
    assert all(row["rebuilt"] for row in report["rows"])
    assert client.post(base+"/workspace/merge",json={}).status_code == 409


def test_final_wording_is_not_inherited_after_semantic_change(lab):
    from copy import deepcopy
    import pytest
    from markush.workspace_proof import bind_sources, verify_columns
    client,root,_ = lab
    base = save_first(client,root,"ID,SMILES\nS1,COc1ccc(F)cc1\nS2,CCOc1ccc(F)cc1\n")
    url = base+"/workspace/manuscript"
    view = client.get(url).json()
    assert view["check"]["final"]["confirmed"] == 2
    column = view["variables"][0]
    groups = [{"name":column["group"],"core":"[*:1]Oc1ccc(F)cc1"}]
    for altered in ([], [column,column], [{**column,"label":"Rb"}]):
        with pytest.raises(ValueError,match="变量列"):
            bind_sources(altered,{"validation":{"rows":[]}},groups)
    for damaged in (column["values"][:1], column["values"][:1]*2):
        with pytest.raises(ValueError):
            verify_columns([{**column,"values":damaged}])
    swapped = deepcopy(column)
    swapped["values"][0]["value"] = swapped["values"][1]["value"]
    with pytest.raises(ValueError):
        verify_columns([swapped])
    block = next(b for b in view["blocks"] if "选自" in b["text"])
    changed = post(client,url+"/edit",json=dict(digest=view["digest"],key=block["key"],
                   action="write",text=block["text"].replace("选自","仅可选自")))
    assert changed["check"]["covered"] == 2 and changed["check"]["final"]["confirmed"] == 0
    doc = client.post(url+"/word",json=dict(digest=changed["digest"],sections=["audit"],variables=[column["key"]]))
    assert doc.status_code == 200,doc.text[:100]
    report = Document(BytesIO(doc.content))
    assert "正文需人工复核" in report.tables[0].cell(1,2).text
    assert not any("通式及定义" in p.text for p in report.paragraphs)
    reset = post(client,url+"/edit",json=dict(digest=changed["digest"],key=block["key"],action="reset"))
    assert reset["check"]["final"]["confirmed"] == 2


def test_user_defined_atom_and_length_require_explicit_domains(lab):
    from markush.chemistry import import_csv
    from markush.stage1_candidates import solve_rows
    client,root,_ = lab
    def intake(text):
        return post(client, "/api/workspace/formula", files={"file":("synthetic.smi",text.encode())})
    for text, kind, mode, samples in (
            ("CC[Y1]C[R1]", "atom", "hetero", ["CCOCC","CCSCC"]),
            ("Fc1ccc([Y1]C[R1])cc1", "atom", "hetero", ["Fc1ccc(OCC)cc1","Fc1ccc(SCC)cc1"]),
            ("[R1]Oc1cc[X]cc1", "atom", "aromatic", ["COc1ccccc1","COc1ccncc1"]),
            ("[R1]Oc1ccc([n1]N)cc1","length","length",["COc1ccc(N)cc1","COc1ccc(CCN)cc1"])):
        initial = intake(text)
        site = next(s for s in initial["sites"] if s["kind"]==kind)
        target = dict(port=site["port"],mode=mode,low=0,high=2)
        path = "/api/workspace/formula/resolve"
        result = post(client,path,json=dict(core=initial["core"],sites=[target]))
        rows = import_csv(("ID,SMILES\nA,"+samples[0]+"\nB,"+samples[1]+"\n").encode())
        verified,pending = solve_rows(result,rows)
        if text == "CC[Y1]C[R1]":
            # Equivalent substituents can still have two possible positions.
            assert not verified and set(pending) == {"A","B"}
            assert all(p["code"] == "ambiguous_assignment" and len(p["alignments"]) == 2
                       for p in pending.values())
        else:
            assert not pending and set(verified)=={"A","B"}
        assert result["mapped"][0]["original"]==site["label"]
        for bad in ([target,target],[dict(target,port=99999)],[dict(target,mode="length",low=9,high=3)]):
            assert client.post(path,json=dict(core=initial["core"],sites=bad)).status_code>=400
    assert any(s["kind"]=="link" for s in intake("CC[L1]N[R1]")["sites"])
    assert any(s["kind"]=="ring" for s in intake("CO[环A]")["sites"])
    assert not client.get(root).json()["project"]["head_id"]
