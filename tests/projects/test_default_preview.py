"""Default ranking is scoped to the signed-in preview without a project toggle."""

import pytest

from markush import workspace_advice
from markush.agents import preview_agent
from markush.projects.preview_permission import grant
from tests.projects.test_project_preview_permission import HEADER, PATH, TABLE, bind, change, draw
from tests.support.workspace_v2 import lab as lab
from tests.support.workspace_v2 import post

TAG = "X-Markush-Preview-Grant"


@pytest.mark.parametrize("old_setting", [None, "off", "anonymous-v1"])
def test_existing_and_new_projects_use_current_preview_only(request, monkeypatch, old_setting):
    client, root, password = request.getfixturevalue("lab")
    monkeypatch.delenv("MARKUSH_APPROVED_PREVIEWS", raising=False)
    bind(client)
    data = client.app.state.store
    project = root.rsplit("/", 1)[-1]
    if old_setting:
        with data.connection(write=True) as db:
            db.execute(
                "INSERT INTO audit(project_id,user_id,action,target,created) "
                "SELECT ?,created_by,'preview.permission',?,unixepoch() FROM projects WHERE id=?",
                (project, old_setting, project),
            )

    path, body = draw(client, root)
    assert not post(client, path + "/assist", json=body).get("preview_ai")
    ready = True
    monkeypatch.setattr(workspace_advice, "can_advise", lambda feature: ready and feature == "assignments")
    calls = []

    def compare(prompt, check, validate, **kw):
        assert check() and "CCOc1cc" not in prompt and project not in prompt
        calls.append(1)
        return validate({"choices": [], "first": "atom"})

    monkeypatch.setattr(preview_agent, "request_advice", compare)
    assert not client.get("/api/me").json().get("preview_controls")
    assist = post(client, path + "/assist", json=body)
    assert assist["preview_ai"] and assist["preview_grant"]
    tag = assist["preview_grant"]
    args = dict(body, use_model=True, consent=False)
    assert client.post(path + "/agent", json=args).status_code == 409
    assert change(client, root, True, 0).status_code == 409
    assert change(client, root, False, 0).status_code == 409
    assert client.get(root + PATH).json()["mode"] == "automatic"
    assert post(client, path + "/agent", json=args, headers={TAG: tag})["used_model"]
    other = "/api/projects/" + post(client, "/api/projects", json={"name": "Another"})["id"]
    other_path, other_body = draw(client, other)
    second = post(client, other_path + "/assist", json=other_body)
    assert second["preview_ai"] and second["preview_grant"] != tag
    assert client.post(other_path + "/agent", json=dict(other_body, use_model=True), headers={TAG: tag}).status_code == 409
    assert calls == [1]
    assert client.put(root + "/members", json={"username": "peer", "role": "editor"}).is_success
    client.headers.pop(HEADER)
    post(client, "/api/logout")
    post(client, "/api/login", json={"username": "peer", "password": password})
    bind(client)
    fresh = post(client, path + "/assist", json=body)
    assert fresh["preview_ai"] and fresh["preview_grant"] != tag
    assert client.post(path + "/agent", json=args, headers={TAG: tag}).status_code == 409
    assert post(client, path + "/agent", json=args, headers={TAG: fresh["preview_grant"]})["used_model"]
    assert calls == [1, 1]
    ready = False
    assert client.post(path + "/agent", json=args, headers={TAG: fresh["preview_grant"]}).status_code == 403
    assert not post(client, path + "/assist", json=body).get("preview_ai")
    assert grant(None, project, "batch", {"local_preview": True}) is None
    assert client.get(root).json()["project"]["head_id"] is None
    with data.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='preview.permission'").fetchone()[0] == int(bool(old_setting))


def test_default_menus_recheck_membership_and_model_failure(request, monkeypatch):
    client, root, _ = request.getfixturevalue("lab")
    monkeypatch.delenv("MARKUSH_APPROVED_PREVIEWS", raising=False)
    bind(client)
    path, body = draw(client, root, TABLE)
    monkeypatch.setattr(workspace_advice, "can_advise", lambda name: name == "assignments")
    tag = post(client, path + "/assist", json=body)["preview_grant"]
    story = dict(body, use_model=True, consent=False)
    called = []

    def unavailable(prompt, check, validate, **kw):
        assert check()
        called.append(1)
        return {"warning": kw["unavailable"]}

    monkeypatch.setattr(preview_agent, "request_advice", unavailable)
    result = post(client, path + "/agent", json=story, headers={TAG: tag})
    assert not result["used_model"] and result["repairs"] and "本机" in result["warning"]
    assert "额度" in result["warning"]
    assert client.post(path + "/learn", json=dict(story, refine=True, instruction="private text"), headers={TAG: tag}).status_code == 403
    assert client.delete(root).is_success
    assert client.post(path + "/agent", json=story, headers={TAG: tag}).status_code in (403, 404)
    assert called == [1]
