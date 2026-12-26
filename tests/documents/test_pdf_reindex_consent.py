"""Synthetic PDF uploads and a network-free recipient for one-operation grants."""

from contextlib import contextmanager
from io import BytesIO
import socket
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
import pytest

from markush import work
from markush.agents.providers import workbuddy_sdk
from markush.app import create_app
from markush.documents import pdf_vision
from markush.infrastructure.backup import backup, restore
from markush.jobs import documents
from markush.jobs.consent import authorized_user, revoke_pending
from markush.storage import decode, encode
from tests.support.workflow import HEADERS, PASSWORD, good, login, pdf

REAL_COMPLETE = workbuddy_sdk.complete


def sample(inline=False):
    if inline:
        return pdf(
            "Claim 1. A synthetic example selected from:) Tj 0 -22 Td (,) Tj "
            "0 -22 Td (,) Tj 0 -22 Td (and another claim."
        )
    writer = PdfWriter()
    writer.append(PdfReader(BytesIO(pdf("Claim 1. A synthetic native page."))))
    writer.add_blank_page(width=600, height=800)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


@pytest.fixture
def lab(tmp_path, monkeypatch):
    received = []
    local = []

    connect = socket.socket.connect

    def reject_network(sock, address):
        # Windows asyncio uses a loopback socket pair for its own wakeups.
        if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return connect(sock, address)
        pytest.fail("External connection attempted")

    def recognize(path, pages, *args, **kwargs):
        local.append(pages)
        return {}, pages

    def receive(prompt, *, images, before_send, **kwargs):
        assert before_send()
        (image,) = images
        page = image["data"]
        received.append(page)
        return encode({"text": f"Claim {page}. Synthetic vision transcription."}), {}

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    monkeypatch.setattr(work, "_pool_size", lambda *_: 0)
    monkeypatch.setattr(work, "recognize_pages", recognize)
    monkeypatch.setattr(pdf_vision, "enabled", lambda: True)
    monkeypatch.setattr(pdf_vision, "render_pages", lambda path, pages, **kw: {p: p for p in pages})
    monkeypatch.setattr(workbuddy_sdk, "complete", receive)
    app = create_app(tmp_path / "first", run_worker=False)
    store = app.state.store
    with TestClient(app, headers=HEADERS) as client:
        actor = store.add_user("operator", PASSWORD)
        login(client, "operator")
        project = good(client.post("/api/projects", json={"name": "PDF 索引"}))["id"]
        yield SimpleNamespace(
            client=client,
            store=store,
            worker=app.state.worker,
            actor=actor,
            project="/api/projects/" + project,
            received=received,
            local=local,
        )


def upload(lab, *, inline=False, allow=True):
    return good(
        lab.client.post(
            lab.project + "/documents",
            data={"kind": "case", "title": "合成案例", "allow_external": allow},
            files={"file": ("case.pdf", sample(inline), "application/pdf")},
        )
    )["document_id"]


def job(store, document, kind="pdf"):
    with store.connection() as db:
        (row,) = db.execute("SELECT * FROM jobs WHERE target=? AND kind=?", (document, kind))
        return row


def actions(store, document):
    with store.connection() as db:
        return [r[0] for r in db.execute("SELECT action FROM audit WHERE target=? ORDER BY id", (document,))]


def upgrade(monkeypatch):
    monkeypatch.setattr(documents, "PDF_TEXT_VERSION", documents.PDF_TEXT_VERSION + 1)


def rebuild(worker, *, inline=False):
    assert worker.once()
    if not inline:
        assert worker.once(ocr=True)
    # Drain any wrongly scheduled external task before checking what was sent.
    while worker.once(ocr=True):
        pass
    assert not worker.once()


