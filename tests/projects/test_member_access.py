"""Project participation, management and live authorization in a synthetic database."""

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from markush.agents.providers.deepseek_layering import select_case_excerpt
from markush.api.formulas import schemes
from markush.app import create_app
from markush.case_retrieval import guided_preview
from markush.chemistry import identity, molecule
from markush.claims import prior_art, review_opinions, review_packets
from markush.claims.upper_layering import upper_case_ids
from markush.documents import handlers
from markush.storage import add_evidence, audit, encode, enqueue
from tests.support.stage_02 import create_reviewed_base
from tests.support.workflow import HEADERS, PASSWORD, good, login, pdf, upload


@pytest.fixture
def team(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path, run_worker=False)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        people = {
            name: store.add_user(name, PASSWORD, admin=name == "admin")
            for name in ("owner", "peer", "admin", "other")
        }
        login(client, "owner")
        project = good(client.post("/api/projects", json={"name": "合成协作"}))["id"]
        with store.connection(write=True) as db:
            # A pre-upgrade owner can have the old editor value. The peer can
            # have the opposite value even if new invitations no longer set it.
            db.execute("UPDATE members SET role='editor' WHERE project_id=?", (project,))
            db.execute("INSERT INTO members VALUES (?,?,'reviewer')", (project, people["peer"]))
        yield client, "/api/projects/" + project, people


def _case(client, root):
    saved = good(
        client.post(
            root + "/documents",
            data={"kind": "case", "title": "合成案例"},
            files={"file": ("demo.pdf", pdf("Claim 1. Synthetic."), "application/pdf")},
        )
    )
    assert client.app.state.worker.once()
    return root + "/documents/" + saved["document_id"]


def _views(client, root, expected):
    (listed,) = good(client.get("/api/projects"))
    assert root.endswith("/" + listed["id"])
    for row in (listed, good(client.get(root))["project"], good(client.get(root + "/workspace"))["project"]):
        assert row["can_manage"] is expected
    return listed


@pytest.mark.parametrize("manager", ["owner", "admin"])
def test_management_and_legacy_invitation_do_not_depend_on_role(team, manager):
    client, root, people = team
    login(client, manager)
    row = _views(client, root, True)
    assert ("owner" in row) == (manager == "admin")
    for name, role in (("other", "reviewer"), ("owner", "editor"), ("peer", "editor")):
        good(client.put(root + "/members", json={"username": name, "role": role}))
    members = good(client.get(root + "/members"))
    assert {m["username"]: m["is_owner"] for m in members} == {
        "owner": True,
        "peer": False,
        "other": False,
    }
    assert next(m for m in members if m["username"] == "peer")["role"] == "reviewer"
    assert good(client.get(root))["project"]["created_by"] == people["owner"]
    assert good(client.get(root + "/audit"))
    login(client, "other")
    assert "owner" not in _views(client, root, False)
    assert client.delete(root).status_code == 403
    login(client, manager)
    assert client.delete(root).status_code == 204
    assert client.get(root).status_code == 404
    assert good(client.get("/api/projects")) == []


@pytest.mark.parametrize("legacy", ["editor", "reviewer"])
def test_members_may_add_local_evidence_but_cannot_change_department_materials(team, legacy):
    client, root, people = team
    case = _case(client, root)
    store = client.app.state.store
    with store.connection(write=True) as db:
        db.execute("UPDATE members SET role=? WHERE user_id=?", (legacy, people["peer"]))
    login(client, "peer")
    body = {"page": 1, "section": "example", "label": "合成例", "excerpt": "项目内补录"}
    entry = good(client.post(case + "/evidence", json={**body, "smiles": "CCO"}))
    assert good(client.get(root + "/evidence/" + entry["id"]))["smiles"] == "CCO"
    assert client.put(case + "/share?shared=true").status_code == 403
    login(client, "owner")
    good(client.put(case + "/share?shared=true"))
    good(client.post(case + "/evidence", json=body))
    before = good(client.get(case + "/evidence"))
    audit = good(client.get(root + "/audit"))
    login(client, "peer")
    assert client.put(case + "/share?shared=false").status_code == 403
    for extra in ({}, {"smiles": "CCC"}):
        assert client.post(case + "/evidence", json={**body, **extra}).status_code == 403
    assert good(client.get(case + "/evidence")) == before
    login(client, "owner")
    assert good(client.get(root + "/audit")) == audit


