"""Separate batch goals must never adopt a drawing or borrow another goal's job."""
from time import sleep

import pytest

from markush.workspace_design import compare_designs
from tests.support.workspace_v2 import lab, post, upload, wait, TABLE
from tests.support.workspace_design import SAMPLES


def test_goal_and_intensity_bind_the_batch_and_only_groups_can_be_adopted(lab):
    client,root,_=lab
    batch=upload(client,root,SAMPLES).json()["batch_id"]
    path=root+"/batches/"+batch+"/design-runs"
    def send(**values):
        return post(client,path,json=dict(expected_head=None, **values))["job_id"]
    ids=dict(balanced=send(),single=send(goal="single"),extended=send(goal="single",intensity="extended"),
             series=send(goal="series"))
    assert len(set(ids.values()))==4 and send(goal="single")==ids["single"]
    assert post(client,path)["job_id"]==ids["balanced"]
    for bad in [dict(goal="bogus"),dict(goal="series",intensity="extended"),dict(draft_author=1)]:
        assert client.post(path,json=bad).status_code==422
    assert client.post(path,json=dict(expected_head="old")).status_code==409
    for slot,job in ids.items():
        result=wait(client,root+"/jobs/"+job)
        spec=result["design"]
        assert spec["goal"]==("single" if slot=="extended" else slot)
        assert spec["intensity"]==("extended" if slot=="extended" else "standard")
        assert spec["batch"]==batch and result["candidates"]
        if slot=="series":
            assert not result["shelf"]["options"] and result["shelf"]["status"]=="grouped"
        if slot in ("single","extended"):
            assert result["shelf"]["status"] in ("found","equivalent")
            assert client.post(path+"/adopt",json=dict(job_id=job,confirmed=True)).status_code==409
    state=client.get(root+"/workspace").json()
    assert state["design"]["id"]==ids["balanced"]
    assert {k:v["id"] for k,v in state["design_runs"].items()}=={k:v for k,v in ids.items() if k!="balanced"}
    assert not client.get(root).json()["versions"]
    apply=dict(job_id=ids["series"],confirmed=True,goal="series")
    assert client.post(path+"/adopt",json=dict(apply,goal="balanced")).status_code==409
    saved=post(client,path+"/adopt",json=apply)
    wait(client,root+"/jobs/"+saved["job_id"])
    state=client.get(root).json()
    assert len(state["versions"])==1
    assert sum(j["kind"]=="total_formula" for j in state["jobs"])==1
    assert client.post(path,json=dict(goal="single",expected_head=None)).status_code==409
    assert client.post(path+"/adopt",json=apply).status_code==409


def test_single_baseline_verified_and_invalid_inputs_separated(lab):
    client,root,_=lab
    batch=upload(client,root,TABLE+"099,bad\n").json()["batch_id"]
    path=root+"/batches/"+batch+"/design-runs"
    job=post(client,path,json=dict(goal="single"))["job_id"]
    shelf=wait(client,root+"/jobs/"+job)["shelf"]
    assert shelf["status"]=="equivalent" and shelf["options"]==[]
    assert sorted(shelf["existing"]["matched"])==["001","010","011"]
    assert not shelf["existing"]["unresolved"]
    assert client.get(root+"/workspace").json()["design"] is None
    assert not client.get(root).json()["versions"]


@pytest.mark.parametrize("extended", [True,False])
def test_bounded_search_retains_partial_group_when_other_paths_stop(monkeypatch,extended):
    from markush.chem_input import import_csv
    from markush import workspace_design as module
    rows=import_csv((TABLE+"100,C1CC1\n").encode(),retain_unspecified=True)
    groups=[dict(core="[*:1]Oc1ccc(F)cc1",name="A",assignments={r["id"]:{} for r in rows[:3]}),
            dict(core="C1CC1",name="B",assignments={"100":{}})]
    budgets=[]
    def limited(data,*,time_limit,deep,preview,previous):
        assert preview and previous is None
        budgets.append((time_limit,deep))
        return dict(status="search_limited")
    def stop(*args,**kwargs):
        raise ValueError("unavailable")
    monkeypatch.setattr(module,"propose_total_formula",limited)
    monkeypatch.setattr(module,"experiment",stop)
    out=compare_designs(rows,[dict(groups=groups)],lambda *_:None,goal="single",extended=extended)
    assert budgets==[(module.search_budget(rows,groups,single=True,extended=extended),extended)]
    assert (30 <= budgets[0][0] <= 240 if extended else 5 <= budgets[0][0] <= 15)
    assert out["limited"] and out["status"]=="partial"
    assert [p["id"] for p in out["options"][0]["unresolved"]]==["100"]
    assert len(out["baseline"])==2


