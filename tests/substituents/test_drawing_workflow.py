"""Real HTTP requests against synthetic, temporary projects."""
import pytest

from tests.support.stage_01 import project_client
from tests.support.stage1_drawing import setup, start, save, CORE
from tests.support.workflow import good, wait_job


def test_exclusion_is_independent_of_writing_and_omitted_fields(project_client):
    core = "N#Cc1ccc([*:1])c([*:2])c1"
    data = b"id,SMILES\nA,N#Cc1ccc(F)c(Cl)c1\nB,N#Cc1ccc(Br)c(C)c1\nC,N#Cc1ccc(N)c(Cl)c1\n"
    client, root, _, path = setup(project_client, data)
    body, _ = start(client, root, path, core=core)
    revision = save(client, path, dict(body, excluded_ids=["C"]))
    for mode in (True, False):
        url = root+"/revisions/"+revision
        preview = good(client.get(url+"/combination-limits", params={"enable":mode}))
        revision = good(client.post(url+"/changes/apply", json=dict(
            preview_id=preview["preview_id"], choice="strict", confirmed=True)))["revision_id"]
        body, t = start(client, root, path, revision, core=core)
        assert t["excluded_ids"] == ["C"]
        assert set(good(client.post(path+"/preview", json=body))["strict"]["applied_ids"]) == {"A","B"}
    revised = save(client, path, dict(body, excluded_ids=[]))
    assert not start(client, root, path, revised, core=core)[1]["excluded_ids"]


@pytest.mark.parametrize("auto", [True, False])
def test_saved_snapshot_distinguishes_this_drawing_from_all_groups(project_client, auto):
    base = "FC(F)(F)c1nc({})ccc1Br"
    tails = ["CO","CCCO","CCNCCO","C1CCC2(CC1)CCOCC2"]
    data = "id,SMILES\n"+"".join(f"{k},{base.format(v)}\n" for k,v in zip("ABCD",tails))
    client, root, _, path = setup(project_client, data.encode(), auto=auto)
    head = good(client.get(root))["project"]["head_id"]
    if head:
        wait_job(client, root, good(client.get(root+"/revisions/"+head))["job"]["id"])
    body, _ = start(client, root, path, head, core=base.format("[*:7][*:9]"))
    plan = good(client.post(path+"/preview",json=body))["strict"]["drawing_summary"]
    assert (plan["applied"], plan["total"], plan["verified"]) == (1,4,4 if auto else 1)
    assert [r["status"] for r in plan["rows"]] == ["automatic","undecided","undecided","unmatched"]
    assert [r["id"] for r in plan["rows"] if r["retained"]] == (list("BCD") if auto else [])
    revision = save(client,path,body)
    assert good(client.get(root+"/revisions/"+revision))["job"]["result"]["drawing_summary"] == plan


@pytest.mark.parametrize("base,tail,instruction", [
    ("N#Cc1cc({})ccc1Br","CC(=O)OCC","第一段为亚甲基，中间只留酯基中的羰基，外侧是乙氧基。"),
    ("CCOc1ccc({})c(C#N)c1","OCCOC","R4为醚氧，R7为亚乙基，外侧为甲氧基。"),
])
def test_preference_screens_large_families_before_limited_full_trials(project_client,base,tail,instruction):
    data = ("id,SMILES\nA,"+base.format(tail)+"\n").encode()
    client, root, _, path = setup(project_client, data)
    body,t = start(client,root,path,core=base.format("[*:4][*:7][*:9]"))
    family, = t["families"]
    assert len(family["options"]) == 6
    body["family"] = family["key"]
    report = good(client.post(path+"/compare",json=dict(body,instruction=instruction)))
    assert report["attempts"] <= 5 and report["skipped"] >= 1
    assert report["selected"] and report["trials"][report["selected"]-1]["preference_match"]
    other = good(client.post(path+"/compare",json=dict(body,instruction="按以往做法")))
    assert other["selected"] is None and other["skipped"]
    assert good(client.get(root))["project"]["head_id"] is None


def test_automatic_review_does_not_guess_or_commit_and_rejects_stale_task(project_client):
    client,root,_,path = setup(project_client)
    body, t = start(client,root,path)
    undecided = good(client.post(path+"/assist",json=body))
    assert undecided["question_count"] == 1 and not undecided["selections"]
    assert undecided["attempts"] == 4 and undecided["follow_up"] is None
    message = "R17为亚甲基，R26为单键直连"
    result = good(client.post(path+"/assist",json=dict(body,instruction=message)))
    assert result["follow_up"] is None and result["question_count"] == 0
    assert result["drawing_summary"]["applied"] == 3
    assert result["selections"][0]["ids"] == ["A","B","C"]
    assert good(client.get(root))["project"]["head_id"] is None
    save(client,path,dict(body,selections=result["selections"]))
    assert client.post(path+"/assist",json=body).status_code == 409

