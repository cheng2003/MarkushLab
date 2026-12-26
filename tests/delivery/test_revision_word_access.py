"""An ordinary draft's last write transaction must authorize the rendered attachment."""

from io import BytesIO

import pytest
from docx import Document

from markush import routes
from markush.api import delivery
from tests.support import stage_01
from tests.support.stage_02 import create_reviewed_base, layered_rule
from tests.support.stage1_assessments import sample
from tests.support.workflow import PASSWORD, good, login, upload, wait_job

project_client = stage_01.project_client


def _exports(store, revision):
    with store.connection() as db:
        return db.execute(
            "SELECT user_id FROM audit WHERE target=? AND action='revision.export'", (revision,)
        ).fetchall()


def _text(data):
    return "\n".join(p.text for p in Document(BytesIO(data)).paragraphs)


@pytest.fixture
def shared_layer(project_client, monkeypatch):
    monkeypatch.setenv("MARKUSH_ENABLE_LAYERING", "1")
    client, root = project_client
    store = client.app.state.store
    data, base = create_reviewed_base(client, root)
    other = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成案例来源"}))["id"]
    case = upload(client, other, "case", "Example 7. Synthetic shared material.")
    support = upload(client, root, "support", "Example 1. Synthetic support.")
    with store.connection(write=True) as db:
        db.execute("UPDATE documents SET title='合成共享标题' WHERE id=?", (case,))
    share = f"{other}/documents/{case}/share"
    good(client.put(share, params={"shared": True}))
    case_id = good(client.get(f"{other}/documents/{case}/evidence"))[0]["id"]
    support_id = good(client.get(f"{root}/documents/{support}/evidence"))[0]["id"]
    rule = layered_rule(data, base, case_id, support_id)
    saved = good(client.post(root + "/revisions", json=rule))
    wait_job(client, root, saved["job_id"])
    return client, root, other, share, case_id, saved["revision_id"], base


def _mark_deleted_only(store, other):
    # An old or separately updated project may still have the shared bit set.
    source = other.rsplit("/", 1)[1]
    with store.connection(write=True) as db:
        db.execute("UPDATE projects SET deleted_at=1 WHERE id=?", (source,))
        assert db.execute("SELECT 1 FROM documents WHERE project_id=? AND shared=1", (source,)).fetchone()


@pytest.mark.parametrize("change", ["withdraw", "delete", "deleted_only", "supersede", "confirm"])
def test_source_or_confirmation_changed_after_word_render(shared_layer, monkeypatch, change):
    client, root, other, share, case_id, revision, _ = shared_layer
    path = f"{root}/revisions/{revision}"
    store = client.app.state.store
    render = routes.draft_docx
    rendered = []

    def change_during_export(*args, **kwargs):
        doc = render(*args, **kwargs)
        rendered.append(_text(doc))
        if change == "withdraw":
            good(client.put(share, params={"shared": False}))
        elif change == "delete":
            assert client.delete(other).status_code == 204
        elif change == "deleted_only":
            _mark_deleted_only(store, other)
        elif change == "supersede":
            with store.connection(write=True) as db:
                db.execute("UPDATE evidence SET superseded=1 WHERE id=?", (case_id,))
        else:
            good(client.post(path + "/review", json={}))
        return doc

    with monkeypatch.context() as patch:
        patch.setattr(routes, "draft_docx", change_during_export)
        response = client.get(path + "/word")
    assert len(rendered) == 1 and "合成共享标题" in rendered[0]
    assert response.status_code == 409 and "合成共享标题" not in response.text
    assert not _exports(store, revision)
    retry = client.get(path + "/word")
    assert retry.status_code == 200 and len(_exports(store, revision)) == 1
    text = _text(retry.content)
    if change == "confirm":
        assert "已确认此版本" in text and "合成共享标题" in text
    elif change in {"withdraw", "delete", "deleted_only"}:
        assert "证据共享已撤回" in text and "合成共享标题" not in text
    else:
        assert "引用页已被替换" in text and "合成共享标题" not in text


