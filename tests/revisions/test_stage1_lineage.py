"""Stage 1 continuation and user decisions. Every route test uses its own temporary store."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.chemistry import identity, molecule, rebuild
from markush.core_diff import _embedding
from markush.stage1_mutations import combo_key
from tests.support.stage1_test_actions import confirm_change, core_edit
from tests.support.core_edit import bridge, start
from tests.support.stage_01 import project_client, save_rules
from tests.support.workflow import HEADERS, good, wait_job


def _saved(root, saved):
    return root+"/revisions/"+saved["revision_id"]


def _apply(client, path, plan, choice="strict"):
    return client.post(path+"/core/apply", json={
        "preview_id":plan["preview_id"], "choice":choice, "confirmed":True})


def _retitle(client, root, path, title):
    view = good(client.get(path))
    body = dict(view["revision"]["data"], parent_id=view["revision"]["id"], title=title)
    return _saved(root,good(client.post(root+"/revisions",json=body)))


def _cut(project_client, prefix="CC(C)N"):
    group = dict(name="G", core=prefix+"(CCC[*:3])C([*:6])[*:9]", assignments={
        "x":["[*:3]COCC[*:6]","[H][*:9]"], "y":["[*:3]CSCC[*:9]","[H][*:6]"],
        "z":["[*:3]CNCC[*:6]","[H][*:9]"]})
    client, root, core = start(project_client,group)
    original = core.removesuffix("/core")
    edit = {"group":"G", "replacement":prefix+"CCC[*:3]"}
    plan = good(client.post(core+"/preview",json=edit))
    assert plan["strict"]["after"] == 0 and plan["alternative"]["after"] == 3
    path = _saved(root,good(_apply(client, original, plan)))
    return client,root,original,path,edit,plan["alternative"]["core"]


def _decision(client, path, action, *lines):
    return client.post(path+"/assignment-decisions",json={"action":action,"lines":list(lines)})


@pytest.mark.parametrize("prefix", ["CC(C)N", "c1ccccc1CN", "CCOC(=O)N", "N#CCN"])
def test_ancestor_cut_across_titles_and_reopened_store(project_client,prefix):
    client,root,original,path,edit,restore = _cut(project_client,prefix)
    deleted = path
    for index in range(4):
        path = _retitle(client,root,path,"标题"+str(index))
    app = create_app(client.app.state.store.root,run_worker=False)
    reopened = TestClient(app,headers=HEADERS)
    reopened.cookies.update(client.cookies)
    try:
        # The editor sends the actual saved serialization, which may be canonicalized.
        stored = good(reopened.get(path))["revision"]["data"]["groups"][0]["core"]
        retry = good(reopened.post(path+"/core/preview",json={**edit,"replacement":stored,"retry_saved":True}))
        assert retry["alternative"]["after"] == 3 and retry["alternative"]["history_distance"] == 5
        assert retry["strict"]["unchanged"]
        manual = good(reopened.post(path+"/core/preview",json={"group":"G","replacement":restore}))
        assert manual["strict"]["after"] == 3 and manual["strict"]["history_distance"] == 5
        assert manual["strict"]["requires_confirmation"]
        result = good(_apply(reopened,path,manual))
        view = good(reopened.get(_saved(root,result)))
        assert view["job"]["result"]["validation"]["status"] == "verified"
        assert set(view["job"]["result"]["verified_ids"]) == {"x","y","z"}
        assert good(reopened.get(deleted))["job"]["result"]["verified_ids"] == []
        assert good(reopened.get(original))["assignment_decisions"] == []
    finally:
        reopened.close()


def test_full_form_and_canvas_recover_the_same_assignments(project_client):
    client,root,original,path,edit,restore = _cut(project_client)
    path = _retitle(client,root,path,"只改标题")
    data = good(client.get(path))["revision"]
    form = dict(data["data"],parent_id=data["id"])
    form["groups"][0]["core"] = restore
    response = client.post(root+"/revisions",json=form)
    assert response.status_code == 409
    preview = response.json()["detail"]
    assert preview["strict"]["history_distance"] == 2 and preview["strict"]["after"] == 3
    saved = good(client.post(path+"/changes/apply",json={"preview_id":preview["preview_id"],"confirmed":True,
                                                         "choice":"strict"}))
    view = good(client.get(_saved(root,saved)))
    rebuilt = view["revision"]["data"]["groups"][0]
    assert rebuilt["core"] == restore
    expected = {
        "x": ["C(COC[*:3])C[*:10]"],
        "y": ["C(CSC[*:3])C[*:10]"],
        "z": ["C(CNC[*:3])C[*:10]"],
    }
    assert rebuilt["assignments"] == expected
    for key, hetero in zip("xyz", "OSN", strict=True):
        target = molecule(f"CC(C)N1CCCC{hetero}CCC1")
        assert rebuild(restore, expected[key]) == identity(target)
    assert all(rebuild(restore,parts) for parts in rebuilt["assignments"].values())
    assert not rebuilt["partial_evidence"]


def test_rejection_is_per_row_persists_and_cannot_be_bypassed_by_restore(project_client):
    client,root,original,path,edit,restore = _cut(project_client)
    review = good(client.post(path+"/core/preview",json={**edit,"retry_saved":True}))
    assert good(client.get(path+"/input-traces/2"))["decision_actions"] == ["reject_history"]
    rejected = _saved(root,good(_decision(client,path,"reject_history",2)))
    assert _apply(client,path,review,"alternative").status_code == 409
    latest = _retitle(client,root,rejected,"保留否决")
    decision, = good(client.get(latest))["assignment_decisions"]
    assert decision["id"] == "x" and decision["kind"] == "reject_history"
    assert decision["source_revision"] == rejected.split("/")[-1]
    retry = good(client.post(latest+"/core/preview",json={**edit,"retry_saved":True}))
    assert retry["alternative"]["gained"] == ["y","z"]
    assert client.post(original+"/restore",params={"expected_head":latest.split("/")[-1]}).status_code == 409
    cleared = _saved(root,good(_decision(client,latest,"clear",2)))
    assert good(client.get(cleared))["assignment_decisions"] == []
    retry = good(client.post(cleared+"/core/preview",json={**edit,"retry_saved":True}))
    assert retry["alternative"]["gained"] == ["x","y","z"]
    assert good(client.get(rejected+"/input-traces/2"))["decision"]["kind"] == "reject_history"


def test_all_rejected_no_ancestor_and_no_forged_partial_evidence(project_client):
    client,root,original,path,edit,restore = _cut(project_client)
    blocked = _saved(root,good(_decision(client,path,"reject_history",2,3,4)))
    version = good(client.get(blocked))["revision"]
    rules = dict(version["data"],parent_id=version["id"])
    for item in rules["groups"][0]["partial_evidence"].values():
        item.update(original_terms=["I[*:3]"],origin_core="I[*:3]",origin_guard="0"*64)
    current = _saved(root,good(client.post(root+"/revisions",json=rules)))
    safe = good(client.get(current))["revision"]["data"]["groups"][0]["partial_evidence"]
    assert all(item["origin_core"]!="I[*:3]" for item in safe.values())
    response = client.post(current+"/core/preview",json={**edit,"retry_saved":True})
    assert response.status_code in (400,422) and "重算后没有新增" in response.text
    assert good(client.get(root))["project"]["head_id"] == current.split("/")[-1]


def test_lock_rechecked_in_form_canvas_fragment_restore_and_after_refresh(project_client):
    client,root,original,deleted,edit,restore = _cut(project_client)
    prior = good(client.post(original+"/restore", params={"expected_head":deleted.split("/")[-1]}))
    wait_job(client,root,prior["job_id"])
    path = _saved(root,prior)
    stale = good(client.post(path+"/core/preview",json=edit))
    locked = _saved(root,good(_decision(client,path,"lock",2,3)))
    assert _apply(client,path,stale).status_code == 409
    latest = _retitle(client,root,locked,"继续填写")
    assert good(client.get(latest+"/input-traces/2"))["decision_actions"] == ["clear"]
    detail = good(client.get(latest))
    changed = dict(detail["revision"]["data"],parent_id=detail["revision"]["id"])
    changed["groups"][0]["assignments"]["x"] = []
    for field in ("assignments","partial_evidence"):
        assert field in changed["groups"][0]
    assert client.post(root+"/revisions",json=changed).status_code == 409
    fragment = dict(group="G",original="[*:3]COCC[*:6]",replacement="[*:3]CNCC[*:6]")
    denied = client.post(latest+"/fragment",json=fragment)
    assert denied.status_code == 409 and "锁定" in denied.text
    plan = good(client.post(latest+"/core/preview",json=edit))
    for choice in ("strict","alternative"):
        assert plan[choice]["blocked_reasons"] and plan[choice]["requires_confirmation"]
        rejected = _apply(client,latest,plan,choice)
        assert rejected.status_code == 409 and "锁定" in rejected.text
    assert client.post(deleted+"/restore",params={"expected_head":detail["revision"]["id"]}).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == detail["revision"]["id"]
    unlocked = _saved(root,good(_decision(client,latest,"clear",2,3)))
    preview = good(client.post(unlocked+"/core/preview",json=edit))
    assert not preview["strict"].get("blocked_reasons")
    assert good(_apply(client,unlocked,preview))["revision_id"]


def test_verified_lock_survives_unique_site_swap_and_rejects_row_reassignment(project_client):
    group = dict(name="G",core="[*:4]CCO[*:8]",assignments={"q":["F[*:4]","C[*:8]"]})
    client,root,core = start(project_client,group)
    revision = core.removesuffix("/core")
    locked = _saved(root,good(_decision(client,revision,"lock",2)))
    proposal = good(client.post(locked+"/core/preview",json={"group":"G","replacement":"[*:8]CCO[*:4]"}))
    assert not proposal["strict"].get("blocked_reasons") and proposal["strict"]["after"] == 1
    saved = _saved(root,good(_apply(client,locked,proposal)))
    detail = good(client.get(saved))
    assert detail["assignment_decisions"] == good(client.get(locked))["assignment_decisions"]
    assert combo_key(detail["revision"]["data"]["groups"][0]["assignments"]["q"]) == combo_key(["F[*:8]","C[*:4]"])
    data = deepcopy(detail["revision"]["data"])
    data["parent_id"] = detail["revision"]["id"]
    data["groups"][0]["name"] = "改组"
    response = client.post(root+"/revisions",json=data)
    assert response.status_code == 409 and "锁定" in response.text


def test_decision_is_atomic_scoped_and_cannot_be_forged(project_client):
    client,root,core = start(project_client,bridge())
    path = core.removesuffix("/core")
    for action, lines in (("lock",[2,2]),("lock",[2,99]),("reject_history",[2]),("clear",[2])):
        assert _decision(client,path,action,*lines).status_code == 409
    assert _decision(client,path,"lock",True).status_code == 422
    assert client.post(path+"/assignment-decisions", json={"action":"lock","lines":[2],"id":"b"}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: _decision(client,path,"lock",2), range(2)))
    assert sorted(r.status_code for r in responses) == [202,409]
    current = _saved(root,next(r.json() for r in responses if r.is_success))
    assert len(good(client.get(root))["versions"]) == 2
    assert not good(client.get(path))["assignment_decision_options"]
    assert not good(client.get(path+"/input-traces/2"))["decision_actions"]
    good(client.post(current+"/review",json={"acknowledge_differences":True}))
    assert not good(client.get(current))["assignment_decision_options"]
    assert _decision(client,current,"clear",2).status_code == 409


def test_remote_symmetry_does_not_permit_distinct_cut_anchors():
    # Two equivalent terminal methyls would select different retained atoms.
    assert _embedding(molecule("CC(C)O"),molecule("CCO")) is None


@pytest.mark.parametrize("action", ["remove", "alter", "move"])
def test_intervening_row_edit_is_a_boundary_only_for_that_row(project_client,action):
    client,root,original,path,edit,restore = _cut(project_client)
    current = good(client.get(path))["revision"]
    rules = dict(current["data"],parent_id=current["id"])
    rows = rules["groups"][0]["assignments"]
    if action == "alter":
        rows["x"] = ["I[*:3]"]
    else:
        rows.pop("x")
        if action == "move":
            rules["groups"].append(dict(name="Other",core=edit["replacement"],assignments={"x":[]}))
    response = client.post(root+"/revisions",json=rules)
    if response.status_code == 409:
        response = confirm_change(client,response)
    edited = _saved(root,good(response))
    latest = _retitle(client,root,edited,"中间修改后另存")
    plan = good(client.post(latest+"/core/preview", json={**edit,"retry_saved":True}))
    assert plan["alternative"]["gained"] == ["y","z"]
    result = good(_apply(client,latest,plan,"alternative"))
    view = good(client.get(_saved(root,result)))
    groups = view["revision"]["data"]["groups"]
    if action != "alter":
        assert "x" not in groups[0]["assignments"]
    if action == "move":
        assert groups[1]["assignments"] == {"x":[]}
    if action == "alter":
        assert groups[0]["partial_evidence"]["x"]["original_terms"] == ["I[*:3]"]
        assert groups[0]["assignments"]["x"] == []


def test_changed_batch_never_inherits_locks_or_ancestor_choices(project_client):
    client,root,core = start(project_client,bridge())
    locked = _saved(root,good(_decision(client,core.removesuffix("/core"),"lock",2)))
    batch = good(client.post(root+"/imports", files={"file":("new.csv",b"id,SMILES\na,CCF\nb,CCCl\n")}))["batch_id"]
    saved = good(client.post(root+"/revisions",json={
        "batch_id":batch,"stage":1,"title":"新批次","groups":[dict(name="G",core="CC[*:1]",
        assignments={"a":["F[*:1]"],"b":["Cl[*:1]"]})]}))
    wait_job(client,root,saved["job_id"])
    latest = _saved(root,saved)
    assert good(client.get(latest))["assignment_decisions"] == []
    assert good(client.get(latest+"/input-traces/2"))["decision_actions"] == ["lock"]
    assert client.post(locked+"/restore",params={"expected_head":saved["revision_id"]}).status_code == 409
    assert _decision(client,locked,"clear",2).status_code == 409


@pytest.mark.parametrize("entry", ["core", "form"])
def test_migrate_manual_child_or_stop_before_pruning_its_source(project_client,entry):
    group = dict(name="G",core="CC(=O)N[*:6]",assignments={
        "x":["CC[*:6]"],"y":["CCC[*:6]"],"z":["C[*:6]"]})
    client,root,core = start(project_client,group)
    path = core.removesuffix("/core")
    saved = good(client.post(path+"/fragment-split", json=dict(group="G",original="CC[*:6]",
                                                              template="[*:6]C[*:3]",format="smiles")))
    path = _saved(root,saved)
    revision = good(client.get(path))["revision"]
    previous, = revision["data"]["groups"][0]["sub_definitions"]
    def change(replacement):
        if entry == "core":
            preview = good(client.post(path+"/core/preview",json=dict(group="G",replacement=replacement)))
            if replacement.endswith("N"):
                assert preview["strict"]["blocked_reasons"]
            return _apply(client,path,preview)
        rules = deepcopy(revision["data"])
        rules["parent_id"] = revision["id"]
        rules["groups"][0]["core"] = replacement
        return client.post(root+"/revisions",json=rules)
    blocked = change("CC(=O)N")
    assert blocked.status_code == 409 and "人工拆分" in blocked.text
    if entry == "form":
        # All rows still rebuild, but a manually typed new scaffold has no R6.
        form = deepcopy(revision["data"])
        form["parent_id"] = revision["id"]
        form["groups"][0].update(core="CC(=O)[*:8]",assignments={
            "x":["CCN[*:8]"],"y":["CCCN[*:8]"],"z":["CN[*:8]"]})
        blocked = client.post(root+"/revisions",json=form)
        assert blocked.status_code == 409 and "人工拆分" in blocked.text
    assert good(client.get(root))["project"]["head_id"] == revision["id"]
    changed = good(change("CC(=O)N[*:8]"))
    result = good(client.get(_saved(root,changed)))
    definition, = result["revision"]["data"]["groups"][0]["sub_definitions"]
    assert definition["id"] == previous["id"] and definition["site"] == 8
    assert result["job"]["result"]["validation"]["status"] == "verified"
    assert result["stage1_draft"]["text_audit"]["ok"]
    assert "R8a" in str(result["stage1_draft"]["body"])


def test_rejected_tentative_values_are_not_tie_breakers_for_a_symmetric_molecule(project_client):
    original = "[*:1]CC[*:2]"
    client,root,core = start(project_client,dict(name="G",core=original,
                                                 assignments={"x":["F[*:1]","Cl[*:2]"]}))
    changed = _saved(root,good(core_edit(client,core,json={"group":"G","replacement":"[*:1]CO[*:2]"})))
    row = good(client.get(changed))["revision"]["data"]["groups"][0]
    assert row["assignments"]["x"] and row["partial_evidence"]["x"]
    denied = _saved(root,good(_decision(client,changed,"reject_history",2)))
    plan = good(client.post(denied+"/core/preview",json={"group":"G","replacement":original}))
    assert plan["strict"]["gained"] == []
    new = _saved(root,good(_apply(client,denied,plan)))
    result = good(client.get(new))
    group = result["revision"]["data"]["groups"][0]
    assert group["assignments"]["x"] == []
    assert group["partial_evidence"]["x"]["original_terms"] == row["assignments"]["x"]
    assert result["assignment_decisions"][0]["kind"] == "reject_history"


def test_recreate_unique_does_not_reparent_away_a_new_lock(project_client):
    client,root = project_client
    data = (b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\n"
            b"C,Fc1ccc(COCc2ccccn2)cc1\n")
    batch = good(client.post(root+"/imports", files={"file":("chains.csv",data)}))["batch_id"]
    records = good(client.get(root+"/batches/"+batch))["records"]
    grouped,_ = save_rules(client,root,batch,[dict(name=r["id"],core=r["key"],assignments={r["id"]:[]})
                                              for r in records])
    trial = root+"/revisions/"+grouped+"/total-formula"
    job = good(client.post(trial))["job_id"]
    assert wait_job(client,root,job)["status"] == "verified"
    unique = _saved(root,good(client.post(trial+"/save")))
    locked = _saved(root,good(_decision(client,unique,"lock",2)))
    switch = root+"/stage1-scheme/switch"
    for choice in ({"scheme":"unique","recreate":True,"expected_job":job},{"scheme":"grouped"}):
        denied = client.post(switch,json=choice)
        assert denied.status_code == 409 and "人工拆分设置" in denied.text
        assert good(client.get(root))["project"]["head_id"] == locked.split("/")[-1]
    cleared = good(_decision(client,locked,"clear",2))
    renewed = _saved(root,good(client.post(switch,json={"scheme":"unique","recreate":True,"expected_job":job})))
    latest = good(client.get(renewed))
    assert latest["revision"]["parent_id"] == cleared["revision_id"]
    assert not latest["assignment_decisions"]


def test_inherited_extra_product_cannot_change_even_with_confirmation(project_client):
    client,root,core = start(project_client,dict(name="G",core="C[*:1]",assignments={"x":["O[*:1]"]},
                                                 combinations=[["O[*:1]"],["C[*:1]"]]))
    path = core.removesuffix("/core")
    plan = good(client.post(core+"/preview",json={"group":"G","replacement":"N[*:1]"}))
    assert "原组合限定" in str(plan["strict"]["blocked_reasons"])
    assert _apply(client,path,plan).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == path.split("/")[-1]


@pytest.mark.parametrize("action", ["remove","move","title"])
def test_ring_fallback_stops_at_intervening_changes(project_client,action):
    initial = dict(name="G",core="Oc1ccc([*:3][*:8])cc1",assignments={
        "A":["R3=O([*:1])[*:3]","R8=NC[*:1]"], "B":["R3=O([*:1])[*:3]","R8=C[*:1]"],
        "C":["R3=O([*:1])[*:3]","R8=C1CC1[*:1]"]})
    client,root,core = start(project_client,initial)
    edited = _saved(root,good(core_edit(client,core,json={"group":"G","replacement":"Oc1ccc([*:3][*:8][*:9])cc1"})))
    snapshot = good(client.get(edited))["revision"]
    def save(path,data):
        response = client.post(root+"/revisions",json=dict(data,parent_id=path.split("/")[-1]))
        if response.status_code == 409:
            response = confirm_change(client,response)
        return _saved(root,good(response))
    if action != "title":
        form = deepcopy(snapshot["data"])
        group = form["groups"][0]
        parts = group["assignments"].pop("C")
        if action == "move":
            form["groups"].append(dict(name="Other",core=group["core"],assignments={"C":parts}))
        edited = save(save(edited,form),snapshot["data"])
    latest = _retitle(client,root,edited,"继续处理环")
    plan = good(client.post(latest+"/linked-r-splits",json={"group":"G"}))
    assert plan["pending_groups"][0]["ids"] == ["C"]
    assert bool(plan["retained_formula"]) == (action == "title")
