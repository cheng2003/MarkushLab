import io

from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from markush.app import create_app
from test_workflow import HEADERS, good, pdf


def test_ocr_retry_keeps_original_pages_manual_evidence_and_native_text(tmp_path, monkeypatch):
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(pdf("Claim 1. A native text claim."))))
    writer.add_blank_page(width=600, height=800)
    writer.add_blank_page(width=600, height=800)
    original = io.BytesIO()
    writer.write(original)
    raw = original.getvalue()
    attempts = []

    def recognize(path, pages, progress, stop):
        assert path.read_bytes() == raw
        attempts.append(pages)
        if len(attempts) == 1:
            raise ValueError("本机 OCR 语言包暂不可用。")
        if len(attempts) == 2:
            return {2: "Claim 2. A synthetic pyrimidine compound as the scanned keyword control."}, [3]
        return {}, []

    monkeypatch.setattr("markush.work.recognize_pages", recognize)
    app = create_app(tmp_path, run_worker=False, local_preview=True)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "扫描件验收"}))["id"]
        upload = good(client.post(project + "/documents", data={"kind": "case", "title": "合成扫描件"},
                                  files={"file": ("scan.pdf", raw, "application/pdf")}))
        document = project + "/documents/" + upload["document_id"]
        worker = app.state.worker
        assert worker.once()
        doc = good(client.get(project))["documents"][0]
        assert doc["status"] == "ready" and doc["ocr_status"] == "queued"
        assert doc["pages_without_text"] == [2, 3]
        native, = good(client.get(document + "/evidence"))
        assert native["page"] == 1 and native["text_source"] == "pdf"
        manual = good(client.post(document + "/evidence", json={
            "page": 3, "section": "figure", "label": "图式 3", "excerpt": "人工登记", "smiles": "CC",
        }))
        assert worker.once(ocr=True)
        doc = good(client.get(project))["documents"][0]
        assert doc["status"] == "ready" and doc["ocr_status"] == "failed" and doc["ocr_error"]

        retry = good(client.post(document + "/ocr"))
        assert good(client.post(document + "/ocr")) == retry
        assert worker.once(ocr=True)
        doc = good(client.get(project))["documents"][0]
        assert doc["pages_without_text"] == [3] and doc["ocr_page_count"] == doc["ocr_failed_page_count"] == 1
        hit, = good(client.get(project + "/evidence", params={"q": "pyrimidine"}))
        assert (hit["page"], hit["label"], hit["text_source"], hit["smiles"]) == (2, "权利要求 2", "ocr", None)

        assert good(client.post(document + "/ocr")) == retry
        assert worker.once(ocr=True)
        assert attempts == [[2, 3], [2, 3], [3]]
        rows = good(client.get(document + "/evidence"))
        assert [row["id"] for row in rows] == [native["id"], hit["id"], manual["id"]]
        assert rows[-1]["text_source"] == "manual" and rows[-1]["smiles"] == "CC"
        assert client.get(document + "/original").content == raw
