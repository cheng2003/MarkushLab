"""An already open page cannot sign on behalf of a later browser login."""

from fastapi.testclient import TestClient

from markush.app import create_app
from tests.support.workflow import HEADERS, PASSWORD, good, login


def test_stale_page_cannot_confirm_as_the_new_session_owner(tmp_path):
    app = create_app(tmp_path / "instance", run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        owner = store.add_user("owner", PASSWORD)
        peer = store.add_user("peer", PASSWORD)
        original = {"X-Markush-Actor": owner}
        assert client.get("/api/projects", headers=original).status_code == 401
        login(client, "owner")
        project = good(client.post("/api/projects", headers=original, json={"name": "共同确认"}))["id"]
        root = "/api/projects/" + project
        good(client.put(root + "/members", json={"username": "peer", "role": "editor"}))
        good(client.post(root + "/demo?auto_draft=true"))
        assert app.state.worker.once()
        assert app.state.worker.once()
        current = good(client.get(root))["project"]["head_id"]
        path = root + "/revisions/" + current + "/review"
        payload = {"acknowledge_differences": True}
        login(client, "peer")
        for _ in range(2):
            response = client.post(path, headers=original, json=payload)
            assert response.status_code == 409
            assert "当前登录账号已变化" in response.json()["detail"]
        with store.connection() as db:
            row = db.execute(
                "SELECT reviewed_by,reviewed_at FROM revisions WHERE id=?", (current,)
            ).fetchone()
            assert tuple(row) == (None, None)
            assert not db.execute("SELECT 1 FROM audit WHERE action='revision.review'").fetchone()
        assert good(client.get("/api/me"))["id"] == peer
        good(client.post(path, headers={"X-Markush-Actor": peer}, json=payload))
        revision = good(client.get(root + "/revisions/" + current))["revision"]
        assert revision["reviewed_by"] == peer


def test_local_preview_and_legacy_clients_keep_their_authenticated_identity(tmp_path):
    app = create_app(tmp_path / "local", local_preview=True, run_worker=False)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        actor = good(client.get("/api/me"))["id"]
        value = {"name": "合成单机"}
        path = "/api/projects"
        for expected in ["", "different"]:
            assert client.post(path, headers={"X-Markush-Actor": expected}, json=value).status_code == 409
        assert good(client.get(path)) == []
        good(client.post(path, headers={"X-Markush-Actor": actor}, json=value))
        assert len(good(client.get(path))) == 1
