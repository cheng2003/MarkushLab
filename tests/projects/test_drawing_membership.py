"""A member can read a drawing or a paragraph only while its project is visible."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from markush.api import batches
from markush.api.formulas import drawing
from markush.app import create_app
from markush.claims import manuscript
from markush.revisions import commit
from tests.support.workflow import HEADERS, PASSWORD, good, login
from tests.support.workspace_v2 import post, upload


@pytest.fixture
def drawing_case(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    app = create_app(tmp_path / "instance", run_worker=False)
    store = app.state.store
    with TestClient(app, headers=HEADERS) as owner, closing(TestClient(app, headers=HEADERS)) as member:
        store.add_user("owner", PASSWORD)
        reader = store.add_user("reader", PASSWORD)
        login(owner, "owner")
        login(member, "reader")
        project = post(owner, "/api/projects", json={"name": "手绘核对"})["id"]
        root = "/api/projects/" + project
        good(owner.put(root + "/members", json={"username": "reader", "role": "reviewer"}))
        batch = good(upload(owner, root))["batch_id"]
        path = f"{root}/batches/{batch}/drawing"
        job = post(owner, path, json={"expected_head": None, "core": "[*:1]Oc1ccc(F)cc1"})["job_id"]
        assert good(member.get(root + "/jobs/" + job))["status"] == "queued"

        def leave():
            with store.connection(write=True) as db:
                changed = db.execute(
                    "DELETE FROM members WHERE project_id=? AND user_id=?", (project, reader)
                )
                assert changed.rowcount == 1

        yield owner, member, root, path, job, leave


def first_revision(owner, root, path, job):
    assert owner.app.state.worker.once()
    plan = post(owner, path + "/preview", json={"expected_head": None, "job_id": job})
    saved = post(
        owner,
        path + "/apply",
        json={"expected_head": None, "preview_id": plan["preview_id"], "confirmed": True},
    )
    return root + "/revisions/" + saved["revision_id"]


@pytest.mark.parametrize("view", ["fragments", "diagnostics", "saved", "draft", "preview", "redraw"])
def test_drawing_read_cannot_use_a_result_published_after_membership_loss(drawing_case, monkeypatch, view):
    owner, member, root, path, job, leave = drawing_case
    store = owner.app.state.store
    head = None
    if view == "redraw":
        head = first_revision(owner, root, path, job).rsplit("/", 1)[-1]
        job = post(owner, path, json={"expected_head": head, "core": "[*:1]Oc1ccc(F)cc1"})["job_id"]
        assert good(member.get(root + "/jobs/" + job))["status"] == "queued"
    job_path = root + "/jobs/" + job
    if view == "saved":
        url = first_revision(owner, root, path, job) + "/drawing-fragments"
        assert good(member.get(url))["assigned"] == 3
    elif view == "draft":
        url = path + "/draft?candidate=" + job
    else:
        url = job_path + "/drawing-" + view

    def request(client):
        if view in ("preview", "redraw"):
            return client.post(path + "/preview", json={"expected_head": head, "job_id": job})
        return client.get(url)

    module = drawing if view in ("preview", "draft", "redraw") else batches
    access = module.access
    scoped = module.scoped
    checked, observed = [], []

    def publish():
        leave()
        if view != "saved":
            assert owner.app.state.worker.once()

    def interrupt(db):
        if not checked:
            # A rollback journal holds the writer back until this reader finishes.
            concurrent = store.journal == "wal" or not db.in_transaction
            checked.append(concurrent)
            if concurrent:
                publish()

    def after_access(db, *args, **kwargs):
        result = access(db, *args, **kwargs)
        if view != "redraw":
            interrupt(db)
        return result

    def read_row(db, table, *args):
        if table == "jobs" and view == "redraw":
            interrupt(db)
        row = scoped(db, table, *args)
        if table == "jobs":
            observed.append(row["status"])
        return row

    with monkeypatch.context() as patch:
        patch.setattr(module, "access", after_access)
        patch.setattr(module, "scoped", read_row)
        response = request(member)
    assert len(checked) == 1
    if not checked[0]:
        publish()
    if response.status_code != 404:
        if view == "saved":
            assert not checked[0] and good(response)["assigned"] == 3
        elif view == "diagnostics":
            assert good(response) == {"available": False, "status": "queued"}
        elif view == "draft":
            assert good(response)["candidate"]["status"] == "queued"
        else:
            assert response.status_code == 409 and "等待" in response.text
    assert "done" not in observed
    assert request(member).status_code == 404
    result = good(request(owner))
    if view == "saved":
        assert result["assigned"] == 3
    elif view == "diagnostics":
        assert result["available"] and len(result["rows"]) == 3
    elif view == "draft":
        assert result["candidate"]["status"] == "done"
    elif view in ("preview", "redraw"):
        assert result["preview_id"]
    else:
        assert result["summary"]["molecules"] == 3


@pytest.mark.parametrize("when", ["before_read", "during_read", "during_calculation"])
def test_preview_checks_membership_before_reading_text_and_issuing_a_ticket(drawing_case, monkeypatch, when):
    owner, member, root, path, job, leave = drawing_case
    base = first_revision(owner, root, path, job)
    url = base + "/workspace/manuscript"
    view = good(owner.get(url))
    block = next(item for item in view["blocks"] if item["section"] == "maximum")

    def edit(view, prefix):
        return post(
            owner,
            url + "/edit",
            json={
                "digest": view["digest"],
                "action": "write",
                "key": block["key"],
                "text": prefix + block["text"],
            },
        )

    def rename(client):
        return client.post(
            base + "/workspace/variables/rename", json={"group": "手绘通式 1", "slot": "R1", "label": "Ra"}
        )

    def previous(response):
        return good(response)["strict"]["manuscript"]["affected"][0]["previous"]

    original = edit(view, "共同核对")
    assert previous(rename(member)).startswith("共同核对")
    put = commit.Stage1Commits.put
    impact = manuscript.preview_edits
    saved = commit.saved_manuscript
    seen, cache, changed = [], [], []

    def change():
        changed.append(True)
        leave()
        edit(original, "离组后更新")

    def before_read(self, *args, **kwargs):
        cache.append((self, set(self.previews)))
        if when == "before_read":
            change()
        return put(self, *args, **kwargs)

    def during_read(db, *args):
        if when == "during_read" and (owner.app.state.store.journal == "wal" or not db.in_transaction):
            change()
        return saved(db, *args)

    def during_calculation(*args, **kwargs):
        if not changed:
            change()
        result = impact(*args, **kwargs)
        seen.append(result["affected"][0]["previous"])
        return result

    with monkeypatch.context() as patch:
        patch.setattr(commit.Stage1Commits, "put", before_read)
        patch.setattr(commit, "saved_manuscript", during_read)
        patch.setattr(manuscript, "preview_edits", during_calculation)
        response = rename(member)
    assert changed == [True]
    assert "离组后更新" not in response.text
    assert response.status_code == 404
    assert seen == ([] if when == "before_read" else [("共同核对" + block["text"])[:180]])
    ((commits, before),) = cache
    assert set(commits.previews) == before
    assert previous(rename(owner)).startswith("离组后更新")
    assert good(owner.get(root))["project"]["head_id"] == base.rsplit("/", 1)[-1]
