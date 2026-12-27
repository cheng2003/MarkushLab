"""Synthetic requests through the same project and job guard as the drawing lesson."""

import json

from markush import workbuddy_sdk
from tests.support.drawing_batch import csv
from tests.support.lesson_menu import CORE, TAILS, choice
from markush.storage import digest
import pytest
from tests.support import stage_01
from tests.support.stage1_drawing import good, setup, start

project_client = stage_01.project_client


def test_guide_is_local_preview_only_and_rejects_a_changed_job(project_client, monkeypatch):
    client, root, _, path = setup(project_client, csv(TAILS))
    body, trial = start(client, root, path, core=CORE)

    def forbidden(*args, **kwargs):
        raise AssertionError("local guide must not dispatch")

    monkeypatch.setattr(workbuddy_sdk, "complete", forbidden)
    report = good(client.post(path + "/guide", json=body))
    assert report["checked"] and report["remaining"] == 6
    assert "picks" not in report and "preview_id" not in report
    assert not good(client.get(root))["project"]["head_id"]
    for extra in (dict(consent=True), dict(use_model=True), dict(refine=True)):
        assert client.post(path + "/guide", json={**body, **extra}).status_code == 400
    assert client.post(path + "/guide", json=dict(body, expected_head="other")).status_code == 409


def test_agent_needs_separate_permission_and_reports_local_ambiguity(project_client, monkeypatch):
    client, root, _, path = setup(project_client, csv(TAILS))
    body, _ = start(client, root, path, core=CORE)
    body.update(instruction="R17为醚氧")
    local = good(client.post(path + "/learn", json=body))
    assert not local["ids"] and local["remaining"] == 6
    assert {k for g in local["analysis"]["groups"] for k in g["ids"]} == {f"M{i}" for i in range(6)}
    sent = []
    monkeypatch.setattr("markush.workspace_advice.can_advise", lambda k: True)

    def fake(prompt, **opts):
        sent.append(prompt)
        return json.dumps({"R17": ["仅醚氧"]}), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", fake)
    for extra in (dict(use_model=False, consent=True), dict(use_model=True, consent=False)):
        assert client.post(path + "/learn", json=dict(body, refine=True, **extra)).status_code == 403
    assert not sent
    answer = good(client.post(path + "/learn", json=dict(body, refine=True, use_model=True, consent=True)))
    assert not answer.get("ids") and answer["analysis"]["steps"]
    assert len(sent) <= 2 and not good(client.get(root))["project"]["head_id"]


def test_change_after_compare_blocks_followup_and_no_revision(project_client, monkeypatch):
    from markush import workspace_advice

    client, root, _, path = setup(project_client, csv(TAILS))
    body, _ = start(client, root, path, core=CORE)
    body.update(
        instruction="R17取醚氧，R4取直链亚烷基，R33从环碳起", consent=True, use_model=True, refine=True
    )
    enabled = [True]
    sent = []
    monkeypatch.setattr(workspace_advice, "can_advise", lambda k: enabled[0])

    def complete(prompt, **opts):
        assert opts["before_send"]()
        sent.append(prompt)
        enabled[0] = False
        return json.dumps(
            {"tool": "compare", "conditions": {"R17": ["仅醚氧"], "R4": ["直链亚烷基"], "R33": ["从环碳起"]}}
        ), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    assert client.post(path + "/learn", json=body).status_code == 409
    assert len(sent) == 1 and not good(client.get(root))["project"]["head_id"]


def test_explicit_empty_confirmation_is_not_a_legacy_example(project_client, monkeypatch):
    client, root, _, path = setup(project_client, csv(TAILS))
    body, trial = start(client, root, path, core=CORE)
    body.update(
        selections=[choice(trial, "M0")],
        manual_ids=[],
        example_ids=["M0"],
        instruction="R17取醚氧，R4取直链亚烷基，R33从环碳起",
    )
    sent = []
    monkeypatch.setattr("markush.workspace_advice.can_advise", lambda k: True)

    def complete(prompt, **kwargs):
        sent.append(prompt)
        return '{"tool":"abstain"}', {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    guide = client.post(path + "/guide", json=body)
    advice = client.post(path + "/learn", json=dict(body, refine=True, use_model=True, consent=True))
    assert not sent and guide.status_code == advice.status_code == 409
    body.pop("manual_ids")
    legacy = client.post(path + "/learn", json=dict(body, held_ids=["M0"], use_model=True, consent=True))
    assert legacy.status_code == 409 and "刷新" in legacy.json()["detail"] and not sent
    assert not good(client.get(root))["project"]["head_id"]


@pytest.mark.parametrize("change", ["logout", "expired", "other"])
def test_each_turn_is_bound_to_the_requesting_session(project_client, monkeypatch, change):
    client, root, _, path = setup(project_client, csv(TAILS))
    body, _ = start(client, root, path, core=CORE)
    body.update(
        instruction="R17取醚氧，R4取直链亚烷基，R33从环碳起", use_model=True, consent=True, refine=True
    )
    sent = []
    store = client.app.state.store
    session = digest(client.cookies.get(client.app.state.session_cookie).encode())
    with store.connection(write=True) as db:
        db.execute(
            "INSERT INTO sessions SELECT 'another-login',user_id,expires FROM sessions WHERE token=?",
            (session,),
        )
    monkeypatch.setattr("markush.workspace_advice.can_advise", lambda k: True)

    def complete(prompt, **kwargs):
        assert kwargs["before_send"]()
        sent.append(prompt)
        if len(sent) == 1:
            with store.connection(write=True) as db:
                if change == "expired":
                    db.execute("UPDATE sessions SET expires=0 WHERE token=?", (session,))
                else:
                    db.execute(
                        "DELETE FROM sessions WHERE token=?",
                        ("another-login" if change == "other" else session,),
                    )
        return json.dumps(
            {
                "tool": "compare" if len(sent) == 1 else "trial",
                "conditions": {"R17": ["仅醚氧"], "R4": ["直链亚烷基"], "R33": ["从环碳起"]},
            }
        ), {}

    monkeypatch.setattr(workbuddy_sdk, "complete", complete)
    response = client.post(path + "/learn", json=body)
    if change == "other":
        assert len(sent) == 2 and good(response)["ids"]
    else:
        assert len(sent) == 1 and response.status_code == 401
    with store.connection() as db:
        assert not db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