def test_former_reviewer_cannot_manage_or_publish_global_rules(team):
    client, root, _ = team
    login(client, "peer")
    assert client.get(root + "/members").status_code == 403
    assert client.get(root + "/audit").status_code == 403
    assert client.put(root + "/members", json={"username": "other", "role": "editor"}).status_code == 403
    assert client.delete(root).status_code == 403
    assert client.put(root + "/layering/rules", json={}).status_code == 403
    _views(client, root, False)
    login(client, "owner")
    assert client.put(root + "/layering/rules", json={}).status_code == 403
    assert {m["username"] for m in good(client.get(root + "/members"))} == {"owner", "peer"}
    assert [e["action"] for e in good(client.get(root + "/audit"))] == ["project.create"]
    login(client, "other")
    assert client.get(root).status_code == 404
    assert client.get(root + "/members").status_code == 404
    assert client.delete(root).status_code == 404


def test_cached_administrator_loses_management_and_layering_even_when_still_a_member(team, monkeypatch):
    client, root, people = team
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    login(client, "admin")
    assert good(client.get(root))["layering_enabled"]
    assert good(client.get(root + "/members"))
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE users SET admin=0 WHERE id=?", (people["admin"],))
        db.execute("INSERT INTO members VALUES (?,?,'reviewer')", (root.split("/")[-1], people["admin"]))
    assert client.put(root + "/layering/rules", json={}).status_code == 403
    assert client.get(root + "/layering/rules").status_code == 403
    assert client.post(root + "/packets", json={"task": "layering"}).status_code == 403
    assert client.delete(root).status_code == 403
    assert client.get(root + "/members").status_code == 403
    assert "owner" not in _views(client, root, False)
    for path in (root, root + "/workspace"):
        assert good(client.get(path))["layering_enabled"] is False


def test_revoked_admin_with_no_membership_cannot_access_previous_project(team):
    client, root, people = team
    login(client, "admin")
    assert client.get(root).is_success
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE users SET admin=0 WHERE id=?", (people["admin"],))
    assert good(client.get("/api/projects")) == []
    for path in (root, root + "/workspace", root + "/members"):
        assert client.get(path).status_code == 404
    assert client.put(root + "/members", json={"username": "admin", "role": "editor"}).status_code == 404
    assert client.post(root + "/demo").status_code == 404
    assert client.delete(root).status_code == 404
    login(client, "owner")
    assert good(client.get(root))["batch"] is None


def test_creator_is_not_a_fallback_grant_and_unknown_owner_does_not_promote_a_member(team):
    client, root, people = team
    with client.app.state.store.connection(write=True) as db:
        db.execute("DELETE FROM members WHERE user_id=?", (people["owner"],))
    assert client.get(root).status_code == 404
    assert client.delete(root).status_code == 404
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE projects SET created_by=NULL")
    login(client, "peer")
    assert client.delete(root).status_code == 403
    _views(client, root, False)
    login(client, "admin")
    _views(client, root, True)
    assert all(m["is_owner"] is False for m in good(client.get(root + "/members")))


@pytest.mark.parametrize("endpoint", ["/api/feedback", "/layering/upper", "/layering/upper?background=true"])
def test_admin_demotion_takes_effect_before_global_feedback_or_upper_layering(team, monkeypatch, endpoint):
    client, root, people = team
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "admin")
    good(client.post("/api/feedback", json={"text": "项目负责人的反馈"}))
    login(client, "admin")
    assert [row["username"] for row in good(client.get("/api/feedback"))] == ["owner"]
    with client.app.state.store.connection(write=True) as db:
        db.execute("UPDATE users SET admin=0 WHERE id=?", (people["admin"],))
        db.execute("INSERT INTO members VALUES (?,?,'editor')", (root.split("/")[-1], people["admin"]))
    if endpoint == "/api/feedback":
        assert good(client.get(endpoint)) == []
    else:
        assert client.post(root + endpoint, json={"revision_id": "missing"}).status_code == 403


def test_invitation_rechecks_admin_inside_write_transaction(team, monkeypatch):
    client, root, people = team
    login(client, "admin")
    assert client.get(root + "/members").is_success
    store = client.app.state.store
    original = store.connection
    revoked = False

    @contextmanager
    def demote_before_transaction(write=False):
        nonlocal revoked
        if write and not revoked:
            with original(write=True) as db:
                db.execute("UPDATE users SET admin=0 WHERE id=?", (people["admin"],))
            revoked = True
        with original(write=write) as db:
            yield db

    monkeypatch.setattr(store, "connection", demote_before_transaction)
    response = client.put(root + "/members", json={"username": "other", "role": "reviewer"})
    assert revoked and response.status_code == 404
    with original() as db:
        assert (
            db.execute("SELECT count(*) FROM members WHERE user_id=?", (people["other"],)).fetchone()[0] == 0
        )
        assert db.execute("SELECT count(*) FROM audit WHERE user_id=?", (people["admin"],)).fetchone()[0] == 0


