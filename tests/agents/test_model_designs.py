"""Structured AI alternatives. The provider is replaced before any chemistry is loaded."""
import json
from types import SimpleNamespace

import pytest

from markush import stage1_assist, workbuddy_sdk
from markush.chemistry import import_csv, molecule
from markush.model_design import model_comparison

from tests.support.stage_01 import good, project_client, save_rules, wait_job
from tests.support.workflow import PASSWORD, login


SOURCE = b"id,SMILES\nPRIVATE-A,N#Cc1ccc(CCOF)cc1\nPRIVATE-B,N#Cc1ccc(CCOCl)cc1\nPRIVATE-C,N#Cc1ccc(CCOBr)cc1"


def drawing(side, port=1, **extra):
    return {"core": f"N#Cc1ccc({side}[*:{port}])cc1", **extra}


def choices(*sides):
    return {"candidates": [drawing(side, strategy="boundary") for side in sides]}


@pytest.fixture(autouse=True)
def model(monkeypatch):
    session = SimpleNamespace(calls=[], replies=[], progress=[])

    def complete(prompt, **options):
        assert session.replies, "No unplanned calls"
        session.calls.append((prompt, options))
        return json.dumps(session.replies.pop(0)), {"queue_ms": 2, "model_ms": 9}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    monkeypatch.setattr(stage1_assist, "available", lambda: True)
    return session


def run(model, **kwargs):
    return stage1_assist.refine(import_csv(SOURCE), lambda msg, **_: model.progress.append(msg), **kwargs)


def test_three_designs_compared_in_one_call_with_scalar_context_only(model):
    model.replies.append({**choices("CCO", "CC", "C"), "local_choice": 1, "focus": "rings"})
    card = {"fixed": 10, "ring_min": 6, "variables": 1}
    comparison = {"group_count": 2, "secret-name": "PRIVATE", "drawings": [
        {**card, "name": "PRIVATE", "cores": ["CCC"]}, {"variables": True, "fixed": 6, "ring_min": 5},
        {**card, "fixed": "PRIVATE"}]}
    result = run(model, instruction="比较几个切口", context={"comparison": comparison})
    assert len(model.calls) == 1 and result["status"] == "verified"
    prompt = model.calls[0][0]
    data = json.loads(prompt.split("\nSMILES\n")[0].splitlines()[-1])
    assert "PRIVATE" not in prompt and data["local"] == {"group_count": 2, "drawings": [card]}
    assert result["assessment"]["local"] == {**card, "focus": "保留环系"}
    assert [d["summary"]["fixed_atoms"] for d in result["designs"]] == [[11], [10], [9]]
    assert len({d["id"] for d in result["designs"]}) == 3
    for item in result["designs"]:
        assert item["id"].startswith("model-")
        assert item["summary"]["clean"] and item["summary"]["verified"] == 3
        assert set(item["groups"][0]["assignments"]) == {"PRIVATE-A", "PRIVATE-B", "PRIVATE-C"}
        assert item["summary"]["strategy"] == "调整切分边界"


def test_local_counts_reject_nonnumeric_and_clip_quantity():
    card = {"fixed": 5, "ring_min": 0, "variables": 1}
    assert model_comparison({"group_count": False}) is None
    assert model_comparison({"group_count": 99, "drawings": [card] * 100})["drawings"] == [card] * 4


def test_model_numbering_cannot_inflate_candidate_count(model):
    model.replies.append({"candidates": [drawing("CC"), drawing("CC", 2), drawing("C")]})
    result = run(model)
    assert len(result["designs"]) == 2
    assert result["assessment"]["equivalent"] == 1


def test_valid_sibling_survives_bad_output_without_retransmission(model):
    model.replies.append({"candidates": [drawing("CCC"), drawing("CC", score=100, clean=True, text="PRIVATE"),
                                        drawing("C", caution="size")]})
    result = run(model)
    assert len(model.calls) == 1 and len(result["designs"]) == 1
    assert "检查" in result["designs"][0]["summary"]["caution"]
    assert result["assessment"]["rejected"] == 2
    assert "score" not in str(result) and "PRIVATE" not in str(result["assessment"])


