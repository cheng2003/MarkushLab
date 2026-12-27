"""Position-aware cuts across different families. No real records or model calls."""
from copy import deepcopy
import pytest

from markush.chemistry import import_csv, normalize_markush_smiles, split_linked_r_values
from markush.cut_preferences import check_preference
from markush.stage1_drawing import catalog
from tests.support import stage_01
from tests.support.stage1_drawing import setup,start,save
from tests.support.workflow import good

project_client = stage_01.project_client

BASE = "COc1nc({})cc(Br)c1"
AMIDES = ["C(=O)NC2CCOCC2","S(=O)(=O)NCC","C(=O)Nc2ncccn2"]
PAIR = "[*:8][*:13]"
TRIPLE = PAIR+"[*:6]"


def batch(tails):
    return ("id,SMILES\n"+"".join(f"T{i},{BASE.format(t)}\n" for i,t in enumerate(tails))).encode()


def options(tail, pattern=PAIR):
    formula = dict(core=normalize_markush_smiles(BASE.format(pattern)),x_sites=None,atom_choices=None)
    trial = catalog(dict(formula=formula,records=import_csv(batch([tail]), retain_unspecified=True),protected=[],history={}))
    return formula["core"], [o["assignments"] for f in trial["families"] for o in f["options"]]


@pytest.mark.parametrize("tail,pattern,request_text,expected", [
    ("OCCN(C)C",PAIR,"R8从氧开始，直到胺氮前的碳为止，胺氮及剩余部分归R13",1),
    ("OCCNC(=O)C",PAIR,"R8从氧开始，到紧挨胺氮的碳为止。胺氮及其余部分归R13",0),
    ("OCCN2CCC2",PAIR,"R13以胺氮开始",1),
    ("CCCOC2CC2",TRIPLE,"R8为直链亚烷基，R13为单个杂原子，剩余归R6",1),
    ("CC(C)OCC",TRIPLE,"R8为直链亚烷基，R13为单个杂原子，剩余归R6",0),
    ("CCNCC",TRIPLE,"R8为直链亚烷基，R13为单个杂原子，剩余归R6",1),
    ("CCSCC",TRIPLE,"R8是直链亚烷基，R13仅含一个杂原子及其氢，剩余归R6",1),
    ("CCNCC",TRIPLE,"R8为直链亚烷基，R13为单个杂原子，剩余归R13",0),
    ("CCNCC",TRIPLE,"R8不是直链亚烷基，R13为单个杂原子",0),
    ("COC",PAIR,"只把醚氧给R13",0),
    ("CNC",PAIR,"只把氮给R8",0),
])
def test_whole_preference_checks_chemical_boundaries(tail,pattern,request_text,expected):
    core,candidates=options(tail,pattern)
    assert candidates
    matches=[p for p in candidates if check_preference(request_text,core,dict(assignments=p,classes=[1]))[0]]
    assert len(matches)==expected


def test_shared_boundary_has_two_real_plans_and_respects_one_prior_decision(project_client):
    client,root,_,path=setup(project_client,batch(AMIDES+["C(=O)N(C)CC"]))
    body,t=start(client,root,path,core=BASE.format(PAIR))
    report=good(client.post(path+"/assist",json=body))
    group, = report["shared"]
    assert group["ids"]==["T0","T1","T2"]
    assert len(group["choices"])==2 and not report["selections"]
    for choice in group["choices"]:
        assert choice["after"]==3
        assert {k for p in choice["picks"] for k in p["ids"]}==set(group["ids"])
        plan=good(client.post(path+"/preview",json=dict(body,selections=choice["picks"])))
        assert plan["strict"]["after"]==3
    one=next(p for p in group["choices"][0]["picks"] if "T0" in p["ids"])
    rev=save(client,path,dict(body,selections=[dict(one,ids=["T0"])]))
    body,t=start(client,root,path,rev,core=BASE.format(PAIR))
    report=good(client.post(path+"/assist",json=body))
    group,=report["shared"]
    assert group["ids"]==["T1","T2"] and group["taught"]==["T0"]
    assert group["suggested"]==group["choices"][0]["key"]
    assert {k for p in report["selections"] for k in p["ids"]}=={"T0"}


