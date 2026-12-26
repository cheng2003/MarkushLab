"""Local PDF extraction, OCR waves and authorized page transcription."""
from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import dataclass, field
import re
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from markush.documents import pdf_vision
from markush.agents.providers import workbuddy_sdk
from markush.jobs.consent import authorized_user, local_document_payload, take_upload_consent
from markush.documents.pdf_quality import (
    PDF_TEXT_VERSION, graphics_and_hidden_text, has_inline_structure_gaps, ocr_defect_count,
    text_language, usable_body,
)
from markush.storage import add_evidence, decode, encode, enqueue


CLAIM = re.compile(
    r"(?im)(?:^|\n)[^\S\n]*(?:"
    r"(?:权\s*利\s*要\s*求|claim)\s*(\d+)(?=[.．、:：\s]|$)"
    r"|(\d{1,3})[.、．]\s*(?="
    r"一种|根据|如?权利要求\s*\d|式\s*[（(]|通式|药物组合物|组合物|化合物|"
    r"治疗.{0,12}(?:方法|用途)|制备.{0,12}方法|使用.{0,12}(?:方法|用途)|"
    r"a\b|an\b|the\b))"
)
EXAMPLE = re.compile(
    r"(?im)(?:^|\n)\s*(?:实\s*施\s*例|(?:preparative )?example)\s*"
    r"(\d+[A-Za-z0-9-]*|[一二三四五六七八九十]+|(?-i:[A-Z])(?:\d+[A-Za-z0-9-]*|-[A-Za-z0-9]+)?|(?-i:[IVXLCDM]+))"
    r"(?![A-Za-z0-9-])"
)
MAX_PAGES = 1200
EXCERPT_LIMIT = 12000


def evidence_chunks(section, label, text):
    text = text.strip()
    for index, start in enumerate(range(0, len(text), EXCERPT_LIMIT)):
        suffix = f" · 第 {index + 1} 段" if index else ""
        yield section, label + suffix, text[start:start + EXCERPT_LIMIT]


def page_sections(text):
    matches = sorted([(m.start(), "claim", next(x for x in m.groups() if x)) for m in CLAIM.finditer(text)] +
                     [(m.start(), "example", m.group(1)) for m in EXAMPLE.finditer(text)])
    if not matches:
        return list(evidence_chunks("description", "说明书", text))
    sections = list(evidence_chunks("description", "说明书", text[:matches[0][0]]))
    for index, (start, section, number) in enumerate(matches):
        end = matches[index + 1][0] if index + 1 < len(matches) else len(text)
        title = ("权利要求 " if section == "claim" else "实施例 ") + number
        sections.extend(evidence_chunks(section, title, text[start:end]))
    return sections


def vision_replacements(recognized, transcribed):
    """Keep existing OCR when a new read loses numbered claims or adds known defects."""
    replacements = {}
    for page, text in transcribed.items():
        previous = recognized.get(page, "")
        existing_claims = {int(match[1] or match[2]) for match in CLAIM.finditer(previous)}
        returned_claims = {int(match[1] or match[2]) for match in CLAIM.finditer(text)}
        if existing_claims - returned_claims or (previous and ocr_defect_count(text) > ocr_defect_count(previous)):
            continue
        replacements[page] = text
    return replacements


def _original(store, document, db, expected=None):
    source = db.execute("SELECT sha256 FROM documents WHERE id=?", (document,)).fetchone()
    try:
        data = store.original(document).read_bytes()
    except OSError:
        raise ValueError("PDF 原件无法读取，请核对材料。") from None
    digest = sha256(data).hexdigest()
    if not source or digest != source["sha256"] or (expected is not None and digest != expected):
        raise ValueError("PDF 原件与上传时不一致，请核对材料。")
    return data, digest


def _check_publication(store, db, row, digest, *, vision):
    _original(store, row["target"], db, digest)
    if vision and not authorized_user(store, row, connection=db):
        raise ValueError("精读授权已失效，未保存本次识别结果。")


def read_verified_ocr(store, stop, row, payload, progress, authorized, recognize_pages):
    with store.connection() as db:
        data, digest = _original(store, row["target"], db)

    def ready():
        with store.connection() as db:
            _original(store, row["target"], db, digest)
        return authorized()

    # Both local OCR and page rendering pass a path to a subprocess. Never
    # let them reopen a mutable original after checking the uploaded bytes.
    with TemporaryDirectory(prefix="markush-ocr-") as folder:
        source = Path(folder) / "verified.pdf"
        source.write_bytes(data)
        del data
        if row["kind"] == "pdf_ocr":
            output = read_ocr(store, stop, row, payload, progress, ready, recognize_pages, source, digest)
        else:
            output = read_vision(store, stop, row, payload, progress, ready, source)
        if output is not None:
            output.source_digest = digest
        return output


