"""A recognized input is personal, survives reopening and never creates a draft."""

from contextlib import closing
from fastapi.testclient import TestClient
from tests.support import workspace_v2
from tests.support.workspace_v2 import HEADERS, post, upload

lab = workspace_v2.lab

CORE = "[*:1]Oc1ccc(F)cc1"


def setup_batch(client, root):
    receipt = upload(client, root)
    assert receipt.is_success
    return root + "/batches/" + receipt.json()["batch_id"] + "/workspace/formulas"


def submit(client, path, text=CORE, name="series.smi", **fields):
    return client.post(path, files={"file": (name, text, "text/plain")}, data=fields)


def recent(client, path):
    res = client.get(path)
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    return res.json()["items"]


def test_private_reopen_and_failed_input(lab):
    client, root, key = lab
    path = setup_batch(client, root)
    assert recent(client, path) == []
    data = submit(client, path, name="C:\\fakepath\\甲.smi")
    assert data.is_success and data.json()["saved"] is True
    items = recent(client, path)
    assert len(items) == 1 and items[0]["name"] == "甲.smi"
    assert items[0]["preview"] == submit(client, "/api/workspace/formula").json()
    assert submit(client, path, "not-a-formula").status_code == 400
    assert recent(client, path) == items
    other = "/api/projects/" + post(client, "/api/projects", json={"name": "Other"})["id"]
    assert recent(client, setup_batch(client, other)) == []
    assert client.get(path.replace(root, other)).status_code == 409
    assert submit(client, path.replace(root, other)).status_code == 409
    assert client.put(root + "/members", json={"username": "peer", "role": "reviewer"}).is_success
    with closing(TestClient(client.app, headers=HEADERS)) as peer:
        post(peer, "/api/login", json=dict(username="peer", password=key))
        assert recent(peer, path) == []
        assert submit(peer, path, pasted="true").is_success
        assert recent(peer, path)[0]["name"] == "粘贴的通式"
        with client.app.state.store.connection(write=True) as db:
            db.execute(
                "DELETE FROM members WHERE project_id=? AND user_id=(SELECT id FROM users WHERE username='peer')",
                (root.split("/")[-1],),
            )
        assert peer.get(path).status_code == 404
        assert submit(peer, path).status_code == 404
    post(client, "/api/logout")
    assert client.get(path).status_code == 401
    post(client, "/api/login", json=dict(username="writer", password=key))
    assert recent(client, path) == items
    state = client.get(root).json()
    assert state["project"]["head_id"] is None and not state["jobs"]
    for name in ("canvases", "ideas"):
        assert client.get(path.rsplit("/", 1)[0] + "/" + name).json() == []


def test_mapping_and_retention(lab):
    client, root, _ = lab
    path = setup_batch(client, root)
    mapped = "[R1]c1cnc([R2])[cH:1]c1C=[O:2]"
    assert submit(client, path, mapped).is_success
    first = recent(client, path)[0]
    assert first["preview"]["ignored_maps"] == [1, 2]
    assert submit(client, path, first["text"], atom_choices='{"X1":["CH","N"],"X2":["O","S"]}').is_success
    assert recent(client, path)[0]["preview"]["atom_choices"] == {"X1": ["CH", "N"], "X2": ["O", "S"]}
    for i in range(6):
        assert submit(client, path, "[*:1]" + "C" * (i + 1), name=f"{i}.smi").is_success
    assert submit(client, path, "[*:1]CCC", name="again.smi").is_success
    assert client.get(path).json()["more"] is True
    assert len(client.get(path, params={"offset": 5}).json()["items"]) == 3
    assert [i["name"] for i in recent(client, path)] == ["again.smi", "5.smi", "4.smi", "3.smi", "1.smi"]


def test_revocation_during_recognition(lab, monkeypatch):
    from markush.substituents.review import handlers

    client, root, _ = lab
    path = setup_batch(client, root)
    original = handlers.inspect_formula

    def after(*args, **kwargs):
        result = original(*args, **kwargs)
        with client.app.state.store.connection(write=True) as db:
            db.execute("DELETE FROM sessions")
        return result

    monkeypatch.setattr(handlers, "inspect_formula", after)
    assert submit(client, path).status_code == 401
    with client.app.state.store.connection() as db:
        assert db.execute("SELECT count(*) FROM workspace_formula_imports").fetchone()[0] == 0


def test_failure_keeps_last_good(lab):
    client, root, _ = lab
    path = setup_batch(client, root)
    assert submit(client, path).is_success
    saved = recent(client, path)
    with client.app.state.store.connection(write=True) as db:
        db.execute(
            "CREATE TRIGGER failed BEFORE INSERT ON workspace_formula_imports BEGIN SELECT RAISE(ABORT,'simulated'); END"
        )
    resp = submit(client, path, "[*:1]CCC")
    assert resp.is_success and resp.json()["saved"] is False and resp.json()["preview"]["core"]
    assert recent(client, path) == saved


