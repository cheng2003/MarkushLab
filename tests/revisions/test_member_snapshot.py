"""A version response must never mix an old membership with a newer confirmation."""

import pytest
from fastapi.testclient import TestClient

from markush.api import revisions
from markush.app import create_app
from markush.storage import audit, now
from tests.support.workflow import HEADERS, PASSWORD, good, login


@pytest.mark.parametrize("suffix", ["", "?preview_only=true", "/input-traces/2"])
def test_version_read_keeps_membership_and_confirmation_together(tmp_path, monkeypatch, suffix):
    app = create_app(tmp_path / "instance", run_worker=False)
    store = app.state.store
    with TestClient(app, headers=HEADERS) as client:
        owner = store.add_user("owner", PASSWORD)
        reader = store.add_user("reader", PASSWORD)
        login(client, "owner")
        project = good(client.post("/api/projects", json={"name": "历史版本核对"}))["id"]
        root = "/api/projects/" + project
        good(client.put(root + "/members", json={"username": "reader", "role": "editor"}))
        good(client.post(root + "/demo?auto_draft=true"))
        assert app.state.worker.once()
        assert app.state.worker.once()
        key = good(client.get(root))["project"]["head_id"]
        path = f"{root}/revisions/{key}"
        login(client, "reader")
        assert client.get(path + suffix).status_code == 200
        access = revisions.access
        checked = []

        def revoke_and_confirm():
            with store.connection(write=True) as db:
                db.execute("DELETE FROM members WHERE project_id=? AND user_id=?", (project, reader))
                db.execute("UPDATE revisions SET reviewed_at=?,reviewed_by=? WHERE id=?", (now(), owner, key))
                audit(db, project, owner, "revision.review", key + " private-confirmation")

        def after_access(db, *args, **kwargs):
            result = access(db, *args, **kwargs)
            if not checked:
                # A rollback journal reader holds a shared lock until it releases its snapshot.
                concurrent = store.journal == "wal" or not db.in_transaction
                checked.append(concurrent)
                if concurrent:
                    revoke_and_confirm()
            return result

        with monkeypatch.context() as patch:
            patch.setattr(revisions, "access", after_access)
            response = client.get(path + suffix)
        assert len(checked) == 1
        assert "private-confirmation" not in response.text
        if checked[0]:
            assert response.status_code == 404
        else:
            assert response.is_success
            revoke_and_confirm()
        assert client.get(path + suffix).status_code == 404
        login(client, "owner")
        assert good(client.get(path))["review_note"] == "private-confirmation"