def parse_document(store, document, progress):
    with store.connection() as db:
        data, digest = _original(store, document, db)
    reader = PdfReader(BytesIO(data), strict=False)
    if reader.is_encrypted:
        raise ValueError("PDF 已加密。请上传可读的原件版本。")
    if not 1 <= len(reader.pages) <= MAX_PAGES:
        raise ValueError(f"PDF 必须有 1–{MAX_PAGES} 页。")
    sections = []
    empty = []
    figures = []
    inline_figures = []
    hidden_pages = []
    ocr_languages = {}
    language_counts = Counter()
    for index, page in enumerate(reader.pages, 1):
        if index % 10 == 1:
            progress(f"解析 PDF {index}/{len(reader.pages)} 页")
        try:
            text = usable_body((page.extract_text() or "").replace("\x00", "").strip())
            if not text:
                text = usable_body(page.extract_text(extraction_mode="layout") or "")
        except (PyPdfError, ValueError, RuntimeError, KeyError):
            text = ""
        try:
            graphics, hidden = graphics_and_hidden_text(page)
        except (PyPdfError, ValueError, RuntimeError, KeyError, AttributeError):
            graphics = hidden = False
        inline_gap = has_inline_structure_gaps(text)
        if inline_gap:
            inline_figures.append(index)
            graphics = True
        language = text_language(text)
        if language:
            language_counts[language] += 1
        if graphics:
            figures.append(index)
        if graphics and hidden:
            hidden_pages.append(index)
            if text:
                if language:
                    ocr_languages[index] = language
                sections.append((index, "figure", "原件页图", "本页带有 OCR 文字层，请结合页面图像核对。"))
        if not text:
            empty.append(index)
            if graphics:
                sections.append((index, "figure", "原件图页", "请查看该页原件中的图式或扫描正文。"))
            continue
        sections.extend((index, section, label, excerpt) for section, label, excerpt in page_sections(text) if excerpt)
    if len(language_counts) == 1:
        document_language = next(iter(language_counts))
        for page in set(empty) | set(hidden_pages):
            ocr_languages.setdefault(page, document_language)
    return sections, {"source_sha256": digest, "pages": len(reader.pages), "sections": len(sections), "pages_without_text": empty,
                      "figure_pages": figures, "inline_figure_pages": inline_figures,
                      "embedded_ocr_pages": hidden_pages, "ocr_languages": ocr_languages,
                      "parser_version": PDF_TEXT_VERSION}


def reindex_case_documents(db):
    rows = db.execute("""SELECT d.id,d.project_id,j.id AS job_id,j.payload
                         FROM documents d JOIN projects p ON p.id=d.project_id
                         LEFT JOIN jobs j ON j.project_id=d.project_id AND j.request_key='pdf:'||d.id
                         WHERE d.kind='case' AND d.status='ready' AND p.deleted_at IS NULL
                           AND COALESCE(json_extract(j.result,'$.parser_version'),0)<?
                           AND (j.status IS NULL OR j.status='done')""", (PDF_TEXT_VERSION,)).fetchall()
    for row in rows:
        if row["job_id"]:
            db.execute("UPDATE jobs SET status='queued',payload=?,error=NULL,progress='等待更新原件索引' WHERE id=?",
                       (local_document_payload(row["payload"]), row["job_id"]))
        else:
            enqueue(db, row["project_id"], "pdf", row["id"], {}, "pdf:" + row["id"])
        # Direct reindexing must also retire work from the previous scan.
        children = db.execute("""SELECT id,kind,status,payload FROM jobs WHERE project_id=? AND target=?
                                 AND kind IN ('pdf_ocr','pdf_ai_ocr') AND status IN ('queued','running')""",
                              (row["project_id"], row["id"])).fetchall()
        for child in children:
            local = local_document_payload(child["payload"])
            if child["status"] == "running":
                # An outstanding response still holds this id. Keep its history
                # but free the deduplication key so new work gets a different id.
                db.execute("UPDATE jobs SET request_key='interrupted:'||id WHERE id=?", (child["id"],))
            if child["kind"] == "pdf_ocr":
                db.execute("""UPDATE jobs SET status=CASE WHEN status='running' THEN 'cancelled' ELSE 'done' END,
                              payload=?,progress='等待新索引' WHERE id=?""", (local, child["id"]))
            else:
                db.execute("""UPDATE jobs SET status='failed',payload=?,progress='任务中断',
                              error='原件索引已更新，请重新确认精读。' WHERE id=?""", (local, child["id"]))