@pytest.mark.parametrize("inline", [False, True])
def test_restart_only_transcribes_during_first_upload_and_new_page_consent(lab, monkeypatch, inline):
    doc = upload(lab, inline=inline)
    url = lab.project + "/documents/" + doc
    first = 1 if inline else 2
    assert lab.worker.once() and lab.worker.once(ocr=True)
    assert lab.received == [first]
    rows = good(lab.client.get(url + "/evidence"))
    (old,) = [row for row in rows if row["text_source"] == "llm_ocr"]
    manual = good(
        lab.client.post(
            url + "/evidence",
            json={
                "page": 1,
                "section": "description",
                "label": "补录",
                "excerpt": "manualnote",
            },
        )
    )
    audit = ["document.import", "document.authorize_vision"]
    assert actions(lab.store, doc) == audit
    lab.worker.start()
    assert not lab.worker.once() and not lab.worker.once(ocr=True)
    upgrade(monkeypatch)
    lab.worker.start()
    rebuild(lab.worker, inline=inline)
    assert lab.received == [first]
    assert lab.local == ([] if inline else [[2], [2]])
    assert actions(lab.store, doc) == audit
    assert good(lab.client.get(lab.project + "/evidence/" + old["id"]))["superseded"]
    rows = good(lab.client.get(url + "/evidence"))
    assert manual["id"] in {row["id"] for row in rows}
    assert all(row["text_source"] != "llm_ocr" for row in rows)
    assert lab.client.get(url + "/original").content == sample(inline)
    assert lab.client.post(url + "/ai-read", json={"pages": [1]}).status_code == 403
    good(lab.client.post(url + "/ai-read", json={"pages": [1], "allow_external": True}))
    assert lab.worker.once(ocr=True)
    assert lab.received == [first, 1]
    assert actions(lab.store, doc) == [*audit, "document.ai_read"]
    lab.worker.start()
    assert not lab.worker.once() and not lab.worker.once(ocr=True)


@pytest.mark.parametrize("stage", ["pdf_queued", "pdf_running", "ocr_queued", "ocr_running", "done"])
def test_restore_and_repeated_start_do_not_regrant_interrupted_upload(lab, tmp_path, monkeypatch, stage):
    doc = upload(lab)
    if stage == "pdf_running":
        assert lab.worker._claim(False, False)
    elif stage.startswith("ocr") or stage == "done":
        assert lab.worker.once()
        if stage == "ocr_running":
            assert lab.worker._claim(True, False)
        elif stage == "done":
            assert lab.worker.once(ocr=True)
    expected = [2] if stage == "done" else []
    assert lab.received == expected
    archive = backup(lab.store, tmp_path / "archive.zip")
    upgrade(monkeypatch)
    for i in range(2):
        path = restore(tmp_path / f"restored-{i}", archive)
        app = create_app(path)
        with TestClient(app, headers=HEADERS):
            store, worker = app.state.store, app.state.worker
            with store.connection() as db:
                assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
            rebuild(worker)
            assert lab.received == expected
            assert job(store, doc, "pdf_ocr")["status"] == "done"
            assert decode(job(store, doc)["result"])["parser_version"] == documents.PDF_TEXT_VERSION
            assert store.original(doc).read_bytes() == sample()
            assert actions(store, doc) == ["document.import", "document.authorize_vision"]
            worker.start()
            assert not worker.once() and not worker.once(ocr=True)


@pytest.mark.parametrize("legacy", ["granted", "no_actor", "no_grant", "no_job"])
def test_direct_reindex_of_legacy_case_preserves_metadata_but_not_grants(lab, legacy):
    doc = upload(lab, allow=False)
    rebuild(lab.worker)
    payload = {"note": "keep", "user": lab.actor, "actor": lab.actor, "allow_external": True}
    if legacy == "no_actor":
        del payload["actor"]
    if legacy == "no_grant":
        payload = {"note": "keep"}
    with lab.store.connection(write=True) as db:
        if legacy == "no_job":
            db.execute("DELETE FROM jobs WHERE kind='pdf'")
        else:
            db.execute(
                """UPDATE jobs SET payload=?,result=json_remove(result,'$.parser_version')
                          WHERE kind='pdf'""",
                (encode(payload),),
            )
        documents.reindex_case_documents(db)
    queued = job(lab.store, doc)
    assert queued["status"] == "queued"
    rebuild(lab.worker)
    assert lab.received == []
    assert decode(queued["payload"]) == ({} if legacy == "no_job" else {"note": "keep"})
    assert decode(job(lab.store, doc, "pdf_ocr")["payload"]) == {}
    assert actions(lab.store, doc) == ["document.import"]