def test_late_import_cannot_rename_newer_or_steal_recency(lab, monkeypatch):
    from markush.substituents.review import handlers

    client, root, _ = lab
    path = setup_batch(client, root)
    original = handlers.inspect_formula

    def slow(*args, **kwargs):
        result = original(*args, **kwargs)
        monkeypatch.setattr(handlers, "inspect_formula", original)
        assert submit(client, path, name="new.smi").is_success
        assert submit(client, path, "[*:1]C", name="last.smi").is_success
        return result

    monkeypatch.setattr(handlers, "inspect_formula", slow)
    assert submit(client, path, name="old.smi").is_success
    items = recent(client, path)
    assert [row["name"] for row in items] == ["last.smi", "new.smi"]
    assert client.get(path, params={"item": items[1]["id"]}).json()["items"] == items[1:]
    assert client.get(path, params={"item": "missing"}).status_code == 404
    assert submit(client, path, "[*:1]C", name="dup.smi").is_success
    assert client.get(path, params={"item": items[0]["id"]}).status_code == 404


def test_private_history_restores_after_restart(lab, tmp_path):
    from markush.infrastructure.backup import backup, restore
    from markush.app import create_app

    client, root, key = lab
    path = setup_batch(client, root)
    assert submit(client, path).is_success
    initial = recent(client, path)
    restored = restore(tmp_path / "returned", backup(client.app.state.store, tmp_path / "private.zip"))
    with TestClient(create_app(restored, run_worker=False), headers=HEADERS) as new:
        new.cookies.update(client.cookies)
        assert new.get(path).status_code == 401
        post(new, "/api/login", json=dict(username="writer", password=key))
        assert recent(new, path) == initial


def test_old_batch_and_other_login_are_rejected(lab):
    client, root, _ = lab
    path = setup_batch(client, root)
    assert submit(client, path).is_success
    for key in ("X-Markush-Actor", "X-Markush-Preview-Session"):
        assert client.get(path, headers={key: "stale"}).status_code == 409
        assert client.post(path, files={"file": ("new.smi", CORE)}, headers={key: "stale"}).status_code == 409
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE projects SET batch_id=NULL WHERE id=?", (root.split("/")[-1],))
    assert client.get(path).status_code == 409
    assert submit(client, path).status_code == 409


def test_history_change_has_narrow_contract(tmp_path, monkeypatch):
    from copy import deepcopy
    from markush.app import create_app
    from scripts.check_contracts import check, FORMULA_IMPORT_ADDITION

    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    app = create_app(tmp_path / "empty", run_worker=False)
    with TestClient(app), app.state.store.connection() as db:
        current = {
            "api": app.openapi(),
            "schema": dict(db.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL")),
        }
    before = deepcopy(current)
    path = "/api/projects/{project}/batches/{batch}/workspace/formulas"
    name = "Body_import_formula_api_projects__project__batches__batch__workspace_formulas_post"
    del before["api"]["paths"][path]
    del before["api"]["components"]["schemas"][name]
    del before["schema"]["workspace_formula_imports"]
    assert check(before, current) == []
    assert (
        FORMULA_IMPORT_ADDITION["workspace_formula_imports"] == current["schema"]["workspace_formula_imports"]
    )
    for change in ("old-api", "new-api", "upload", "table", "extra"):
        broken = deepcopy(current)
        if change == "old-api":
            del broken["api"]["paths"]["/api/workspace/formula"]
        if change == "new-api":
            del broken["api"]["paths"][path]["get"]["parameters"]
        if change == "upload":
            broken["api"]["components"]["schemas"][name]["properties"]["pasted"]["default"] = True
        if change == "table":
            broken["schema"]["workspace_formula_imports"] += " "
        if change == "extra":
            broken["schema"]["surprise"] = "CREATE TABLE surprise(id INT)"
        assert check(before, broken) == [
            "Database schema changed" if change in ("table", "extra") else "API contract changed"
        ]


def test_shared_preview_has_no_personal_imports(tmp_path, monkeypatch):
    from markush.app import create_app

    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    with TestClient(
        create_app(tmp_path / "shared", run_worker=False, local_preview=True),
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
        headers=HEADERS,
    ) as c:
        root = "/api/projects/" + post(c, "/api/projects", json={"name": "Preview"})["id"]
        path = setup_batch(c, root)
        assert submit(c, "/api/workspace/formula").is_success
        assert submit(c, path).status_code == 403
        assert c.get(path).status_code == 403
        with c.app.state.store.connection() as db:
            assert db.execute("SELECT count(*) FROM workspace_formula_imports").fetchone()[0] == 0
