"""Integrated first-drawing, teaching and exception tests with isolated, synthetic batches."""
from copy import deepcopy

import pytest

from markush.chemistry import import_csv, normalize_markush_smiles, rebuild
from markush.contracts import CoreEdit, Revision
from markush.core_edit import plan_edit
from markush.stage1_candidates import solve_rows
from markush.stage1_drawing import catalog, drawing_key, history_protection
from markush.stage1_mutations import combo_key
from test_stage_01 import project_client, save_rules
from test_workflow import good, wait_job

BASE = "N#Cc1cc(Cl)cc({})c1"
CORE = BASE.format("[*:17][*:26][*:32]")


def sample(tails=("CO","CN","CO")):
    return ("id,SMILES\n"+"".join(f"{chr(65+i)},{BASE.format(tail)}\n" for i,tail in enumerate(tails))).encode()


def setup(project_client, data=None, auto=False):
    client, root = project_client
    imported = good(client.post(root+"/imports", params={"auto_draft":auto},
                                files={"file":("test.csv",data or sample())}))
    wait_job(client,root,imported["job_id"])
    batch = imported["batch_id"]
    return client, root, batch, root+"/batches/"+batch+"/drawing"


def start(client, root, path, head=None, core=CORE, choices=None):
    body = dict(core=core, expected_head=head, atom_choices=choices)
    job = good(client.post(path,json=body))["job_id"]
    result = wait_job(client,root,job)
    return dict(job_id=job,expected_head=head),result


def pick(trial, ids):
    family, = trial["families"]
    option, = [o for o in family["options"]
               if {"R17=C([*:1])[*:17]", "R26=[*:1]-[*:2]"} <= set(o["assignments"][ids[0]])]
    return dict(family=family["key"], option=option["key"], ids=ids)


def save(client, path, body):
    plan = good(client.post(path+"/preview",json=body))
    assert plan["strict"]["requires_confirmation"] and not plan["strict"].get("blocked_reasons")
    token = dict(expected_head=body["expected_head"],preview_id=plan["preview_id"],confirmed=True)
    return good(client.post(path+"/apply",json=token))["revision_id"]


def test_first_drawing_only_accepts_server_options_and_commits_once(project_client):
    client,root,_,path = setup(project_client)
    body, trial = start(client, root, path)
    assert not trial["auto_ids"] and not trial["pending"]
    family, = trial["families"]
    assert set(family["ids"])=={"A","B","C"} and len(family["options"])==4
    chosen = pick(trial,["A","B"])
    for updates in (dict(selections=[chosen,chosen]),dict(selections=[dict(chosen,option="fake")]),
                    dict(selections=[dict(chosen,ids=["A","missing"])]),
                    dict(selections=[chosen],excluded_ids=["A"]),dict(undo_ids=["B"]),
                    dict(lock=True,excluded_ids=["A"])):
        assert client.post(path+"/preview",json={**body,**updates}).status_code==409
    assert client.post(path+"/preview",json=dict(body, assignments={"X":[]})).status_code==422
    plan = good(client.post(path+"/preview",json=dict(body,selections=[chosen],lock=True,excluded_ids=["C"])))
    assert not good(client.get(root))["project"]["head_id"]
    token = dict(preview_id=plan["preview_id"],expected_head=None,confirmed=True)
    assert client.post(path+"/apply",json=dict(token,confirmed=False)).status_code==409
    result = good(client.post(path+"/apply",json=token))
    assert good(client.post(path+"/apply",json=token))==result
    view = good(client.get(root+"/revisions/"+result["revision_id"]))
    assert len(good(client.get(root))["versions"])==1
    assert {r["id"] for r in view["assignment_decisions"]}=={"A","B"}
    assert view["job"]["result"]["unassigned_ids"]==["C"]
    assert client.post(path+"/preview",json=dict(body,selections=[chosen])).status_code==409
    _,next_trial = start(client,root,path,result["revision_id"])
    assert next_trial["protected_ids"]==["A","B"] and next_trial["excluded_ids"]==["C"]
    assert not next_trial["undoable_ids"]