@pytest.mark.parametrize("running", [False, True])
def test_direct_reindex_expires_old_vision_only_for_that_document(lab, running):
    old = upload(lab, inline=True)
    assert lab.worker.once()
    if running:
        assert lab.worker._claim(True, False)
    other = upload(lab)
    assert lab.worker.once()
    with lab.store.connection(write=True) as db:
        db.execute(
            "UPDATE jobs SET result=json_set(result,'$.parser_version',0) WHERE kind='pdf' AND target=?",
            (old,),
        )
        documents.reindex_case_documents(db)
    rebuild(lab.worker, inline=True)
    assert lab.received == [2]
    assert job(lab.store, other, "pdf_ocr")["status"] == "done"
    interrupted = job(lab.store, old, "pdf_ai_ocr")
    assert interrupted["status"] == "failed"
    assert decode(interrupted["payload"]) == {"pages": [1]}
    assert lab.client.post(lab.project + "/jobs/" + interrupted["id"] + "/retry").status_code == 409


@pytest.mark.parametrize("kind", ["pdf", "pdf_ocr"])
def test_failed_job_retry_and_later_upgrade_are_local(lab, monkeypatch, kind):
    doc = upload(lab)

    def fail(*args, **kwargs):
        raise ValueError("synthetic interruption")

    with monkeypatch.context() as patch:
        if kind == "pdf_ocr":
            assert lab.worker.once()
        patch.setattr(work, "parse_document" if kind == "pdf" else "recognize_pages", fail)
        assert lab.worker.once(ocr=kind == "pdf_ocr")
    failed = job(lab.store, doc, kind)
    assert failed["status"] == "failed"
    with lab.store.connection(write=True) as db:
        db.execute(
            "UPDATE jobs SET payload=json_set(payload,'$.user',?) WHERE id=?", (lab.actor, failed["id"])
        )
    good(lab.client.post(lab.project + "/jobs/" + failed["id"] + "/retry"))
    if kind == "pdf":
        assert lab.worker.once()
    assert lab.worker.once(ocr=True)
    assert lab.received == []
    retried = job(lab.store, doc, kind)
    assert retried["status"] == "done"
    good(lab.client.post(lab.project + "/documents/" + doc + "/ocr"))
    assert lab.worker.once(ocr=True)
    upgrade(monkeypatch)
    lab.worker.start()
    rebuild(lab.worker)
    assert lab.received == []
    assert decode(retried["payload"]) == {}
    assert actions(lab.store, failed["id"]) == ["job.retry"]


@pytest.mark.parametrize("inline", [False, True])
def test_revoked_during_parse_cannot_be_copied_from_claim_snapshot(lab, monkeypatch, inline):
    doc = upload(lab, inline=inline)
    parse = work.parse_document

    def revoke(*args):
        result = parse(*args)
        with lab.store.connection(write=True) as db:
            revoke_pending(db, "synthetic restart")
        return result

    monkeypatch.setattr(work, "parse_document", revoke)
    rebuild(lab.worker, inline=inline)
    assert job(lab.store, doc)["status"] == "done"
    assert lab.received == []


def test_revoke_membership_during_render_stops_first_delivery(lab, monkeypatch):
    doc = upload(lab)
    assert lab.worker.once()

    def remove_member(path, pages, **kwargs):
        with lab.store.connection(write=True) as db:
            db.execute("DELETE FROM members WHERE user_id=?", (lab.actor,))
        return {p: p for p in pages}

    monkeypatch.setattr(pdf_vision, "render_pages", remove_member)
    assert lab.worker.once(ocr=True)
    assert lab.received == []
    assert job(lab.store, doc, "pdf_ocr")["status"] == "done"


