"""Shared job scheduler and transactional result publication."""
import logging
import os
import threading

from .documents import pdf_vision
from .agents import scaffold_assist as stage1_assist
from .chemistry import propose
from markush.substituents.drawing.diagnostics import DrawingResult
from markush.claims.coverage import (
    calculate, compare_prior, coverage_snapshot, groups_for_claim, independent_expanded, range_comparison,
    structure_delta,
)
from markush.jobs.consent import authorized_user, revoke_pending
from .linked_r_batch import CHAIN_AI_JOB
from markush.documents.ocr import recognize_pages
from markush.jobs.progress import start_timing, update_timing
from markush.formulas.total_formula import propose_total_formula
from .storage import decode, encode, revoke_inactive_drafts
from markush.jobs import drafts
from .jobs import structures as job_structures, documents as job_documents, models as job_models
from markush.jobs.documents import (
    CLAIM, EXAMPLE, MAX_PAGES, EXCERPT_LIMIT, evidence_chunks, page_sections, vision_replacements,
    parse_document, reindex_case_documents, replace_pdf_evidence, prioritize_ocr_waves,
    infer_document_language, DocumentResult,
)
from markush.jobs.models import active_chain_draft, UPPER_LAYERING_JOB
from markush.jobs.structures import save_first_groups, enqueue_total_formula, verified_formula_for_input


