"""New writes need current evidence even when the originating draft remains readable."""

import pytest

from tests.support.revision_history import (
    _finish,
    _finish_import,
    _member,
    _path,
    _reference,
    _state,
)
from tests.support.stage_01 import project_client
from tests.support.stage_02 import EXTRA, create_reviewed_base, layered_rule
from tests.support.workflow import good, login, wait_job

__all__ = ["project_client"]


@pytest.mark.parametrize("operation", ["save", "apply", "revise"])
@pytest.mark.parametrize("kind", ["case", "support"])
def test_replaced_page_cannot_change_current_draft(project_client, monkeypatch, operation, kind):
    client, root = project_client
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    data, base = create_reviewed_base(client, root)
    refs = {name: _reference(client, root, name)[1] for name in ("case", "support")}
    rules = layered_rule(data, base, refs["case"], refs["support"])
    current = base
    path, body = root + "/revisions", rules
    if operation == "apply":
        packet = good(
            client.post(
                root + "/packets",
                json={"task": "layering", "revision_id": base, "evidence_ids": list(refs.values())},
            )
        )
        suggestion = {
            "severity": "info",
            "claim_id": "C1",
            "text": "添加结构组合",
            "evidence_ids": list(refs.values()),
            "layering": {"edits": [{"group": "式 I", "add": [EXTRA]}], "observed_dependent": True},
        }
        opinion = good(
            client.post(
                root + "/opinions",
                json={"packet_id": packet["packet_id"], "source": "human", "suggestions": [suggestion]},
            )
        )["ids"][0]
        path, body = root + "/layering/" + opinion + "/apply", {"reason": "选择当前建议"}
    elif operation == "revise":
        current = _finish(client, root, client.post(path, json=rules))
        good(client.post(_path(root, current) + "/review", json={}))
        prior = _reference(client, root, "prior")[0]

    _finish_import(client, root)
    _member(client, root, "editor")
    if operation == "revise":
        plan = {"base_revision_id": current, "document_ids": [prior]}
        trial = good(client.post(root + "/prior-art/preview", json=plan))
        path = root + "/prior-art/revisions"
        body = {"plan": plan, "preview_token": trial["preview_token"], "reason": "仅核查原件"}

    with client.app.state.store.connection(write=True) as db:
        assert db.execute("UPDATE evidence SET superseded=1 WHERE id=?", (refs[kind],)).rowcount == 1
    before = _state(client, root)
    assert before[0] == current
    assert good(client.get(_path(root, current)))["revision"]["id"] == current
    result = client.post(path, json=body)
    assert result.status_code == 409, result.status_code
    assert "替换" in result.json()["detail"]
    assert _state(client, root) == before


def test_prior_trial_is_personal_even_with_identical_documents(project_client):
    client, root = project_client
    _, base = create_reviewed_base(client, root)
    prior = _reference(client, root, "prior")[0]
    plan = {"base_revision_id": base, "document_ids": [prior]}
    path = root + "/prior-art"
    first = good(client.post(path + "/preview", json=plan))["preview_token"]
    _finish_import(client, root)
    member = _member(client, root, "editor")
    before = _state(client, root)
    body = {"plan": plan, "preview_token": first, "reason": "个人试算核查"}
    assert client.post(path + "/revisions", json=body).status_code == 409
    assert _state(client, root) == before
    second = good(client.post(path + "/preview", json=plan))["preview_token"]
    assert first != second
    saved = _finish(client, root, client.post(path + "/revisions", json={**body, "preview_token": second}))
    assert good(client.get(_path(root, saved)))["revision"]["author"] == member


@pytest.mark.parametrize("change", ["replaced", "withdrawn", "unchanged"])
@pytest.mark.parametrize("confirm", [True, False])
def test_formula_revalidates_inherited_case(project_client, confirm, change):
    client, root = project_client
    data = b"id,SMILES\nA,Fc1ccc(Cc2ccccn2)cc1\nB,Fc1ccc(CCc2ccccn2)cc1\nC,Fc1ccc(COCc2ccccn2)cc1\n"
    batch = good(client.post(root + "/imports", files={"file": ("rings.csv", data, "text/csv")}))["batch_id"]
    records = good(client.get(f"{root}/batches/{batch}"))["records"]
    groups = [
        {"name": r["id"], "core": r["key"], "assignments": {r["id"]: []}, "combinations": None}
        for r in records
    ]
    owner = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成案例库"}))["id"]
    case, ref = _reference(client, owner, "case")
    share = owner + "/documents/" + case + "/share"
    good(client.put(share, params={"shared": True}))
    rules = {
        "stage": 1,
        "batch_id": batch,
        "title": "合成基础稿",
        "groups": groups,
        "case_evidence_ids": [ref],
    }
    base = _finish(client, root, client.post(root + "/revisions", json=rules))
    _finish_import(client, root)
    _member(client, root, "editor")
    route = _path(root, base) + "/total-formula"
    job = good(client.post(route))["job_id"]
    assert wait_job(client, root, job)["status"] == "verified"
    if change == "withdrawn":
        login(client, "reviewer")
        good(client.put(share, params={"shared": False}))
        login(client, "peer")
    elif change == "replaced":
        with client.app.state.store.connection(write=True) as db:
            assert db.execute("UPDATE evidence SET superseded=1 WHERE id=?", (ref,)).rowcount == 1
    before = _state(client, root)
    response = client.post(route + "/save", params={"confirm": confirm})
    if change == "unchanged":
        saved = good(response)["revision_id"]
        revision = good(client.get(_path(root, saved)))["revision"]
        assert bool(revision["reviewed_at"]) == confirm
        assert revision["data"]["case_evidence_ids"] == [ref]
        return
    assert response.status_code == 409, response.status_code
    assert ("替换" if change == "replaced" else "可用") in response.json()["detail"]
    assert _state(client, root) == before
