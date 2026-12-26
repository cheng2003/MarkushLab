"""Cross-project workflow checks for legacy member rows and shared drafts."""

import pytest
from fastapi.testclient import TestClient

from markush.app import create_app
from tests.support.workflow import HEADERS, PASSWORD, good, login


def _finish_coverage(app, job):
    for _ in range(6):
        with app.state.store.connection() as db:
            state = db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()
            if state["status"] == "done":
                return
        assert app.state.worker.once()
    pytest.fail("The synthetic draft did not complete its coverage check")


@pytest.mark.parametrize("legacy_role", ["editor", "reviewer"])
def test_handoff_confirmation_and_history_across_legacy_roles(tmp_path, legacy_role):
    app = create_app(tmp_path / "instance", run_worker=False)
    store = app.state.store
    with TestClient(app, headers=HEADERS) as client:
        people = {name: store.add_user(name, PASSWORD) for name in ("owner", "starter", "writer", "peer")}
        login(client, "owner")
        project = good(client.post("/api/projects", json={"name": "合成协作验证"}))["id"]
        root = "/api/projects/" + project
        other_role = "reviewer" if legacy_role == "editor" else "editor"
        # An existing installation may have either stored value for either person.
        with store.connection(write=True) as db:
            db.executemany(
                "INSERT INTO members(project_id,user_id,role) VALUES (?,?,?)",
                [
                    (project, people["starter"], "reviewer"),
                    (project, people["writer"], legacy_role),
                    (project, people["peer"], other_role),
                ],
            )

        login(client, "starter")
        task = good(client.post(root + "/demo?auto_draft=true"))
        with store.connection(write=True) as db:
            db.execute(
                "DELETE FROM members WHERE project_id=? AND user_id=?",
                (project, people["starter"]),
            )
        assert app.state.worker.once()
        assert client.get(root).status_code == 404
        login(client, "writer")
        state = good(client.get(root))
        assert state["project"]["head_id"] is None and not state["versions"]
        job = good(client.get(root + "/jobs/" + task["job_id"]))
        assert job["status"] == "done" and job["result"]["candidates"]
        assert job["draft_pending"]
        assert client.get(root + "/members").status_code == 403
        adopt = root + "/batches/" + task["batch_id"] + "/design-runs/adopt"
        request = {"job_id": task["job_id"], "confirmed": True}
        accepted = good(client.post(adopt, json=request))
        first_id = accepted["revision_id"]
        assert client.post(adopt, json=request).status_code == 409
        _finish_coverage(app, accepted["job_id"])

        login(client, "peer")
        assert client.get(root + "/members").status_code == 403
        first = root + "/revisions/" + first_id
        good(client.post(first + "/review", json={"acknowledge_differences": True}))
        copy = good(client.post(first + "/editable-copy"))
        _finish_coverage(app, copy["job_id"])
        login(client, "writer")
        restore = first + "/restore"
        expected = {"expected_head": copy["revision_id"]}
        restored = good(client.post(restore, params=expected))
        assert client.post(restore, params=expected).status_code == 409
        _finish_coverage(app, restored["job_id"])
        assert client.delete(root).status_code == 403
        login(client, "owner")
        final = good(client.get(root))
        assert final["project"]["head_id"] == restored["revision_id"]
        with store.connection() as db:
            versions = {
                v["id"]: v for v in db.execute("SELECT * FROM revisions WHERE project_id=?", (project,))
            }
            assert len(versions) == 3
            original = versions[first_id]
            assert original["author"] == people["writer"]
            assert original["reviewed_by"] == people["peer"] and original["reviewed_at"]
            assert versions[copy["revision_id"]]["author"] == people["peer"]
            current = versions[restored["revision_id"]]
            assert current["author"] == people["writer"]
            assert current["parent_id"] == copy["revision_id"]
            assert current["reviewed_at"] is None and current["reviewed_by"] is None
            assert db.execute(
                "SELECT 1 FROM audit WHERE project_id=? AND user_id=? AND action='revision.restore' AND target=?",
                (project, people["writer"], restored["revision_id"]),
            ).fetchone()