def test_teaching_survives_title_change_exclusion_and_partial_undo_without_touching_other_rows(project_client):
    client,root,batch,path = setup(project_client)
    old = dict(name="旧组",core=BASE.format("[*:17]"),assignments={"A":["OC[*:17]"],"B":["NC[*:17]"],"C":["OC[*:17]"]})
    original,_ = save_rules(client,root,batch,[old])
    body,t = start(client,root,path,original)
    selected = pick(t,["A","B"])
    revision = save(client,path,dict(body,selections=[selected],excluded_ids=["C"]))
    view = good(client.get(root+"/revisions/"+revision))
    first = view["revision"]["data"]
    assert len(first["groups"])==2
    assert first["groups"][0]["assignments"]=={"C":["OC[*:17]"]}
    updated = good(client.post(root+"/revisions",json=dict(first,title="更改标题",parent_id=revision)))
    wait_job(client,root,updated["job_id"])
    body,t = start(client,root,path,updated["revision_id"])
    assert t["excluded_ids"]==["C"]
    assert set(t["undoable_ids"])=={"A","B"}
    assert set(next(o for o in t["families"][0]["options"] if o["key"]==selected["option"])["suggested_ids"])=={"A","B"}
    temp = save(client,path,dict(body,excluded_ids=["B","C"]))
    body,t = start(client,root,path,temp)
    assert set(t["excluded_ids"])=={"B","C"} and "B" in t["undoable_ids"]
    revision = save(client,path,dict(body,undo_ids=["B"]))
    final = good(client.get(root+"/revisions/"+revision))
    restored, retained = final["revision"]["data"]["groups"]
    assert restored["assignments"]=={"C":["OC[*:17]"],"B":["NC[*:17]"]}
    assert retained["assignments"]=={"A":first["groups"][1]["assignments"]["A"]}
    assert final["job"]["result"]["exact"]
    _,t = start(client,root,path,revision)
    assert t["undoable_ids"]==["A"] and t["excluded_ids"]==["C"]
    _,new = start(client,root,path,revision,BASE.format("[*:17][*:26][*:42]"))
    assert not new["undoable_ids"] and not new["excluded_ids"]


def test_existing_auto_draft_can_use_user_drawing_without_moving_excluded_rows(project_client):
    client,root,_,path = setup(project_client,auto=True)
    current = good(client.get(root))["project"]["head_id"]
    assert current
    view = good(client.get(root+"/revisions/"+current))
    wait_job(client,root,view["job"]["id"])
    body,t = start(client,root,path,current)
    assert not t["protected_ids"]
    new = save(client,path,dict(body,selections=[pick(t,["A","B"])],excluded_ids=["C"]))
    previous = good(client.get(root+"/revisions/"+current))["revision"]["data"]
    assert previous==view["revision"]["data"]
    after = good(client.get(root+"/revisions/"+new))
    owner = next(g for g in after["revision"]["data"]["groups"] if "C" in g["assignments"])
    assert owner["assignments"]["C"]==next(g["assignments"]["C"] for g in previous["groups"] if "C" in g["assignments"])
    assert after["job"]["result"]["exact"]


def test_first_preview_cannot_overwrite_new_head_or_changed_trial(project_client):
    client,root,batch,path = setup(project_client)
    body,t = start(client,root,path)
    choice = dict(body,selections=[pick(t,["A"])])
    plan = good(client.post(path+"/preview",json=choice))
    token = dict(expected_head=None,preview_id=plan["preview_id"],confirmed=True)
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=result||' ' WHERE id=?",(body["job_id"],))
    assert client.post(path+"/apply",json=token).status_code==409
    second = good(client.post(path+"/preview",json=choice))
    other,_ = save_rules(client,root,batch,[dict(name="G",core=BASE.format("[*:17]"),assignments={"A":["OC[*:17]"]})])
    assert client.post(path+"/apply",json=dict(token,preview_id=second["preview_id"])).status_code==409
    assert good(client.get(root))["project"]["head_id"]==other


