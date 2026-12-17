"""Cross-entry checks for stage 1. All data are invented inside pytest's temporary store."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from markush.app import create_app
from markush.storage import decode, digest, encode
from test_stage_01 import project_client, save_rules
from test_workflow import HEADERS, good, wait_job


@pytest.fixture
def base(project_client):
    client, root = project_client
    csv = b"id,SMILES\np,CCOc1ccc(Cl)cc1\nq,CCOc1ccc(F)cc1\n"
    batch = good(client.post(root + "/imports", files={"file": ("row.csv", csv, "text/csv")}))["batch_id"]
    group = dict(name="G", core="CCOc1ccc([*:7])cc1", assignments={"p": ["Cl[*:7]"], "q": ["F[*:7]"]})
    revision, result = save_rules(client, root, batch, [group])
    assert result["verified_ids"] == ["p", "q"]
    path = f"{root}/revisions/{revision}"
    rules = good(client.get(path))["revision"]["data"]
    rules["parent_id"] = revision
    return client, root, path, rules


def risk(response):
    assert response.status_code == 409, response.text[:500]
    detail = response.json()["detail"]
    assert detail["code"] == "stage1_confirmation_required"
    return detail


def approve(detail):
    return {"preview_id": detail["preview_id"], "choice": "strict", "confirmed": True}


def test_generic_edit_same_impact_and_source_bound_consent(base):
    client, root, path, rules = base
    replacement = "CCOc1ccccc1"
    raw = {"group": "G", "replacement": replacement}
    core = good(client.post(path+"/core/preview", json=raw))
    assert client.post(path+"/core?confirm_pending=true", json=raw).status_code == 409
    rules["groups"][0]["core"] = replacement
    report = risk(client.post(root+"/revisions", json=rules))
    assert report["apply_path"] == path.removeprefix("/api") + "/changes/apply"
    for field in ("before", "after", "lost", "scope_lost", "requires_confirmation"):
        assert report["strict"][field] == core["strict"][field]
    assert report["strict"]["lost"] == ["p","q"]
    apply = path+"/changes/apply"
    action = approve(report)
    assert client.post(path+"/core/apply", json=action).status_code == 409
    assert client.post(apply, json=approve(core)).status_code == 409
    assert client.post(apply, json={**action, "confirmed":False}).status_code == 409
    assert client.post(apply, json={**action, "choice":"alternative"}).status_code == 409
    assert client.post(apply, json={**action, "rules": rules}).status_code == 422
    prior = good(client.get(root))
    assert prior["project"]["head_id"] == rules["parent_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: good(client.post(apply, json=action)),range(2)))
    assert first == second
    assert len(good(client.get(root))["versions"]) == len(prior["versions"])+1
    detail = good(client.get(root+"/revisions/"+first["revision_id"]))
    group = detail["revision"]["data"]["groups"][0]
    assert set(group["partial_evidence"]) == {"p", "q"}
    assert detail["job"]["result"]["verified_ids"] == []
    with client.app.state.store.connection() as db:
        record = db.execute("""SELECT t.rule_digest,t.outcome_digest,t.confirmed,r.data,j.result
                               FROM stage1_change_receipts t JOIN revisions r ON r.parent_id=t.parent_id
                               JOIN jobs j ON j.target=r.id AND j.kind='coverage'
                               WHERE t.preview_id=? AND r.id=?""",
                            (action["preview_id"],first["revision_id"])).fetchone()
        assert record["confirmed"] and record["rule_digest"] == digest(record["data"].encode())
        assert record["outcome_digest"] == digest(record["result"].encode())
    assert client.post(path+"/core/apply", json=approve(core)).status_code == 409


@pytest.mark.parametrize("mutate", ["records", "coverage"])
def test_in_place_source_change_rejects_pending_confirmation(base, mutate):
    client, root, path, rules = base
    rules["groups"][0]["assignments"]["p"] = ["I[*:7]"]
    plan = risk(client.post(root+"/revisions", json=rules))
    # Simulate a data correction or a legacy job rewrite without a new revision ID.
    with client.app.state.store.connection(write=True) as db:
        if mutate == "records":
            records = decode(db.execute("SELECT records FROM batches WHERE id=?", (rules["batch_id"],)).fetchone()[0])
            records[0]["raw"] = "changed"
            db.execute("UPDATE batches SET records=? WHERE id=?", (encode(records), rules["batch_id"]))
        else:
            db.execute("UPDATE jobs SET result=result || ' ' WHERE kind='coverage' AND target=?",
                       (rules["parent_id"],))
    assert client.post(path+"/changes/apply", json=approve(plan)).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == rules["parent_id"]


def test_user_form_keeps_explicit_values_and_stale_preview_cannot_commit(base):
    client, root, path, rules = base
    rules["groups"][0]["assignments"]["q"] = ["C[*:7]"]
    proposal = risk(client.post(root+"/revisions", json=rules))
    assert proposal["strict"]["lost"] == ["q"]
    other = deepcopy(rules)
    other["groups"][0]["assignments"]["p"] = ["Br[*:7]"]
    second = risk(client.post(root+"/revisions", json=other))
    saved = good(client.post(path+"/changes/apply", json=approve(proposal)))
    current = good(client.get(root+"/revisions/"+saved["revision_id"]))
    assert current["revision"]["data"]["groups"][0]["assignments"] == rules["groups"][0]["assignments"]
    assert client.post(path+"/changes/apply", json=approve(second)).status_code == 409


def test_explicit_replay_survives_restart(base):
    from fastapi.testclient import TestClient
    client, root, path, rules = base
    plan = good(client.post(path+"/core/preview", json={"group":"G","replacement":"CCOc1ccccc1"}))
    action = approve(plan)
    saved = good(client.post(path+"/core/apply", json=action))
    # Reconstruct the routes with an empty preview cache and the same isolated store.
    app = create_app(client.app.state.store.root, run_worker=False)
    replay = TestClient(app, headers=HEADERS)
    replay.cookies.update(client.cookies)
    try:
        assert good(replay.post(path+"/core/apply", json=action)) == saved
        assert replay.post(path+"/core/apply", json={**action,"choice":"alternative"}).status_code == 409
        assert replay.post(path+"/changes/apply", json=action).status_code == 409
    finally:
        replay.close()


def test_restore_checks_head_and_expired_mutation(base,monkeypatch):
    from markush import routes
    client, root, path, rules = base
    proposed = deepcopy(rules)
    proposed["groups"][0]["assignments"]["p"] = ["I[*:7]"]
    plan = risk(client.post(root+"/revisions", json=proposed))
    future = routes.monotonic() + 901
    monkeypatch.setattr(routes, "monotonic", lambda: future)
    assert client.post(path+"/changes/apply", json=approve(plan)).status_code == 409
    rules['title']="changed"
    saved = good(client.post(root+"/revisions", json=rules))
    assert client.post(path+"/restore").status_code == 409
    assert client.post(path+"/restore?expected_head="+rules["parent_id"]).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == saved["revision_id"]
    assert good(client.post(path+"/restore?expected_head="+saved["revision_id"]))["revision_id"]


def test_fragment_impacts_and_approval_rechecked(base):
    client, root, path, rules = base
    frag = {"group":"G", "original":"Cl[*:7]", "replacement":"Br[*:7]"}
    detail = risk(client.post(path+"/fragment", json=frag))
    assert detail["strict"]["lost"] == ["p"]
    assert good(client.get(root))["project"]["head_id"] == rules["parent_id"]
    good(client.post(path+"/review", json={}))
    assert client.post(path+"/changes/apply", json=approve(detail)).status_code == 409


def test_same_counts_can_hide_changed_explicit_products(project_client):
    client, root = project_client
    csv = b"id,SMILES\nx,Cc1ccnc(C)c1\ny,CCc1ccnc(C)c1\n"
    batch = good(client.post(root+"/imports", files={"file":("swap.csv",csv,"text/csv")}))["batch_id"]
    other = ["C[*:4]", "CCC[*:7]"]
    observed = {"x":["C[*:4]", "C[*:7]"], "y":["CC[*:4]", "C[*:7]"]}
    group = dict(name="G",core="[*:4]c1ccnc([*:7])c1",assignments=observed,
                 combinations=[*observed.values(),other])
    saved = good(client.post(root + "/revisions", json=dict(title="swap",stage=1,batch_id=batch,groups=[group],
        write_combination_limits=True,claims=[{"id":"C1"},{"id":"C2","parent":"C1","combinations":{"G":[other]}}])))
    wait_job(client,root,saved["job_id"])
    path = root+"/revisions/"+saved["revision_id"]
    plan = good(client.post(path+"/core/preview",json={"group":"G","replacement":"[*:7]c1ccnc([*:4])c1"}))
    summary = plan["strict"]
    assert summary["before"] == summary["after"] == 2
    assert not summary["claim_deltas"] and not summary["requires_confirmation"]
    assert any("R4 → R7" in note for note in summary["migrations"])
    # A deliberate manual substitution still changes both product sets, even at the same counts.
    data = good(client.get(path))["revision"]["data"]
    data["parent_id"] = saved["revision_id"]
    replacement = ["CCC[*:4]", "C[*:7]"]
    data["groups"][0]["combinations"][-1] = replacement
    data["claims"][1]["combinations"]["G"] = [replacement]
    unsafe = risk(client.post(root+"/revisions",json=data))
    summary = unsafe["strict"]
    assert summary["before"] == summary["after"] == 2
    assert summary["requires_confirmation"] and summary["risks"]
    assert {d["claim_id"] for d in summary["claim_deltas"] if d["lost"] == d["gained"] == 1} == {"C1","C2"}
    assert client.post(path+"/changes/apply",json={**approve(unsafe),"confirmed":False}).status_code == 409
    saved = good(client.post(path+"/core/apply",json={**approve(plan),"confirmed":False}))
    after = good(client.get(root+"/revisions/"+saved["revision_id"]))["job"]["result"]
    assert [set(c["structures"]) for c in after["claim_ranges"]] == [
        set(c["structures"]) for c in good(client.get(path))["job"]["result"]["claim_ranges"]]


def test_removing_text_or_explicit_restrictions_with_identical_products(project_client):
    client, root = project_client
    batch = good(client.post(root+"/imports", files={"file": ("two.csv", b"id,SMILES\nA,CCCl\nB,CCF\n")}))["batch_id"]
    rows = {"A":["Cl[*:5]"], "B":["F[*:5]"]}
    start = good(client.post(root+"/revisions", json=dict(
        batch_id=batch, stage=1, title="手工限定", scope="open",
        groups=[dict(name="G",core="CC[*:5]",assignments=rows)],
        claims=[dict(id="C1", text="仅限式一的列明组合"), dict(id="C2",parent="C1",
                groups=["G"], combinations={"G":list(rows.values())})])))
    wait_job(client,root,start["job_id"])
    data = good(client.get(root+"/revisions/"+start["revision_id"]))["revision"]["data"]
    data.update(parent_id=start["revision_id"], scope="finite", claims=[dict(id="C1"), dict(id="C2",parent="C1")])
    report = risk(client.post(root+"/revisions", json=data))["strict"]
    assert not report["lost"] and not report["claim_deltas"]
    risks = " ".join(report["risks"])
    assert "C1 原有的文字限定" in risks and "C2 原有的组合限定" in risks and "适用通式" in risks


def test_equivalent_traversal_keeps_original_evidence_and_checks_recut(base):
    client, root, path, rules = base
    proposal = good(client.post(path+"/core/preview", json={"group":"G","replacement":"CCOc1ccccc1"}))
    saved = good(client.post(path+"/core/apply", json=approve(proposal)))
    updated = good(client.get(root+"/revisions/"+saved["revision_id"]))["revision"]["data"]
    updated["parent_id"] = saved["revision_id"]
    evidence = updated["groups"][0]["partial_evidence"]
    assert set(evidence) == {"p","q"}
    updated["groups"][0].update(core="c1ccccc1OCC", partial_evidence={})
    saved = good(client.post(root+"/revisions",json=updated))
    current = good(client.get(root+"/revisions/"+saved["revision_id"]))["revision"]["data"]
    assert current["groups"][0]["partial_evidence"] == evidence


def test_manual_recut_cannot_hide_behind_smiles_traversal(project_client):
    client, root = project_client
    batch = good(client.post(root+"/imports",files={"file":("chain.csv",b"id,SMILES\nx,ClCCCCF\n")}))["batch_id"]
    group = dict(name="G",core="[*:1]C[*:2]",assignments={"x":["Cl[*:1]","FCCC[*:2]"]})
    rev, prior = save_rules(client, root, batch, [group])
    assert prior["verified_ids"] == ["x"]
    group.update(core="C([*:1])[*:2]",assignments={"x":["ClC[*:1]","FCC[*:2]"]})
    detail = risk(client.post(root+"/revisions",json=dict(parent_id=rev,stage=1,title="重切",batch_id=batch,
                                                           groups=[group])))["strict"]
    assert detail["before"] == detail["after"] == 1 and "拆分方式改变" in "".join(detail["risks"])


@pytest.mark.parametrize("reverse", [False, True])
def test_form_migrates_dependent_limits_for_both_groups_regardless_of_order(project_client, reverse):
    client, root = project_client
    batch = good(client.post(root+"/imports", files={"file":("pairs.csv",b"id,SMILES\na,CCCl\nb,COF\n")}))["batch_id"]
    groups = [dict(name="A",core="CC[*:1]",assignments={"a":["Cl[*:1]"]}),
              dict(name="B",core="CO[*:1]",assignments={"b":["F[*:1]"]})]
    if reverse:
        groups.reverse()
    saved = good(client.post(root+"/revisions", json=dict(batch_id=batch,stage=1,title="two",groups=groups,
            claims=[dict(id="C1"),dict(id="C2",parent="C1",combinations={"A":[["Cl[*:1]"]],"B":[["F[*:1]"]]})])))
    wait_job(client,root,saved["job_id"])
    data = good(client.get(root+"/revisions/"+saved["revision_id"]))["revision"]["data"]
    data["parent_id"] = saved["revision_id"]
    for group in data["groups"]:
        group["core"] = group["core"].replace(":1", ":2")
    changed = good(client.post(root+"/revisions",json=data))
    current = good(client.get(root+"/revisions/"+changed["revision_id"]))
    assert set(current["job"]["result"]["verified_ids"]) == {"a", "b"}
    assert current["revision"]["data"]["claims"][1]["combinations"] == {"A":[["Cl[*:2]"]],"B":[["F[*:2]"]]}