def test_initial_local_success_cannot_grant_first_send_on_upgrade(lab, monkeypatch):
    doc = upload(lab)
    with monkeypatch.context() as patch:
        patch.setattr(work, "recognize_pages", lambda *_a, **_k: ({2: "Plain local description."}, []))
        rebuild(lab.worker)
    assert lab.received == []
    assert decode(job(lab.store, doc)["result"])["ocr_pages"] == [2]
    upgrade(monkeypatch)
    lab.worker.start()
    rebuild(lab.worker)
    assert lab.received == []
    assert decode(job(lab.store, doc)["result"])["pages_without_text"] == [2]


def test_upgrade_expires_pending_manual_read_until_reconfirmed(lab, monkeypatch):
    doc = upload(lab)
    rebuild(lab.worker)
    url = lab.project + "/documents/" + doc + "/ai-read"
    request = {"pages": [1], "allow_external": True}
    good(lab.client.post(url, json=request))
    upgrade(monkeypatch)
    lab.worker.start()
    rebuild(lab.worker)
    assert lab.received == [2]
    assert job(lab.store, doc, "pdf_ai_ocr")["status"] == "failed"
    good(lab.client.post(url, json=request))
    assert lab.worker.once(ocr=True)
    assert lab.received == [2, 1]
    assert actions(lab.store, doc).count("document.ai_read") == 2


def test_reindex_rollback_preserves_original_state_before_local_requeue(lab, monkeypatch):
    doc = upload(lab)
    assert lab.worker.once()
    before = [dict(job(lab.store, doc, kind)) for kind in ("pdf", "pdf_ocr")]
    upgrade(monkeypatch)
    with pytest.raises(RuntimeError, match="abort"):
        with lab.store.connection(write=True) as db:
            documents.reindex_case_documents(db)
            raise RuntimeError("abort")
    assert before == [dict(job(lab.store, doc, kind)) for kind in ("pdf", "pdf_ocr")]
    with lab.store.connection(write=True) as db:
        documents.reindex_case_documents(db)
    rebuild(lab.worker)
    assert lab.received == []


