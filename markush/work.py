import logging
import os
from collections import Counter
import re
import threading

from pypdf import PdfReader
from pypdf.errors import PyPdfError
from rdkit import Chem, rdBase

from . import pdf_vision, stage1_assist, workbuddy_sdk
from .candidate_comparison import assess_candidates, compare_demo
from .chemistry import coverage, decompose, identity, molecule, propose
from .contracts import Revision
from .linked_r_batch import CHAIN_AI_JOB, CHAIN_AI_SETTING, classify_chain_cuts, linked_r_chain
from .ocr import recognize_pages
from .pdf_quality import (PDF_TEXT_VERSION, graphics_and_hidden_text, has_inline_structure_gaps,
                          ocr_defect_count, text_language, usable_body)
from .progress import start_timing, update_timing
from .total_formula import ALIGNMENT_VERSION, checked_total_candidate, formula_metrics, propose_total_formula, same_formula
from .storage import add_evidence, decode, encode, enqueue, save_revision, uid

log = logging.getLogger(__name__)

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


def enqueue_total_formula(db, project, revision, records, groups, *, refresh=False, deep=False):
    key = f"total_formula:v{ALIGNMENT_VERSION}:{revision}"
    previous = db.execute("""SELECT id,status FROM jobs WHERE project_id=? AND target=? AND kind='total_formula'
                             AND request_key LIKE ? ORDER BY created DESC,rowid DESC LIMIT 1""",
                          (project, revision, key + "%")).fetchone()
    if previous and (not (refresh or deep) or previous["status"] in {"queued", "running"}):
        return previous["id"]
    request_key = key + ":" + uid() if previous else key
    return enqueue(db, project, "total_formula", revision,
                   {"records": records, "baseline": formula_metrics(groups), "deep": deep, "refresh": refresh,
                    "baseline_group": groups[0] if len(groups) == 1 else None}, request_key)


def verified_formula_for_input(db, job, records):
    """Reuse only this account's checked program formula for the exact same input."""
    previous = db.execute("""
        SELECT old_job.payload, old_job.result
        FROM revisions current_revision
        JOIN projects current_project ON current_project.id=current_revision.project_id
        JOIN batches current_batch ON current_batch.id=current_revision.batch_id
        JOIN projects old_project ON old_project.created_by=current_project.created_by
        JOIN batches old_batch ON old_batch.project_id=old_project.id AND old_batch.sha256=current_batch.sha256
        JOIN revisions old_revision ON old_revision.batch_id=old_batch.id AND old_revision.project_id=old_project.id
        JOIN jobs old_job ON old_job.target=old_revision.id AND old_job.project_id=old_project.id
        WHERE current_revision.id=? AND current_project.id=? AND current_project.created_by IS NOT NULL
          AND current_project.deleted_at IS NULL AND old_project.deleted_at IS NULL
          AND (current_project.id=old_project.id OR NOT EXISTS (
              SELECT 1 FROM members m WHERE m.project_id IN (current_project.id, old_project.id)
                  AND m.user_id<>current_project.created_by))
          AND old_job.kind='total_formula' AND old_job.status='done'
          AND json_extract(old_job.result,'$.status')='verified'
          AND json_extract(old_job.result,'$.alignment.status')='consistent'
          AND json_extract(old_job.result,'$.algorithm_version')=?
        ORDER BY old_job.created DESC, old_job.rowid DESC
    """, (job["target"], job["project_id"], ALIGNMENT_VERSION))
    for row in previous:
        if decode(row["payload"]).get("records") != records:
            continue
        result = decode(row["result"])
        alignment = result["alignment"]
        if alignment.get("review_ids") or alignment.get("unassessed_ids"):
            continue
        try:
            if result.get("kind") == "merged" or result.get("model_call"):
                continue
            if checked := checked_total_candidate(records, result["group"], alignment):
                # A single independently recomputed program drawing is safe to re-check.
                # Context, manual groups and resume maps never travel between projects.
                if result.get("kind") and result["kind"] != "merged":
                    checked["kind"] = result["kind"]
                return checked
        except (KeyError, ValueError, RuntimeError):
            continue
    return None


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


