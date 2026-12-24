"""Private pending selections on a specific drawing and base revision."""
import pytest

from tests.support.stage_01 import project_client, save_rules
from tests.support.stage1_drawing import BASE, setup, start, pick, save
from tests.support.workflow import PASSWORD, good, login, wait_job


def test_draft_is_not_teaching_or_authorization_and_rejects_late_writes(project_client):
    client,root,_,path=setup(project_client)
    body,t=start(client,root,path)
    url=path+"/draft"
    assert good(client.get(url))==dict(token=None,draft=None)
    chosen=pick(t,["A"])
    draft=dict(body,instruction="内段保留至此",individual=[["A",chosen["option"]],["B",""]],
               position="",excluded_ids=["C"],undo_ids=[])
    for patch in (dict(undo_ids=["A"]),dict(excluded_ids=["Z"]),dict(position="missing"),
                  dict(individual=[["A","fake"]]),dict(individual=[["A",""],["A",""]])):
        assert client.post(url,json=dict(draft,**patch)).status_code==409
    for patch in (dict(lock=True),dict(use_model=True),dict(confirmed=True)):
        assert client.post(url,json=dict(draft,**patch)).status_code==422
    first=good(client.post(url,json=draft))["token"]
    snap=good(client.get(url))
    assert snap["draft"]==draft and snap["token"]==first
    second=good(client.post(url,json=dict(draft,previous_token=first,individual=[])))["token"]
    assert second!=first
    assert client.post(url,json=dict(draft,previous_token=first)).status_code==409
    assert client.post(url,json=draft).status_code==409
    assert not good(client.get(url))["draft"]["individual"]
    assert not good(client.get(root))["project"]["head_id"]
    assert not good(client.post(path+"/assist",json=body))["selections"]
    save(client,path,dict(body,selections=[chosen]))
    assert good(client.get(url))==dict(token=None,draft=None)
    assert client.post(url,json=dict(draft,previous_token=second)).status_code==409
    recovered = good(client.get(url+"?include_previous=true"))
    assert not recovered["draft"] and not recovered["token"]
    assert set(recovered["previous"]) == {"group", "pins", "created"}
    assert recovered["previous"]["group"]["core"] == t["core"]
    assert good(client.get(url+"?include_previous=true&mode=auto"))["previous"] is None


def test_enlarged_cut_catalog_does_not_reuse_a_cached_v8_trial(project_client,monkeypatch):
    from markush import stage1_drawing

    client,root,_,path=setup(project_client)
    with monkeypatch.context() as older:
        older.setattr(stage1_drawing,"DRAW_VERSION",8)
        stale,trial=start(client,root,path)
        old_choice=pick(trial,["A"])
        token=good(client.post(path+"/draft",json=dict(stale,instruction="旧候选",
                   individual=[["A",old_choice["option"]]],position="",excluded_ids=[],undo_ids=[])))["token"]
    current,_=start(client,root,path)
    assert current["job_id"]!=stale["job_id"]
    assert start(client,root,path)[0]==current
    assert client.post(path+"/preview",json=dict(stale,selections=[old_choice])).status_code==409
    saved=good(client.get(path+"/draft"))
    assert saved["token"]==token and saved["draft"] is None
    assert good(client.get(root))["project"]["head_id"] is None


def _pending(project_client):
    client, root, batch, path = setup(project_client)
    original = dict(name="原组", core=BASE.format("[*:17]"),
                    assignments={"A":["OC[*:17]"],"B":["NC[*:17]"],"C":["OC[*:17]"]})
    head, _ = save_rules(client, root, batch, [original])
    body, trial = start(client, root, path, head)
    head = save(client, path, dict(body,selections=[pick(trial,["A"])],excluded_ids=["C"],lock=True))
    body, trial = start(client, root, path, head)
    assert trial["protected_ids"]==["A"] and trial["excluded_ids"]==["C"]
    selection = pick(trial, ["B"])
    draft = dict(body, instruction="保留内段", individual=[["B",selection["option"]]], position="",
                 excluded_ids=["C"], undo_ids=[])
    token = good(client.post(path+"/draft", json=draft))["token"]
    rules = good(client.get(root+"/revisions/"+head))["revision"]["data"]
    return client, root, path, dict(rules,parent_id=head,title="仅改标题"), draft, token, selection