@pytest.mark.parametrize("reply", [
    choices("C", "CC", "CCO", ""), {**choices("C"), "verified": True},
    {"candidates": [drawing("CC", strategy="private information")]},
    {"candidates": [drawing("CC", assignments={})]},
    {**choices("CC"), "local_choice": True},
])
def test_does_not_treat_model_prose_or_claims_as_proof(model, reply):
    model.replies.append(reply)
    with pytest.raises(ValueError):
        run(model)
    assert len(model.calls) == 1


def test_bad_boundary_repaired_once_only_and_no_row_sent_as_feedback(model):
    model.replies.extend([choices("CCC", "CCCC"), choices("C", "CC")])
    result = run(model)
    assert len(model.calls) == 2 and len(result["designs"]) == 2
    second = model.calls[1][0]
    assert "PRIVATE-" not in second and '"code":"attachment_mismatch"' in second
    assert "strategy" not in json.loads(second.split("\nSMILES\n")[0].splitlines()[-1])["correction"]["candidate"]


def test_same_as_current_first_does_not_hide_new_drawing(model):
    model.replies.extend([drawing("CCO"), choices("CCO", "CC", "C")])
    first = run(model)
    result = run(model, context={"existing": [first["group"]]})
    assert result["group"]["core"] == drawing("CC")["core"]
    assert result["assessment"]["equivalent"] == 1 and len(result["designs"]) == 2


def request_candidates(client, project, model):
    upload = good(client.post(project + "/imports?auto_draft=true",
                              files={"file": ("test.csv", SOURCE, "text/csv")}))
    wait_job(client, project, upload["job_id"])
    head = good(client.get(project))["project"]["head_id"]
    # Import publishes the head before its independent coverage job completes.
    coverage = good(client.get(f"{project}/revisions/{head}"))["job"]
    assert wait_job(client, project, coverage["id"])["exact"]
    path = f"{project}/revisions/{head}/total-formula"
    job = good(client.post(path))["job_id"]
    wait_job(client, project, job)
    model.replies.append(choices("CCO", "CC", "C"))
    assisted = good(client.post(path + "/assist", json={"confirmed": True, "instruction": "比较几个切口"}))["job_id"]
    report = wait_job(client, project, assisted)
    assert report["status"] == "verified"
    assert all("groups" not in item for item in report["designs"])
    assert len(report["designs"]) == 2
    return head, path, job, assisted, report["designs"]


def test_preview_then_adopt_secondary_candidate_only_under_its_own_job(project_client, model):
    client, project = project_client
    head, path, local, assisted, options = request_candidates(client, project, model)
    route = path + "/designs/" + options[-1]["id"]
    assert client.get(route, params={"job_id": local}).status_code == 409
    assert client.get(path + "/designs/primary", params={"job_id": assisted}).status_code == 409
    preview = good(client.get(route, params={"job_id": assisted}))
    assert not preview["blocked"] and preview["check"]["verified"] == 3
    assert good(client.get(project))["project"]["head_id"] == head
    body = {"job_id": assisted, "preview": preview["preview"]}
    assert client.post(path + "/designs/" + options[0]["id"], json=body).status_code == 409
    result = good(client.post(route, json=body))
    assert result["created"] and result["revision_id"] != head
    rules = good(client.get(project + "/revisions/" + result["revision_id"]))["revision"]["data"]
    assert rules["groups"][0]["core"] == options[-1]["summary"]["cores"][0]
    assert client.post(route, json=body).status_code == 409


def test_replaced_model_job_invalidates_unsubmitted_preview(project_client, model):
    client, project = project_client
    head, path, _, assisted, options = request_candidates(client, project, model)
    route = path + "/designs/" + options[-1]["id"]
    preview = good(client.get(route, params={"job_id": assisted}))
    model.replies.append(choices("C"))
    retry = good(client.post(path + "/assist", json={"confirmed": True, "instruction": "保留氰基"}))["job_id"]
    wait_job(client, project, retry)
    assert client.post(route, json={"job_id": assisted, "preview": preview["preview"]}).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == head


def test_same_project_other_editor_must_preview_separately(project_client, model):
    client, project = project_client
    head, path, _, assisted, options = request_candidates(client, project, model)
    route = path + "/designs/" + options[-1]["id"]
    preview = good(client.get(route, params={"job_id": assisted}))
    client.app.state.store.add_user("second", PASSWORD)
    good(client.put(project + "/members", json={"username": "second", "role": "editor"}))
    login(client, "second")
    assert client.post(route, json={"job_id": assisted, "preview": preview["preview"]}).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == head
    other = good(client.get(route, params={"job_id": assisted}))
    assert other["preview"] != preview["preview"]
    assert good(client.post(route, json={"job_id": assisted, "preview": other["preview"]}))["created"]