def test_explicit_limits_stay_intact_in_batch_and_inclusion_plan(project_client):
    client,root,batch,path = setup(project_client)
    allowed = [["OC[*:17]"]]
    g = dict(name="G",core=BASE.format("[*:17]"),assignments={"A":allowed[0]},combinations=allowed)
    first,_ = save_rules(client,root,batch,[g])
    _,trial = start(client,root,path,first)
    assert trial["protected_ids"]==["A"]
    edit = dict(group="G",replacement=g["core"],retry_saved=True)
    plan = good(client.post(root+"/revisions/"+first+"/core/preview",json=edit))
    assert plan["strict"]["unchanged"]
    assert plan["include_unassigned"]["include_ids"]==["C"]
    assert "已限定" in plan["strict"]["unassigned_scan"]["pending"][0]["reason"]
    token = dict(preview_id=plan["preview_id"],choice="include_unassigned",confirmed=True)
    apply = root+"/revisions/"+first+"/core/apply"
    assert client.post(apply,json=dict(token,confirmed=False)).status_code==409
    after = good(client.post(apply,json=token))
    assert good(client.post(apply,json=token))==after
    group, = good(client.get(root+"/revisions/"+after["revision_id"]))["revision"]["data"]["groups"]
    assert group["combinations"]==allowed and set(group["assignments"])=={"A","C"}


def test_edit_additions_are_a_separate_plan_and_do_not_steal_another_group():
    data = b"id,SMILES\nA,COc1ncc(F)cc1Cl\nB,COc1ncc(Br)cc1C\nC,COc1ncc(OC)cc1C#N\nD,COc1ncc(F)cc1C\n"
    rows = import_csv(data)
    previous = Revision(batch_id="test",stage=1,title="试算",groups=[
        dict(name="G",core="COc1ncc([*:5])cc1Cl",assignments={"A":["F[*:5]"]}),
        dict(name="other",core=rows[3]["key"],assignments={"D":[]})]).model_dump()
    original = deepcopy(previous)
    result = plan_edit(previous,rows,CoreEdit(group="G",replacement="COc1ncc([*:5])cc1[*:18]"))
    assert previous==original
    assert result["strict"]["outcome"]["verified_ids"]==["A","D"]
    assert result["include_unassigned"]["summary"]["include_ids"]==["B","C"]
    assert result["include_unassigned"]["rules"]["groups"][1]==original["groups"][1]
    assert result["include_unassigned"]["outcome"]["exact"]


@pytest.mark.parametrize("core,targets,counts",[
    ("[*:19]c1ccc([*:27])cc1",["Fc1ccc(Cl)cc1","Fc1ccc(F)cc1"],[2,0]),
    ("COc1cc2cc([*:4])ccc2cc1",["COc1cc2cc(OC)ccc2cc1"],[1]),
    ("CC([*:2])([*:3])N",["CC(F)(Cl)N"],[2]),
    (BASE.format("[*:17]([*:26])[*:32]"),[BASE.format("C(N)O")],[2]),
    (BASE.format("[*:17]2[*:26][*:32]2"),[BASE.format("C2CN2")],[2]),
])
def test_ambiguous_ordinary_branch_and_ring_solutions_roundtrip_but_never_auto_select(core,targets,counts):
    data = "id,SMILES\n"+"".join(f"{i},{value}\n" for i,value in enumerate(targets))
    rows = import_csv(data.encode(), retain_unspecified=True)
    core = normalize_markush_smiles(core)
    auto, pending = solve_rows(dict(core=core),rows)
    for row,num in zip(rows,counts,strict=True):
        if not num:
            assert row["id"] in auto
            continue
        assert row["id"] not in auto
        assert len(pending[row["id"]]["options"])==num
        for terms in pending[row["id"]]["options"]:
            assert rebuild(core,terms)==row["key"]


def test_truncated_and_invalid_rows_never_enter_automatic_or_manual_selections():
    data = sample(("C"*29,"NCOSF"))+b"bad,broken(\n"
    formula = dict(core=BASE.format("[*:17][*:26][*:32][*:45][*:51]"))
    result = catalog(dict(records=import_csv(data),formula=formula,protected=[],history={}))
    assert result["auto_ids"]==["B"] and not result["families"]
    assert set(r["id"] for r in result["pending"])=={"A","bad"}


