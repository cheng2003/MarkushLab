import io
from threading import Event

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from markush import ocr, pdf_quality, pdf_vision, work
from markush.app import create_app
from tests.support.workflow import HEADERS, good, pdf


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


def test_pdf_quality_catches_mojibake_wrong_language_and_inline_gaps():
    assert not pdf_quality.usable_body("Ã©Â§Ã¨Â°Ã¼Â±Ã¶Ã¤Â¸Â­Ã¦Â–Â‡" * 4)
    assert not pdf_quality.usable_body("bcdfghjklmnpqrstvwxz " * 6)
    assert not pdf_quality.usable_body("!@#$%^&*()_+-=[]{}|;:',.<>?/~`" * 4)
    valid_iupac = "实施例40 5-[1-(2-甲基咪唑-1-基)乙基]-2-[(吡啶-2-基甲基)氨基]-1H-苯并[d]咪唑"
    assert pdf_quality.usable_body(valid_iupac) == valid_iupac
    assert pdf_quality.looks_like_wrong_language_ocr(
        "1. A compound of Formula I, or a pharmaceutically acceptable salt thereof ， wherein R 口 and RI 心 are selected.",
        "zh-Hans-CN",
    )
    assert not pdf_quality.looks_like_wrong_language_ocr(
        "1. A compound of Formula I, wherein R’ and R’’ are independently selected from C1-6 alkyl.",
        "en-US",
    )
    assert pdf_quality.has_inline_structure_gaps("在本发明的某些实施方案中，环D选自 、 、 或 。")
    assert pdf_quality.ocr_needs_vision_review("11. 一种药物组合物，包含权利要求凵 0 任意一项所述的化合物")
    assert pdf_quality.ocr_needs_vision_review("11. The compound of claims 1q0 wherein R is CI-6aIkyI")


def test_readable_tsv_drops_low_confidence_drawing_blocks_even_when_page_score_high():
    header = "level\tblock_num\tpar_num\tline_num\tconf\ttext\n"
    clean = "1. A compound of Formula I or a pharmaceutically acceptable salt thereof wherein R1 is fluoro."
    drawing = "Rt Sy N fe M-A Re-EL"
    rows = [f"5\t1\t1\t1\t94\t{w}" for w in clean.split()] + [f"5\t2\t1\t1\t38\t{w}" for w in drawing.split()]
    out = ocr.readable_tsv(header + "\n".join(rows))
    assert "A compound of Formula I" in out
    assert "Rt Sy" not in out


def test_hybrid_vision_polishes_ocr_and_supports_on_demand_ai_read(tmp_path, monkeypatch):
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(pdf("Claim 1. A native text claim."))))
    writer.add_blank_page(width=600, height=800)
    original = io.BytesIO()
    writer.write(original)
    raw = original.getvalue()

    monkeypatch.setattr(
        "markush.work.recognize_pages",
        lambda path, pages, progress, stop, **kw: ({2: "11. 一种药物组合物，包含权利要求凵 0 任意一项所述的化合物"}, []),
    )
    monkeypatch.setattr(pdf_vision, "enabled", lambda: True)
    vision_calls = []

    def fake_transcribe(path, pages, progress, stop, *, model=None, priority=None, before_send=None):
        assert before_send()
        vision_calls.append(list(pages))
        return {p: f"{1 if p == 1 else 11}. 一种药物组合物，包含权利要求1-10任意一项所述的化合物（第{p}页精读）。"
                for p in pages}, []

    monkeypatch.setattr(pdf_vision, "transcribe_pages", fake_transcribe)
    app = create_app(tmp_path, run_worker=False, local_preview=True)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000), headers=HEADERS) as client:
        project = "/api/projects/" + good(client.post("/api/projects", json={"name": "混合精读验收"}))["id"]
        upload = good(client.post(project + "/documents", data={"allow_external": True, "kind": "case", "title": "扫描案例"},
                                  files={"file": ("scan.pdf", raw, "application/pdf")}))
        document = project + "/documents/" + upload["document_id"]
        worker = app.state.worker
        assert worker.once()
        assert worker.once(ocr=True)
        assert vision_calls == [[2]]
        detail = good(client.get(project))
        assert detail["pdf_vision_available"] is True
        doc = detail["documents"][0]
        assert doc["llm_ocr_page_count"] == 1 and doc["pages_without_text"] == []
        rows = good(client.get(document + "/evidence"))
        p2 = next(r for r in rows if r["page"] == 2)
        assert p2["text_source"] == "llm_ocr" and "权利要求1-10" in p2["excerpt"]

        good(client.post(document + "/ai-read", json={"pages": [1], "allow_external": True}))
        assert worker.once(ocr=True)
        assert vision_calls == [[2], [1]]
        rows_after = good(client.get(document + "/evidence"))
        p1 = next(r for r in rows_after if r["page"] == 1)
        assert p1["text_source"] == "llm_ocr" and "第1页精读" in p1["excerpt"]

        monkeypatch.setattr(pdf_vision, "transcribe_pages", lambda *_args, **_kwargs: ({2: "12. A compound."}, []))
        good(client.post(document + "/ai-read", json={"pages": [2], "allow_external": True}))
        assert worker.once(ocr=True)
        material = good(client.get(project))["documents"][0]
        assert material["ai_ocr_status"] == "failed" and "保留原摘录" in material["ai_ocr_error"]
        assert next(r for r in good(client.get(document + "/evidence")) if r["page"] == 2)["id"] == p2["id"]


