"""Poll only the active legacy first-draft request. Do not return its payload."""

from tests.support.draft_requests import case, check_pending, lose, request_draft
from tests.support.workflow import good, login
from tests.support.workspace_v2 import TABLE, upload

__all__ = ["case"]


def test_waiting_for_handoff_has_only_a_job_pointer(case):
    client, root, store, worker, starter, _ = case
    job = request_draft(client, root)
    lose(store, starter)
    login(client, "owner")
    for status in ("queued", "running", "failed", "queued"):
        with store.connection(write=True) as db:
            assert db.execute("UPDATE jobs SET status=? WHERE id=?", (status, job["job_id"])).rowcount == 1
        state = good(client.get(root + "/workspace"))
        assert state["draft_pending"] is None
        summary = {"id": job["job_id"], "target": job["batch_id"], "status": status, "kind": "scaffolds"}
        assert state.get("draft_in_progress") == (None if status == "failed" else summary)
    assert worker.once()
    check_pending(client, root, job)
    assert good(client.get(root + "/workspace"))["draft_in_progress"] is None


def test_new_batch_without_delegation_does_not_poll_previous_task(case):
    client, root, _, _, _, _ = case
    first = request_draft(client, root)
    second = good(upload(client, root, TABLE, "?auto_draft=false"))
    assert first["batch_id"] != second["batch_id"]
    state = good(client.get(root + "/workspace"))
    assert state["draft_pending"] is None and state["draft_in_progress"] is None