def parse_document(store, document, progress):
    reader = PdfReader(store.original(document), strict=False)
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
    return sections, {"pages": len(reader.pages), "sections": len(sections), "pages_without_text": empty,
                      "figure_pages": figures, "inline_figure_pages": inline_figures,
                      "embedded_ocr_pages": hidden_pages, "ocr_languages": ocr_languages,
                      "parser_version": PDF_TEXT_VERSION}


def reindex_case_documents(db):
    rows = db.execute("""SELECT d.id,d.project_id,j.id AS job_id
                         FROM documents d JOIN projects p ON p.id=d.project_id
                         LEFT JOIN jobs j ON j.project_id=d.project_id AND j.request_key='pdf:'||d.id
                         WHERE d.kind='case' AND d.status='ready' AND p.deleted_at IS NULL
                           AND COALESCE(json_extract(j.result,'$.parser_version'),0)<?
                           AND (j.status IS NULL OR j.status='done')""", (PDF_TEXT_VERSION,)).fetchall()
    for row in rows:
        if row["job_id"]:
            db.execute("UPDATE jobs SET status='queued',error=NULL,progress='等待更新原件索引' WHERE id=?",
                       (row["job_id"],))
        else:
            enqueue(db, row["project_id"], "pdf", row["id"], {}, "pdf:" + row["id"])
        db.execute("""UPDATE jobs SET status='done' WHERE project_id=? AND request_key=? AND status='queued'""",
                   (row["project_id"], "pdf-ocr:" + row["id"]))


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


def groups_for_claim(rules, claim):
    groups = rules["groups"]
    if claim.get("parent"):
        parent = next(item for item in rules["claims"] if item["id"] == claim["parent"])
        groups = groups_for_claim(rules, parent)
    restrictions = claim.get("combinations", {})
    return [{**group, "combinations": restrictions[group["name"]]} if group["name"] in restrictions else group
            for group in groups if claim.get("groups") is None or group["name"] in claim["groups"]]


def structure_delta(before, after):
    return {"added": sorted(after - before), "retained": sorted(after & before), "removed": sorted(before - after)}


def independent_expanded(result, changes):
    independent_ids = {claim["claim_id"] for claim in result["claim_ranges"] if not claim.get("parent")}
    return any(row["added"] for row in changes["claims"] if row["claim_id"] in independent_ids)


def range_comparison(before, after, records):
    before_total = set(before["generated_smiles"])
    after_total = set(after["generated_smiles"])
    previous = {item["claim_id"]: item for item in before["claim_ranges"]}
    current = {item["claim_id"]: item for item in after["claim_ranges"]}
    claims = []
    for item in after["claim_ranges"]:
        base = previous.get(item["claim_id"]) or previous.get(item["parent"]) or current.get(item["parent"])
        if "structures" not in item or (base and "structures" not in base):
            continue
        claims.append({"claim_id": item["claim_id"], "before_claim_id": base["claim_id"] if base else None,
                       "complete": item["complete"] and (not base or base["complete"]),
                       **structure_delta(set(base["structures"]) if base else set(), set(item["structures"]))})
    ids = {}
    for record in records:
        if not record["problems"]:
            ids.setdefault(record["key"], []).append(record["id"])
    return {"complete": before["complete"] and after["complete"], "input_ids": ids, "claims": claims,
            **structure_delta(before_total, after_total)}


def coverage_snapshot(db, project, revision, records):
    row = db.execute(
        "SELECT result FROM jobs WHERE project_id=? AND kind='coverage' AND target=? AND status='done'",
        (project, revision["id"]),
    ).fetchone()
    result = decode(row["result"]) if row else None
    from .stage1_validation import current_validation
    if result and ((revision["stage"] == 1 and not current_validation(result))
                   or any("structures" not in claim for claim in result["claim_ranges"])):
        return calculate(records, decode(revision["data"]), [], lambda _: None, alignment=result.get("alignment"))
    return result


