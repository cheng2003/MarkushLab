"""Offline backup recovery checks using an isolated synthetic workspace."""
import hashlib
import sqlite3
from contextlib import closing

from markush.backup import backup, restore
from markush.storage import encode, now, uid
from tests.support.workspace_review import save_first
from tests.support.workspace_v2 import lab, post


def test_backup_restore_keeps_workspace_and_revokes_sessions_and_external_jobs(lab, tmp_path):
    from markush.app import create_app
    from fastapi.testclient import TestClient
    from docx import Document
    from io import BytesIO

    client, root, password = lab
    base = save_first(client, root, "ID,SMILES\n001,COc1ccc(F)cc1\n002,CCOc1ccc(F)cc1\n")
    revision = base.rsplit("/", 1)[-1]
    manuscript_url = base + "/workspace/manuscript"
    view = client.get(manuscript_url).json()
    claim = next(block for block in view["blocks"] if block["section"] == "definition")
    changed = post(client, manuscript_url + "/edit", json=dict(
        digest=view["digest"], key=claim["key"], action="write", text="甲稿" + claim["text"]))
    assert changed["digest"]

    store = client.app.state.store
    # The fixture starts a local worker. Stop it before inserting queued rows so
    # the recovery assertions exercise only the archive transformation.
    client.app.state.worker.shutdown()
    project = root.rsplit("/", 1)[-1]
    original = b"%PDF-1.4\nsynthetic local recovery fixture\n%%EOF\n"
    document_id = uid()
    store.original(document_id).write_bytes(original)
    sha = hashlib.sha256(original).hexdigest()
    with store.connection(write=True) as db:
        db.execute("""INSERT INTO documents
            (id,project_id,kind,filename,title,publication,published,tags,sha256,created,pages,status,message)
            VALUES(?,?,?,?,?,?,?,?,?,?,?, 'ready','')""",
                   (document_id, project, "support", "synthetic.pdf", "synthetic", "", "", "", sha, now(), 1))
        for kind in ("pdf", "pdf_ocr", "pdf_ai_ocr"):
            job_id = uid()
            db.execute("""INSERT INTO jobs
                (id,project_id,kind,status,target,request_key,payload,result,error,progress,created)
                VALUES(?,?,?,'queued',?,?,?,NULL,NULL,'synthetic queued',?)""",
                       (job_id, project, kind, document_id, "recovery:" + kind,
                        encode({"allow_external": True}), now()))

    archive = backup(store, tmp_path / "workspace-backup.zip")
    restored_path = restore(tmp_path / "restored", archive)
    restored_store = type(store)(restored_path)
    with closing(sqlite3.connect(restored_store.database)) as db:
        assert db.execute("SELECT id FROM users WHERE username='writer'").fetchone()
        project_row = db.execute("SELECT head_id,batch_id FROM projects WHERE id=?", (project,)).fetchone()
        assert project_row and project_row[0] == revision and project_row[1]
        assert db.execute("SELECT id FROM revisions WHERE id=? AND project_id=?", (revision, project)).fetchone()
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        doc = db.execute("SELECT sha256 FROM documents WHERE id=?", (document_id,)).fetchone()
        assert doc and hashlib.sha256(restored_store.original(document_id).read_bytes()).hexdigest() == doc[0] == sha
        jobs = {row[0]: (row[1], row[2]) for row in db.execute(
            "SELECT kind,status,payload FROM jobs WHERE target=?", (document_id,))}
    assert set(jobs) == {"pdf", "pdf_ocr", "pdf_ai_ocr"}
    for kind in ("pdf", "pdf_ocr"):
        status, payload = jobs[kind]
        assert status == "queued"
        assert "allow_external" not in payload or '"allow_external":false' in payload
    assert jobs["pdf_ai_ocr"][0] == "failed"

    restored_app = create_app(restored_path, run_worker=False)
    with TestClient(restored_app, headers={"X-Markush-Request": "1"}) as restored_client:
        restored_client.cookies.update(client.cookies)
        assert restored_client.get("/api/me").status_code == 401
        post(restored_client, "/api/login", json=dict(username="writer", password=password))
        assert restored_client.get(root + "/workspace").status_code == 200
        restored_view = restored_client.get(base + "/workspace/manuscript").json()
        restored_claim = next(block for block in restored_view["blocks"] if block["section"] == "definition")
        assert restored_claim["text"].startswith("甲稿")
        assert restored_client.get(root + "/members").status_code == 200
        assert "甲稿" in "\n".join(p.text for p in Document(BytesIO(
            restored_client.post(base + "/workspace/manuscript/word", json=dict(
                digest=restored_view["digest"], sections=["definition"], variables=[])).content
        )).paragraphs)