@pytest.mark.parametrize("inline", [True, False])
def test_late_result_cannot_use_replacement_job_after_direct_reindex(lab, monkeypatch, inline):
    doc = upload(lab, inline=inline)
    worker = lab.worker
    assert worker.once()
    row, payload, timing = worker._claim(True, False)
    old_result = worker._execute(row, payload, lambda *_: None, lambda: bool(authorized_user(lab.store, row)))
    assert lab.received == [1 if inline else 2]
    upgrade(monkeypatch)
    with lab.store.connection(write=True) as db:
        documents.reindex_case_documents(db)
    assert worker.once()
    if inline:
        good(
            lab.client.post(
                lab.project + "/documents/" + doc + "/ai-read", json={"pages": [1], "allow_external": True}
            )
        )
    current, params, timer = worker._claim(True, False)
    assert not authorized_user(lab.store, row)
    worker._complete(row, payload, timing, old_result)
    assert decode(job(lab.store, doc)["result"])["parser_version"] == documents.PDF_TEXT_VERSION
    output = worker._execute(
        current, params, lambda *_: None, lambda: bool(authorized_user(lab.store, current))
    )
    worker._complete(current, params, timer, output)
    assert lab.received == ([1, 1] if inline else [2])
    assert decode(job(lab.store, doc)["result"]).get("llm_ocr_pages", []) == ([1] if inline else [])


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("action", ["delete", "member", "reindex", "unrelated"])
def test_final_sdk_read_rechecks_concurrent_commit(lab, monkeypatch, inline, action):
    """Commit after reading the job, inside the final SDK handoff check."""
    doc = upload(lab, inline=inline)
    assert lab.worker.once()
    connection = lab.store.connection
    changes = []

    def change():
        if action == "delete":
            assert lab.client.delete(lab.project).status_code == 204
        else:
            with connection(write=True) as other:
                if action == "member":
                    other.execute("DELETE FROM members WHERE user_id=?", (lab.actor,))
                elif action == "reindex":
                    other.execute(
                        "UPDATE jobs SET result=json_set(result,'$.parser_version',0) WHERE kind='pdf'"
                    )
                    documents.reindex_case_documents(other)
                else:
                    other.execute("UPDATE projects SET name='unrelated'")
        changes.append(action)

    @contextmanager
    def intercepted(write=False):
        with connection(write=write) as db:
            if write or changes:
                yield db
                return

            class Reader:
                def execute(self, sql, *args):
                    cursor = db.execute(sql, *args)
                    if "FROM jobs" not in sql or changes:
                        return cursor
                    row = cursor.fetchone()
                    # Without WAL a concurrent writer must wait for the read transaction to end.
                    if not db.in_transaction or lab.store.journal == "wal":
                        change()
                    return SimpleNamespace(fetchone=lambda: row)

                def commit(self):
                    db.commit()
                    if not changes:
                        change()

            yield Reader()

    @contextmanager
    def environment(_):
        with monkeypatch.context() as patch:
            patch.setattr(lab.store, "connection", intercepted)
            yield {}

    def receive(*args, **kwargs):
        body = decode(kwargs["input"])
        page = body["images"][0]["data"]
        lab.received.append(page)
        text = encode({"text": f"Claim {page}. Synthetic vision transcription."})
        return SimpleNamespace(returncode=0, stdout=encode({"model": body["model"], "output": text}))

    monkeypatch.setattr(workbuddy_sdk, "complete", REAL_COMPLETE)
    monkeypatch.setattr(workbuddy_sdk, "available", lambda: True)
    monkeypatch.setattr(workbuddy_sdk, "api_keys", lambda: ["synthetic"])
    monkeypatch.setattr(workbuddy_sdk, "local_only", lambda: False)
    monkeypatch.setattr(workbuddy_sdk, "runner_environment", environment)
    monkeypatch.setattr(
        workbuddy_sdk,
        "subprocess",
        SimpleNamespace(run=receive, TimeoutExpired=workbuddy_sdk.subprocess.TimeoutExpired),
    )
    assert lab.worker.once(ocr=True)
    assert changes == [action]
    assert lab.received == ([1 if inline else 2] if action == "unrelated" else [])
    if action == "reindex":
        rebuild(lab.worker, inline=inline)
        assert lab.received == []
    if action == "delete":
        assert job(lab.store, doc, "pdf_ai_ocr" if inline else "pdf_ocr")["status"] == "cancelled"
    with connection() as db:
        count = db.execute("SELECT count(*) FROM evidence WHERE text_source='llm_ocr'").fetchone()[0]
        assert count == int(action == "unrelated")


@pytest.mark.parametrize("mode", ["auto", "inline", "manual", "stream"])
@pytest.mark.parametrize("action", ["member", "original", "before", "control"])
def test_pdf_publication_rechecks_consent_and_source(lab, monkeypatch, mode, action):
    if mode == "stream":
        writer = PdfWriter()
        writer.append(PdfReader(BytesIO(sample())))
        writer.add_blank_page(width=600, height=800)
        out = BytesIO()
        writer.write(out)
        doc = good(
            lab.client.post(
                lab.project + "/documents",
                data={"kind": "case", "title": "合成案例", "allow_external": True},
                files={"file": ("case.pdf", out.getvalue(), "application/pdf")},
            )
        )["document_id"]
        monkeypatch.setattr(documents, "prioritize_ocr_waves", lambda pages: [[2], [3]])
        monkeypatch.setattr(
            pdf_vision, "select_vision_pages", lambda *args, **kw: [2] if 2 in args[1] else []
        )
    else:
        doc = upload(lab, inline=mode == "inline", allow=mode != "manual")
    assert lab.worker.once()
    if mode == "manual":
        assert lab.worker.once(ocr=True)
        good(
            lab.client.post(
                lab.project + "/documents/" + doc + "/ai-read", json={"pages": [2], "allow_external": True}
            )
        )
    receive = workbuddy_sdk.complete
    path = lab.store.original(doc)

    def change(*args, **kwargs):
        result = receive(*args, **kwargs)
        if action == "original":
            path.write_bytes(pdf("Claim 1. Replaced original."))
        else:
            with lab.store.connection(write=True) as db:
                if action == "member":
                    db.execute("DELETE FROM members WHERE user_id=?", (lab.actor,))
                else:
                    db.execute("UPDATE projects SET name='unrelated'")
        return result

    monkeypatch.setattr(workbuddy_sdk, "complete", change)
    if action == "before":
        path.write_bytes(pdf("Claim 1. Different original."))
    assert lab.worker.once(ocr=True)
    page = 1 if mode == "inline" else 2
    assert lab.received == ([] if action == "before" else [page])
    with lab.store.connection() as db:
        count = db.execute("SELECT count(*) FROM evidence WHERE text_source='llm_ocr'").fetchone()[0]
    assert count == int(action == "control")
    parsed = decode(job(lab.store, doc)["result"])
    assert parsed.get("llm_ocr_pages", []) == ([page] if action == "control" else [])
    if action in ("member", "original"):
        kind = "pdf_ai_ocr" if mode in ("manual", "inline") else "pdf_ocr"
        assert job(lab.store, doc, kind)["status"] == "failed"