@pytest.mark.parametrize("ring", ["c1ccc({})cc1", "c1nnc({})cc1"])
def test_symmetric_choices_keep_attachment_direction_for_prefixes(ring):
    core = normalize_markush_smiles("[*:4]"+ring.format("[*:17]"))
    rows = import_csv(("id,SMILES\nA,OC"+ring.format("C#N")+"\n").encode())
    result = catalog(dict(records=rows,formula=dict(core=core),protected=[],history={}))
    assert not result["auto_ids"] and not result["position_choices"]
    family, = result["families"]
    assert {combo_key(o["assignments"]["A"]) for o in family["options"]} == {
        combo_key(["OC[*:4]", "N#C[*:17]"]), combo_key(["OC[*:17]", "N#C[*:4]"])}


def test_batch_position_rules_select_only_verified_cut_options_and_skip_protected_rows():
    core = normalize_markush_smiles("[*:2][*:1]c1ncccc1")
    rows = import_csv(b"""id,SMILES
A,c1cccnc1Nc2ccc(-c3ccc(C)cc3)cc2
B,c1cccnc1Oc2ccc(-c3ccc(F)cc3)cc2
C,c1cccnc1Cc2ccc(-c3ccc(Cl)cc3)cc2
D,c1cccnc1Nc2ccc(-c3ccc(Br)cc3)cc2
E,CCO""")
    found = {}
    for records in (rows,rows[::-1]):
        trial = catalog(dict(records=records,formula=dict(core=core),protected=["D"],history={}))
        assert not trial["auto_ids"] and len(trial["families"])==3
        assert trial["protected_ids"]==["D"] and [r["id"] for r in trial["pending"]]==["E"]
        lookup = {(k,o["key"]):v for f in trial["families"] for o in f["options"]
                  for k,v in o["assignments"].items()}
        assert {p["id"] for p in trial["position_choices"]}=={"after_unit_1","before_last_unit","after_first_ring"}
        for rule in trial["position_choices"]:
            assert set(rule["options_by_id"])=={"A","B","C"}
            for row in rows[:3]:
                k = row["id"]
                parts = lookup[k,rule["options_by_id"][k]]
                assert rebuild(core,parts)==row["key"]
                assert found.setdefault((k,rule["id"]),combo_key(parts))==combo_key(parts)
    for k,linker,tail in (("A","N","C"),("B","O","F"),("C","C","Cl")):
        assert f"R1={linker}([*:1])[*:3]" in found[k,"after_unit_1"]
        assert f"R2={tail}[*:3]" in found[k,"before_last_unit"]
        assert len({v for (key,_),v in found.items() if key==k})==3


def test_excluded_unassigned_row_is_not_reintroduced_by_canvas_retry(project_client):
    client,root,_,path = setup(project_client,b"id,SMILES\nA,N#Cc1ccc(F)cc1\nB,N#Cc1ccc(Cl)cc1\nC,N#Cc1ccc(Br)cc1\n")
    body,t = start(client,root,path,core="N#Cc1ccc([*:12])cc1")
    current = save(client,path,dict(body,excluded_ids=["B"]))
    route = root+"/revisions/"+current
    group, = good(client.get(route))["revision"]["data"]["groups"]
    plan = good(client.post(route+"/core/preview",json=dict(group=group["name"],replacement=group["core"],retry_saved=True)))
    scan = plan["strict"]["unassigned_scan"]
    assert not scan["eligible_ids"] and "include_unassigned" not in plan
    assert scan["pending"][0]["id"]=="B" and "排除" in scan["pending"][0]["reason"]
    body,t = start(client,root,path,current,group["core"])
    assert t["excluded_ids"]==["B"]
    # Only an explicit uncheck can restore the row. An omitted field is a retry.
    assert good(client.post(path+"/preview", json=body))["strict"]["excluded_ids"] == ["B"]
    new = save(client,path,dict(body,excluded_ids=[]))
    assert good(client.get(root+"/revisions/"+new))["job"]["result"]["exact"]
    assert not start(client,root,path,new,group["core"])[1]["excluded_ids"]