def test_visual_read_prioritizes_damaged_claims_and_keeps_known_numbers():
    fewer_defects = "1. A compound wherein R1 is C,_,alkyl."
    more_defects = "2. A compound wherein R1 is C,_,alkyl and R2 is C,_4alkyl.\n3. A compound of claim 2."
    corrected = "2. A compound wherein R1 and R2 are C1-4 alkyl.\n3. A compound of claim 2."
    original = {2: fewer_defects, 26: more_defects}
    assert pdf_vision.select_vision_pages(original, [], limit=1) == [26]
    assert work.vision_replacements(original, {26: corrected}) == {26: corrected}
    assert work.vision_replacements(original, {26: corrected.splitlines()[0]}) == {}
    assert work.vision_replacements({26: corrected}, {26: more_defects}) == {}


def test_ordinary_example_phrase_does_not_start_a_new_section():
    text = "example in the treatment of disease.\nExample as illustrated above.\nExample A-2: Preparation.\n实施例十一：合成。"
    assert [(section, label) for section, label, _ in work.page_sections(text)] == [
        ("description", "说明书"), ("example", "实施例 A-2"), ("example", "实施例 十一"),
    ]


def test_prioritize_ocr_waves_puts_claim_regions_first():
    assert work.prioritize_ocr_waves([1, 2, 3]) == [[1, 2, 3]]
    waves = work.prioritize_ocr_waves(list(range(1, 81)))
    assert waves[0] == list(range(1, 11)) + list(range(61, 81))
    flattened = [p for w in waves for p in w]
    assert sorted(flattened) == list(range(1, 81)) and len(flattened) == 80


def test_translated_chinese_patent_claims_are_classified_as_claims():
    text = (
        "1.式(I)的化合物：\n或其药学上可接受的盐，其中R1为烷基。\n"
        "2.权利要求1的化合物或其药学上可接受的盐，其中R1为甲基。\n"
        "19.药物组合物，其包含权利要求1-2中任一项的化合物。\n"
        "20.治疗需要治疗的对象的癌症的方法，其包括施用权利要求1的化合物。"
    )
    sections = [(section, label) for section, label, _ in work.page_sections(text)]
    assert sections == [
        ("claim", "权利要求 1"),
        ("claim", "权利要求 2"),
        ("claim", "权利要求 19"),
        ("claim", "权利要求 20"),
    ]
    assert pdf_vision.CLAIM_SIGNAL.search("1.式(I)的化合物：")
    assert pdf_vision.CLAIM_SIGNAL.search("2.权利要求1的化合物或其药学上可接受的盐")


def test_noisy_chemical_table_ocr_is_filtered_out():
    noisy = (
        "说 N N N 0 明 0 氯 $ ， 2 甲基环戊基卜 2-111-( 甲 基磺酰基啶 4 基基吡啶并卩适嘧 啶訂在酮 "
        "实施例 49 的对映异构体 H N M MH',CDClj) & 42 13 HZ„ 2 》 l) ， 4 £ 4 @， 莘 6 H7.„ H). "
        "N N N 0 环戊基氧代丞二氢吡啶并 《 2 ， 3 ． 嘧啶 ÷ 2 一基 ） 氨基卜斗甲基哌啶 丨 丶 丿 乛 凵 @ №"
    )
    clean = (
        "1. 一种式(I)化合物或其药学上可接受的盐，其中R1选自C1-C6烷基、C3-C8环烷基或3-10元杂环基，"
        "所述基团任选被一个或多个独立选自F、Cl、OH、CN和C1-C4烷氧基的取代基取代。"
    )
    assert pdf_quality.looks_like_noisy_ocr(noisy)
    assert ocr.ocr_body(noisy) == ""
    assert not pdf_quality.looks_like_noisy_ocr(clean)
    assert ocr.ocr_body(clean) == clean


