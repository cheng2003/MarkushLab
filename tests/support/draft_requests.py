"""Synthetic first-draft requests with a manually driven worker."""

import pytest
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.storage import uid
from tests.support.workflow import HEADERS, PASSWORD, good, login
from tests.support.workspace_v2 import TABLE, upload


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    app = create_app(tmp_path / "instance", run_worker=False)
    store = app.state.store
    with TestClient(app, headers=HEADERS) as client:
        # All accounts share a synthetic password. Login and request authorization are real.
        owner = store.add_user("owner", PASSWORD)
        starter = uid()
        with store.connection(write=True) as db:
            db.execute(
                "INSERT INTO users SELECT ?, 'starter', secret, 0 FROM users WHERE id=?", (starter, owner)
            )
        login(client, "owner")
        project = good(client.post("/api/projects", json={"name": "handoff"}))["id"]
        root = "/api/projects/" + project
        good(client.put(root + "/members", json={"username": "starter", "role": "editor"}))
        login(client, "starter")
        yield client, root, store, app.state.worker, starter, owner


def request_draft(client, root):
    return good(upload(client, root, TABLE, "?auto_draft=true"))


def lose(store, actor, *, rejoin=False):
    with store.connection(write=True) as db:
        membership = db.execute("SELECT * FROM members WHERE user_id=?", (actor,)).fetchone()
        assert membership
        db.execute("DELETE FROM members WHERE user_id=?", (actor,))
        if rejoin:
            db.execute("INSERT INTO members VALUES(?,?,?)", tuple(membership))


def check_pending(client, root, task):
    state = good(client.get(root))
    assert not state["project"]["head_id"] and not state["versions"]
    assert not any(job["kind"] in ("coverage", "total_formula") for job in state["jobs"])
    job = good(client.get(root + "/jobs/" + task["job_id"]))
    assert job["status"] == "done" and job["result"]["candidates"]
    assert job["draft_pending"] and job["draft_requested_by"] == "starter" and job["draft_reason"]
    assert "payload" not in job
    summary = good(client.get(root + "/workspace"))["draft_pending"]
    assert summary["id"] == task["job_id"] and summary["target"] == task["batch_id"]
    assert summary["draft_pending"] and summary["result"] is None
    with client.app.state.store.connection() as db:
        assert not db.execute("SELECT 1 FROM audit WHERE action='revision.auto_save'").fetchone()