def test_title_only_rebinds_private_draft_to_identical_current_job(project_client):
    from markush.stage1_drawing import catalog
    from markush.storage import decode

    client, root, path, rules, draft, token, selection = _pending(project_client)
    for mode in ("representative", "auto"):
        url = path+"/draft?mode="+mode
        assert good(client.get(url)) == dict(token=None, draft=None)
        assert client.post(url, json=dict(draft, previous_token=token)).status_code == 409
        good(client.post(url, json=dict(draft, instruction=mode)))
        assert good(client.get(url))["draft"]["instruction"] == mode
        assert good(client.get(path+"/draft"))["token"] == token
    assert client.get(path+"/draft?mode=other").status_code == 422
    assert client.post(path+"/draft?mode=other", json=draft).status_code == 422
    saved = good(client.post(root+"/revisions", json=rules))
    new = saved["revision_id"]
    assert "drawing_summary" not in wait_job(client,root,saved["job_id"])
    recovered = good(client.get(path+"/draft"))
    assert recovered["draft"] and recovered["token"]!=token
    body, trial = start(client,root,path,new)
    assert body["job_id"]!=draft["job_id"]
    original = good(client.get(root + "/jobs/" + draft["job_id"] + "/drawing-diagnostics"))
    inherited = good(client.get(root + "/jobs/" + body["job_id"] + "/drawing-diagnostics"))
    assert original["revision"] == draft["expected_head"]
    assert inherited["revision"] == new and inherited["reused_from"] == draft["job_id"]
    assert original["rows"] == inherited["rows"]
    assert recovered["draft"]=={**draft,**body}
    for mode in ("representative", "auto"):
        other = good(client.get(path+"/draft?mode="+mode))
        assert other["draft"] == {**draft, **body, "instruction":mode}
        assert other["token"] != recovered["token"]
    assert trial["protected_ids"]==["A"] and trial["excluded_ids"]==["C"]
    with client.app.state.store.connection() as db:
        payload = decode(db.execute("SELECT payload FROM jobs WHERE id=?", (body["job_id"],)).fetchone()[0])
        assert catalog(payload)==trial
        assert db.execute("SELECT token FROM stage1_drawing_scratch WHERE parent_id=?",
                          (draft["expected_head"],)).fetchone()[0]==token
    plan = good(client.post(path+"/preview",json=dict(body,selections=[selection],excluded_ids=["C"])))
    assert not plan["strict"].get("blocked_reasons")
    assert client.post(path+"/draft",json=dict(draft,previous_token=token)).status_code==409
    assert client.post(path+"/draft",json=dict(recovered["draft"],previous_token=token)).status_code==409
    good(client.post(path+"/draft",json=dict(recovered["draft"],previous_token=recovered["token"])))


@pytest.mark.parametrize("change", [
    "other_user", "reason", "scope", "core", "old_catalog", "changed_result",
    "rules_digest", "protected", "history", "records", "expected_head",
])
def test_title_recovery_fails_closed_without_blocking_the_edit(project_client, monkeypatch, change):
    from markush import stage1_drawing
    from markush.drawing_scratch import job_key
    from markush.stage1_commit import fingerprint
    from markush.storage import decode, encode
    from tests.support.stage1_test_actions import confirm_change

    client, root, path, rules, draft, _, _ = _pending(project_client)
    if change=="other_user":
        client.app.state.store.add_user("other", PASSWORD, admin=True)
        login(client, "other")
    elif change=="reason":
        rules["reason"]="同时变更修改理由"
    elif change=="scope":
        rules["scope"]="open"
    elif change=="core":
        original, = [g for g in rules["groups"] if g["name"]=="原组"]
        original["core"]=original["core"].replace("[*:17]","[*:27]")
        original["assignments"]={k:[v.replace("[*:17]","[*:27]") for v in parts]
                                 for k,parts in original["assignments"].items()}
    elif change=="old_catalog":
        monkeypatch.setattr(stage1_drawing,"DRAW_VERSION",stage1_drawing.DRAW_VERSION+1)
    elif change=="changed_result":
        with client.app.state.store.connection(write=True) as db:
            db.execute("UPDATE jobs SET result='{}' WHERE id=?", (draft["job_id"],))
    else:
        # A valid token, job key and digest alone do not prove that the catalog
        # belongs to the actual parent, rules, input records and lock history.
        with client.app.state.store.connection(write=True) as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (draft["job_id"],)).fetchone()
            payload = decode(job["payload"])
            assert payload[change]
            payload[change] = {} if change=="history" else [] if change in ("protected","records") else "stale"
            db.execute("UPDATE jobs SET payload=?,request_key=? WHERE id=?",
                       (encode(payload),job_key(job["target"],payload),draft["job_id"]))
            db.execute("UPDATE stage1_drawing_scratch SET drawing_digest=? WHERE parent_id=?",
                       (fingerprint(encode(payload)+":"+job["result"]),draft["expected_head"]))
    response = client.post(root+"/revisions",json=rules)
    saved = good(confirm_change(client,response) if response.status_code==409 else response)
    assert good(client.get(root))["project"]["head_id"]==saved["revision_id"]
    assert good(client.get(path+"/draft"))==dict(token=None,draft=None)
    if change=="other_user":
        login(client,"reviewer")
        assert good(client.get(path+"/draft"))==dict(token=None,draft=None)
