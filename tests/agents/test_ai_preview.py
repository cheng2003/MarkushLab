"""Cancellation belongs to a login and a read-only request, never to a saved job."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

import pytest

from markush import ai_preview, workbuddy_sdk as sdk
from markush.app import COOKIE
from markush.stage1_api.previews import _watch
from tests.support.stage1_repair import _optional_bond_case, _repair, project_client
from tests.support.workflow import PASSWORD, login


def test_cancel_is_private_and_only_interrupts_the_tagged_read_only_call(project_client, monkeypatch):
    client, project = project_client
    path = _optional_bond_case(client, project)
    head = client.get(project).json()["project"]["head_id"]
    endpoint = path+"/linked-r-splits"
    me = client.cookies[COOKIE]
    client.app.state.store.add_user("other", PASSWORD)
    login(client, "other")
    token = "d"*32
    status = "/api/ai/previews/"+token
    headers = {"cookie": f"{COOKIE}={me}", "X-Markush-Preview": token}
    waiting = Event()
    def complete(*a, **kw):
        with sdk.GATE.slot():
            ai_preview.set_stage("analyzing")
            waiting.set()
            until = monotonic()+5
            while monotonic() < until:
                ai_preview.checkpoint()
                sleep(.02)
            pytest.fail("request was not interrupted")
    monkeypatch.setattr(sdk, "available", lambda: True)
    monkeypatch.setattr(sdk, "complete", complete)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(client.post, endpoint, json=_repair(), headers=headers)
        assert waiting.wait(3)
        assert client.get(status).json() == {"stage":"idle"}
        assert client.post(status+"/cancel").status_code == 200
        assert client.get(status, headers=headers).json() == {"stage":"analyzing"}
        assert client.post(endpoint, json=_repair(), headers=headers).status_code == 409
        assert sdk.queue_status()["active"] == 1
        assert client.post(status+"/cancel", headers=headers).status_code == 200
        assert pending.result(timeout=2).status_code == 409
    assert client.post(status+"/cancel", headers=headers).status_code == 200
    assert not client.app.state.ai_previews and sdk.queue_status()["active"] == 0
    assert client.get(project, headers=headers).json()["project"]["head_id"] == head


def test_early_close_rejects_late_arrival_but_has_no_authority_over_saves(project_client):
    client, project = project_client
    token = "2"*32
    headers = {"X-Markush-Preview":token}
    assert client.post("/api/ai/previews/"+token+"/cancel").status_code == 200
    path = _optional_bond_case(client, project)
    assert client.post(path+"/linked-r-splits", json=_repair(), headers=headers).status_code == 409
    assert client.post(path+"/linked-r-splits", json={"group":"series"}).status_code == 200
    assert client.post(path+"/linked-r-splits", json=_repair(),
                       headers={"X-Markush-Preview":"short"}).status_code == 400
    # The cancellation token cannot intercept an unrelated database mutation.
    assert client.post("/api/projects", json={"name":"saved"}, headers=headers).is_success
    assert not client.app.state.ai_previews


def test_disabled_preparation_and_controls_need_login(project_client, monkeypatch):
    client, _ = project_client
    monkeypatch.setenv("MARKUSH_WORKBUDDY_PREWARM", "0")
    assert client.post("/api/ai/prepare/standard").json() == {"ok":False}
    client.cookies.clear()
    assert client.post("/api/ai/prepare/standard").status_code == 401
    path = "/api/ai/previews/"+"5"*32
    assert client.get(path).status_code == client.post(path+"/cancel").status_code == 401


def test_disconnected_preview_sets_its_own_signal():
    class Gone:
        async def is_disconnected(self):
            return True
    state = ai_preview.Preview()
    with ai_preview.bind(state):
        asyncio.run(_watch(Gone().is_disconnected, state))
        with pytest.raises(ai_preview.PreviewCancelled):
            ai_preview.checkpoint()
    ai_preview.checkpoint()


@pytest.mark.parametrize("name", ["integration", "chemistry", "writing", "delivery"])
def test_preview_belongs_to_configured_cookie(tmp_path, name):
    from fastapi.testclient import TestClient
    from markush.app import create_app
    from markush.storage import digest
    from tests.support.workflow import HEADERS, good

    cookie = f"markush_{name}_session"
    app = create_app(tmp_path, run_worker=False, session_cookie=cookie)
    with TestClient(app, headers=HEADERS) as client:
        actor = app.state.store.add_user("writer", PASSWORD)
        login(client, "writer")
        token = "a"*32
        url = "/api/ai/previews/"+token
        key = (actor, digest(client.cookies[cookie].encode()), token)
        preview = app.state.ai_previews[key] = ai_preview.Preview(stage="waiting")
        client.cookies.set(COOKIE, "unrelated")
        assert good(client.get(url))["stage"] == "waiting"
        login(client, "writer")
        assert good(client.get(url))["stage"] == "idle"
        good(client.post(url+"/cancel"))
        assert not preview.stopped.is_set()
        current = ai_preview.Preview(stage="waiting")
        app.state.ai_previews[actor, digest(client.cookies[cookie].encode()), token] = current
        client.cookies.set(COOKIE, "changed")
        good(client.post(url+"/cancel"))
        assert current.stopped.is_set() and not preview.stopped.is_set()
