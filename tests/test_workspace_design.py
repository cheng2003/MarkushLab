from test_workspace_v2 import lab, post, upload, wait

from markush.workspace_design import signature
from markush.workspace_proposals import evaluate

SAMPLES = """ID,SMILES
01,COc1ccc(F)cc1
02,CCOc1ccc(F)cc1
03,CCCOc1ccc(F)cc1
04,CC(C)Oc1ccc(F)cc1
05,C1CC1Oc1ccc(F)cc1
06,NCCOc1ccc(F)cc1
07,OCCOc1ccc(F)cc1
08,Fc1ccc(OCc2ccccc2)cc1
"""


def test_candidates_are_distinct_and_account_for_whole_input(lab):
    client, root, _ = lab
    sent = upload(client, root, SAMPLES).json()
    url = root+"/batches/"+sent["batch_id"]+"/design-runs"
    job = post(client, url)
    result = wait(client, root+"/jobs/"+job["job_id"])
    options = result["shelf"]["options"]
    assert 2 <= len(options) <= 3
    original = result["candidates"][0]["groups"][0]
    assert len({signature(original), *(signature(o["group"]) for o in options)}) == 1+len(options)
    assert any(len(o["matched"]) == 8 for o in options)
    assert any(o["unresolved"] and o["delta"] > 0 for o in options)
    state = client.get(root+"/workspace").json()
    assert not state["project"]["head_id"]
    for option in options:
        summary, _, _ = evaluate(option["group"], state["batch"]["records"])
        assert all(summary[key] == option[key] for key in summary)
        assert len(option["matched"])+len(option["unresolved"])+len(option["ambiguous"]) == 8
    assert client.post(url+"/adopt", json={**job, "confirmed": True, "choice": options[0]["id"]}).status_code == 422


def test_personal_ideas_do_not_write_or_rebind_the_current_draft(lab):
    client, root, key = lab
    batch = upload(client, root, SAMPLES).json()["batch_id"]
    base = root+"/batches/"+batch
    url = base+"/workspace/ideas"
    for name, core in [("first", "[*:1]Oc1ccc(F)cc1"), ("second", "[*:1]c1ccc(F)cc1")]:
        job = post(client, base+"/drawing", json={"core": core, "expected_head": None})
        wait(client, root+"/jobs/"+job["job_id"])
        body = dict(name=name, job_id=job["job_id"], expected_head=None)
        post(client, url, json=body)
        assert client.post(url, json=body).status_code == 409
        assert client.post(url, json={**body, "core": "O"}).status_code == 422
    items = client.get(url).json()
    assert len(items) == 2 and all(len(item["matched"]) == 8 for item in items)
    assert not client.get(root+"/workspace").json()["project"]["head_id"]
    post(client, "/api/logout")
    post(client, "/api/login", json=dict(username="peer", password=key))
    reply = client.get(url)
    assert reply.status_code in (403, 404) or reply.json() == []


def test_one_structure_has_no_invented_alternative(lab):
    client, root, _ = lab
    batch = upload(client, root, "ID,SMILES\n1,CCO\n2,CCO\n").json()["batch_id"]
    job = post(client, root+"/batches/"+batch+"/design-runs")
    result = wait(client, root+"/jobs/"+job["job_id"])
    assert result["shelf"]["options"] == []
    assert result["shelf"]["notes"] and result["candidates"]
    saved = post(client, root+"/batches/"+batch+"/design-runs/adopt", json={**job, "confirmed": True})
    wait(client, root+"/jobs/"+saved["job_id"])
    path = root+"/revisions/"+saved["revision_id"]
    assert client.get(path).json()["total_formula_job"] is None
    assert client.post(path+"/total-formula").status_code == 409