def replace_pdf_evidence(db, document, pages=None, *, sources=None):
    allowed = sources or ("embedded_ocr",) if pages is not None else ("pdf", "ocr", "llm_ocr", "embedded_ocr", "page_image")
    placeholders = ",".join("?" for _ in allowed)
    sql = f"UPDATE evidence SET superseded=1 WHERE document_id=? AND superseded=0 AND text_source IN ({placeholders})"
    params = [document, *allowed]
    if pages is not None:
        sql += " AND page IN (SELECT value FROM json_each(?))"
        params.append(encode(sorted(pages)))
    db.execute(sql, params)
    db.execute("""DELETE FROM evidence_search WHERE evidence_id IN
                  (SELECT id FROM evidence WHERE document_id=? AND superseded=1)""", (document,))


def prioritize_ocr_waves(pages, *, front=10, back=20, chunk=24):
    """Process patent claim regions (front + back pages) first, then stream middle pages."""
    ordered = sorted(dict.fromkeys(pages))
    if len(ordered) <= front + back + 5:
        return [ordered] if ordered else []
    priority = sorted(set(ordered[:front]) | set(ordered[-back:]))
    priority_set = set(priority)
    rest = [page for page in ordered if page not in priority_set]
    waves = [priority]
    for start in range(0, len(rest), chunk):
        waves.append(rest[start:start + chunk])
    return waves


def infer_document_language(recognized):
    counts = Counter()
    for text in recognized.values():
        if lang := text_language(text):
            counts[lang] += 1
    if len(counts) == 1:
        return next(iter(counts))
    if counts:
        top, count = counts.most_common(1)[0]
        if count / sum(counts.values()) >= 0.85:
            return top
    return None


@dataclass
class DocumentResult:
    result: dict
    sections: list | None
    scan: dict | None = None
    source_id: str | None = None
    vision_pages: set = field(default_factory=set)
    replace_pages: set | None = None
    replace_sources: tuple | None = None
    source_digest: str | None = None