def test_true_shared_preference_does_not_approve_extra_structures(project_client):
    client,root,_,path=setup(project_client,batch(["CCOC2CCC2","CCCSCC","CCNCC"]))
    body,_=start(client,root,path,core=BASE.format(TRIPLE))
    text="从母核向外，R8 是直链亚烷基，R13 仅含紧随其后的单个杂原子及其氢，剩余归 R6。"
    report=good(client.post(path+"/assist",json=dict(body,instruction=text)))
    assert report["drawing_summary"]["applied"]==3
    assert sorted(report["learned_ids"]) == ["T0", "T1", "T2"]
    assert set(report["drawing_summary"]["batch_sources"]) == set(report["learned_ids"])
    assert report["preflight"]["extra_count"]>0 and not report.get("preview_id")
    assert not report["questions"] and not report["follow_up"]
    assert not good(client.get(root))["project"]["head_id"]


def test_one_interpretation_for_distinct_classes_rechecks_without_selecting(project_client,monkeypatch,tmp_path):
    import json
    from markush import workbuddy_sdk as sdk
    (tmp_path/"instance"/"auto-linked-chain-ai").touch()
    calls=[]
    def reply(prompt,**kw):
        calls.append(prompt)
        return json.dumps(dict(tool="interpret",conditions={"R8":"亚甲基","R13":"其余"})),{}
    monkeypatch.setattr(sdk,"api_keys",lambda:[])
    monkeypatch.setattr(sdk,"available",lambda:True)
    monkeypatch.setattr(sdk,"complete",reply)
    client,root,_,path=setup(project_client,batch(["COC","CNCC","CCCCC","CCCl","NCC"]))
    body,t=start(client,root,path,core=BASE.format(PAIR))
    body["instruction"]="靠母核的 R8 只想要一个 CH2，远处那一截放 R13"
    prep=good(client.post(path+"/assist",json=body))
    assert not calls and prep["follow_up"] and not prep["selections"]
    report=good(client.post(path+"/compare",json=dict(body,family=prep["follow_up"],interpret=True,
                                                      use_model=True,held_ids=["T3"],excluded_ids=["T4"])))
    assert len(calls)==1 and report["model_status"]=="interpreted" and report["preselected"] is None
    combined=report["combined"]
    assert combined and combined["ids"]==["T0","T1","T2"] and len(combined["picks"])>=2
    assert combined["after"]==3 and not good(client.get(root))["project"]["head_id"]
    preview=good(client.post(path+"/preview",json=dict(body,selections=combined["picks"],excluded_ids=["T4"])))
    assert preview["strict"]["extra_count"]==combined["extra_count"]
    assert preview["strict"]["preference_review"]



@pytest.mark.parametrize("conditions", [
    {"R8":"亚乙基","R13":"其余"},
    {"R8":"亚乙基","R6":"其余"},
    {"R8":"其余","R13":"氮","R6":"甲基"},
])
def test_remainder_cannot_hide_another_variable(conditions):
    from markush.cut_preferences import verify_interpretation
    core,items=options("CCNC",TRIPLE)
    trial_rows=[dict(trial=i+1,proposal=dict(assignments=a,classes=[1]),passed=True) for i,a in enumerate(items)]
    with pytest.raises(ValueError):
        verify_interpretation(conditions,core,trial_rows,"R8拿亚乙基，其余按上次分配")



def test_disconnection_prevents_a_second_model_turn(project_client,monkeypatch):
    from fastapi import Request
    from markush import workbuddy_sdk as sdk
    calls=[]
    def response(*args,**kwargs):
        calls.append(1)
        return '{"tool":"inspect","codes":["P1"]}',{}
    async def disconnected(_):
        return bool(calls)
    monkeypatch.setattr(Request,"is_disconnected",disconnected)
    monkeypatch.setattr(sdk,"api_keys",lambda:[])
    monkeypatch.setattr(sdk,"available",lambda:True)
    monkeypatch.setattr(sdk,"complete",response)
    client,root,_,path=setup(project_client)
    body,t=start(client,root,path)
    report=good(client.post(path+"/compare",json=dict(body,family=t["families"][0]["key"],
                   use_model=True,model_mode="multi",instruction="希望缩短一节")))
    assert len(calls)==1 and report["model_status"]=="cancelled"
    assert report["preselected"] is None and not good(client.get(root))["project"]["head_id"]



