"""A saved revision, its inherited state and the caller's receipt are one write."""
import inspect
import sqlite3

import pytest

from markush import storage
from tests.support.workspace_review import save_first
from tests.support.workspace_v2 import TABLE, lab, post


def test_save_revision_preserves_positional_and_keyword_contract():
    signature = inspect.signature(storage.save_revision)
    assert str(signature) == (
        "(db, project, actor, rules, records, prior, action='revision.save', outcome=None, *, "
        "auto_total=False, alignment=None, decision_change=None, lock_proof=None, teaching=None, "
        "structure_add=None, structure_release=None, disposition_source=None, recovery=None)"
    )


def test_failed_receipt_rolls_back_publication_then_replay_is_read_only(lab, monkeypatch):
    client, root, _ = lab
    store = client.app.state.store
    first = save_first(client, root, TABLE)
    url = first + "/changes/apply"
    preview = post(client, first + "/workspace/variables/rename",
                   json=dict(group="手绘通式 1", slot="R1", label="Ra"))
    request = dict(preview_id=preview["preview_id"], choice="strict", confirmed=True)

    def snapshot():
        with store.connection() as db:
            db.execute("BEGIN")
            tables = ("projects", "revisions", "stage1_assignment_decisions", "stage1_drawing_history",
                      "stage1_structure_locks", "stage1_change_receipts", "workspace_manuscripts", "audit")
            state = {table: [tuple(row) for row in db.execute("SELECT * FROM " + table + " ORDER BY rowid")]
                     for table in tables}
            state["jobs"] = [tuple(row) for row in db.execute(
                "SELECT * FROM jobs WHERE kind='coverage' ORDER BY rowid")]
            return state

    # Observe the historical module attributes at the point of use, after imports.
    original_enqueue, original_audit = storage.enqueue, storage.audit
    connections = []
    writes = []

    def enqueue(db, *args, **kwargs):
        assert db.in_transaction
        connections.append(db)
        writes.append("coverage")
        return original_enqueue(db, *args, **kwargs)

    def audit(db, *args, **kwargs):
        assert db.in_transaction and db is connections[-1]
        writes.append("audit")
        return original_audit(db, *args, **kwargs)

    monkeypatch.setattr(storage, "enqueue", enqueue)
    monkeypatch.setattr(storage, "audit", audit)
    with store.connection(write=True) as db:
        db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON stage1_change_receipts
                      BEGIN SELECT RAISE(ABORT, 'receipt fault'); END""")
    before = snapshot()
    with pytest.raises(sqlite3.IntegrityError, match="receipt fault"):
        client.post(url, json=request)
    assert snapshot() == before
    with store.connection(write=True) as db:
        db.execute("DROP TRIGGER reject_receipt")

    saved = post(client, url, json=request)
    after = snapshot()
    for table in ("revisions", "jobs", "stage1_change_receipts", "audit"):
        assert len(after[table]) == len(before[table]) + 1
    assert post(client, url, json=request) == saved
    assert client.post(url, json={**request, "choice": "alternative"}).status_code == 409
    assert snapshot() == after
    assert writes == ["coverage", "audit"] * 2