def test_unlocking_a_reference_cannot_override_a_previous_manual_hydrogen_cut(project_client):
    client,root,batch,path = setup(project_client,sample(("CO","CNO")))
    old = dict(name="G",core=BASE.format("[*:17]"),assignments={"A":["OC[*:17]"],"B":["ONC[*:17]"]})
    original,_ = save_rules(client,root,batch,[old])
    def decide(revision,action):
        return good(client.post(root+"/revisions/"+revision+"/assignment-decisions",
                                json=dict(action=action,lines=[3])))["revision_id"]
    locked = decide(original,"lock")
    body,t = start(client,root,path,locked)
    family, = t["families"]
    option, = [o for o in family["options"] if "R32=[H][*:2]" in o["assignments"]["A"]]
    first = save(client,path,dict(body,selections=[dict(family=family["key"],option=option["key"],ids=["A"])]))
    cleared = decide(first,"clear")
    body,t = start(client,root,path,cleared)
    assert t["auto_ids"]==["B"] and t["undoable_ids"]==["A"]
    recommended, = [o for f in t["families"] for o in f["options"] if "A" in o["suggested_ids"]]
    assert "R32=[H][*:2]" in recommended["assignments"]["A"]


def test_an_excluded_reference_cannot_fix_an_ambiguous_cut_in_first_drawing(project_client):
    client,root,_,path = setup(project_client,sample(("CO","CNO","CCC","CO")))
    body,t = start(client,root,path)
    assert set(t["auto_ids"]) == {"B","C"}
    family, = t["families"]
    assert set(family["ids"]) == {"A","D"} and len(family["options"]) == 4
    hints = [o for o in family["options"] if o.get("reference_ids")]
    assert len(hints)==1 and hints[0]["reference_ids"]=={"A":["B"], "D":["B"]}
    assert "R26=[*:1]-[*:2]" in hints[0]["assignments"]["A"]
    assert not any(o["suggested_ids"] for o in family["options"])
    revision = save(client,path,dict(body,excluded_ids=["B"]))
    view = good(client.get(root+"/revisions/"+revision))
    assert view["job"]["result"]["verified_ids"]==["C"]
    _,next_trial = start(client,root,path,revision)
    assert next_trial["excluded_ids"]==["B"]
    next_family, = next_trial["families"]
    assert len(next_family["options"])==4
    assert not any(o.get("reference_ids") for o in next_family["options"])


@pytest.mark.parametrize("tails", [("O",), ("O","CO"), ("O","OC"), ("O","CO","OC")])
def test_two_site_hydrogen_and_direct_bond_keep_both_choices_with_or_without_references(tails):
    rows = import_csv(sample(tails))
    core = normalize_markush_smiles(BASE.format("[*:17][*:26]"))
    for records in (rows, rows[::-1]):
        t = catalog(dict(records=records,formula=dict(core=core),protected=[],history={}))
        assert set(t["auto_ids"]) == {r["id"] for r in rows[1:]}
        family, = t["families"]
        assert family["ids"] == ["A"] and len(family["options"]) == 2
        for option in family["options"]:
            terms = option["assignments"]["A"]
            assert rebuild(core, terms)==rows[0]["key"]
            target = "CO" if "R17=[*:17]-[*:1]" in terms else "OC"
            refs = [r["id"] for r,tail in zip(rows,tails,strict=True) if tail==target]
            assert option.get("reference_ids",{}).get("A",[])==refs
            assert not option["suggested_ids"]


def test_chain_row_with_66_cuts_reports_the_64_candidate_cap_instead_of_becoming_a_unique_match():
    rows = import_csv(sample(("C"*13,"CNO")))
    t = catalog(dict(records=rows,formula=dict(core=CORE),protected=[],history={}))
    assert t["auto_ids"]==["B"] and not t["families"]
    pending, = t["pending"]
    assert pending["id"]=="A" and "上限" in pending["reason"]


