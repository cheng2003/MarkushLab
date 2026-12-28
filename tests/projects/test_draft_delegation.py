"""An interrupted personal draft request may leave a project candidate, never a signature."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import sqlite3
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from markush.app import create_app
from markush.infrastructure.backup import backup, restore
from markush.storage import decode, encode
from tests.support import draft_requests
from tests.support.draft_requests import check_pending, lose, request_draft
from tests.support.workflow import HEADERS, good, login
from tests.support.workspace_v2 import upload

case = draft_requests.case


def adopt(client, root, task, **kwargs):
    return client.post(
        root + "/batches/" + task["batch_id"] + "/design-runs/adopt",
        json={"job_id": task["job_id"], "confirmed": True, **kwargs},
    )


def check_saved(store, actor):
    with store.connection() as db:
        (revision,) = db.execute("SELECT * FROM revisions")
        assert revision["author"] == actor and revision["stage"] == 1
        assert revision["reviewed_at"] is None and revision["reviewed_by"] is None
        assert (
            db.execute("SELECT head_id FROM projects WHERE id=?", (revision["project_id"],)).fetchone()[0]
            == revision["id"]
        )
        (job,) = db.execute("SELECT * FROM jobs WHERE kind='coverage'")
        assert job["target"] == revision["id"] and decode(job["payload"])["auto_total"]
        return revision["id"]


@pytest.mark.parametrize("phase", ["queued", "running", "rejoined", "retry"])
def test_revoked_request_keeps_project_candidates_only(case, phase, monkeypatch):
    client, root, store, worker, actor, owner = case
    task = request_draft(client, root)
    path = root + "/jobs/" + task["job_id"]
    if phase == "running":
        original = worker._complete

        def before_commit(*args):
            lose(store, actor, rejoin=True)
            return original(*args)

        monkeypatch.setattr(worker, "_complete", before_commit)
    else:
        if phase == "retry":
            with monkeypatch.context() as patch:
                patch.setattr(worker, "_execute", lambda *_: int("failed"))
                assert worker.once()
            assert good(client.get(path))["status"] == "failed"
        lose(store, actor, rejoin=phase in ("rejoined", "retry"))
        if phase == "queued":
            assert client.get(path).status_code == 404
            assert client.get(root + "/workspace").status_code == 404
            assert adopt(client, root, task).status_code == 404
    login(client, "owner")
    if phase == "retry":
        good(client.post(path + "/retry"))
    assert worker.once()
    check_pending(client, root, task)
    assert adopt(client, root, task, confirmed=False).status_code == 409
    assert adopt(client, root, task, goal="balanced").status_code == 409
    assert adopt(client, root, dict(task, batch_id="stale")).status_code == 409
    saved = good(adopt(client, root, task))
    assert check_saved(store, owner) == saved["revision_id"]
    assert adopt(client, root, task).status_code == 409
    assert not good(client.get(path)).get("draft_pending")
    assert good(client.get(root + "/workspace"))["draft_pending"] is None
    with store.connection() as db:
        events = {tuple(row) for row in db.execute("SELECT user_id,action,target FROM audit")}
        assert (actor, "batch.import", task["batch_id"]) in events
        assert (owner, "workspace.adopt_source", task["job_id"]) in events
        assert (owner, "revision.adopt_draft", saved["revision_id"]) in events
        if phase == "retry":
            assert (owner, "job.retry", task["job_id"]) in events


@pytest.mark.parametrize("change", ["role", "retain_admin", "retain_member", "admin_regained", "retry"])
def test_only_real_loss_ends_delegation(case, change):
    client, root, store, worker, actor, owner = case
    task = request_draft(client, root)
    with store.connection(write=True) as db:
        if change == "role":
            db.execute("UPDATE members SET role='reviewer' WHERE user_id=?", (actor,))
        elif change == "retry":
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (task["job_id"],))
        else:
            db.execute("UPDATE users SET admin=1 WHERE id=?", (actor,))
            if change != "retain_member":
                db.execute("DELETE FROM members WHERE user_id=?", (actor,))
            if change != "retain_admin":
                db.execute("UPDATE users SET admin=0 WHERE id=?", (actor,))
            if change == "admin_regained":
                db.execute("UPDATE users SET admin=1 WHERE id=?", (actor,))
    login(client, "owner")
    if change == "retry":
        good(client.post(root + "/jobs/" + task["job_id"] + "/retry"))
    assert worker.once()
    if change == "admin_regained":
        check_pending(client, root, task)
    else:
        check_saved(store, actor)
        assert worker.once()
        assert [j["kind"] for j in good(client.get(root))["jobs"]].count("total_formula") == 1


def restart_without_threads(worker, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(worker, "run", lambda *args: None)
        worker.start()
        worker.shutdown()


@pytest.mark.parametrize("phase", ["queued", "running", "failed", "cancelled", "legacy"])
def test_backup_never_restores_personal_authority(case, phase, tmp_path, monkeypatch):
    client, root, store, worker, actor, owner = case
    task = good(client.post(root + "/demo?auto_draft=true"))
    job = task["job_id"]
    with store.connection(write=True) as db:
        if phase == "legacy":
            db.execute("DELETE FROM audit WHERE target=?", (job,))
            payload = decode(db.execute("SELECT payload FROM jobs WHERE id=?", (job,)).fetchone()[0])
            db.execute(
                "UPDATE jobs SET payload=? WHERE id=?",
                (encode({k: payload[k] for k in ("draft_author", "records", "synthetic_demo")}), job),
            )
        else:
            db.execute("UPDATE jobs SET status=? WHERE id=?", (phase, job))
    archive = backup(store, tmp_path / "snapshot.zip")
    target = restore(tmp_path / "copy", archive)
    app = create_app(target, run_worker=False)
    calls = []
    monkeypatch.setattr("markush.jobs.structures.compare_demo", lambda *args: calls.append(True))
    with TestClient(app, headers=HEADERS) as restored:
        login(restored, "owner")
        resumed = app.state.worker
        restart_without_threads(resumed, monkeypatch)
        restart_without_threads(resumed, monkeypatch)
        if phase == "cancelled":
            assert not resumed.once()
            assert adopt(restored, root, task).status_code == 409
            return
        if phase == "failed":
            good(restored.post(root + "/jobs/" + job + "/retry"))
        assert resumed.once()
        check_pending(restored, root, task)
        good(adopt(restored, root, task))
        check_saved(app.state.store, owner)
        assert not calls
    if phase in ("running", "queued", "legacy"):
        restart_without_threads(worker, monkeypatch)
        assert worker.once()
        if phase == "legacy":
            check_pending(client, root, task)
        else:
            check_saved(store, actor)


def test_unrecorded_loss_is_rechecked_on_publish(case):
    client, root, store, worker, actor, _ = case
    task = request_draft(client, root)
    # A separate legacy writer did not go through Store.connection.
    with closing(sqlite3.connect(store.database)) as db, db:
        db.execute("DELETE FROM members WHERE user_id=?", (actor,))
    assert worker.once()
    login(client, "owner")
    check_pending(client, root, task)


def test_handoff_rechecks_submission_and_serializes_two_writers(case):
    client, root, store, worker, actor, owner = case
    task = request_draft(client, root)
    lose(store, actor, rejoin=True)
    assert worker.once()
    check_pending(client, root, task)
    other = "/api/projects/" + good(client.post("/api/projects", json={"name": "other"}))["id"]
    assert adopt(client, other, task).status_code in (404, 409)
    barrier = Barrier(2)

    def race(name):
        # Only the fixture manages the application lifespan.
        with closing(TestClient(client.app, headers=HEADERS)) as peer:
            login(peer, name)
            barrier.wait(timeout=10)
            return adopt(peer, root, task).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(race, ("owner", "starter"))) == [202, 409]
    with store.connection() as db:
        winner = db.execute("SELECT user_id FROM audit WHERE action='workspace.adopt_source'").fetchone()[0]
    assert winner in (owner, actor)
    check_saved(store, winner)


@pytest.mark.parametrize(
    "conflict", ["other_batch", "existing", "cancelled", "empty", "ordinary", "input", "result", "no_author"]
)
def test_only_current_verifiable_candidates_can_be_adopted(case, conflict, monkeypatch):
    client, root, store, worker, actor, _ = case
    task = good(upload(client, root, query="" if conflict == "ordinary" else "?auto_draft=true"))
    job = task["job_id"]
    if conflict == "empty":
        monkeypatch.setattr("markush.work.propose", lambda *args, **kwargs: [])
    if conflict == "other_batch":
        good(upload(client, root, query=""))
    if conflict == "cancelled":
        with store.connection(write=True) as db:
            db.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (job,))
        assert not worker.once()
    if conflict == "existing":
        from markush.chemistry import propose

        records = good(client.get(root))["batch"]["records"]
        groups = [group for item in propose(records) for group in item["groups"]]
        saved = good(
            client.post(
                root + "/revisions",
                json=dict(batch_id=task["batch_id"], stage=1, title="first", groups=groups),
            )
        )
    if conflict == "no_author":
        with store.connection(write=True) as db:
            db.execute("UPDATE jobs SET payload=json_remove(payload,'$.draft_author') WHERE id=?", (job,))
    lose(store, actor, rejoin=True)
    if conflict != "cancelled":
        assert worker.once()
    if conflict in ("input", "result"):
        check_pending(client, root, task)
        with store.connection(write=True) as db:
            if conflict == "result":
                db.execute(
                    "UPDATE jobs SET result=json_set(result,'$.candidates[0].groups[0].name','changed') WHERE id=?",
                    (job,),
                )
            else:
                db.execute("UPDATE batches SET records='[]' WHERE id=?", (task["batch_id"],))
    assert not good(client.get(root + "/jobs/" + job)).get("draft_pending")
    assert adopt(client, root, task).status_code == 409
    assert good(client.get(root))["project"]["head_id"] == (
        saved["revision_id"] if conflict == "existing" else None
    )


def test_last_write_failure_rolls_back_and_retry_never_renews_authority(case, monkeypatch):
    client, root, store, worker, actor, owner = case
    task = request_draft(client, root)
    from markush import storage

    def fail_audit(*args):
        raise ValueError("synthetic audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(storage._RevisionWriter, "record_action", fail_audit)
        assert worker.once()
    path = root + "/jobs/" + task["job_id"]
    assert good(client.get(path))["status"] == "failed"
    assert not good(client.get(root))["versions"]
    lose(store, actor)
    login(client, "owner")
    good(client.post(path + "/retry"))
    assert worker.once()
    check_pending(client, root, task)
    with monkeypatch.context() as patch:
        patch.setattr(storage._RevisionWriter, "record_action", fail_audit)
        response = adopt(client, root, task)
        assert response.status_code == 500
        assert "synthetic audit failure" not in response.text
    check_pending(client, root, task)
    good(adopt(client, root, task))
    check_saved(store, owner)


@pytest.mark.parametrize("reason", ["normal", "restored", "rejoined", "unproven", "manual", "text"])
def test_startup_needs_original_unchanged_finite_draft_and_continuous_grant(
    case, tmp_path, monkeypatch, reason
):
    client, root, store, worker, actor, owner = case
    task = request_draft(client, root)
    assert worker.once()
    first = check_saved(store, actor)
    with store.connection(write=True) as db:
        db.execute("UPDATE revisions SET data=json_set(data,'$.scope','open') WHERE id=?", (first,))
        if reason == "unproven":
            db.execute("DELETE FROM audit WHERE target=?", (task["job_id"],))
        elif reason == "manual":
            db.execute("UPDATE revisions SET data=json_set(data,'$.title','manual') WHERE id=?", (first,))
        elif reason == "text":
            db.execute(
                """INSERT INTO workspace_manuscripts(project_id,batch_id,revision_id,actor,created,edits)
                       SELECT project_id,batch_id,id,?,created,'{}' FROM revisions WHERE id=?""",
                (owner, first),
            )
    if reason == "rejoined":
        lose(store, actor, rejoin=True)
    if reason == "restored":
        target = restore(tmp_path / "copy", backup(store, tmp_path / "snapshot.zip"))
        with TestClient(create_app(target, run_worker=False), headers=HEADERS) as restored:
            restart_without_threads(restored.app.state.worker, monkeypatch)
            login(restored, "owner")
            assert good(restored.get(root))["project"]["head_id"] == first
        return
    restart_without_threads(worker, monkeypatch)
    restart_without_threads(worker, monkeypatch)
    state = good(client.get(root))
    with store.connection() as db:
        assert (
            decode(db.execute("SELECT data FROM revisions WHERE id=?", (first,)).fetchone()[0])["scope"]
            == "open"
        )
        if reason == "normal":
            assert len(state["versions"]) == 2
            current = db.execute(
                "SELECT * FROM revisions WHERE id=?", (state["project"]["head_id"],)
            ).fetchone()
            assert current["parent_id"] == first and decode(current["data"])["scope"] == "finite"
            assert current["reviewed_by"] is None and current["reviewed_at"] is None
            assert db.execute(
                "SELECT 1 FROM audit WHERE action='revision.correct_auto_scope' AND target=?",
                (current["id"],),
            ).fetchone()
        else:
            assert len(state["versions"]) == 1 and state["project"]["head_id"] == first
            assert good(client.get(root + "/workspace"))["draft_scope_warning"]


@pytest.mark.parametrize("moment", ["start", "claim", "retry", "invite", "promotion", "scope"])
def test_observed_legacy_revocation_survives_regrant(case, monkeypatch, moment):
    client, root, store, worker, actor, _ = case
    task = request_draft(client, root)
    job = task["job_id"]
    if moment == "scope":
        assert worker.once()
        first = check_saved(store, actor)
        with store.connection(write=True) as db:
            db.execute("UPDATE revisions SET data=json_set(data,'$.scope','open') WHERE id=?", (first,))
    if moment == "retry":
        with store.connection(write=True) as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job,))
    login(client, "owner")
    # Removal by an older writer, visible to the new application before re-invitation.
    with closing(sqlite3.connect(store.database)) as db, db:
        db.execute("DELETE FROM members WHERE user_id=?", (actor,))
    if moment in ("start", "scope"):
        restart_without_threads(worker, monkeypatch)
    elif moment == "claim":
        row, payload, timing = worker._claim(False, False)
    elif moment == "retry":
        good(client.post(root + "/jobs/" + job + "/retry"))

    def stopped():
        with store.connection() as db:
            return db.execute(
                "SELECT count(*) FROM audit WHERE action='draft.revoked' AND target=?", (job,)
            ).fetchone()[0]

    if moment not in ("invite", "promotion"):
        assert stopped() == 1
    if moment == "promotion":
        with store.connection(write=True) as db:
            db.execute("UPDATE users SET admin=1 WHERE id=?", (actor,))
    else:
        good(client.put(root + "/members", json={"username": "starter", "role": "editor"}))
    assert stopped() == 1
    if moment == "scope":
        restart_without_threads(worker, monkeypatch)
        assert check_saved(store, actor) == first
        return
    if moment == "claim":
        result = worker._execute(row, payload, lambda *args, **kwargs: None, lambda: False)
        worker._complete(row, payload, timing, result)
    else:
        assert worker.once()
    check_pending(client, root, task)


@pytest.mark.parametrize("moment", ["normal", "prepare", "reply", "retry"])
def test_synthetic_demo_comparison_is_not_reused_after_interruption(case, monkeypatch, moment):
    from types import SimpleNamespace
    import httpx
    from markush.agents import candidate_comparison as demo

    client, root, store, worker, actor, _ = case
    task = good(client.post(root + "/demo?auto_draft=true"))
    path = root + "/jobs/" + task["job_id"]
    requests = []
    original = demo.verified_options

    def options(*args):
        result = original(*args)
        if moment == "prepare":
            lose(store, actor, rejoin=True)
        return result

    def receive(request):
        requests.append(request.url.path)
        if moment == "reply":
            lose(store, actor, rejoin=True)
        message = {"content": encode({"candidate": "C1-B", "reason": "synthetic"})}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": message}]})

    # Only this module sees the fake client. There is no forwarding transport.
    def fake_client(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(receive), **kwargs)

    monkeypatch.setattr(demo, "httpx", SimpleNamespace(Client=fake_client, HTTPError=httpx.HTTPError))
    monkeypatch.setattr(demo, "deepseek_key", lambda: "synthetic")
    monkeypatch.setattr(demo, "verified_options", options)
    if moment == "retry":
        with store.connection(write=True) as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (task["job_id"],))
        good(client.post(path + "/retry"))
    assert worker.once()
    result = good(client.get(path))["result"]
    assert len(requests) == int(moment in ("normal", "reply"))
    if moment in ("prepare", "reply"):
        check_pending(client, root, task)
    else:
        check_saved(store, actor)
    if moment == "normal":
        assert result["comparison"]["recommendations"][0]["candidate"] == "C1-B"
    else:
        assert not result.get("comparison", {}).get("recommendations")


def test_recalculating_demo_is_distinct_from_retrying_its_failed_job(case, monkeypatch):
    client, root, store, worker, actor, owner = case
    calls = []
    monkeypatch.setattr("markush.jobs.structures.compare_demo", lambda *args: calls.append(True) or {})
    task = good(client.post(root + "/demo"))
    assert worker.once()
    path = root + "/batches/" + task["batch_id"] + "/regenerate-scaffolds"
    good(client.post(path))
    assert worker.once()
    assert len(calls) == 2
    retry = good(client.post(path))["job_id"]
    with store.connection(write=True) as db:
        db.execute("UPDATE jobs SET status='failed' WHERE id=?", (retry,))
    good(client.post(root + "/jobs/" + retry + "/retry"))
    assert worker.once()
    assert len(calls) == 2
    assert not good(client.get(root))["versions"]


@pytest.fixture
def interrupt_read(case, monkeypatch):
    """Commit at the first point a competing SQLite writer can acquire the lock."""
    store = case[2]
    if store.journal == "wal":
        return lambda db, change: change()

    connection = store.connection

    @contextmanager
    def intercepted(write=False):
        # A rollback journal blocks the writer until commit or reader teardown.
        with ExitStack() as release, connection(write=write) as db:

            class Reader:
                def __getattr__(self, name):
                    return getattr(db, name)

                def interrupt(self, change):
                    if db.in_transaction:
                        release.callback(change)
                    else:
                        change()

                def commit(self):
                    db.commit()
                    release.close()

            yield db if write else Reader()

    monkeypatch.setattr(store, "connection", intercepted)
    return lambda db, change: db.interrupt(change)


@pytest.mark.parametrize("interruption", ["revoked", "unrelated", "rollback"])
def test_demo_rechecks_changes_inside_authorization_read(case, monkeypatch, interruption, interrupt_read):
    from markush.jobs import drafts

    client, root, store, worker, actor, _ = case
    task = good(client.post(root + "/demo?auto_draft=true"))
    original = drafts.live_user
    touched, comparisons = [], []

    def change():
        if interruption == "revoked":
            lose(store, actor, rejoin=True)
        elif interruption == "rollback":
            with store.connection(write=True) as other:
                other.execute("DELETE FROM members WHERE user_id=?", (actor,))
                other.rollback()
        else:
            with store.connection(write=True) as other:
                other.execute("UPDATE projects SET name='other'")

    def read_then_change(db, requester):
        user = original(db, requester)
        if not touched:
            touched.append(requester)
            interrupt_read(db, change)
        return user

    monkeypatch.setattr(drafts, "live_user", read_then_change)
    monkeypatch.setattr(
        "markush.jobs.structures.compare_demo", lambda *args: comparisons.append(True) or {"status": "local"}
    )
    assert worker.once()
    assert touched == [actor]
    assert len(comparisons) == int(interruption != "revoked")
    if interruption == "revoked":
        check_pending(client, root, task)
        assert "comparison" not in good(client.get(root + "/jobs/" + task["job_id"]))["result"]
    else:
        check_saved(store, actor)


def test_job_lookup_never_includes_candidates_created_after_membership_loss(
    case, monkeypatch, interrupt_read
):
    from markush.api import batches

    client, root, store, worker, actor, _ = case
    task = request_draft(client, root)
    path = root + "/jobs/" + task["job_id"]
    original = batches.access
    changed = []

    def finish():
        lose(store, actor)
        assert worker.once()

    def remove_then_finish(db, project, user):
        state = original(db, project, user)
        if not changed:
            changed.append(user["id"])
            interrupt_read(db, finish)
        return state

    monkeypatch.setattr(batches, "access", remove_then_finish)
    response = client.get(path)
    assert changed == [actor]
    if response.status_code != 404:
        original_snapshot = good(response)
        assert original_snapshot["status"] == "queued" and original_snapshot["result"] is None
        assert not original_snapshot.get("draft_pending")
    assert client.get(path).status_code == 404
    login(client, "owner")
    check_pending(client, root, task)


def test_demo_observes_legacy_loss_even_when_old_writer_later_restores_membership(case, monkeypatch):
    client, root, store, worker, actor, _ = case
    task = good(client.post(root + "/demo?auto_draft=true"))
    row, payload, timing = worker._claim(False, False)
    calls = []
    monkeypatch.setattr("markush.jobs.structures.compare_demo", lambda *args: calls.append(True) or {})
    with closing(sqlite3.connect(store.database)) as other:
        membership = other.execute("SELECT * FROM members WHERE user_id=?", (actor,)).fetchone()
        with other:
            other.execute("DELETE FROM members WHERE user_id=?", (actor,))
        result = worker._execute(row, payload, lambda *args, **kwargs: None, lambda: False)
        assert not calls
        with other:
            other.execute("INSERT INTO members VALUES(?,?,?)", membership)
    worker._complete(row, payload, timing, result)
    check_pending(client, root, task)


def test_observed_loss_is_not_discarded_when_membership_changes_during_stable_read(
    case, monkeypatch, interrupt_read
):
    from fastapi import HTTPException
    from markush.jobs import drafts

    client, root, store, worker, actor, _ = case
    task = good(client.post(root + "/demo?auto_draft=true"))
    row, payload, timing = worker._claim(False, False)
    calls, rejoined = [], []
    original = drafts.action_access

    def rejoin():
        with closing(sqlite3.connect(store.database)) as writer, writer:
            writer.execute("INSERT INTO members VALUES(?,?,?)", membership)
        rejoined.append(True)

    def rejoin_after_denial(*args):
        try:
            return original(*args)
        except HTTPException:
            interrupt_read(args[0], rejoin)
            raise

    monkeypatch.setattr(drafts, "action_access", rejoin_after_denial)
    monkeypatch.setattr("markush.jobs.structures.compare_demo", lambda *args: calls.append(True) or {})
    with closing(sqlite3.connect(store.database)) as other, other:
        membership = other.execute("SELECT * FROM members WHERE user_id=?", (actor,)).fetchone()
        other.execute("DELETE FROM members WHERE user_id=?", (actor,))
    result = worker._execute(row, payload, lambda *args, **kwargs: None, lambda: False)
    worker._complete(row, payload, timing, result)
    assert rejoined == [True]
    assert not calls
    check_pending(client, root, task)
