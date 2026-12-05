import io
from threading import Event

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from markush import ocr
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


def test_english_fallback_replaces_failed_page_and_keeps_native_ocr(monkeypatch):
    line = "Cycloalkyldiamine derivatives are disclosed as chemical compounds in the published reference patent"
    header = "level\tblock_num\tpar_num\tline_num\tconf\ttext\n"

    def tsv(confidence):
        return header + "\n".join(f"5\t1\t1\t1\t{confidence}\t{word}" for word in line.split())

    assert ocr.readable_tsv(tsv(90)) == line
    assert not ocr.readable_tsv(tsv(40))
    low_confidence_column = "\n".join(f"5\t2\t1\t1\t35\t{word}" for word in line.split())
    assert ocr.readable_tsv(tsv(90) + "\n" + low_confidence_column) == line
    assert not ocr.readable_tsv(header + "5\t1\t1\t1\t94\tC")

    def recognize(path, pages, progress, stop, *, languages):
        assert languages == {"2": "en-US", "3": "en-US"}
        return {1: "Windows OCR 中文条款"}, [2, 3]

    def render(path, pages, *, long_edge):
        assert pages == [2, 3] and long_edge == 3000
        return {2: "d29yZA==", 3: "bm9pc2U="}

    def run(args, *, input, **kwargs):
        assert args[1:3] == ["stdin", "stdout"]
        assert args[-5:] == ["-l", "eng", "--psm", "3", "tsv"]
        return type("Reply", (), {"stdout": tsv(90 if input == b"word" else 40).encode("utf-8")})()

    monkeypatch.setattr(ocr, "recognize_windows_pages", recognize)
    monkeypatch.setattr(ocr, "tesseract_program", lambda: "tesseract")
    monkeypatch.setattr(ocr, "tesseract_languages", lambda program: {"eng"})
    monkeypatch.setattr(ocr, "render_pages", render)
    monkeypatch.setattr(ocr.subprocess, "run", run)
    result, failed = ocr.recognize_pages("case.pdf", [1, 2, 3], lambda _: None, Event(),
                                         languages={"2": "en-US", "3": "en-US"})
    assert result == {1: "Windows OCR 中文条款", 2: line}
    assert failed == [3]


def test_finds_gutters_by_layout_and_ignores_continuous_single_column():
    for width, height, left_end, right_start in ((600, 800, 260, 288), (920, 1120, 438, 473)):
        image = Image.new("L", (width, height), 255)
        draw = ImageDraw.Draw(image)
        for top in range(height // 6, height * 3 // 4, 24):
            draw.rectangle((width // 8, top, left_end - 1, top + 6), fill=0)
            draw.rectangle((right_start, top, width * 7 // 8, top + 6), fill=0)
        found = ocr.column_divider(image)
        assert found and left_end <= found[0] < found[1] <= right_start
        for top in range(height // 6, height * 3 // 4, 24):
            draw.rectangle((width // 8, top, width * 7 // 8, top + 6), fill=0)
        assert ocr.column_divider(image) is None


def test_requires_multiple_lines_to_detect_column_mixing():
    tsv = "level\tblock_num\tpar_num\tline_num\tleft\twidth\ttext\n"
    rows = [f"5\t1\t1\t{line}\t{x}\t50\tCompound" for line in range(1, 4) for x in (110, 400)]
    assert ocr.merged_ocr_lines(tsv + "\n".join(rows), 260, 280)
    assert not ocr.merged_ocr_lines(tsv + "\n".join(rows[:4]), 260, 280)


def test_failed_column_crop_keeps_both_columns_from_full_page(monkeypatch):
    header = "level\tblock_num\tpar_num\tline_num\tleft\twidth\tconf\ttext\n"
    left = [f"5\t1\t1\t{line}\t100\t70\t90\tLeft compound {line}" for line in range(1, 4)]
    right = [f"5\t1\t1\t{line}\t390\t70\t90\tRight claim {line}" for line in range(1, 4)]
    full = header + "\n".join(row for pair in zip(left, right) for row in pair)
    right_claim = "A readable composition claim from the successful crop and with its original line order."
    accepted_right = header + "5\t1\t1\t1\t100\t200\t90\t" + right_claim
    results = iter([full, header, accepted_right])
    monkeypatch.setattr(ocr, "column_divider", lambda _: (260, 280))
    monkeypatch.setattr(ocr, "tesseract_tsv", lambda *args: next(results))
    with io.BytesIO() as stream:
        Image.new("L", (600, 800), 255).save(stream, "PNG")
        text = ocr.tesseract_page("tesseract", stream.getvalue(), "eng")

    columns = text.split("\n\n")
    assert columns == ["Left compound 1\nLeft compound 2\nLeft compound 3", right_claim]