def compare_prior(result, documents):
    if not documents:
        return []
    signatures = {}

    def stereo(smiles):
        if smiles not in signatures:
            mol = molecule(smiles)
            unspecified = any(site.specified == Chem.StereoSpecified.Unspecified for site in Chem.FindPotentialStereo(mol))
            Chem.RemoveStereochemistry(mol)
            signatures[smiles] = identity(mol), unspecified
        return signatures[smiles]

    comparisons = []
    for claim in result["claim_ranges"]:
        products = set(claim["structures"])
        connectivity = {}
        if any(item["smiles"] for document in documents for item in document["evidence"]):
            for key in sorted(products):
                graph, unspecified = stereo(key)
                connectivity.setdefault(graph, []).append((key, unspecified))
        for document in documents:
            confirmed = [item for item in document["evidence"] if item["smiles"]]
            matches, stereo_review = [], []
            for item in confirmed:
                smiles = item["smiles"]
                graph, unspecified = stereo(smiles)
                hit = {"evidence_id": item["id"], "page": item["page"], "label": item["label"], "smiles": smiles}
                if smiles in products and not unspecified:
                    matches.append(hit)
                ambiguous = [key for key, pending in connectivity.get(graph, []) if pending or unspecified]
                if ambiguous:
                    stereo_review.append({**hit, "possible_structures": ambiguous})
            reasons = []
            if not confirmed:
                reasons.append("尚无人工确认的具体结构。请核对原件并补录图式。")
            if any(not item["smiles"] for item in document["evidence"]):
                reasons.append("原件中的文字、通式及未录入结构仍需人工核查。")
            if document.get("pages_without_text"):
                reasons.append("部分原件页缺少文字，请按页核对图式。")
            if not claim["complete"]:
                reasons.append("该条款只完成部分结构核算。")
            if stereo_review:
                reasons.append("有连接相同且立体信息未指定的结构，需核对实际构型。")
            if confirmed and not products:
                reasons.append("该条款没有已枚举的结构。")
            status = ("structure_hit" if matches else "manual_required" if reasons
                      else "no_hit_in_confirmed_structures")
            comparisons.append({"claim_id": claim["claim_id"], "document_id": document["id"],
                                "title": document["title"], "publication": document.get("publication", ""),
                                "published": document.get("published", ""), "status": status,
                                "confirmed_structure_count": len({item["smiles"] for item in confirmed}),
                                "evidence_ids": [item["id"] for item in document["evidence"]],
                                "matches": matches, "stereo_review": stereo_review, "review_reasons": reasons})
    return comparisons


def calculate(records, rules, prior, progress, *, alignment=None):
    progress("逐编号回拼并核算范围")
    result = coverage(records, rules["groups"], rules["scope"])
    result["engine"] = f"RDKit {rdBase.rdkitVersion}"
    claim_results = {}
    claim_problems = []
    claim_blockers = []
    claim_ranges = []
    stage_one = rules.get("stage") == 1
    independent_products = set()
    for claim in rules["claims"]:
        groups = groups_for_claim(rules, claim)
        if groups == rules["groups"]:
            result_for_claim = result
        else:
            group_ids = {number for group in groups for number in group["assignments"]}
            inputs = [row for row in records if row["id"] in group_ids]
            result_for_claim = coverage(inputs, groups, rules["scope"])
        products = set(result_for_claim["generated_smiles"])
        claim_results[claim["id"]] = (products, result_for_claim["complete"])
        parent = claim.get("parent")
        complete = result_for_claim["complete"]
        relation = "independent" if not parent else "partial"
        outside = set()
        if stage_one:
            if not parent:
                independent_products.update(products)
            if not products or result_for_claim["issues"] or result_for_claim["truncated"]:
                claim_problems.append({"claim_id": claim["id"], "reason": "条款没有完整、可回拼的有限结构。"})
        if not parent and rules.get("stage") == 3 and not products:
            claim_blockers.append({"claim_id": claim["id"], "reason": "独立项没有有效的有限结构。"})
        if parent:
            parent_products, parent_complete = claim_results[parent]
            outside = products - parent_products
            if rules.get("stage") in (2, 3):
                if result_for_claim["issues"] or result_for_claim["truncated"]:
                    claim_blockers.append({"claim_id": claim["id"], "reason": "从属项的组合无法完整回拼。"})
                elif not products or outside:
                    claim_blockers.append({"claim_id": claim["id"], "reason":
                                           "从属项包含母项以外的结构。" if outside else "从属项的有限范围为空。"})
            if parent_complete and complete:
                if outside:
                    relation = "outside_parent"
                elif not products:
                    relation = "empty"
                elif products == parent_products:
                    relation = "equal"
                else:
                    relation = "subset"
            reasons = {
                "outside_parent": "从属项包含母项以外的结构。",
                "empty": "从属项的有限范围为空。",
                "equal": "从属项与母项范围相同，需补充限定。",
                "partial": "从属项与母项的范围关系待人工复核。",
            }
            if relation in reasons and (relation not in {"empty", "equal"} or rules.get("stage") in (2, 3)):
                claim_problems.append({"claim_id": claim["id"], "reason": reasons[relation]})
        claim_ranges.append({"claim_id": claim["id"], "parent": parent, "structure_count": len(products),
                             "listing_truncated": result_for_claim["truncated"],
                             "complete": complete, "relation": relation, "structures": sorted(products),
                             "outside_parent_smiles": sorted(outside),
                             "parent_excluded_smiles": sorted(parent_products - products) if parent else []})
    if stage_one and independent_products != set(result["generated_smiles"]):
        claim_problems.append({"claim_id": None, "reason": "独立项合计覆盖的结构与基础通式的结构集合不同。"})
    result["claim_ranges"] = claim_ranges
    result["claim_issues"] = claim_problems
    result["claim_blockers"] = claim_blockers
    if claim_problems:
        result["exact"] = False
    if stage_one:
        from .stage1_validation import validate_stage1

        progress("逐分子核对变量、片段来源与成文范围")
        if alignment is not None:
            result["alignment"] = alignment
        validate_stage1(records, rules, result, independent_products)
    result["prior_comparison"] = compare_prior(result, prior)
    return result


