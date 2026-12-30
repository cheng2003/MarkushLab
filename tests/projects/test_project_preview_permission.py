"""Legacy deployments with explicit allowlists still enforce project and session boundaries."""

import json

import pytest
from fastapi.testclient import TestClient

from markush import workspace_advice
from markush.agents import preview_agent
from markush.app import create_app
from markush.backup import backup, restore
from tests.support.workspace_v2 import HEADERS, post, upload, wait
from tests.support.workspace_v2 import lab as lab

PATH = "/preview-permission"
HEADER = "X-Markush-Preview-Session"
TABLE = "ID,SMILES\nA,CCOc1cc(F)c(Cl)cc1\nB,CCOc1nc(F)c(Br)cc1\n"


@pytest.fixture(autouse=True)
def legacy_allowlist(monkeypatch):
    monkeypatch.setenv("MARKUSH_APPROVED_PREVIEWS", "[]")


def bind(client):
    client.headers[HEADER] = client.get("/api/me").headers[HEADER]


def change(client, root, allow, version):
    return client.put(root + PATH, json={"allow_anonymous": allow, "expected_version": version})


def draw(client, root, table=TABLE, *, replace=False):
    result = upload(client, root, table, query="" if replace else "?start=validate_only")
    assert result.status_code == 202
    if result.json()["job_id"]:
        wait(client, root + "/jobs/" + result.json()["job_id"])
    batch = result.json()["batch_id"]
    path = f"{root}/batches/{batch}/drawing"
    job = post(client, path, json={"expected_head": None, "core": "CCOc1cc(F)c([*:2])cc1"})["job_id"]
    wait(client, root + "/jobs/" + job)
    return path, {"job_id": job, "expected_head": None}


def test_project_allow_covers_next_batch_only_in_that_project(request, monkeypatch):
    client, root, _ = request.getfixturevalue("lab")
    bind(client)
    first, body = draw(client, root)
    monkeypatch.setattr(workspace_advice, "can_advise", lambda feature: feature == "assignments")
    assert client.get(root + PATH).json() == {"mode": "off", "version": 0, "available": True}
    assert not post(client, first + "/assist", json=body).get("preview_ai")
    grant = change(client, root, True, 0).json()
    assert grant["version"] > 0 and grant["mode"] == "project"
    prior_tag = post(client, first + "/assist", json=body)["preview_grant"]
    other = "/api/projects/" + post(client, "/api/projects", json={"name": "Other"})["id"]
    distinct, row = draw(client, other)
    assert not post(client, distinct + "/assist", json=row).get("preview_ai")
    assert client.post(distinct + "/agent", json=dict(row, use_model=True)).status_code == 403
    second, current = draw(client, root, TABLE.replace("B,", "C,"), replace=True)
    preview = post(client, second + "/assist", json=current)
    assert second != first and preview["preview_ai"]
    assert preview["preview_grant"] != prior_tag
    assert client.post(first + "/agent", json=dict(body, use_model=True)).status_code == 409

    calls = []

    def revoke(prompt, guard, validate, **kw):
        assert guard()
        calls.append(1)
        off = change(client, root, False, grant["version"]).json()
        assert off["mode"] == "off"
        assert change(client, root, True, off["version"]).json()["mode"] == "project"
        guard()
        pytest.fail("an older call cannot outlive revocation and re-approval")

    monkeypatch.setattr(preview_agent, "request_advice", revoke)

    def send():
        return client.post(second + "/agent", json=dict(current, use_model=True))

    assert send().status_code == 409
    client.headers["X-Markush-Preview-Grant"] = prior_tag
    assert send().status_code == 409
    assert not calls
    client.headers["X-Markush-Preview-Grant"] = preview["preview_grant"]
    assert send().status_code == 409
    assert calls == [1]
    assert send().status_code == 409 and calls == [1]
    assert change(client, root, False, grant["version"]).status_code == 409
    assert client.get(root).json()["project"]["head_id"] is None