def test_edit_cannot_silently_infer_an_unassigned_cut_from_another_unassigned_row():
    rows = import_csv(sample(("CO","CNO","CCC")))
    core = normalize_markush_smiles(CORE)
    rules = Revision(batch_id="b",stage=1,title="从同批补入",groups=[
        dict(name="G",core=BASE.format("[*:17]"),assignments={"C":["CCC[*:17]"]})]).model_dump()
    plans = plan_edit(rules,rows,CoreEdit(group="G",replacement=core))
    scan = plans["strict"]["summary"]["unassigned_scan"]
    assert scan["eligible_ids"]==["B"] and [row["id"] for row in scan["pending"]]==["A"]
    assert set(plans["include_unassigned"]["outcome"]["verified_ids"])=={"B","C"}


def test_exceptions_on_other_drawings_preserve_original_lesson_and_undo(project_client):
    client,root,_,path = setup(project_client,sample(("CO","CN")))
    body,t = start(client,root,path)
    first = save(client,path,dict(body,selections=[pick(t,["A"])]))
    other = [BASE.format("[*:17]"),BASE.format("[*:42]")]
    current = first
    for core in other:
        body,t = start(client,root,path,current,core)
        assert not t["excluded_ids"] and not t["undoable_ids"]
        current = save(client,path,dict(body,excluded_ids=["A"]))
    for core in other:
        _,t = start(client,root,path,current,core)
        assert t["excluded_ids"]==["A"] and not t["undoable_ids"]
    body,t = start(client,root,path,current)
    assert not t["excluded_ids"] and t["undoable_ids"]==["A"]
    suggested, = [o for f in t["families"] for o in f["options"] if "A" in o["suggested_ids"]]
    assert "R26=[*:1]-[*:2]" in suggested["assignments"]["A"]
    undone = save(client,path,dict(body,undo_ids=["A"]))
    assert good(client.get(root+"/revisions/"+undone))["job"]["result"]["verified_ids"]==["B"]
    for core in other:
        _,t = start(client,root,path,undone,core)
        assert t["excluded_ids"]==["A"]
    _,t = start(client,root,path,undone)
    assert not t["undoable_ids"]


def test_old_history_only_supplies_teaching_to_its_matching_non_excluded_group():
    group = dict(name="G",core=BASE.format("[*:17]"),assignments={
        "A":["OC[*:17]"], "B":["NC[*:17]"], "C":["CC[*:17]"]})
    signature = drawing_key(group)
    other = dict(group,core=BASE.format("[*:32]"))
    lesson = dict(drawing=signature,chosen=list(combo_key(group["assignments"]["A"])),before=None)
    history = {"A":lesson,
               "B":dict(lesson,chosen=list(combo_key(group["assignments"]["B"])),excluded=True),
               "C":dict(drawing=drawing_key(other),excluded=True)}
    assert history_protection(group,history)==({"A","B"},{"A"})
    assert history_protection(other,history)==({"C"},set())
    result = catalog(dict(records=import_csv(sample(("CO","CN","CC"))),formula=dict(core=group["core"]),
                          protected=[],history=history))
    assert result["excluded_ids"]==["B"]
    assert set(result["undoable_ids"])=={"A","B"}


def test_multiple_claims_must_stay_in_a_scoped_edit(project_client):
    client,root,batch,path = setup(project_client)
    group = dict(name="G",core=BASE.format("[*:17]"),assignments={"A":["OC[*:17]"]})
    rules = Revision(batch_id=batch,stage=1,title="保留原限定",groups=[group],
                     claims=[dict(id="C1"),dict(id="C2",parent="C1",combinations={"G":[["OC[*:17]"]]})])
    first = good(client.post(root+"/revisions",json=rules.model_dump()))
    wait_job(client,root,first["job_id"])
    response = client.post(path,json=dict(core=CORE,expected_head=first["revision_id"]))
    assert response.status_code==409 and "条款范围" in response.json()["detail"]
    assert good(client.get(root))["project"]["head_id"]==first["revision_id"]