def test_no_direct_save_when_an_automatic_cut_misses_the_preference(project_client):
    client,root,_,path = setup(project_client,b"id,SMILES\nA,CCc1ccccc1\n")
    body,_ = start(client,root,path,core="c1ccc([*:1][*:2])cc1")
    request = dict(body,instruction="R1为单键直连")
    local = good(client.post(path+"/assist",json=request))
    assert "preview_id" not in local and "不符合" in local["preflight"]["preference_review"]
    assert good(client.post(path+"/preview",json=request))["strict"]["preference_review"]
    assert not good(client.get(root))["project"]["head_id"]


def test_bad_input_is_not_removed_from_the_denominator(project_client):
    client,root,_,path = setup(project_client,b"id,SMILES\nA,Fc1ccccc1\nB,XX\nC,CC.O\n")
    body,_ = start(client,root,path,core="c1ccc([*:1])cc1")
    report = good(client.post(path+"/assist",json=body))
    assert "preview_id" not in report
    assert [r["status"] for r in report["drawing_summary"]["rows"]] == ["automatic","invalid","invalid"]
    assert report["drawing_summary"]["total"] == 3


def test_clean_drawing_can_be_confirmed_once_and_retried_safely(project_client):
    client,root,_,path = setup(project_client,b"id,SMILES\nA,Clc1ccccc1\nB,Fc1ccccc1\n")
    body,_ = start(client,root,path,core="c1ccc([*:1])cc1")
    report = good(client.post(path+"/assist",json=body))
    token = dict(preview_id=report["preview_id"],expected_head=None,confirmed=True)
    assert not good(client.get(root))["project"]["head_id"]
    assert client.post(path+"/apply",json=dict(token,confirmed=False)).status_code==409
    first = good(client.post(path+"/apply",json=token))
    assert good(client.post(path+"/apply",json=token)) == first
    assert len(good(client.get(root))["versions"])==1


@pytest.mark.parametrize("action,status",[
    ({"tool":"finish","trial":1}, "invalid"),
    ({"tool":"interpret","conditions":{"R900":"单键直连"}}, "invalid"),
    ({"tool":"interpret","conditions":{"R17":"亚甲基"}}, "invalid"),
    ({"tool":"interpret","conditions":{"R17":"亚甲基","R26":"单键直连","R32":"其余"}}, "interpreted"),
    ({"tool":"interpret","conditions":{"R17":"羰基","R26":"单键直连","R32":"其余"}}, "needs_input"),
    ({"tool":"abstain"}, "abstained"),
])
def test_interpretation_checks_actual_atoms_without_writing_or_preselecting(project_client,monkeypatch,action,status,tmp_path):
    (tmp_path/"instance"/"auto-linked-chain-ai").touch()
    import json
    from markush import workbuddy_sdk as sdk
    monkeypatch.setattr(sdk, "api_keys", lambda: [])
    monkeypatch.setattr(sdk, "available", lambda: True)
    calls = []
    def response(prompt,**kwargs):
        calls.append(prompt)
        return json.dumps(action),{}
    monkeypatch.setattr(sdk, "complete",response)
    client,root,_,path = setup(project_client)
    body,t = start(client,root,path)
    body["instruction"] = "R17 取一个饱和碳，R26 只连接两段，剩余归 R32"
    prep = good(client.post(path+"/assist",json=body))
    assert not calls and not prep["selections"]
    report = good(client.post(path+"/compare",json=dict(body,family=prep["follow_up"],interpret=True,use_model=True)))
    assert len(calls)==1 and CORE not in calls[0] and "examples" not in calls[0]
    assert report["model_status"]==status and report["selected"] is None
    if status=="interpreted":
        match = report["trials"][report["interpretation"]["trial"]-1]
        from tests.support.stage1_drawing import pick
        assert match["proposal"]["picks"] == [pick(t,list("ABC"))]
    assert good(client.get(root))["project"]["head_id"] is None

@pytest.mark.parametrize("first,second", [("R2","R1"),("Ra","Rb")])
def test_displayed_labels_are_authoritative_for_drawing_preferences(project_client,first,second):
    client,root,_,path = setup(project_client,b"id,SMILES\nA,COCc1ccccc1\n")
    core = f"c1ccc([*:1][*:2])cc1 |$;;;;{first};{second};;$|"
    body,t = start(client,root,path,core=core)
    report = good(client.post(path+"/assist",json=dict(body,instruction="R1为亚甲基")))
    assert "preview_id" not in report and not report["selections"] and not report["follow_up"]
    assert t["site_labels"] == {"R1":first,"R2":second}
    if first=="R2":
        correct = good(client.post(path+"/assist",json=dict(body,instruction="R2为亚甲基，R1为甲氧基")))
        assert correct["selections"] and correct["preview_id"]


def test_background_request_rechecks_permission_before_model_call(project_client,monkeypatch):
    from markush import workbuddy_sdk as sdk
    monkeypatch.setattr(sdk,"api_keys",lambda:[])
    monkeypatch.setattr(sdk,"available",lambda:True)
    monkeypatch.setattr(sdk,"complete",lambda *_a,**_k:pytest.fail("disabled automatic request"))
    client,root,_,path=setup(project_client)
    body,t=start(client,root,path)
    response=client.post(path+"/compare",json=dict(body, family=t["families"][0]["key"],
                             instruction="不确定偏好", interpret=True,use_model=True))
    assert response.status_code==409 and "关闭" in response.text