def test_model_cannot_drop_a_protected_atom_via_design_save_or_switch(project_client, model):
    client, project = project_client
    head, _, _, _, _ = request_candidates(client, project, model)
    rules = good(client.get(project + "/revisions/" + head))["revision"]["data"]
    group, = rules["groups"]
    core = group["core"]
    oxygen, = [atom.GetIdx() for atom in molecule(core).GetAtoms() if atom.GetAtomicNum() == 8]
    locks = project + "/batches/" + rules["batch_id"] + "/drawing/locks"
    locked = good(client.post(locks, json={"expected_head": head, "group": group["name"],
                          "pins": [{"core": core, "atoms": [oxygen]}]}))["revision_id"]
    path = project + "/revisions/" + locked + "/total-formula"
    wait_job(client, project, good(client.post(path))["job_id"])
    model.replies.append(choices("CC", "C"))
    job = good(client.post(path + "/assist", json={"confirmed": True}))["job_id"]
    wait_job(client, project, job)
    result = good(client.get(path + "?assisted=true"))
    assert not result["preferred"] and "骨架锁" in result["blocked"]
    assert all("骨架锁" in d["summary"]["blocked"] for d in result["designs"])
    route = path + "/designs/" + result["designs"][0]["id"]
    preview = good(client.get(route, params={"job_id": job}))
    assert "骨架锁" in preview["blocked"]
    assert client.post(route, json={"job_id": job, "preview": preview["preview"]}).status_code == 409
    assert client.post(path + "/save?assisted=true&total_job=" + job).status_code == 409
    switch = {"expected_head": locked, "scheme": "unique", "recreate": True,
              "assisted": True, "expected_job": job}
    assert client.post(project + "/stage1-scheme/switch", json=switch).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == locked


def test_measured_pairs_require_separate_consent_and_complete_whole_draft_review(project_client, model):
    client, project = project_client
    source = b"id,SMILES\nA,Cc1ccnc(F)c1\nB,CCc1ccnc(F)c1\nC,Cc1ccnc(Cl)c1\n"
    upload = good(client.post(project + "/imports", files={"file": ("pairs.csv", source, "text/csv")}))
    wait_job(client, project, upload["job_id"])
    groups = [{"name": item["id"], "core": item["key"], "assignments": {item["id"]: []}}
              for item in import_csv(source)]
    head, _ = save_rules(client, project, upload["batch_id"], groups)
    path = project + "/revisions/" + head + "/total-formula"
    wait_job(client, project, good(client.post(path))["job_id"])
    model.replies.append({"candidates": [{"core": "[*:1]c1nccc([*:2])c1"},
                                         {"core": "[*:1]c1nccc(C[*:2])c1"}]})
    job = good(client.post(path + "/assist", json={"confirmed": True}))["job_id"]
    first = wait_job(client, project, job)["designs"][0]
    summary = first["summary"]
    assert summary["extra"] == 1 and summary["complete"] and not summary["clean"]
    observed = summary["observed_preview"]
    free = path + "/designs/" + first["id"]
    limited = path + "/designs/" + observed
    left = good(client.get(free, params={"job_id": job}))
    assert left["blocked"] and left["check"]["draft_scope"]["extra_count"] == 1
    right = good(client.get(limited, params={"job_id": job}))
    assert not right["blocked"] and right["check"]["draft_scope"]["extra_count"] == 0
    assert right["check"]["verified"] == 3 and "实测组合" in right["title"]
    assert client.post(free, json={"job_id": job, "preview": left["preview"]}).status_code == 409
    assert client.post(limited, json={"job_id": job, "preview": left["preview"]}).status_code == 409
    assert client.post(path + "/save?assisted=true", json={}).status_code == 409
    assert good(client.get(project))["project"]["head_id"] == head
    saved = good(client.post(limited, json={"job_id": job, "preview": right["preview"]}))
    revision = good(client.get(project + "/revisions/" + saved["revision_id"]))
    assert revision["revision"]["data"]["write_combination_limits"] is True
    assert revision["job"]["result"]["validation"]["status"] == "verified"
