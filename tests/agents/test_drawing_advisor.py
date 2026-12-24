"""Integrated first-drawing comparisons with synthetic structures and an offline model."""
import json

import pytest

from markush import workbuddy_sdk as sdk
from tests.support.stage1_drawing import pick, save, setup, start
from tests.support.stage_01 import project_client
from tests.support.workflow import good


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(sdk, "api_keys", lambda: [])
    monkeypatch.setattr(sdk, "available", lambda: True)
    monkeypatch.setattr(sdk, "complete", lambda *_a,**_k: pytest.fail("unexpected model call"))


def compare(client, path, body, **updates):
    return good(client.post(path+"/compare", json={**body, **updates}))


def test_compare_before_first_save_is_read_only_and_picks_are_server_options(project_client):
    client, root, _, path = setup(project_client)
    base, drawing = start(client,root,path)
    family, = drawing["families"]
    body = dict(base,family=family["key"])
    first = compare(client,path,body)
    assert not first["rounds"] and first["requires_review"] and first["timing"]["cache_hits"]==0
    assert len(first["trials"])==len(family["options"])==4
    for trial, option in zip(first["trials"], family["options"], strict=True):
        assert trial["passed"] and trial["after"]==3
        proposal = trial["proposal"]
        assert set(proposal)=={"picks","choice","repair_preview"} and proposal["choice"]==option["key"]
        assert proposal["picks"]==[dict(family=family["key"],option=option["key"],ids=family["ids"])]
    again = compare(client,path,body)
    assert again["timing"]["cache_hits"]==4 and again["trials"]==first["trials"]
    assert not good(client.get(root))["project"]["head_id"]
    assert client.post(path+"/compare",json=dict(body,family="fake")).status_code==409
    assert client.post(path+"/compare",json=dict(body,held_ids=["missing"])).status_code==409
    assert client.post(path+"/compare",json=dict(body,held_ids=["A","A"])).status_code==409
    assert client.post(path+"/compare",json=dict(body,selections=[pick(drawing,["A","B","C"])])).status_code==409
    assert client.post(path+"/compare",json=dict(body,override=True)).status_code==422
    target = first["trials"][1]["proposal"]
    head = save(client,path,dict(base,selections=target["picks"],lock=True))
    assert client.post(path+"/compare",json=body).status_code==409
    result = good(client.get(root+"/revisions/"+head))
    assert result["revision"]["data"]["groups"][0]["assignments"]==family["options"][1]["assignments"]
    assert len(result["assignment_decisions"])==3 and result["job"]["result"]["exact"]


@pytest.mark.parametrize("preserved",["selected","held","excluded","taught"])
def test_every_trial_preserves_individual_choices_exclusions_and_teaching(project_client, preserved):
    client, root, _, path = setup(project_client)
    base, drawing = start(client,root,path)
    chosen = pick(drawing,["A"])
    if preserved=="taught":
        head = save(client,path,dict(base,selections=[chosen]))
        base,drawing = start(client,root,path,head)
        assert drawing["undoable_ids"]==["A"]
    body = dict(base,family=drawing["families"][0]["key"])
    if preserved!="taught":
        compare(client,path,body)
    if preserved=="selected":
        body.update(selections=[chosen])
    if preserved=="held":
        body.update(held_ids=["A"])
    if preserved=="excluded":
        body.update(excluded_ids=["A"])
    report = compare(client,path,body)
    assert report["timing"]["cache_hits"]==0 and len(report["trials"])==4
    for trial in report["trials"]:
        assert trial["passed"]
        picks, = trial["proposal"]["picks"]
        assert set(picks["ids"])=={"B","C"}
        assert trial["after"]==(3 if preserved in ("selected","taught") else 2)
    assert all(d["changed"]==2 for d in report["differences"])


def test_position_rules_cover_the_same_rows_and_consent_is_per_request(project_client,monkeypatch):
    rows = ("id,SMILES\n" + "".join(
        f"internal-{n},c1cccnc1{link}c2ccc(-c3ccc({tail})cc3)cc2\n"
        for n,(link,tail) in enumerate([("N","C"),("O","F"),("C","Cl"),("N","Br"),("C","C")]))).encode()
    client,root,_,path=setup(project_client,rows)
    base, drawing=start(client,root,path,core="[*:2][*:1]c1ncccc1")
    assert len(drawing["position_choices"])==3
    prompts=[]
    def complete(prompt,**options):
        assert "internal-" not in prompt and base["job_id"] not in prompt
        prompts.append(json.loads(prompt.splitlines()[-1]))
        return '{"tool":"finish","trial":2}', {}
    monkeypatch.setattr(sdk,"complete",complete)
    for i,consent in enumerate((False,True,False)):
        report=compare(client,path,base,excluded_ids=["internal-0"],use_model=True,model_mode="single",
                       instruction="请在首个环系后切开",include_structures=consent)
        assert report["selected"]==2 and report["rounds"]==1
        assert report["timing"]["cache_hits"]==(3 if i else 0)
        for trial, position in zip(report["trials"], drawing["position_choices"],strict=True):
            picks = trial["proposal"]["picks"]
            assert trial["passed"] and trial["proposal"]["choice"]==position["id"]
            assert {k:p["option"] for p in picks for k in p["ids"]}=={
                k:v for k,v in position["options_by_id"].items() if k!="internal-0"}
        if consent:
            examples = prompts[-1]["examples"]
            assert len({e["molecule"] for e in examples})==3
            assert all(set(e["by_trial"])=={"1","2","3"} for e in examples)
        else:
            assert "examples" not in prompts[-1] and "[*:" not in str(prompts[-1])
    assert len(prompts)==3 and not good(client.get(root))["versions"]


def test_snapshot_changed_while_model_worked_discards_answer(project_client,monkeypatch):
    client,root,_,path=setup(project_client)
    base, drawing=start(client,root,path)
    def change_job(prompt,**opts):
        with client.app.state.store.connection(write=True) as db:
            db.execute("UPDATE jobs SET result=result||' ' WHERE id=?",(base["job_id"],))
        return '{"tool":"finish","trial":2}', {}
    monkeypatch.setattr(sdk,"complete",change_job)
    result=client.post(path+"/compare",json=dict(base,use_model=True,family=drawing["families"][0]["key"]))
    assert result.status_code==409 and not good(client.get(root))["versions"]


def test_uncommitted_override_is_protected_but_never_counted_as_past_teaching(project_client,monkeypatch):
    client,root,_,path=setup(project_client)
    base,drawing=start(client,root,path)
    original=pick(drawing,["A"])
    head=save(client,path,dict(base,selections=[original]))
    base,drawing=start(client,root,path,head)
    family,=drawing["families"]
    taught,=[o["key"] for o in family["options"] if "A" in o["suggested_ids"]]
    changed=next(o["key"] for o in family["options"] if o["key"]!=taught)
    prompts=[]
    def complete(prompt,**options):
        prompts.append(json.loads(prompt.splitlines()[-1]))
        return '{"tool":"abstain"}',{}
    monkeypatch.setattr(sdk,"complete",complete)
    for option,count in [(taught,1),(changed,0)]:
        selection=dict(family=family["key"],option=option,ids=["A"])
        result=compare(client,path,base,use_model=True,family=family["key"],selections=[selection])
        assert all(row["taught_checked"]==count for row in prompts[-1]["measured"])
        for trial in result["trials"]:
            assert all("A" not in pick["ids"] for pick in trial["proposal"]["picks"])
    assert good(client.get(root))["project"]["head_id"]==head