def _change_after_check(monkeypatch, store, module, name, change):
    """Commit on a second connection after the first authorization check."""
    original = getattr(module, name)
    connection = store.connection
    changed = []

    def commit_change():
        with connection(write=True) as db:
            change(db)
        changed.append(True)

    def checked(db, *args, **kwargs):
        result = original(db, *args, **kwargs)
        if not changed and (store.journal == "wal" or not db.in_transaction):
            commit_change()
        return result

    @contextmanager
    def intercept(write=False):
        with connection(write=write) as db:

            class Reader:
                def __getattr__(self, attr):
                    return getattr(db, attr)

                def commit(self):
                    # Without WAL a writer cannot commit while the read lock is held.
                    db.commit()
                    if not changed:
                        commit_change()

            yield db if write else Reader()

    monkeypatch.setattr(module, name, checked)
    monkeypatch.setattr(store, "connection", intercept)
    return changed


def test_demotion_during_audit_read_cannot_reveal_new_events(team, monkeypatch):
    client, root, people = team
    login(client, "admin")
    assert good(client.get(root + "/audit"))

    def demote(db):
        db.execute("UPDATE users SET admin=0 WHERE id=?", (people["admin"],))
        audit(db, root.split("/")[-1], people["owner"], "private.event", "after-demotion")

    changed = _change_after_check(
        monkeypatch, client.app.state.store, review_opinions, "action_access", demote
    )
    result = client.get(root + "/audit")
    assert changed == [True] and "after-demotion" not in result.text
    assert result.status_code == 404
    assert client.get(root + "/audit").status_code == 404


@pytest.mark.parametrize("resource", ["evidence", "original"])
@pytest.mark.parametrize("revoke", [True, False])
def test_withdrawing_shared_case_during_read_hides_private_additions(team, monkeypatch, resource, revoke):
    client, root, _ = team
    case = _case(client, root)
    document = case.split("/")[-1]
    good(client.put(case + "/share?shared=true"))
    login(client, "other")
    reader = good(client.post("/api/projects", json={"name": "引用项目"}))["id"]
    path = f"/api/projects/{reader}/documents/{document}/{resource}"
    before = client.get(path)
    assert before.is_success

    def withdraw(db):
        if not revoke:
            db.execute("UPDATE projects SET name='unrelated' WHERE id=?", (reader,))
            return
        db.execute("UPDATE documents SET shared=0 WHERE id=?", (document,))
        add_evidence(db, document, 1, "claim", "local", "after-withdrawal", text_source="manual")

    changed = _change_after_check(monkeypatch, client.app.state.store, handlers, "read_document", withdraw)
    result = client.get(path)
    assert changed == [True] and b"after-withdrawal" not in result.content
    if revoke:
        assert result.status_code == 404
        assert client.get(path).status_code == 404
    else:
        assert result.is_success and result.content == before.content


