"""Stage 1 transaction and consent boundaries. Synthetic data and fake provider only."""
import sqlite3

import pytest
from fastapi import HTTPException

from markush import workspace_advice
from markush.stage1_api import formulas
from tests.support.workspace_review import apply, save_first
from tests.support.workspace_v2 import TABLE, lab, post, wait


def test_restore_rolls_back_if_the_final_manuscript_insert_fails(lab):
    client, root, _ = lab
    store = client.app.state.store
    original = save_first(client, root, TABLE)
    renamed = post(client, original + "/workspace/variables/rename",
                   json=dict(group="手绘通式 1", slot="R1", label="Ra"))
    head = apply(client, original, renamed)

    def state():
        with store.connection() as db:
            # Do not compare unrelated progress updates from the worker.
            return {
                "head": db.execute("SELECT head_id FROM projects WHERE id=?", (root.split("/")[-1],)).fetchone()[0],
                "jobs": db.execute("SELECT count(*) FROM jobs WHERE kind='coverage'").fetchone()[0],
                **{table: db.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in (
                    "revisions", "workspace_manuscripts", "stage1_assignment_decisions",
                    "stage1_structure_locks", "audit",
                )},
            }

    url = original + "/restore?expected_head=" + head
    with store.connection(write=True) as db:
        db.execute("""CREATE TRIGGER block_snapshot BEFORE INSERT ON workspace_manuscripts
                      BEGIN SELECT RAISE(ABORT, 'rollback test'); END""")
    before = state()
    assert before["head"] == head
    with pytest.raises(sqlite3.IntegrityError, match="rollback test"):
        client.post(url)
    assert state() == before
    with store.connection(write=True) as db:
        db.execute("DROP TRIGGER block_snapshot")
    saved = post(client, url)
    wait(client, root + "/jobs/" + saved["job_id"])
    after = state()
    assert saved["text_source"] == original.split("/")[-1]
    assert after["head"] == saved["revision_id"]
    for key in ("revisions", "jobs", "workspace_manuscripts"):
        assert after[key] == before[key] + 1
    assert client.post(url).status_code == 409
    assert state() == after


@pytest.mark.parametrize("checks,replies,expected", [
    ([False], [], "revoked"),
    ([True, False], ['{"choice":1}'], "expired"),
    ([True, True, False], ["bad"], "revoked"),
    ([True, True, True, True], ['{"choice":2}', '{"choice":1}'], "valid"),
    ([True, True, True, True], ["bad", "bad"], "invalid"),
    ([True], [None], "unavailable"),
])
def test_advice_rechecks_authorization_and_retries_only_bad_content(monkeypatch, checks, replies, expected):
    calls = []
    permissions = iter(checks)

    def allowed():
        return next(permissions)

    def complete(prompt, *, timeout, retries, before_send):
        assert before_send is allowed and timeout == 45 and retries == 0
        reply = replies[len(calls)]
        calls.append(prompt)
        if reply is None:
            raise workspace_advice.workbuddy_sdk.WorkBuddySDKError("provider unavailable")
        return reply, None

    monkeypatch.setattr(workspace_advice.workbuddy_sdk, "complete", complete)
    result = workspace_advice.request_advice(
        "choose", allowed, lambda data: "valid" if data == {"choice": 1} else None,
        correction=" again", unavailable="unavailable", invalid="invalid", stale="revoked", expired="expired",
    )
    assert calls == ["choose", "choose again"][:len(replies)]
    assert result == ("valid" if expected == "valid" else {"warning": expected})


@pytest.mark.parametrize("assisted", [False, True])
def test_candidate_rechecked_at_commit_even_if_a_retry_kept_the_job_id(assisted):
    kind = formulas.stage1_assist.JOB_KIND if assisted else "total_formula"
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        db.execute("CREATE TABLE jobs(id, project_id, target, kind, created, status, result)")
        db.execute("INSERT INTO jobs VALUES('j1','p','source',?,1,'done','first')", (kind,))
        original = formulas.total_formula_job(db, "p", "source", assisted)
        assert original["result"] == "first"

        def recheck():
            formulas._recheck_candidate(db, "p", "source", assisted, original)

        recheck()
        for status, payload in (("running", "first"), ("done", "replacement")):
            db.execute("UPDATE jobs SET status=?,result=?", (status, payload))
            with pytest.raises(HTTPException) as conflict:
                recheck()
            assert conflict.value.status_code == 409
        db.execute("INSERT INTO jobs VALUES('j2','p','source',?,1,'done','first')", (kind,))
        with pytest.raises(HTTPException) as conflict:
            recheck()
        assert conflict.value.status_code == 409
    finally:
        db.close()
