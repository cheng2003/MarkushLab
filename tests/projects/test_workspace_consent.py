"""Synthetic regression tests for explicit consent before external PDF vision."""
import io

from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from markush import pdf_vision
from markush.app import create_app
from markush.storage import decode
from tests.support.workflow import HEADERS, good, pdf


def _scan_pdf(marker="A"):
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(pdf(f"Claim 1. Synthetic compound {marker}."))))
    writer.add_blank_page(width=600, height=800)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def _job(client, app, project, raw, *, allow_external=None, title="合成材料", kind="case"):
    data = {"kind": kind, "title": title}
    if allow_external is not None:
        data["allow_external"] = str(allow_external).lower()
    uploaded = good(client.post(project + "/documents", data=data,
                                files={"file": (title + ".pdf", raw, "application/pdf")}))
    with app.state.store.connection() as db:
        job_id = uploaded.get("job_id")
        if not job_id:
            job_id = db.execute("SELECT id FROM jobs WHERE request_key=?",
                                ("pdf:" + uploaded["document_id"],)).fetchone()["id"]
        return decode(db.execute("SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone()["payload"])


def test_pdf_upload_consent_defaults_to_deny_and_explicit_true_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_vision, "enabled", lambda: True)
    app = create_app(tmp_path, run_worker=False, local_preview=True)
    raw = _scan_pdf()
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "合成同意默认拒绝"}))["id"]
        denied = _job(client, app, project, raw)
        assert denied.get("allow_external") is not True
        allowed = _job(client, app, project, _scan_pdf("B"), allow_external=True)
        assert allowed["allow_external"] is True


def test_legacy_ai_read_requires_explicit_allow_external(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_vision, "enabled", lambda: True)
    app = create_app(tmp_path, run_worker=False, local_preview=True)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "旧任务授权"}))["id"]
        upload = good(client.post(project + "/documents", data={"kind": "support", "title": "旧任务目标"},
                                  files={"file": ("support.pdf", _scan_pdf("C"), "application/pdf")}))
        document = project + "/documents/" + upload["document_id"]
        assert app.state.worker.once()
        monkeypatch.setattr("markush.work.recognize_pages", lambda *_args, **_kwargs: ({2: "Claim 2. Synthetic scan."}, []))
        assert app.state.worker.once(ocr=True)
        with app.state.store.connection(write=True) as db:
            from markush.storage import enqueue
            job = enqueue(db, project.rsplit("/", 1)[-1], "pdf_ai_ocr", upload["document_id"],
                          {"pages": [1]}, "legacy-ai-read:" + upload["document_id"])
        assert app.state.worker.once(ocr=True)
        with app.state.store.connection() as db:
            row = db.execute("SELECT payload FROM jobs WHERE id=?", (job,)).fetchone()
            assert decode(row["payload"]).get("allow_external") is not True
        denied = client.post(document + "/ai-read", json={"pages": [1]})
        assert denied.status_code == 403
        permitted = client.post(document + "/ai-read", json={"pages": [1], "allow_external": True})
        assert permitted.status_code == 202
        with app.state.store.connection() as db:
            row = db.execute("SELECT payload FROM jobs WHERE request_key=?", ("pdf-ai-ocr:" + upload["document_id"],)).fetchone()
            payload = decode(row["payload"])
            assert payload.pop("actor")
            assert payload == {"pages": [1], "allow_external": True}


def test_upload_flag_defaults_to_false_even_for_inline_figure_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_vision, "enabled", lambda: True)
    monkeypatch.setattr("markush.work.parse_document", lambda *_args, **_kwargs: ([], {
        "pages": 1, "pages_without_text": [], "embedded_ocr_pages": [], "inline_figure_pages": [1],
        "ocr_languages": {},
    }))
    app = create_app(tmp_path, run_worker=False, local_preview=True)
    calls = []
    monkeypatch.setattr(pdf_vision, "transcribe_pages", lambda *args, **kwargs: calls.append(args[1]) or ({1: "synthetic"}, []))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "插图默认不外发"}))["id"]
        # Exercise the actual upload payload and require it to be absent by default.
        _job(client, app, project, _scan_pdf("D"))
        assert app.state.worker.once()
        with app.state.store.connection() as db:
            queued = db.execute("SELECT kind,payload FROM jobs WHERE kind='pdf_ai_ocr'").fetchall()
        assert not queued
        assert calls == []