@pytest.mark.parametrize("view", ["default", "guided", "prior", "formula"])
@pytest.mark.parametrize("change", ["revoke", "demote", "unrelated"])
def test_project_preview_cannot_read_data_added_after_revocation(tmp_path, monkeypatch, view, change):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    app = create_app(tmp_path)
    with TestClient(app, headers=HEADERS) as client:
        store = app.state.store
        store.add_user("owner", PASSWORD)
        peer = store.add_user("peer", PASSWORD, admin=change == "demote")
        login(client, "owner")
        project = good(client.post("/api/projects", json={"name": "仅项目内可见"}))["id"]
        root = "/api/projects/" + project
        if change != "demote":
            good(client.put(root + "/members", json={"username": "peer", "role": "editor"}))
        _, base = create_reviewed_base(client, root)
        module, guard = review_packets, "action_access"
        if view == "formula":
            module, guard = schemes, "access"
            endpoint = root + f"/revisions/{base}/total-formula"
            with store.connection(write=True) as db:
                job = enqueue(db, project, "total_formula", base, {}, "test-formula")
                db.execute(
                    "UPDATE jobs SET status='done',result=? WHERE id=?", (encode({"status": "no_match"}), job)
                )
        elif view == "prior":
            module = prior_art
            document = upload(client, root, "prior", "Example 1. Original text.")
            endpoint = root + "/prior-art/preview"
            body = {"base_revision_id": base, "document_ids": [document]}
        else:
            document = upload(
                client, root, "case", "1. A compound. 2. A compound of claim 1, wherein X1 is N."
            )
            endpoint = root + "/layering/case-preview"
            body = {"revision_id": base, "guidance": "找 X1=N 的从属项" if view == "guided" else ""}

        def request():
            return client.get(endpoint) if view == "formula" else client.post(endpoint, json=body)

        login(client, "peer")
        before = good(request())
        if view in ("default", "guided"):
            assert before["matches"]

        def update(db):
            if change == "unrelated":
                db.execute("UPDATE projects SET name='unrelated' WHERE id=?", (project,))
                return
            if change == "demote":
                db.execute("UPDATE users SET admin=0 WHERE id=?", (peer,))
            else:
                db.execute("DELETE FROM members WHERE project_id=? AND user_id=?", (project, peer))
            if view == "formula":
                result = encode({"status": "no_match", "message": "privateafter"})
                db.execute("UPDATE jobs SET result=? WHERE id=?", (result, job))
            elif view == "prior":
                smiles = identity(molecule("Fc1nccc(C)c1"))
                add_evidence(
                    db, document, 1, "example", "privateafter", "Example 2.", smiles, text_source="manual"
                )
            else:
                text = "3. A compound of claim 1, wherein X1 is N. privateafter."
                add_evidence(db, document, 1, "claim", "Claim 3", text, text_source="pdf")

        changed = _change_after_check(monkeypatch, store, module, guard, update)
        response = request()
        assert changed == [True] and "privateafter" not in response.text
        if change == "unrelated":
            assert good(response) == before
        else:
            assert response.status_code == request().status_code == 404
            login(client, "owner")
            assert "privateafter" in request().text


@pytest.mark.parametrize(
    "view", ["projects", "original", "evidence", "detail", "search", "guided", "default", "upper", "reuse"]
)
def test_deleted_project_cannot_keep_sharing_cases_through_a_stale_flag(team, view):
    client, root, _ = team
    store = client.app.state.store
    content = pdf("1. A compound. 2. A compound of claim 1, wherein X1 is N.")
    files = {"file": ("demo.pdf", content, "application/pdf")}
    request = {"files": files, "data": {"kind": "case", "title": "已删除的来源"}}
    doc = good(client.post(root + "/documents", **request))["document_id"]
    assert client.app.state.worker.once()
    path = root + "/documents/" + doc
    ref = good(client.get(path + "/evidence"))[0]["id"]
    good(client.put(path + "/share?shared=true"))
    with store.connection(write=True) as db:
        add_evidence(db, doc, 1, "claim", "manual", "privateannotation", text_source="manual")
    login(client, "other")
    reader = good(client.post("/api/projects", json={"name": "引用项目"}))["id"]
    project = "/api/projects/" + reader

    def visible():
        if view == "projects":
            return any(row["id"] == doc for row in good(client.get(project))["documents"])
        if view == "search":
            return bool(good(client.get(project + "/evidence", params={"q": "privateannotation"})))
        if view in ("original", "evidence", "detail"):
            url = project + ("/evidence/" + ref if view == "detail" else f"/documents/{doc}/{view}")
            response = client.get(url)
            assert response.status_code in (200, 404)
            return response.is_success
        with store.connection() as db:
            if view == "guided":
                return bool(guided_preview(db, reader, "找 X1=N 的从属项")["matches"])
            if view == "default":
                return bool(select_case_excerpt(db, reader, {"groups": []}))
            return bool(upper_case_ids(db, reader))

    assert visible()
    with store.connection(write=True) as db:
        db.execute("UPDATE projects SET deleted_at=1 WHERE id=?", (root.split("/")[-1],))
        assert db.execute("SELECT shared FROM documents WHERE id=?", (doc,)).fetchone()[0] == 1
    if view == "reuse":
        result = good(client.post(project + "/documents", **request))
        if result.get("job_id"):
            assert client.app.state.worker.once()
        detail = client.get(project + "/documents/" + result["document_id"] + "/evidence")
        assert good(detail) and "privateannotation" not in detail.text
    else:
        assert not visible()
