"""Synthetic structures only. The fake model requests local tool calls, never writes."""
from tests.support.stage1_test_actions import core_edit
import json

import pytest

from markush import workbuddy_sdk
from markush.chemistry import molecule
from markush.linked_r_batch import linked_r_chain
from tests.support.core_edit import start
from tests.support.stage_01 import project_client
from tests.support.workflow import good


@pytest.fixture
def pending(project_client, monkeypatch):
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: False)
    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: [])
    old = "Oc1ccc([*:3][*:8])cc1"
    edge, = linked_r_chain(molecule(old))
    group = dict(name="G", core=old, assignments={
        key:[f"R3=O([*:3])[*:{edge.join}]", f"R8={tail}[*:{edge.join}]"]
        for key, tail in [("secret-a", "NC"), ("secret-b", "NCC"), ("secret-c", "NCC")]})
    client, project, path = start(project_client, group)
    saved = good(core_edit(client, path, json={
        "group": "G", "replacement": old.replace("[*:8]", "[*:8][*:9]")}))
    return client, project, project + "/revisions/" + saved["revision_id"] + "/linked-r-splits"


def test_local_compare_and_save_respect_exclusion_and_protect_old_rows(pending, monkeypatch):
    client, project, path = pending
    monkeypatch.setattr(workbuddy_sdk, "complete", lambda *_a, **_k: pytest.fail("unexpected SDK call"))
    head = good(client.get(project))["project"]["head_id"]
    report = good(client.post(path+"/compare", json={"group":"G", "excluded_ids":["secret-c"]}))
    assert report["rounds"] == 0 and report["excluded"] == 1
    assert len(report["trials"]) == 2 and report["local_selected"] == 1
    assert report["selected"] is None and report["requires_review"]
    assert "多种拆分方式" in report["note"]
    for trial in report["trials"]:
        assert set(trial["proposal"]["assignments"]) == {"secret-b"}
    assert good(client.get(project))["project"]["head_id"] == head
    data = good(client.get(project+"/revisions/"+head))["revision"]["data"]["groups"][0]
    proposal = report["trials"][0]["proposal"]
    data["assignments"].update(proposal["assignments"])
    saved = good(client.post(path+"/save-repair", json={"group":data,"repair_ids":["secret-b"]}))
    check = good(client.get(project+"/revisions/"+saved["revision_id"]))
    assert check["job"]["result"]["verified_ids"] == ["secret-a","secret-b"]


def test_advisor_runs_real_trial_and_gets_feedback_before_choosing(pending, monkeypatch):
    client, project, path = pending
    prompts = []
    def complete(prompt, **kwargs):
        assert 'secret-' not in prompt and '[*:' not in prompt and 'Oc1' not in prompt
        prompts.append(json.loads(prompt.splitlines()[-1]))
        if len(prompts)==1:
            return '{"tool":"inspect","codes":["P1","P2"]}', {}
        observed = prompts[-1]["observations"]
        assert len(observed) == 2 and all(i["after"] == 3 and i["passed"] for i in observed)
        examined = prompts[-1]["results"][0]["evidence"]
        assert {e["code"] for e in examined} == {"P1","P2"}
        assert all(e["ranges"] and e["taught_checked"]==0 for e in examined)
        if len(prompts)==2:
            return '{"tool":"compare","trials":[1,2]}', {}
        assert prompts[-1]["results"][1]["changed"]==2
        assert prompts[-1]["results"][1]["by_site"]=={"R8":2,"R9":2}
        return '{"tool":"finish","trial":2}', {}
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    before = good(client.get(project))["project"]["head_id"]
    report = good(client.post(path+"/compare", json={"group":"G","use_model":True,"instruction":"保留两个碳"}))
    assert len(prompts) == report["rounds"] == 3
    assert report["selected"] == report["model_selected"] == 2
    assert report["local_selected"]==1 and report["model_status"]=="recommended"
    assert report["preselected"] is None and report["requires_review"] and "手动选择" in report["note"]
    one, two = report["trials"]
    assert one["proposal"]["assignments"] != two["proposal"]["assignments"]
    assert good(client.get(project))["project"]["head_id"] == before


@pytest.mark.parametrize("reply", ['{"tool":"save"}','{"tool":"trial","order":["Z99"]}',
                                  '{"tool":"trial","order":["P1","P2"]}',"bad"])
def test_unsafe_or_repeated_call_falls_back_without_changes(pending, monkeypatch, reply):
    client, project, path = pending
    before = good(client.get(project))["project"]["head_id"]
    monkeypatch.setattr(workbuddy_sdk,"available",lambda:True)
    monkeypatch.setattr(workbuddy_sdk,"complete",lambda *_a,**_k: (reply,{}))
    result = good(client.post(path+"/compare",json={"group":"G","use_model":True}))
    local = good(client.post(path+"/compare",json={"group":"G"}))
    assert len(result["trials"]) == 2 and result["rounds"] == 1 and result["note"]
    assert result["trials"]==local["trials"] and not result["model_selected"]
    assert result["selected"] is None and result["local_selected"]==local["local_selected"]==1
    assert local["selected"] is None
    assert good(client.get(project))["project"]["head_id"] == before


def test_cache_never_crosses_working_assignments_or_held_rows(pending,monkeypatch):
    client, project, path = pending
    def compare(**updates):
        return good(client.post(path+"/compare", json=dict(group="G",**updates)))
    live = compare()
    assert not live["timing"]["catalog_hit"]
    second = compare()
    assert second["timing"]["catalog_hit"] and second["timing"]["cache_hits"]>0
    assert second["trials"]==live["trials"]
    held = compare(excluded_ids=["secret-c"])
    assert not held["timing"]["catalog_hit"] and not held["timing"]["cache_hits"]
    assert all(set(t["proposal"]["assignments"])=={"secret-b"} for t in held["trials"])
    current = good(client.get(project))["project"]["head_id"]
    group, = good(client.get(project+"/revisions/"+current))["revision"]["data"]["groups"]
    working = group["assignments"]
    working["secret-b"] = live["trials"][0]["proposal"]["assignments"]["secret-b"]
    manual = compare(assignments=working)
    assert not manual["timing"]["catalog_hit"] and not manual["timing"]["cache_hits"]
    assert all(set(t["proposal"]["assignments"])=={"secret-c"} for t in manual["trials"])
    assert compare()["trials"]==live["trials"]


def test_sdk_timeout_does_not_choose_the_first_cut(pending, monkeypatch):
    client, project, path = pending
    def timeout(*args, **kwargs):
        raise workbuddy_sdk.WorkBuddySDKError("untrusted error content")
    monkeypatch.setattr(workbuddy_sdk,"available",lambda:True)
    monkeypatch.setattr(workbuddy_sdk,"complete",timeout)
    result=good(client.post(path+"/compare",json=dict(group="G",use_model=True)))
    assert result["model_status"]=="unavailable" and result["selected"] is None
    assert result["local_selected"]==1 and len(result["trials"])==2
    assert "untrusted" not in str(result)