def read_ocr(store, stop, row, payload, progress, authorized, recognize_pages, path, digest):
    job_id = row["id"]
    sections = replace_pages = replace_sources = None
    vision_pages = set()
    with store.connection() as db:
        source = db.execute(
            "SELECT id,result FROM jobs WHERE project_id=? AND request_key=? AND status='done'",
            (row["project_id"], "pdf:" + row["target"]),
        ).fetchone()
    scan = decode(source["result"])
    pages = sorted(set(scan["pages_without_text"]) | set(scan.get("embedded_ocr_pages", [])))
    waves = prioritize_ocr_waves(pages)
    total_pages = len(pages)
    done_pages = 0
    all_ocr_pages = set()
    all_vision_pages = set()
    all_failed = set()
    vision_budget = (pdf_vision.auto_page_limit() if authorized()
                     and pdf_vision.enabled() else 0)
    ocr_languages = dict(scan.get("ocr_languages") or {})
    streamed = len(waves) > 1
    for wave_index, wave in enumerate(waves):
        if stop.is_set():
            raise InterruptedError
        label = "优先识别权利要求页" if streamed and wave_index == 0 else "本地 OCR"
        progress(f"{label} {done_pages}/{total_pages} 页")
        wave_langs = {str(p): ocr_languages[str(p)] for p in wave if str(p) in ocr_languages}
        if not wave_langs and ocr_languages:
            wave_langs = {str(p): ocr_languages[p] for p in wave if p in ocr_languages}
        options = {"languages": wave_langs} if wave_langs else {}
        recognized, failed = recognize_pages(
            path, wave, progress, stop, **options,
        )
        if wave_index == 0 and not ocr_languages and recognized:
            if inferred := infer_document_language(recognized):
                for pending_page in pages:
                    ocr_languages.setdefault(str(pending_page), inferred)
                scan["ocr_languages"] = ocr_languages
        wave_vision = set()
        if vision_budget > 0:
            is_last_wave = wave_index == len(waves) - 1
            vision_targets = pdf_vision.select_vision_pages(
                recognized, failed,
                embedded_ocr_pages=[p for p in scan.get("embedded_ocr_pages", []) if p in wave],
                inline_figure_pages=scan.get("inline_figure_pages", []) if is_last_wave else (),
                limit=vision_budget,
                claims_only=streamed and not is_last_wave,
            )
            if vision_targets and authorized():
                progress(f"AI 精读关键页 0/{len(vision_targets)} 页")
                vision_recognized, _ = pdf_vision.transcribe_pages(
                    path, vision_targets, progress, stop, before_send=authorized,
                )
                vision_budget = max(0, vision_budget - len(vision_targets))
                vision_recognized = vision_replacements(recognized, vision_recognized)
                if vision_recognized:
                    wave_vision = set(vision_recognized)
                    recognized.update(vision_recognized)
                    failed = [p for p in failed if p not in wave_vision]
        done_pages += len(wave)
        all_ocr_pages.update(recognized.keys() - wave_vision)
        all_vision_pages.update(wave_vision)
        all_failed.update(failed)
        wave_sections = [(page, section, title, excerpt)
                         for page, text in recognized.items()
                         for section, title, excerpt in page_sections(text)]
        scan["ocr_pages"] = sorted((set(scan.get("ocr_pages", [])) | recognized.keys()) - wave_vision)
        scan["llm_ocr_pages"] = sorted(set(scan.get("llm_ocr_pages", [])) | wave_vision)
        scan["pages_without_text"] = [page for page in scan["pages_without_text"] if page not in recognized]
        scan["embedded_ocr_pages"] = [page for page in scan.get("embedded_ocr_pages", []) if page not in recognized]
        scan["sections"] += len(wave_sections)
        if streamed:
            with store.connection(write=True) as db:
                if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'", (job_id,)).fetchone():
                    return None
                _check_publication(store, db, row, digest, vision=bool(wave_vision))
                if wave_vision:
                    replace_pdf_evidence(db, row["target"], wave_vision,
                                         sources=("pdf", "ocr", "llm_ocr", "embedded_ocr"))
                non_vision = set(recognized) - wave_vision
                if non_vision:
                    replace_pdf_evidence(db, row["target"], non_vision,
                                         sources=("embedded_ocr", "ocr", "llm_ocr"))
                for page, section, title, excerpt in wave_sections:
                    add_evidence(db, row["target"], page, section, title, excerpt,
                                 text_source="llm_ocr" if page in wave_vision else "ocr")
                message = "部分页面需要人工录入证据。" if scan["pages_without_text"] else ""
                db.execute("UPDATE documents SET status='ready',pages=?,message=? WHERE id=?",
                           (scan["pages"], message, row["target"]))
                db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(scan), source["id"]))
        else:
            sections = wave_sections
            vision_pages = wave_vision
            replace_pages = set(recognized)
            replace_sources = ("embedded_ocr", "ocr", "llm_ocr")
    result = {"ocr_pages": sorted(all_ocr_pages - all_vision_pages),
              "llm_ocr_pages": sorted(all_vision_pages),
              "failed_pages": sorted(all_failed - all_ocr_pages - all_vision_pages)}
    return DocumentResult(result, sections, scan, source["id"], vision_pages, replace_pages, replace_sources)