def active_chain_draft(db, task):
    return db.execute("""SELECT r.author,r.batch_id,r.data FROM projects p JOIN revisions r ON r.id=p.head_id
                         WHERE p.id=? AND r.id=? AND r.batch_id=p.batch_id AND p.deleted_at IS NULL
                           AND r.stage=1 AND r.reviewed_at IS NULL""", (task["project_id"], task["target"])).fetchone()


UPPER_LAYERING_JOB = "upper_layering"


def _pool_size(name, default, maximum=8):
    raw = os.environ.get(name, "").strip()
    if raw.isdigit():
        return max(1, min(maximum, int(raw)))
    return default


class _Signal:
    """Broadcast wake-up signal so multiple worker threads wake cleanly without races."""

    def __init__(self):
        self._cond = threading.Condition()
        self._generation = 0

    def snapshot(self):
        with self._cond:
            return self._generation

    def set(self):
        with self._cond:
            self._generation += 1
            self._cond.notify_all()

    def wait_next(self, seen, timeout=0.7):
        with self._cond:
            if self._generation == seen:
                self._cond.wait(timeout=timeout)
            return self._generation


class Worker:
    def __init__(self, store):
        self.store = store
        self.wake = _Signal()
        self.ocr_wake = _Signal()
        self.assist_wake = _Signal()
        self.stop = threading.Event()
        self.threads = []

    def start(self):
        self.stop.clear()
        with self.store.connection(write=True) as db:
            db.execute("""UPDATE jobs SET status='failed',error='服务已重启，可手动重新发起模型请求。',progress='任务中断'
                          WHERE status='running' AND kind IN (?,?,?)""",
                       (stage1_assist.JOB_KIND, CHAIN_AI_JOB, UPPER_LAYERING_JOB))
            if not (self.store.root / CHAIN_AI_SETTING).is_file():
                db.execute("""UPDATE jobs SET status='failed',error='自动归属已关闭。',progress='任务中断'
                              WHERE status='queued' AND kind=?""", (CHAIN_AI_JOB,))
            db.execute("UPDATE jobs SET status='queued',timing=NULL,progress='服务重启后重新排队' WHERE status='running'")
            reindex_case_documents(db)
            # Earlier automatic drafts treated an X position as open scope even when they listed only observed combinations.
            legacy_drafts = db.execute("""
                SELECT r.id,r.project_id,r.author,r.data,b.records
                FROM projects p JOIN revisions r ON r.id=p.head_id
                JOIN batches b ON b.id=r.batch_id AND b.id=p.batch_id
                WHERE p.deleted_at IS NULL AND r.stage=1 AND r.reviewed_at IS NULL
                  AND json_extract(r.data,'$.scope')='open'
                  AND EXISTS (SELECT 1 FROM audit a WHERE a.project_id=p.id AND a.target=r.id
                              AND a.action='revision.auto_save')
            """).fetchall()
            for draft in legacy_drafts:
                rules = decode(draft["data"])
                rules.update(scope="finite", parent_id=draft["id"])
                save_revision(db, draft["project_id"], draft["author"], rules, decode(draft["records"]), [],
                              "revision.auto_save")
        worker_count = _pool_size("MARKUSH_WORKERS", 2, 6)
        ocr_count = _pool_size("MARKUSH_OCR_WORKERS", 2, 4)
        ai_count = _pool_size("MARKUSH_AI_WORKERS", 4, 12)
        self.threads = [
            *(threading.Thread(target=self.run, args=(False, self.wake), daemon=True, name=f"markush-worker-{i}")
              for i in range(1, worker_count + 1)),
            *(threading.Thread(target=self.run, args=(True, self.ocr_wake), daemon=True, name=f"markush-ocr-{i}")
              for i in range(1, ocr_count + 1)),
            *(threading.Thread(target=self.run, args=(False, self.assist_wake, True), daemon=True, name=f"markush-ai-{i}")
              for i in range(1, ai_count + 1)),
        ]
        for thread in self.threads:
            thread.start()

    def shutdown(self):
        self.stop.set()
        self.wake.set()
        self.ocr_wake.set()
        self.assist_wake.set()
        for thread in self.threads:
            thread.join()

    def run(self, ocr, wake, assisted=False):
        seen = wake.snapshot()
        while not self.stop.is_set():
            try:
                if self.once(ocr, assisted):
                    seen = wake.snapshot()
                    continue
            except Exception:
                log.exception("后台任务调度失败")
            seen = wake.wait_next(seen, 0.7)

    def prepare_chain_proposal(self, task, payload, progress):
        if payload.get("allow_external") is not True:
            raise ValueError("未授权本次外部模型归属。")
        if not (self.store.root / CHAIN_AI_SETTING).is_file():
            raise ValueError("自动归属已关闭。")
        with self.store.connection() as db:
            source = active_chain_draft(db, task)
            if not source:
                return {"status": "stale", "assigned": 0}
            batch = db.execute("SELECT records FROM batches WHERE id=?", (source["batch_id"],)).fetchone()
            records = decode(batch["records"])
        rules = decode(source["data"])
        group = next(item for item in rules["groups"] if item["name"] == payload["group"])
        plan = classify_chain_cuts(group, records, linked_r_chain(molecule(group["core"])),
                                   progress=progress, background=True)
        return {**plan, "group": group["name"], "assigned": len(plan["assignments"]),
                "status": "ready" if plan["assignments"] else "unresolved"}

    def once(self, ocr=False, assisted=False):
        with self.store.connection(write=True) as db:
            row = db.execute("""SELECT * FROM jobs WHERE status='queued'
                                  AND (kind IN ('pdf_ocr','pdf_ai_ocr'))=?
                                  AND (kind IN (?,?,?))=?
                                ORDER BY EXISTS (
                                    SELECT 1 FROM jobs r
                                    WHERE r.project_id=jobs.project_id AND r.status='running'
                                      AND (r.kind IN ('pdf_ocr','pdf_ai_ocr'))=?
                                      AND (r.kind IN (?,?,?))=?
                                ), created, rowid LIMIT 1""",
                             (int(ocr), stage1_assist.JOB_KIND, CHAIN_AI_JOB, UPPER_LAYERING_JOB, int(assisted),
                              int(ocr), stage1_assist.JOB_KIND, CHAIN_AI_JOB, UPPER_LAYERING_JOB, int(assisted))).fetchone()
            if not row:
                return False
            payload = decode(row["payload"])
            timing = start_timing(db, row, payload)
            db.execute("UPDATE jobs SET status='running',progress='正在处理',timing=? WHERE id=?",
                       (encode(timing) if timing else None, row["id"]))
        job_id = row["id"]

        def progress(text, *, completed=None, total=None):
            update_timing(timing, text, completed, total)
            with self.store.connection(write=True) as db:
                db.execute("UPDATE jobs SET progress=?,timing=? WHERE id=? AND status='running'",
                           (text, encode(timing) if timing else None, job_id))

        try:
            sections = None
            scan = None
            vision_pages = set()
            replace_sources = None
            replace_pages = None
            if row["kind"] == "scaffolds":
                progress("正在提取通式与取代基")
                candidates = propose(payload["records"], progress=progress)
                if any(candidate.get("alternatives") for candidate in candidates):
                    progress("逐个核算候选的分子归属与成文范围")
                    assess_candidates(payload["records"], candidates, calculate)
                result = {"candidates": candidates}
                if payload.get("workspace_compare"):
                    from .workspace_design import compare_designs
                    try:
                        result["shelf"] = compare_designs(payload["records"], candidates, progress)
                    except (ValueError, RuntimeError, IndexError, OverflowError):
                        result["shelf"] = dict(limited=True, options=[], baseline=[],
                                               notes=["部分候选未能核算，保留初始分组。"])
                if payload.get("synthetic_demo"):
                    result["comparison"] = compare_demo(payload["records"], candidates, progress)
            elif row["kind"] == "total_formula":
                with self.store.connection() as db:
                    deep = payload.get("deep", False)
                    version = db.execute("SELECT data FROM revisions WHERE project_id=? AND id=?",
                                         (row["project_id"], row["target"])).fetchone()
                    rules = decode(version["data"]) if version else {}
                    prior = db.execute("""SELECT result FROM jobs WHERE project_id=? AND target=?
                        AND kind='total_formula' AND status='done' ORDER BY created DESC,rowid DESC LIMIT 1""",
                                       (row["project_id"], row["target"])).fetchone() if deep else None
                    result = None if deep or payload.get("refresh") else verified_formula_for_input(
                        db, row, payload["records"])
                limits = rules.get("write_combination_limits", False)
                if result:
                    from .formula_design import recheck_drawing
                    progress("重验相同输入的已核对通式", completed=2, total=3)
                    result = recheck_drawing(result, payload["records"], rules.get("groups", []), limits)
                if not result:
                    result = propose_total_formula(payload["records"], progress, groups=rules.get("groups", []),
                                                   limits=limits, deep=deep,
                                                   previous=decode(prior["result"]) if prior else None)
                result["baseline"] = payload["baseline"]
                if result["status"] == "verified" and (baseline_group := payload.get("baseline_group")):
                    result["equivalent"] = same_formula(baseline_group, result["group"])
            elif row["kind"] == stage1_assist.JOB_KIND:
                def authorized():
                    with self.store.connection() as db:
                        actor = payload.get("actor")
                        return bool(db.execute("""SELECT 1 FROM projects p
                            JOIN jobs j ON j.project_id=p.id AND j.id=? AND j.status='running'
                            WHERE p.id=? AND p.head_id=? AND p.batch_id=? AND p.deleted_at IS NULL
                            AND (? IS NULL OR EXISTS (SELECT 1 FROM users u WHERE u.id=? AND (u.admin OR
                                EXISTS (SELECT 1 FROM members m WHERE m.project_id=p.id AND m.user_id=u.id))))""",
                            (job_id, row["project_id"], row["target"], payload["batch_id"], actor, actor)).fetchone())

                if authorized():
                    if payload.get("refine"):
                        result = stage1_assist.refine(payload["records"], progress, instruction=payload["instruction"],
                                                      context={**payload.get("context", {}),
                                                               "existing": payload["existing_formulas"]},
                                                      before_send=authorized)
                    else:
                        result = stage1_assist.suggest(payload["records"], progress, before_send=authorized)
                    if not authorized():
                        result = {"status": "stale", "message": "当前基础稿已更新，请从当前版本发起。"}
                    elif result["status"] == "verified" and not result.get("designs") and any(
                        same_formula(group, result["group"]) for group in payload["existing_formulas"]
                    ):
                        result = {"status": "equivalent", "message": "模型给出的通式与已有方案等价。",
                                  "model_call": result.get("model_call")}
                else:
                    result = {"status": "stale", "message": "当前基础稿已更新，请从当前版本发起。"}
            elif row["kind"] == CHAIN_AI_JOB:
                result = self.prepare_chain_proposal(row, payload, progress)
            elif row["kind"] == UPPER_LAYERING_JOB:
                from fastapi import HTTPException
                from .review import execute_upper_layering
                try:
                    result = execute_upper_layering(
                        self.store, row["project_id"], row["target"], payload["user"],
                        model=payload.get("model"), progress=progress,
                    )
                except HTTPException as exc:
                    raise ValueError(str(exc.detail)) from None
            elif row["kind"] == "stage1_draw":
                from .stage1_drawing import catalog
                progress("按手绘通式逐条核对结构与切分候选")
                result = catalog(payload)
            elif row["kind"] in {"decompose", "decompose_selection"}:
                result = decompose(payload["records"], payload["core"], selected_ids=payload["input_ids"])
                if row["kind"] == "decompose_selection":
                    check = coverage(payload["records"], result["groups"])
                    result["coverage"] = {key: check[key] for key in ("exact", "verified_ids", "missing_ids", "extras")}
            elif row["kind"] == "coverage":
                result = calculate(payload["records"], payload["rules"], payload["prior"], progress,
                                   alignment=payload.get("alignment"))
            elif row["kind"] == "pdf":
                sections, result = parse_document(self.store, row["target"], progress)
            elif row["kind"] == "pdf_ocr":
                with self.store.connection() as db:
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
                vision_budget = (pdf_vision.auto_page_limit() if payload.get("allow_external") is True
                                 and pdf_vision.enabled() else 0)
                ocr_languages = dict(scan.get("ocr_languages") or {})
                streamed = len(waves) > 1
                for wave_index, wave in enumerate(waves):
                    if self.stop.is_set():
                        raise InterruptedError
                    label = "优先识别权利要求页" if streamed and wave_index == 0 else "本地 OCR"
                    progress(f"{label} {done_pages}/{total_pages} 页")
                    wave_langs = {str(p): ocr_languages[str(p)] for p in wave if str(p) in ocr_languages}
                    if not wave_langs and ocr_languages:
                        wave_langs = {str(p): ocr_languages[p] for p in wave if p in ocr_languages}
                    options = {"languages": wave_langs} if wave_langs else {}
                    recognized, failed = recognize_pages(
                        self.store.original(row["target"]), wave, progress, self.stop, **options,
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
                        if vision_targets:
                            progress(f"AI 精读关键页 0/{len(vision_targets)} 页")
                            vision_recognized, _ = pdf_vision.transcribe_pages(
                                self.store.original(row["target"]), vision_targets, progress, self.stop,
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
                        with self.store.connection(write=True) as db:
                            if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'", (job_id,)).fetchone():
                                return True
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
            elif row["kind"] == "pdf_ai_ocr":
                if payload.get("allow_external") is not True:
                    raise ValueError("原页外发未获授权，请明确同意后重新发起。")
                with self.store.connection() as db:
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
                try:
                    vision_recognized, failed = pdf_vision.transcribe_pages(
                        self.store.original(row["target"]), pages, progress, self.stop,
                        priority=workbuddy_sdk.PRIORITY_USER_JOB,
                    )
                except TypeError:
                    vision_recognized, failed = pdf_vision.transcribe_pages(
                        self.store.original(row["target"]), pages, progress, self.stop,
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
            else:
                raise ValueError("不支持的后台任务。")
            progress("正在保存基础草稿" if row["kind"] == "scaffolds" else "正在保存结果",
                     completed=11 if row["kind"] == "scaffolds" else None)
            with self.store.connection(write=True) as db:
                if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'", (job_id,)).fetchone():
                    return True
                if row["kind"] == CHAIN_AI_JOB and result["status"] == "ready" and not active_chain_draft(db, row):
                    result = {"status": "stale", "assigned": 0}
                if row["kind"] == "scaffolds" and payload.get("draft_author"):
                    project = db.execute("SELECT batch_id,head_id FROM projects WHERE id=?", (row["project_id"],)).fetchone()
                    groups = [group for item in result["candidates"] for group in item["groups"]]
                    if groups and project and project["batch_id"] == row["target"] and not project["head_id"]:
                        rules = Revision(batch_id=row["target"], stage=1, title="基础马库什权利要求草稿", groups=groups)
                        save_revision(db, row["project_id"], payload["draft_author"], rules.model_dump(),
                                      payload["records"], [], "revision.auto_save", auto_total=True)
                if (row["kind"] == "coverage" and payload.get("auto_total")
                        and result["exact"] and result["generated_count"] > 1):
                    rules = payload["rules"]
                    if rules["stage"] == 1 and db.execute(
                        """SELECT 1 FROM projects WHERE id=? AND head_id=? AND batch_id=? AND deleted_at IS NULL""",
                        (row["project_id"], row["target"], rules["batch_id"]),
                    ).fetchone():
                        enqueue_total_formula(db, row["project_id"], row["target"], payload["records"], rules["groups"])
                if sections is not None:
                    parsed = scan if ocr else result
                    if ocr:
                        if vision_pages:
                            replace_pdf_evidence(db, row["target"], vision_pages,
                                                 sources=("pdf", "ocr", "llm_ocr", "embedded_ocr"))
                        other_pages = (replace_pages or set()) - vision_pages
                        if other_pages:
                            replace_pdf_evidence(db, row["target"], other_pages, sources=replace_sources)
                    else:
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
                        db.execute("UPDATE jobs SET result=? WHERE id=?", (encode(scan), source["id"]))
                    elif parsed["pages_without_text"] or parsed["embedded_ocr_pages"]:
                        ocr_payload = {"allow_external": payload.get("allow_external") is True}
                        job = enqueue(db, row["project_id"], "pdf_ocr", row["target"], ocr_payload, "pdf-ocr:" + row["target"])
                        db.execute("UPDATE jobs SET status='queued',payload=?,result=NULL,error=NULL,progress='排队中' WHERE id=?",
                                   (encode(ocr_payload), job))
                    elif (parsed.get("inline_figure_pages") and payload.get("allow_external") is True
                          and pdf_vision.enabled() and pdf_vision.auto_page_limit() > 0):
                        ai_pages = parsed["inline_figure_pages"][:min(8, pdf_vision.auto_page_limit())]
                        ai_payload = {"pages": ai_pages, "allow_external": True}
                        job = enqueue(db, row["project_id"], "pdf_ai_ocr", row["target"], ai_payload,
                                      "pdf-ai-ocr:" + row["target"])
                        db.execute("UPDATE jobs SET status='queued',payload=?,result=NULL,error=NULL,progress='AI 精读排队中' WHERE id=?",
                                   (encode(ai_payload), job))
                update_timing(timing, "已完成", finished=True)
                db.execute("UPDATE jobs SET status='done',result=?,timing=?,error=NULL,progress='已完成' WHERE id=?",
                           (encode(result), encode(timing) if timing else None, job_id))
            if row["kind"] == "pdf" and (
                result["pages_without_text"] or result["embedded_ocr_pages"]
                or (result.get("inline_figure_pages") and payload.get("allow_external") is True and pdf_vision.enabled())
            ):
                self.ocr_wake.set()
        except Exception as exc:
            if ocr and self.stop.is_set() and isinstance(exc, InterruptedError):
                return True
            message = str(exc) if isinstance(exc, ValueError) else "任务处理失败，可复核输入后重试。"
            log.warning("任务 %s 失败 (%s)", job_id, type(exc).__name__)
            with self.store.connection(write=True) as db:
                if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'", (job_id,)).fetchone():
                    return True
                if row["kind"] == "pdf":
                    db.execute("""UPDATE documents SET status=CASE WHEN status='ready' THEN status ELSE 'failed' END,
                                  message=? WHERE id=?""", (message, row["target"]))
                update_timing(timing, "任务失败")
                db.execute("UPDATE jobs SET status='failed',error=?,timing=?,progress='任务失败' WHERE id=?",
                           (message, encode(timing) if timing else None, job_id))
        return True