log = logging.getLogger(__name__)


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
        from markush.infrastructure.projections import ProjectionCache
        self.store = store
        self.fragment_books = ProjectionCache(entries=4)
        self.layering_gateway = None
        self.wake = _Signal()
        self.ocr_wake = _Signal()
        self.assist_wake = _Signal()
        self.stop = threading.Event()
        self.threads = []

    def start(self):
        self.stop.clear()
        with self.store.connection(write=True) as db:
            revoke_pending(db, "服务已重启，请重新确认模型请求。")
            db.execute("UPDATE jobs SET status='queued',timing=NULL,progress='服务重启后重新排队' WHERE status='running'")
            reindex_case_documents(db)
            revoke_inactive_drafts(db)
            db.execute("""UPDATE jobs SET payload=json_remove(payload,'$.synthetic_demo','$.demo_actor')
                          WHERE kind='scaffolds' AND status IN ('queued','failed')
                            AND json_valid(payload) AND json_extract(payload,'$.synthetic_demo')""")
            drafts.correct_auto_scope(db)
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
        return job_models.prepare_chain_proposal(self.store, task, payload, progress)

    def _claim(self, ocr, assisted):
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
                return None
            payload = decode(row["payload"])
            if row["kind"] == "scaffolds" and (payload.get("draft_author") or payload.get("demo_actor")):
                revoke_inactive_drafts(db, row["id"])
            timing = start_timing(db, row, payload)
            db.execute("UPDATE jobs SET status='running',progress='正在处理',timing=? WHERE id=?",
                       (encode(timing) if timing else None, row["id"]))
        return row, payload, timing

    def _execute(self, row, payload, progress, authorized):
        kind = row["kind"]
        if kind == "scaffolds":
            from markush.formulas.designs.runs import previous_run
            previous = previous_run(self.store, row, payload)
            return job_structures.scaffold_candidates(
                payload, progress, propose, calculate, previous=previous,
                allow_demo=lambda: drafts.allow_demo_comparison(self.store, row, payload))
        if kind == "total_formula":
            return job_structures.total_formula(self.store, row, payload, progress, propose_total_formula)
        if kind == stage1_assist.JOB_KIND:
            return job_models.assisted_formula(payload, progress, authorized)
        if kind == CHAIN_AI_JOB:
            return self.prepare_chain_proposal(row, payload, progress)
        if kind == UPPER_LAYERING_JOB:
            return job_models.upper_layering(self.store, row, payload, progress, authorized,
                                              gateway=self.layering_gateway)
        if kind == "pdf":
            sections, result = parse_document(self.store, row["target"], progress)
            digest = result.pop("source_sha256", None)
            return DocumentResult(result, sections, source_digest=digest)
        if kind in ("pdf_ocr", "pdf_ai_ocr"):
            return job_documents.read_verified_ocr(
                self.store, self.stop, row, payload, progress, authorized, recognize_pages
            )
        output = job_structures.local_job(kind, payload, progress, calculate)
        if isinstance(output, DrawingResult) and len(payload["records"]) >= 64:
            # Keep optional cold preparation out of both the HTTP request and
            # the publication transaction. A miss always uses the checked input.
            from markush.infrastructure.serialization import fingerprint
            from markush.substituents.fragments.choices import build_book
            result = output.result
            if any(len(g["sites"]) > 1 for g in result["_fragment_index"]["groups"]):
                progress("准备完整片段及可选切口")
                key = fingerprint(row["payload"] + ":" + encode(result))
                try:
                    self.fragment_books.read(row["project_id"], key, lambda: build_book(payload, result))
                except (ValueError, RuntimeError, KeyError, IndexError, TypeError, OverflowError):
                    logging.getLogger(__name__).warning("Fragment menu preparation failed, recomputing on demand")
        return output

    def _still_running(self, db, row):
        return db.execute(
            """SELECT 1 FROM jobs WHERE id=? AND status='running' AND (kind<>? OR payload=?)""",
            (row["id"], UPPER_LAYERING_JOB, row["payload"]),
        ).fetchone() is not None

    def _complete(self, row, payload, timing, output):
        job_id = row["id"]
        result = output.result if isinstance(output, (DocumentResult, DrawingResult)) else output
        with self.store.connection(write=True) as db:
            if not self._still_running(db, row):
                return
            if row["kind"] == CHAIN_AI_JOB and result["status"] == "ready" and not active_chain_draft(db, row):
                result = {"status": "stale", "assigned": 0}
            if row["kind"] == "scaffolds" and "comparison" in result and not drafts.demo_active(db, row, payload):
                result.pop("comparison")
            if isinstance(output, DocumentResult):
                job_documents.persist_document(self.store, db, row, payload, output)
            elif row["kind"] == "scaffolds" and payload.get("draft_author"):
                if not db.execute("""SELECT 1 FROM jobs WHERE id=? AND project_id=? AND kind='scaffolds'
                                      AND target=? AND request_key=? AND payload=?""",
                                  (job_id, row["project_id"], row["target"], row["request_key"], row["payload"])).fetchone():
                    return
                drafts.publish(db, row, payload, result)
            elif row["kind"] == UPPER_LAYERING_JOB:
                result = job_models.publish_upper_layering(db, output)
            else:
                job_structures.follow_up(db, row, payload, result)
            if isinstance(output, DrawingResult):
                db.execute("INSERT OR REPLACE INTO drawing_diagnostics(job_id,evidence) VALUES(?,?)",
                           (job_id, encode(output.diagnostics)))
            update_timing(timing, "已完成", finished=True)
            db.execute("UPDATE jobs SET status='done',result=?,timing=?,error=NULL,progress='已完成' WHERE id=?",
                       (encode(result), encode(timing) if timing else None, job_id))
        if row["kind"] == "pdf" and (
            result["pages_without_text"] or result["embedded_ocr_pages"]
            or (result.get("inline_figure_pages") and payload.get("allow_external") is True and pdf_vision.enabled())
        ):
            self.ocr_wake.set()

    def _fail(self, row, timing, exc):
        job_id = row["id"]
        message = str(exc) if isinstance(exc, ValueError) else "任务处理失败，可复核输入后重试。"
        log.warning("任务 %s 失败 (%s)", job_id, type(exc).__name__)
        with self.store.connection(write=True) as db:
            if not self._still_running(db, row):
                return
            if row["kind"] == "pdf":
                db.execute("""UPDATE documents SET status=CASE WHEN status='ready' THEN status ELSE 'failed' END,
                              message=? WHERE id=?""", (message, row["target"]))
            update_timing(timing, "任务失败")
            db.execute("UPDATE jobs SET status='failed',error=?,timing=?,progress='任务失败' WHERE id=?",
                       (message, encode(timing) if timing else None, job_id))

    def once(self, ocr=False, assisted=False):
        task = self._claim(ocr, assisted)
        if not task:
            return False
        row, payload, timing = task
        job_id = row["id"]

        def authorized():
            return bool(authorized_user(self.store, row))

        def progress(text, *, completed=None, total=None):
            update_timing(timing, text, completed, total)
            with self.store.connection(write=True) as db:
                db.execute(
                    """UPDATE jobs SET progress=?,timing=? WHERE id=? AND status='running'
                       AND (kind<>? OR payload=?)""",
                    (text, encode(timing) if timing else None, job_id, UPPER_LAYERING_JOB, row["payload"]),
                )

        try:
            output = self._execute(row, payload, progress, authorized)
            if output is None:  # A running OCR wave was cancelled.
                return True
            saving = "正在核对首稿委托" if payload.get("draft_author") else "正在保存候选预览"
            progress(saving if row["kind"] == "scaffolds" else "正在保存结果",
                     completed=11 if row["kind"] == "scaffolds" else None)
            self._complete(row, payload, timing, output)
        except Exception as exc:
            if not (ocr and self.stop.is_set() and isinstance(exc, InterruptedError)):
                self._fail(row, timing, exc)
        return True
