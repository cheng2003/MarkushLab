"""Synthetic multi-cut menus. The teacher uses different option numbers in every family."""
from markush import workbuddy_sdk
from tests.support.lesson_menu import CORE, TAILS, choice
from tests.support.drawing_batch import csv
from tests.support import stage_01
from tests.support.stage1_drawing import good, setup, start, save

project_client = stage_01.project_client


def lesson(project_client):
    client,root,_,path = setup(project_client,csv(TAILS))
    body,t = start(client,root,path,core=CORE)
    data = dict(body,selections=[choice(t,"M0")],example_ids=["M0"])
    return client,root,path,body,t,data


def test_transfer_verify_scratch_save_and_do_not_reteach(project_client):
    client,root,path,body,t,data = lesson(project_client)
    r = good(client.post(path+"/learn",json=data))
    assert r["ids"] == ["M1","M2","M3"] and r["remaining"] == 2, r
    assert not r["used_model"] and r["after"] == 4
    assert {i:p["option"] for p in r["picks"] for i in p["ids"]} == {i:choice(t,i)["option"] for i in r["ids"]}
    picks = data["selections"]+r["picks"]
    scratch = dict(body,individual=[(i,p["option"]) for p in picks for i in p["ids"]], learned_ids=r["ids"])
    good(client.post(path+"/draft",json=scratch))
    assert good(client.get(path+"/draft"))["draft"]["learned_ids"] == r["ids"]
    head = save(client,path,dict(body,selections=picks,learned_ids=r["ids"]))
    _, again = start(client,root,path,head,core=CORE)
    assert set(again["previous_batch_ids"])==set(r["ids"])
    assert "M0" in again["undoable_ids"]


def test_withheld_and_conflicting_examples(project_client):
    client,_,path,_,t,data = lesson(project_client)
    r = good(client.post(path+"/learn",json=dict(data,held_ids=["M1"],excluded_ids=["M2"])))
    assert r["ids"] == ["M3"]
    for i in ["M1","M4"]:
        second = choice(t,i,"仅氮" if i=="M4" else "仅醚氧")
        payload = dict(data,selections=data["selections"]+[second],example_ids=["M0",i])
        report = good(client.post(path+"/learn",json=payload))
        if i=="M4":
            assert "示范" in report["warning"] and "ids" not in report
        else:
            assert report["ids"] == ["M2","M3"]
    for bad in (dict(example_ids=["M1"]),dict(learned_ids=["M0"]),dict(held_ids=["missing"])):
        assert client.post(path+"/learn",json=dict(data,**bad)).status_code==409
    assert client.post(path+"/preview",json={**{k:v for k,v in data.items() if k!="example_ids"},
                                              "learned_ids":["M1"]}).status_code==409


def test_explicit_ai_consent_evidence_and_veto(project_client,monkeypatch):
    client,_,path,_,t,data = lesson(project_client)
    sent = []
    monkeypatch.setattr("markush.workspace_advice.can_advise",lambda k:k=="assignments")
    data.update(use_model=True,instruction="R17 取醚氧，R4 取中间碳链，R33 收下末尾芳环及取代基")
    def complete(prompt, **kwargs):
        assert kwargs["before_send"]()
        sent.append(prompt)
        return '{"R17":["仅醚氧"],"R4":["直链亚烷基"],"R33":["从环碳起"]}', {}
    monkeypatch.setattr(workbuddy_sdk,"complete",complete)
    assert client.post(path+"/learn",json=data).status_code==403 and not sent
    data.update(consent=True)
    r = good(client.post(path+"/learn",json=data))
    assert r["used_model"] and r["ids"] == ["M1","M2","M3"],r
    assert len(sent)==1 and all(w not in sent[0] for w in ["M0","M1",t["core"],"[*:",path])
    r = good(client.post(path+"/learn",json=dict(data,instruction="R17为氮，R4取中间碳链，R33收下芳环")))
    assert "warning" in r,r
    monkeypatch.setattr(workbuddy_sdk,"complete",lambda *a,**k:('{"R17":["编造"],"R4":[1],"R33":true}',{}))
    assert "warning" in good(client.post(path+"/learn",json=data))