@pytest.mark.parametrize("tails", [["CBr","CN"],["Nc2ccccc2","NCC"],["OC","CNC"]])
def test_uncertain_preference_does_not_prefill_an_ordinary_cut_even_in_mixed_batches(project_client,tails):
    from tests.support.workflow import wait_job
    client,root,_,path=setup(project_client,batch(tails))
    job=good(client.post(path,json=dict(core=BASE.format(PAIR),expected_head=None,check_cut_preference=True)))["job_id"]
    trial=wait_job(client,root,job)
    assert not trial["auto"] and trial["families"]
    body=dict(job_id=job,expected_head=None,instruction="按第一组未录入的特殊偏好处理")
    report=good(client.post(path+"/assist",json=body))
    assert not report["selections"] and not report.get("preview_id")
    assert {k for q in report["questions"] for k in q["ids"]}=={"T0","T1"}
    assert client.post(path+"/preview",json=body).status_code==409
    assert not good(client.get(root))["project"]["head_id"]


def test_preference_reviewed_recuts_keep_exact_lesson_on_reopen(project_client):
    from tests.support.workflow import wait_job
    client,root,_,path=setup(project_client,batch(["CBr","CF"]))
    core=BASE.format(PAIR)
    job=good(client.post(path,json=dict(core=core,expected_head=None,check_cut_preference=True)))["job_id"]
    wait_job(client,root,job)
    body=dict(job_id=job,expected_head=None,instruction="R8为单键直连")
    report=good(client.post(path+"/assist",json=body))
    assert {k for p in report["selections"] for k in p["ids"]}=={"T0","T1"}
    head=save(client,path,dict(body,selections=report["selections"]))
    body,t=start(client,root,path,head,core=core)
    assert set(t["undoable_ids"])=={"T0","T1"} and not t["auto_ids"]
    restored=good(client.post(path+"/assist",json=body))
    assert {k for p in restored["selections"] for k in p["ids"]}=={"T0","T1"}
    assert restored["selections"] == report["selections"]
    options = {(f["key"], o["key"]): o["assignments"] for f in t["families"] for o in f["options"]}
    for selection in restored["selections"]:
        values = options[selection["family"], selection["option"]]
        for key in selection["ids"]:
            assert "R8=[*:8]-[*:1]" in values[key]
            assert "R13=" + ("Br" if key == "T0" else "F") + "C[*:1]" in values[key]
    # Input COc1nc(CBr)... or COc1nc(CF)... has the same 4-5 scaffold edge in both rows.
    packet = good(client.get(root + "/revisions/" + head + "/workspace/variables"))
    assert [row["id"] for row in packet["rows"]] == ["T0", "T1"]
    for row in packet["rows"]:
        bond, = row["cells"]["0/R8"]
        tail, = row["cells"]["0/R13"]
        assert (bond["atoms"], bond["attachments"], bond["bond_indices"]) == ([], [4, 5], [4])
        assert (tail["atoms"], tail["attachments"], tail["bond_indices"]) == ([5, 6], [4], [4, 5])



def test_confirmed_choice_is_kept_but_never_a_shared_boundary_vote(project_client):
    client, root, _, path = setup(project_client, batch(AMIDES + ["C(=O)N(C)CC"]))
    core = BASE.format(PAIR)
    body, trial = start(client, root, path, core=core)
    group, = good(client.post(path + "/assist", json=body))["shared"]
    one = next(p for p in group["choices"][0]["picks"] if "T0" in p["ids"])
    saved = save(client, path, dict(body, selections=[dict(one, ids=["T0"])], manual_ids=["T0"]))
    body, trial = start(client, root, path, saved, core=core)
    report = good(client.post(path + "/assist", json=body))
    assert {k for p in report["selections"] for k in p["ids"]} == {"T0"}
    assert all(not q["taught"] and not q["suggested"] for q in report["shared"])
    from markush.substituents.drawing.catalog import history_for, history_protection
    from markush.storage import decode
    with client.app.state.store.connection() as db:
        rules = decode(db.execute("SELECT data FROM revisions WHERE id=?", (saved,)).fetchone()[0])
        history = history_for(db, saved)
    assert history_protection(rules["groups"][0], history) == ({"T0"}, set())