def test_only_live_manager_may_change_authorization(request, monkeypatch):
    client, root, pw = request.getfixturevalue("lab")
    assert change(client, root, True, 0).status_code == 409
    bind(client)
    assert change(client, root, True, 0).status_code == 403  # offline
    monkeypatch.setattr(workspace_advice, "can_advise", lambda feature: True)
    assert change(client, root, 1, 0).status_code == 422
    assert change(client, root, True, False).status_code == 422
    prior = client.headers.pop(HEADER)
    post(client, "/api/logout")
    post(client, "/api/login", json={"username": "writer", "password": pw})
    client.headers[HEADER] = prior
    assert change(client, root, True, 0).status_code == 409
    client.headers.pop(HEADER)
    bind(client)
    assert client.put(root + "/members", json={"username": "peer", "role": "editor"}).is_success
    assert change(client, root, True, 0).json()["mode"] == "project"
    path, body = draw(client, root)
    client.headers.pop(HEADER)
    post(client, "/api/logout")
    post(client, "/api/login", json={"username": "peer", "password": pw})
    bind(client)
    assert client.get(root + PATH).status_code == 403
    assert change(client, root, False, 0).status_code == 403
    assert post(client, path + "/assist", json=body)["preview_ai"]
    dbs = client.app.state.store
    with dbs.connection(write=True) as db:
        db.execute("DELETE FROM members WHERE user_id=(SELECT id FROM users WHERE username='peer')")
    assert client.post(path + "/agent", json=dict(body, use_model=True)).status_code in (403, 404)


def test_offline_disable_blocks_legacy_and_restored_projects(request, tmp_path, monkeypatch):
    client, root, pw = request.getfixturevalue("lab")
    bind(client)
    first, body = draw(client, root)
    other = "/api/projects/" + post(client, "/api/projects", json={"name": "Other"})["id"]
    second, row = draw(client, other)
    actor = client.get("/api/me").json()["id"]
    exact = [[actor, path.split("/")[3], path.split("/")[5]] for path in (first, second)]
    monkeypatch.setenv("MARKUSH_APPROVED_PREVIEWS", json.dumps(exact))
    monkeypatch.setattr(workspace_advice, "can_advise", lambda feature: True)
    assert client.get(root + PATH).json()["mode"] == "batch"
    grant = change(client, root, True, 0).json()
    archive = backup(client.app.state.store, tmp_path / "archive.zip")
    monkeypatch.setattr(workspace_advice, "can_advise", lambda feature: False)
    assert change(client, root, False, grant["version"]).json()["mode"] == "off"
    monkeypatch.setattr(workspace_advice, "can_advise", lambda feature: True)
    assert not post(client, first + "/assist", json=body).get("preview_ai")
    assert post(client, second + "/assist", json=row)["preview_ai"]
    data = restore(tmp_path / "restored", archive)
    with TestClient(create_app(data), headers=HEADERS) as recovered:
        post(recovered, "/api/login", json={"username": "writer", "password": pw})
        bind(recovered)
        for path, spec in ((first, body), (second, row)):
            assert not post(recovered, path + "/assist", json=spec).get("preview_ai")
            assert recovered.post(path + "/agent", json=dict(spec, use_model=True)).status_code == 403
        assert recovered.get(root + PATH).json()["version"] > grant["version"]


def test_mailbox_demotion_retires_only_grants_which_lose_management(tmp_path, monkeypatch):
    mailbox = {"domains": ("example.com",), "admins": {"admin@example.com"}}
    monkeypatch.setattr(workspace_advice, "can_advise", lambda feature: True)
    with TestClient(create_app(tmp_path / "app", run_worker=False, mailbox=mailbox), headers=HEADERS) as client:
        def login(name):
            client.headers.pop(HEADER, None)
            post(client, "/api/mailbox-login", json={"email": name + "@example.com"})
            bind(client)

        def project(name):
            return "/api/projects/" + post(client, "/api/projects", json={"name": name})["id"]

        login("owner")
        other = project("Other")
        replaced = project("Reapproved")
        login("admin")
        own = project("Owned")
        granted = change(client, other, True, 0).json()
        mine = change(client, own, True, 0).json()
        old = change(client, replaced, True, 0).json()
        login("owner")
        latest = change(client, replaced, True, old["version"]).json()
        mailbox["admins"].clear()
        login("admin")
        assert client.get(own + PATH).json() == mine
        login("owner")
        off = client.get(other + PATH).json()
        assert off["mode"] == "off" and off["version"] > granted["version"]
        assert client.get(replaced + PATH).json() == latest
        mailbox["admins"].add("admin@example.com")
        login("admin")
        assert client.get(other + PATH).json() == off
        assert change(client, other, True, granted["version"]).status_code == 409
        assert change(client, other, True, off["version"]).json()["mode"] == "project"