def test_legacy_run_and_old_inputs_cannot_be_rebound():
    from markush.storage import encode
    from markush.workspace_runs import identify, identities
    rows=[dict(id="01",key="CC",line=2,problems=[])]
    legacy=dict(request_key="workspace:scaffolds:b",target="b",kind="scaffolds",
                payload=encode(dict(records=rows,workspace_compare=True)))
    keys=identities("b",rows)
    assert identify(legacy,"b",rows,keys)=="balanced"
    assert identify(legacy,"b",[],identities("b",[])) is None
    assert identify(dict(legacy,kind="coverage"),"b",rows,keys) is None
    assert identify(dict(legacy,payload=encode(dict(records=rows,workspace_compare=True,draft_author="w"))),
                    "b",rows,keys) is None
    key,(_,spec)=next((k,v) for k,v in keys.items() if v[0]=="single")
    assert key not in identities("other",rows) and key not in identities("b",[])
    swapped=dict(legacy,request_key=key,payload=encode(dict(records=rows,workspace_compare=True,
                                                          design=dict(spec,goal="series"))))
    assert identify(swapped,"b",rows,keys) is None


def test_retry_keeps_the_original_goal_and_rejects_replaced_batches(lab,monkeypatch):
    from markush import work
    client,root,secret=lab
    batch=upload(client,root).json()["batch_id"]
    path=root+"/batches/"+batch+"/design-runs"
    def fail(*args,**kwargs):
        raise ValueError("interrupted")
    with monkeypatch.context() as context:
        context.setattr(work,"propose",fail)
        jobs=[]
        for goal in ("single","series"):
            identifier=post(client,path,json=dict(goal=goal))["job_id"]
            url=root+"/jobs/"+identifier
            for _ in range(120):
                if client.get(url).json()["status"]=="failed":
                    break
                sleep(.05)
            assert client.get(url).json()["status"]=="failed"
            jobs.append(url)
    post(client,"/api/login",json=dict(username="peer",password=secret))
    assert client.post(jobs[0]+"/retry").status_code==404
    assert client.post(path,json=dict(goal="single")).status_code==404
    post(client,"/api/login",json=dict(username="writer",password=secret))
    assert post(client,jobs[0]+"/retry")["job_id"]==jobs[0].rsplit("/",1)[1]
    assert wait(client,jobs[0])["design"]["goal"]=="single"
    assert client.get(jobs[1]).json()["status"]=="failed"
    assert client.post(jobs[0]+"/retry").status_code==409
    # Only the legacy import can replace a batch. The validation-only path must refuse.
    assert upload(client,root,SAMPLES).status_code==409
    replacement=upload(client,root,SAMPLES,query="").json()
    assert replacement["batch_id"]!=batch
    wait(client,root+"/jobs/"+replacement["job_id"])
    assert client.post(jobs[1]+"/retry").status_code==409
    assert client.get(root+"/workspace").json()["design_runs"]=={}
    assert client.get(root).json()["versions"]==[]


def test_tied_single_candidates_preserve_both_carbon_domains(monkeypatch):
    from markush.chem_input import import_csv
    from markush import workspace_design as module
    rows=import_csv(b"ID,SMILES\n01,Fc1ccccc1\n02,Fc1ccncc1\n",retain_unspecified=True)
    groups=[dict(core=row["key"],name=row["id"],assignments={row["id"]:[]}) for row in rows]
    def option(label):
        return dict(core="Fc1cc[cH:1]cc1",x_sites=1,atom_choices={"X1":[label,"N"]})
    first,second=option("C"),option("CH")
    monkeypatch.setattr(module,"propose_total_formula",lambda *a,**kw:dict(group=first))
    monkeypatch.setattr(module,"experiment",lambda *a,**kw:dict(limited=False,proposals=[]))
    comparison=compare_designs(rows,[dict(groups=groups,alternatives=[dict(groups=[second])])],
                               lambda *_:None,goal="single")
    assert comparison["status"]=="found"
    assert [item["group"]["atom_choices"] for item in comparison["options"]]==[
        second["atom_choices"],first["atom_choices"]]
    assert all(len(item["matched"])==2 for item in comparison["options"])