@pytest.mark.parametrize("action", ["review", "restore", "word"])
def test_deleted_only_source_is_unavailable_even_when_still_shared(shared_layer, action):
    client, root, other, _, _, revision, base = shared_layer
    store = client.app.state.store
    path = f"{root}/revisions/{revision}"
    if action == "restore":
        saved = good(client.post(f"{root}/revisions/{base}/restore", params={"expected_head": revision}))
        wait_job(client, root, saved["job_id"])
    _mark_deleted_only(store, other)
    before = good(client.get(root))
    if action == "word":
        doc = client.get(path + "/word")
        assert doc.status_code == 200
        text = _text(doc.content)
        assert "证据共享已撤回" in text and "合成共享标题" not in text
        assert len(_exports(store, revision)) == 1
        return
    if action == "restore":
        response = client.post(path + "/restore", params={"expected_head": saved["revision_id"]})
    else:
        response = client.post(path + "/review", json={})
    assert response.status_code == 404
    after = good(client.get(root))
    assert before["project"]["head_id"] == after["project"]["head_id"]
    assert before["versions"] == after["versions"]


@pytest.mark.parametrize("change", ["member", "shared", "failure", "switch", "delete", "unrelated"])
def test_response_preparation_precedes_authorization_and_audit(shared_layer, monkeypatch, change):
    client, root, _, share, _, revision, base = shared_layer
    store = client.app.state.store
    actor = store.add_user("reader", PASSWORD)
    good(client.put(root + "/members", json={"username": "reader", "role": "editor"}))
    if change == "member":
        login(client, "reader")
    prepare = delivery.word_attachment

    def during_preparation(*args):
        attachment = prepare(*args)
        if change == "failure":
            raise RuntimeError("synthetic attachment failure")
        if change == "member":
            with store.connection(write=True) as db:
                db.execute("DELETE FROM members WHERE user_id=?", (actor,))
        elif change == "shared":
            good(client.put(share, params={"shared": False}))
        elif change == "delete":
            assert client.delete(root).status_code == 204
        elif change == "unrelated":
            good(client.post("/api/projects", json={"name": "其他项目"}))
        else:
            # Replacing the project head is allowed. The exported revision still exists.
            good(client.post(f"{root}/revisions/{base}/restore", params={"expected_head": revision}))
        return attachment

    monkeypatch.setattr(delivery, "word_attachment", during_preparation)
    url = f"{root}/revisions/{revision}/word"
    if change == "failure":
        with pytest.raises(RuntimeError, match="synthetic attachment failure"):
            client.get(url)
    else:
        response = client.get(url)
        assert (
            response.status_code
            == {"member": 404, "shared": 409, "switch": 200, "delete": 404, "unrelated": 200}[change]
        )
        if change in {"switch", "unrelated"}:
            assert revision in _text(response.content)
    assert len(_exports(store, revision)) == int(change in {"switch", "unrelated"})


@pytest.mark.parametrize("username", ["IP", "本机预览"])
def test_account_label_does_not_confer_professional_or_local_identity(project_client, username):
    client, root = project_client
    version, path = sample(client, root)
    actor = client.app.state.store.add_user(username, PASSWORD)
    good(client.put(root + "/members", json={"username": username, "role": "editor"}))
    login(client, username)
    good(client.post(path + "/review", json={}))
    record = good(client.get(path))["revision"]
    assert record["reviewed_by"] == actor and not record["reviewed_locally"]
    text = _text(client.get(path + "/word").content)
    assert f"账号「{username}」已确认此版本" in text and version in text
    assert "IP已确认此版本" not in text and "本机预览已确认此版本" not in text


def test_unapproved_draft_cannot_be_delivered_with_outdated_confirmation(project_client, monkeypatch):
    client, root = project_client
    version, path = sample(client, root)
    render = routes.draft_docx

    def confirm(*args, **kwargs):
        doc = render(*args, **kwargs)
        good(client.post(path + "/review", json={}))
        return doc

    monkeypatch.setattr(routes, "draft_docx", confirm)
    assert client.get(path + "/word").status_code == 409
    assert not _exports(client.app.state.store, version)