@pytest.mark.parametrize("reindex", [False, True])
def test_replaced_pdf_cannot_populate_another_uploads_index(lab, monkeypatch, reindex):
    doc = upload(lab, allow=False)
    if reindex:
        rebuild(lab.worker)
        upgrade(monkeypatch)
        with lab.store.connection(write=True) as db:
            documents.reindex_case_documents(db)
    lab.store.original(doc).write_bytes(pdf("Claim 1. Foreign replacement content."))
    assert lab.worker.once()
    assert not lab.received
    with lab.store.connection() as db:
        assert not db.execute("SELECT 1 FROM evidence WHERE excerpt LIKE '%Foreign replacement%'").fetchall()
    assert job(lab.store, doc)["status"] == "failed"


def test_pdf_render_reads_verified_copy_and_rechecks_before_send(lab, monkeypatch):
    doc = upload(lab)
    assert lab.worker.once()
    path = lab.store.original(doc)
    initial = path.read_bytes()
    rendered = []

    def replace(source, pages, **kwargs):
        path.write_bytes(pdf("Claim 1. Foreign replacement content."))
        rendered.append(source.read_bytes())
        return {page: page for page in pages}

    monkeypatch.setattr(pdf_vision, "render_pages", replace)
    assert lab.worker.once(ocr=True)
    assert rendered == [initial]
    assert not lab.received
    assert job(lab.store, doc, "pdf_ocr")["status"] == "failed"


@pytest.mark.parametrize("route", ["read", "reuse", "healthy"])
def test_pdf_original_is_bound_across_projects(lab, route):
    doc = upload(lab, allow=False)
    rebuild(lab.worker)
    expected = sample()
    path = lab.store.original(doc)
    if route != "healthy":
        path.write_bytes(pdf("Claim 1. Unrelated foreign PDF."))
    if route == "read":
        response = lab.client.get(lab.project + f"/documents/{doc}/original")
        assert response.status_code == 409
        return
    lab.store.add_user("second", PASSWORD)
    login(lab.client, "second")
    root = "/api/projects/" + good(lab.client.post("/api/projects", json={"name": "Second"}))["id"]
    saved = good(
        lab.client.post(
            root + "/documents",
            data={"kind": "case", "title": "Same input"},
            files={"file": ("same.pdf", expected, "application/pdf")},
        )
    )
    link = root + "/documents/" + saved["document_id"] + "/original"
    response = lab.client.get(link)
    assert response.status_code == 200
    assert response.content == expected
    assert bool(saved.get("reused")) == (route == "healthy")
    partial = lab.client.get(link, headers={"Range": "bytes=1-12"})
    assert partial.status_code == 206 and partial.content == expected[1:13]


