"""Private pending selections on a specific drawing and base revision."""
from test_stage_01 import project_client
from test_stage1_drawing import setup,start,pick,save
from test_workflow import good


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