def read_vision(store, stop, row, payload, progress, authorized, path):
    if not authorized():
        raise ValueError("原页外发未获授权，请明确同意后重新发起。")
    with store.connection() as db:
        source = db.execute(
            "SELECT id,result FROM jobs WHERE project_id=? AND request_key=? AND status='done'",
            (row["project_id"], "pdf:" + row["target"]),
        ).fetchone()
        existing = db.execute(
            """SELECT page, excerpt FROM evidence WHERE document_id=? AND superseded=0
               AND text_source IN ('pdf','ocr','llm_ocr','embedded_ocr') ORDER BY page,rowid""",
            (row["target"],),
        ).fetchall()
    scan = decode(source["result"])
    by_page = {}
    for item in existing:
        by_page[item["page"]] = (by_page.get(item["page"], "") + "\n" + item["excerpt"]).strip()
    requested = payload.get("pages")
    if requested:
        pages = sorted({int(p) for p in requested if 1 <= int(p) <= scan["pages"]})[:pdf_vision.MAX_MANUAL_PAGES]
    else:
        pages = pdf_vision.select_vision_pages(
            by_page, scan.get("pages_without_text", []),
            embedded_ocr_pages=scan.get("embedded_ocr_pages", []),
            inline_figure_pages=scan.get("inline_figure_pages", []),
            limit=pdf_vision.MAX_MANUAL_PAGES,
        )
        if not pages:
            pages = sorted(set(scan.get("pages_without_text", [])) | set(scan.get("embedded_ocr_pages", [])))[:pdf_vision.MAX_MANUAL_PAGES]
    if not pages:
        raise ValueError("该材料没有需要 AI 精读的页面。")
    if not pdf_vision.enabled():
        raise ValueError("WorkBuddy 视觉模型尚未配置，无法执行 AI 原页精读。")
    progress(f"AI 精读原页 0/{len(pages)} 页")
    vision_recognized, failed = pdf_vision.transcribe_pages(
        path, pages, progress, stop,
        priority=workbuddy_sdk.PRIORITY_USER_JOB, before_send=authorized,
    )
    if not vision_recognized and failed:
        raise ValueError("AI 原页精读未能完成，请检查 WorkBuddy 配置或稍后重试。")
    replacements = vision_replacements(by_page, vision_recognized)
    retained = sorted(set(vision_recognized) - replacements.keys())
    if retained and not replacements:
        raise ValueError("精读结果遗漏已有权利要求或增加了识别疑点，已保留原摘录。")
    vision_recognized = replacements
    vision_pages = set(vision_recognized)
    sections = [(page, section, label, excerpt)
                for page, text in vision_recognized.items()
                for section, label, excerpt in page_sections(text)]
    scan["llm_ocr_pages"] = sorted(set(scan.get("llm_ocr_pages", [])) | vision_pages)
    scan["ocr_pages"] = [page for page in scan.get("ocr_pages", []) if page not in vision_pages]
    scan["pages_without_text"] = [page for page in scan["pages_without_text"] if page not in vision_pages]
    scan["embedded_ocr_pages"] = [page for page in scan.get("embedded_ocr_pages", []) if page not in vision_pages]
    scan["sections"] += len(sections)
    replace_pages = vision_pages
    replace_sources = ("pdf", "ocr", "llm_ocr", "embedded_ocr")
    result = {"llm_ocr_pages": sorted(vision_pages), "failed_pages": sorted(failed)}
    if retained:
        result["retained_pages"] = retained
    return DocumentResult(result, sections, scan, source["id"], vision_pages, replace_pages, replace_sources)


def persist_document(store, db, row, payload, document):
    """Apply the last wave under the worker's running-job check and transaction."""
    _check_publication(store, db, row, document.source_digest,
                       vision=bool(document.result.get("llm_ocr_pages")) or row["kind"] == "pdf_ai_ocr")
    sections = document.sections
    if sections is None:
        return
    scan, result = document.scan, document.result
    ocr = document.source_id is not None
    vision_pages = document.vision_pages
    replace_pages, replace_sources = document.replace_pages, document.replace_sources
    parsed = scan if ocr else result
    if ocr:
        if vision_pages:
            replace_pdf_evidence(db, row["target"], vision_pages,
                                 sources=("pdf", "ocr", "llm_ocr", "embedded_ocr"))
        other_pages = (replace_pages or set()) - vision_pages
        if other_pages:
            replace_pdf_evidence(db, row["target"], other_pages, sources=replace_sources)
    else:
        upload_consent = take_upload_consent(db, row, payload)
        replace_pdf_evidence(db, row["target"])
    for page, section, label, excerpt in sections:
        text_source = (
            "llm_ocr" if page in vision_pages else
            "ocr" if ocr else
            "page_image" if section == "figure" else
            "embedded_ocr" if page in parsed.get("embedded_ocr_pages", ()) else "pdf"
        )
        add_evidence(db, row["target"], page, section, label, excerpt,
                     text_source=text_source)
    message = "部分页面需要人工录入证据。" if parsed["pages_without_text"] else ""
    db.execute("UPDATE documents SET status='ready',pages=?,message=? WHERE id=?",
               (parsed["pages"], message, row["target"]))
    if ocr:
        db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(scan), document.source_id))
    elif parsed["pages_without_text"] or parsed["embedded_ocr_pages"]:
        job = enqueue(db, row["project_id"], "pdf_ocr", row["target"], upload_consent, "pdf-ocr:" + row["target"])
        db.execute("UPDATE jobs SET status='queued',payload=?,result=NULL,error=NULL,progress='排队中' WHERE id=?",
                   (encode(upload_consent), job))
    elif (parsed.get("inline_figure_pages") and upload_consent
          and pdf_vision.enabled() and pdf_vision.auto_page_limit() > 0):
        ai_pages = parsed["inline_figure_pages"][:min(8, pdf_vision.auto_page_limit())]
        ai_payload = {"pages": ai_pages, **upload_consent}
        job = enqueue(db, row["project_id"], "pdf_ai_ocr", row["target"], ai_payload,
                      "pdf-ai-ocr:" + row["target"])
        db.execute("UPDATE jobs SET status='queued',payload=?,result=NULL,error=NULL,progress='AI 精读排队中' WHERE id=?",
                   (encode(ai_payload), job))