@pytest.mark.parametrize("route", ["duplicate", "after_check", "link_swap"])
def test_pdf_reuse_keeps_the_verified_upload(lab, monkeypatch, route):
    from markush.documents import handlers

    doc = upload(lab, allow=False)
    rebuild(lab.worker)
    expected = sample()
    path = lab.store.original(doc)
    other = pdf("Claim 1. Wrong source content.")
    if route == "after_check":
        send = handlers.FileResponse.__call__

        async def change(response, *args, **kwargs):
            path.write_bytes(other)
            return await send(response, *args, **kwargs)

        monkeypatch.setattr(handlers.FileResponse, "__call__", change)
        response = lab.client.get(
            lab.project + f"/documents/{doc}/original", headers={"Range": "bytes=0-300"}
        )
        assert response.status_code == 206 and response.content == expected[:301]
        return
    if route == "duplicate":
        path.write_bytes(other)
        second = upload(lab, allow=False)
        assert second != doc
    else:
        link = handlers.os.link

        def swap(source, dest):
            path.write_bytes(other)
            link(source, dest)

        monkeypatch.setattr(handlers.os, "link", swap)
        lab.project = "/api/projects/" + good(lab.client.post("/api/projects", json={"name": "New"}))["id"]
        second = upload(lab, allow=False)
    assert lab.store.original(second).read_bytes() == expected
    assert not lab.received


@pytest.mark.parametrize("revoke", [False, True])
def test_original_download_rechecks_access_and_removes_snapshot(lab, monkeypatch, revoke):
    from markush.documents import handlers

    doc = upload(lab, allow=False)
    rebuild(lab.worker)
    copy = handlers.shutil.copyfile
    snapshots = []

    def copying(source, destination, **kwargs):
        copy(source, destination, **kwargs)
        snapshots.append(destination)
        if revoke:
            with lab.store.connection(write=True) as db:
                db.execute("DELETE FROM members WHERE user_id=?", (lab.actor,))

    monkeypatch.setattr(handlers.shutil, "copyfile", copying)
    response = lab.client.get(lab.project + f"/documents/{doc}/original")
    assert response.status_code == (404 if revoke else 200)
    assert len(snapshots) == 1 and not snapshots[0].parent.exists()
    assert lab.store.original(doc).read_bytes() == sample()


@pytest.mark.parametrize("active", ["queued", "running"])
def test_ai_read_busy_scope(lab, active):
    doc = upload(lab, allow=False)
    rebuild(lab.worker)
    path = lab.project + f"/documents/{doc}/ai-read"

    def request(page):
        return lab.client.post(path, json={"pages": [page], "allow_external": True})

    first = good(request(1))["job_id"]
    if active == "running":
        assert lab.worker._claim(True, False)
    assert good(request(1))["job_id"] == first
    assert request(2).status_code == 409
    lab.store.add_user("peer", PASSWORD)
    good(lab.client.put(lab.project + "/members", json={"username": "peer", "role": "editor"}))
    login(lab.client, "peer")
    assert request(1).status_code == 409
    assert decode(job(lab.store, doc, "pdf_ai_ocr")["payload"])["pages"] == [1]
    assert actions(lab.store, doc).count("document.ai_read") == 1
    if active == "queued":
        assert lab.worker.once(ocr=True)
        assert lab.received == [1]


def test_ai_read_requeue_has_no_stale_pages(lab, monkeypatch):
    doc = upload(lab, allow=False)
    rebuild(lab.worker)
    path = lab.project + f"/documents/{doc}/ai-read"
    for page in (1, 2):
        good(lab.client.post(path, json={"pages": [page], "allow_external": True}))
        assert job(lab.store, doc, "pdf_ai_ocr")["result"] is None
        if page == 2:
            monkeypatch.setattr(pdf_vision, "transcribe_pages", lambda *_a, **_kw: ({}, [2]))
        assert lab.worker.once(ocr=True)
        task = job(lab.store, doc, "pdf_ai_ocr")
        if page == 1:
            assert decode(task["result"])["llm_ocr_pages"] == [1]
        else:
            assert task["status"] == "failed" and task["result"] is None
            assert decode(job(lab.store, doc)["result"])["llm_ocr_pages"] == [1]
