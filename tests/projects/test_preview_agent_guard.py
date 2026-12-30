"""Anonymous automatic comparison stays bound to the originating preview."""

import pytest

from markush import workspace_advice
from markush.agents import preview_agent
from tests.support.workspace_v2 import post, upload, wait
from tests.support.workspace_v2 import lab as lab

TABLE = "ID,SMILES\nSENSITIVE-ROW,CCOc1cc(F)c(Cl)cc1\nEXAMPLE,CCOc1nc(F)c(Br)cc1\n"


@pytest.fixture()
def preview(request):
    client, root, _ = request.getfixturevalue("lab")
    batch = upload(client, root, TABLE).json()["batch_id"]
    path = f"{root}/batches/{batch}/drawing"
    job = post(client, path, json={"expected_head": None, "core": "CCOc1cc(F)c([*:2])cc1"})["job_id"]
    wait(client, root + "/jobs/" + job)
    return client, root, path + "/agent", dict(job_id=job, expected_head=None)


def test_offline_and_bad_grants_cannot_send(preview, monkeypatch):
    monkeypatch.setenv("MARKUSH_APPROVED_PREVIEWS", "[]")
    client, root, url, body = preview
    monkeypatch.setattr(preview_agent, "request_advice", lambda *a, **k: pytest.fail("unexpected call"))
    assert client.post(url, json=dict(body, use_model=True, consent=True)).status_code == 403
    monkeypatch.setattr(workspace_advice, "can_advise", lambda name: name == "assignments")
    assert client.post(url, json=dict(body, use_model=True)).status_code == 403
    assert client.post(url, json=dict(body, use_model=True, consent=1)).status_code == 422
    assert client.post(url, json=dict(body, expected_head="other")).status_code == 409
    answer = post(client, url, json=body)
    assert answer["repairs"][0]["gained"] == ["EXAMPLE"]
    assert client.get(root).json()["project"]["head_id"] is None


def test_one_model_choice_requires_current_basis(preview, monkeypatch):
    client, root, url, body = preview
    import json

    delivered = []
    scope = [client.get("/api/me").json()["id"], root.split("/")[-1], url.split("/batches/")[1].split("/")[0]]
    monkeypatch.setenv("MARKUSH_APPROVED_PREVIEWS", json.dumps([scope]))
    enabled = True
    monkeypatch.setattr(workspace_advice, "can_advise", lambda name: enabled and name == "assignments")

    def ask(prompt, check, validate, **kwargs):
        assert "SENSITIVE-ROW" not in prompt and "CCOc1" not in prompt
        assert check()
        delivered.append(1)
        return validate(dict(choices=[], first="atom"))

    monkeypatch.setattr(preview_agent, "request_advice", ask)
    args = dict(body, use_model=True, consent=False)
    assert client.post(url, json=args).status_code == 409
    client.headers["X-Markush-Preview-Session"] = client.get("/api/me").headers["X-Markush-Preview-Session"]
    answer = post(client, url, json=args)
    assert answer["used_model"] and answer["repairs"][0]["action"] == "atom"

    def revoke(prompt, check, validate, **kwargs):
        nonlocal enabled
        enabled = False
        return ask(prompt, check, validate)

    monkeypatch.setattr(preview_agent, "request_advice", revoke)
    assert client.post(url, json=args).status_code == 409
    assert delivered == [1]
    assert client.get(root).json()["project"]["head_id"] is None


def test_old_page_cannot_resend_after_same_actor_signs_in_again(preview, request, monkeypatch):
    client, _, url, body = preview
    _, _, secret = request.getfixturevalue("lab")
    header = "X-Markush-Preview-Session"
    original = client.get("/api/me").headers[header]
    post(client, "/api/logout")
    response = client.post("/api/login", json={"username": "writer", "password": secret})
    assert response.headers[header] != original
    monkeypatch.setattr(workspace_advice, "can_advise", lambda name: True)
    monkeypatch.setattr(preview_agent, "request_advice", lambda *a, **k: pytest.fail("new session"))
    for endpoint in ("agent", "learn"):
        reply = client.post(
            url.removesuffix("agent") + endpoint,
            json=dict(body, use_model=True, consent=True),
            headers={header: original},
        )
        assert reply.status_code == 409 and "会话" in reply.json()["detail"]
    assert post(client, url, json=body)["repairs"]


def test_scoped_preview_permission_is_exact_and_revocable(preview, monkeypatch):
    import json

    client, root, url, body = preview
    actor = client.get("/api/me").json()["id"]
    project = root.split("/")[-1]
    batch = url.split("/batches/")[1].split("/")[0]
    header = "X-Markush-Preview-Session"
    client.headers[header] = client.get("/api/me").headers[header]
    monkeypatch.setattr(workspace_advice, "can_advise", lambda name: name == "assignments")
    monkeypatch.setattr(preview_agent, "request_advice", lambda *a, **k: pytest.fail("unexpected delivery"))
    args = dict(body, use_model=True, consent=False)
    name = "MARKUSH_APPROVED_PREVIEWS"
    for raw in (
        "",
        "true",
        "{",
        "[]",
        '["*"]',
        json.dumps([["other", project, batch]]),
        json.dumps([[actor, "other", batch]]),
        json.dumps([[actor, project, "other"]]),
    ):
        monkeypatch.setenv(name, raw)
        assert not post(client, url.removesuffix("agent") + "assist", json=body).get("preview_ai")
        assert client.post(url, json=args).status_code == 403
    monkeypatch.setenv(name, json.dumps([[actor, project, batch]]))
    assert post(client, url.removesuffix("agent") + "assist", json=body)["preview_ai"]
    lesson = url.removesuffix("agent") + "learn"
    assert client.post(lesson, json=dict(args, refine=True, instruction="private text")).status_code == 403

    def ask(prompt, check, validate, **kwargs):
        assert check()
        monkeypatch.delenv(name)
        check()
        pytest.fail("revoked grant")

    monkeypatch.setattr(preview_agent, "request_advice", ask)
    assert client.post(url, json=args).status_code == 409
    assert client.get(root).json()["project"]["head_id"] is None