def test_incomplete_rules_never_break_ties_or_override_known_clauses(project_client):
    client,_,path,body,t,data = lesson(project_client)
    response = good(client.post(path+"/learn",json=dict(body,instruction="R17为醚氧")))
    assert not response["ids"] and response["remaining"]==6
    assert response["reasons"]["仍有多种切法"] == ["M0","M1","M2","M3","M5"]
    assert response["reasons"]["没有符合规则的切法"] == ["M4"]
    for bad in ["R27为醚氧", "R17为氮", "部分编号 R17为醚氧", "这句话没有办法解析"]:
        result = good(client.post(path+"/learn",json=dict(data,instruction=bad)))
        assert result.get("warning") and not result.get("ids")
    combined = good(client.post(path+"/learn",json=dict(data,instruction="R4为两个亚甲基")))
    assert combined["ids"] == ["M3"]
    assert combined["remaining"] == 4


def test_model_unavailable_or_permissions_changed(project_client, monkeypatch):
    from markush import workspace_advice
    client,_,path,body,t,data = lesson(project_client)
    data.update(use_model=True,consent=True)
    monkeypatch.setattr(workspace_advice,"can_advise",lambda k:False)
    assert client.post(path+"/learn",json=data).status_code==403
    enabled = [True]
    monkeypatch.setattr(workspace_advice,"can_advise",lambda k:enabled[0])
    def fail(*args,**kwargs):
        raise workbuddy_sdk.WorkBuddySDKError("service offline")
    monkeypatch.setattr(workbuddy_sdk,"complete",fail)
    assert "暂时不可用" in good(client.post(path+"/learn",json=data))["warning"]
    def changed(*args,**kwargs):
        enabled[0] = False
        return '{"R17":["仅醚氧"]}',{}
    monkeypatch.setattr(workbuddy_sdk,"complete",changed)
    assert client.post(path+"/learn",json=data).status_code==409


def test_deadline_is_not_an_ambiguous_cut_or_a_partial_lesson(project_client, monkeypatch):
    from markush import drawing_lesson
    client, _, path, _, t, data = lesson(project_client)
    measure = drawing_lesson.measure_options
    # An interrupted block has no usable menu, even when the example was supplied.
    with monkeypatch.context() as patch:
        clock = iter((0, 41))
        patch.setattr(drawing_lesson, "monotonic", lambda: next(clock))
        patch.setattr(drawing_lesson, "measure_options", lambda *a, **kw: {})
        plan = good(client.post(path+"/learn", json=data))
        assert "超时" in plan["warning"] and "未填入" in plan["warning"]
        assert "picks" not in plan and "ids" not in plan

    # Rows in earlier complete blocks remain usable. Timed-out rows are accounted
    # for separately from rejected or chemically ambiguous matches.
    def partial(trial, ids):
        return measure(trial, ids-{"M3"}, float("inf")), {"M3"}

    monkeypatch.setattr(drawing_lesson, "_measure", partial)
    plan = good(client.post(path+"/learn", json=data))
    assert plan["ids"] == ["M1", "M2"] and plan["remaining"] == 3
    assert [ids for reason, ids in plan["reasons"].items() if "超时" in reason] == [["M3"]]
    assert sorted(k for ids in plan["reasons"].values() for k in ids) == ["M3", "M4", "M5"]


def test_reopen_previous_example_only_by_explicit_request(project_client):
    client, root, path, body, trial, _ = lesson(project_client)
    # Legacy drawings record an explicit lesson. Ordinary confirmations are
    # tested separately and remain ineligible.
    head = save(client, path, dict(body, selections=[choice(trial, "M0")]))
    opened, again = start(client, root, path, head, core=CORE)
    picks = [choice(again, "M0")]
    request = dict(opened, selections=picks, manual_ids=[], instruction="沿用上次示范")
    result = good(client.post(path + "/learn", json=request))
    assert result.get("ids") == ["M1", "M2", "M3"], result
    assert result["examples"] == ["M0"] and not result["used_model"]
    assert not good(client.post(path + "/learn", json=dict(request, manual_ids=["M0"]))).get("picks")
    assert client.get(root).json()["project"]["head_id"] == head
