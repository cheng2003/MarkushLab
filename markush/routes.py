import logging
import os
from functools import lru_cache
from copy import deepcopy
from dataclasses import replace
from time import monotonic, perf_counter
from pathlib import Path

from anyio import from_thread
from fastapi import Depends, File, HTTPException, Request, Response, UploadFile

from . import contracts as c
from .core_edit import plan_edit, prepare_form_changes
from . import layering_models
from . import pdf_vision
from . import stage1_assist
from . import stage1_drawing, scope_progress
from . import workbuddy_sdk
from .assignment_trace import input_assignment_trace
from .candidate_comparison import DEMO_CSV
from .chemdraw import EditableFigures, word_available
from .chemistry import (atom_variable_count, atom_variable_positions, coverage, draft_attachment_atoms, import_csv, molecule,
                        normalize_markush_smiles, rebuild, validate_draft_structure)
from .deepseek_layering import available as deepseek_available
from .export import (DraftRenderingError, claim_content, draft_docx, stage1_claim_body, stage1_draft,
                     structure_references)
from .fragment_split import preview_fragment_split, prune_group_sub_definitions, replace_sub_definition_structure
from .linked_r_batch import (
    CHAIN_AI_JOB,
    CHAIN_AI_SETTING,
    ai_split_linked_r,
    apply_position_split,
    apply_review_cut,
    batch_split,
    chain_review_summary,
    chain_split_plan,
    classify_chain_cuts,
    linked_r_chain,
    linked_r_graph,
    matches_before_chain_extension,
    pending_terminal_hydrogen_paths,
    preview_similar_chain_cuts,
    remerge_linked_r_assignments,
    suggest_chain_cuts,
    summarize_applied_chain_cuts,
)
from .linked_r_graph import graph_split_plan
from .stage1_changes import edit_alignment, normalize_evidence, summarize_change
from .stage1_commit import Source, Stage1Commits, completed_coverage, fingerprint
from .stage1_decisions import decision_options, decisions_for
from .stage1_lineage import trace_sources
from .managed_agents import available as workbuddy_api_available
from .shared_layout import absorb_fixed_structures
from .spreadsheet import import_xlsx
from .stage1_assessments import Stage1Assessments
from .stage1_validation import (RENDER_VERSION, VERSION as VALIDATION_VERSION, clean_stage1, consistent_reference,
                                current_validation)
from .storage import LOCAL_PREVIEW_USER, audit, decode, digest, encode, enqueue, now, reusable_guidance, save_revision, uid
from .total_formula import ALIGNMENT_VERSION
from .upper_layering import option_values


def missing():
    raise HTTPException(404, "记录不存在或当前账号无权访问。")


def update_group_fragment_references(group, claims, replacements):
    found = False

    def replace(combo):
        nonlocal found
        found = found or any(part in replacements for part in combo)
        return [replacements.get(part, part) for part in combo]

    group["assignments"] = {identifier: replace(combo) for identifier, combo in group["assignments"].items()}
    if group["combinations"] is not None:
        group["combinations"] = [replace(combo) for combo in group["combinations"]]
    for claim in claims:
        combinations = claim.get("combinations", {})
        if group["name"] in combinations:
            combinations[group["name"]] = [replace(combo) for combo in combinations[group["name"]]]
    if found:
        prune_group_sub_definitions(group)
    return found


def access(db, project, user, review=False):
    row = db.execute("""SELECT p.*,m.role FROM projects p LEFT JOIN members m ON m.project_id=p.id AND m.user_id=?
                        WHERE p.id=? AND p.deleted_at IS NULL""", (user["id"], project)).fetchone()
    if not row or (not user["admin"] and not row["role"]):
        missing()
    if review and not (user["admin"] or row["role"] == "reviewer"):
        raise HTTPException(403, "此操作需要项目审核权限。")
    return row


def scoped(db, table, project, identifier):
    row = db.execute(f"SELECT * FROM {table} WHERE project_id=? AND id=?", (project, identifier)).fetchone()
    if not row:
        missing()
    return row


def job_view(row, full=True):
    return {**{key: row[key] for key in ("id", "kind", "status", "target", "progress", "error", "created")},
            "timing": {key: value for key, value in (decode(row["timing"]) or {}).items() if key != "workload"} or None,
            "result": decode(row["result"]) if full else None}


@lru_cache(maxsize=64)
def _cached_stage1_preview(serialized_rules, inherit):
    return stage1_preview(decode(serialized_rules), inherit=inherit)


def stage1_preview(rules, *, inherit=False):
    draft = stage1_draft(rules)
    content = stage1_claim_body(rules, draft, inherit=inherit)
    draft.update({key: content[key] for key in ("body", "fragments", "sub_definitions", "text_audit")})
    if rules["stage"] == 1:
        draft["structure_review"] = {
            "groups": [(draft["structures"][group["name"]]["label"], "、".join(group["assignments"]) or "无", group["core"])
                       for group in rules["groups"]],
            "inputs": content["inputs"],
            "mappings": content["mappings"],
        }
    return draft


def validation_summary(result):
    """Keep per-atom data in the job snapshot; expose only compact abnormal row summaries."""
    validation = result["validation"]
    summary = {key: value for key, value in validation.items() if key != "rows"}
    abnormal_rows = []
    for row in validation.get("rows", ()):
        abnormal = [
            {"group": assignment["group"], "status": assignment["status"],
             **({"reason": assignment["reason"]} if assignment.get("reason") else {})}
            for assignment in row.get("assignments", ())
            if assignment.get("status") != "rebuilt"
        ]
        if row.get("status") != "rebuilt" or abnormal:
            abnormal_rows.append({
                "line": row.get("line"),
                "id": row.get("id"),
                "status": row.get("status"),
                "assignments": abnormal,
            })
    if abnormal_rows:
        summary["abnormal_rows"] = abnormal_rows
    return summary


def grouping_check(result):
    return {"exact": result["exact"], "verified_ids": result["verified_ids"],
            "draft_scope": result["draft_scope"], "validation": validation_summary(result)}


def group_has_variables(group):
    return bool(group.get("x_sites") or group.get("x1") or "[*:" in (group.get("core") or ""))


def revision_scheme(rules):
    explicit = rules.get("scheme")
    if explicit in {"unique", "grouped"}:
        return explicit
    if rules.get("title") == "唯一通式草稿":
        return "unique"
    return "grouped"


def stage1_scheme_tracks(db, project, batch_id, current_row):
    rows = db.execute("""
        SELECT id, data, reviewed_at
        FROM revisions
        WHERE project_id=? AND batch_id=? AND stage=1
        ORDER BY created DESC, rowid DESC
    """, (project, batch_id)).fetchall()
    picked = {"unique": None, "grouped": None}
    for item in rows:
        rules = decode(item["data"])
        scheme = revision_scheme(rules)
        if picked[scheme] is None:
            refs = structure_references(rules["groups"])
            formulas = [
                {"name": g["name"], "core": g["core"], "label": refs[g["name"]]["label"],
                 "x_sites": g.get("x_sites"), "x1": bool(g.get("x1"))}
                for g in rules["groups"] if refs[g["name"]]["kind"] == "formula"
            ]
            fixed_count = len({
                cid for g in rules["groups"] if refs[g["name"]]["kind"] == "fixed"
                for cid in g["assignments"]
            })
            job = db.execute("""
                SELECT status,
                       json_extract(result, '$.exact') AS exact,
                       json_extract(result, '$.scope') AS scope,
                       json_extract(result, '$.validation.version') AS validation_version,
                       json_extract(result, '$.validation.render_version') AS render_version,
                       json_extract(result, '$.validation.status') AS validation_status,
                       json_array_length(result, '$.verified_ids') AS verified
                FROM jobs
                WHERE project_id=? AND target=? AND kind='coverage'
            """, (project, item["id"])).fetchone()
            picked[scheme] = {
                "revision_id": item["id"],
                "reviewed_at": item["reviewed_at"],
                "job_status": job["status"] if job else None,
                "formula_count": len(formulas),
                "fixed_count": fixed_count,
                "formulas": formulas,
                "verified": job["verified"] if job else None,
                "exact": bool(job["exact"]) if job and job["exact"] is not None else None,
                "scope": (job["scope"] if job and job["scope"] else rules.get("scope")),
                "validation_status": (job["validation_status"] if job and job["render_version"] == RENDER_VERSION
                                      and job["validation_version"] == VALIDATION_VERSION else None),
            }
        if picked["unique"] is not None and picked["grouped"] is not None:
            break
    scope_progress.apply_statuses(db, project, {s["revision_id"]:s for s in picked.values() if s})
    return {
        "active": revision_scheme(decode(current_row["data"])),
        "unique": picked["unique"],
        "grouped": picked["grouped"],
    }


def grouped_stage1_reference(db, revision):
    reference = db.execute("""WITH RECURSIVE ancestors(id, parent_id, depth) AS (
        SELECT id, parent_id, 0 FROM revisions
        WHERE id=:parent AND project_id=:project AND batch_id=:batch AND stage=1
        UNION ALL
        SELECT r.id, r.parent_id, a.depth+1 FROM ancestors a JOIN revisions r ON r.id=a.parent_id
        WHERE r.project_id=:project AND r.batch_id=:batch AND r.stage=1
    )
    SELECT r.*, j.result AS coverage_result
    FROM ancestors a JOIN revisions r ON r.id=a.id
    JOIN jobs j ON j.project_id=r.project_id AND j.target=r.id AND j.kind='coverage'
    WHERE json_array_length(r.data, '$.groups')>1 AND j.status='done'
      AND json_extract(j.result, '$.exact')=1
    ORDER BY a.depth LIMIT 1""", {
        "parent": revision["parent_id"], "project": revision["project_id"], "batch": revision["batch_id"],
    }).fetchone()
    if reference is None:
        return None
    view = version_view(reference)
    checked = decode(view.pop("coverage_result"))
    if not current_validation(checked):
        from .work import calculate
        batch = scoped(db, "batches", revision["project_id"], revision["batch_id"])
        checked = calculate(decode(batch["records"]), view["data"], [], lambda _: None, alignment=checked.get("alignment"))
        if not checked["exact"]:
            return None
    return {"revision": view, "stage1_draft": stage1_preview(view["data"]),
            "job": {"status": "done", "result": grouping_check(checked)}}


def checked_draft_docx(*args, chemdraw=False, image_fallback=False, **kwargs):
    if chemdraw:
        try:
            if not word_available():
                raise DraftRenderingError("当前无法生成包含可编辑 ChemDraw 对象的 Word。")
            figures = EditableFigures()
            return figures.embed(draft_docx(*args, draw=figures.draw, **kwargs)), "chemdraw"
        except Exception as exc:
            if not image_fallback:
                if isinstance(exc, (ValueError, RuntimeError)):
                    raise HTTPException(409, str(exc) if isinstance(exc, ValueError) else "ChemDraw Word 生成失败。") from exc
                raise
            logging.getLogger(__name__).warning("ChemDraw export used the image fallback (%s).", type(exc).__name__)
    try:
        return draft_docx(*args, **kwargs), "images"
    except DraftRenderingError as exc:
        raise HTTPException(409, str(exc)) from exc


def word_attachment(data, name, word_format):
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f"attachment; filename={name}.docx",
                             "X-Markush-Word-Format": word_format})


def version_view(row, full=True):
    value = dict(row)
    data = decode(value.pop("data"))
    return {**value, "title": data["title"], "data": data if full else None,
            "reviewed_locally": value["reviewed_by"] == LOCAL_PREVIEW_USER}


def evidence_rows(db, project, ids, kind=None, allow_withdrawn=False):
    result = []
    for identifier in dict.fromkeys(ids):
        row = db.execute(
            """SELECT e.*,d.title,d.kind,d.publication,d.published,d.tags FROM evidence e
               JOIN documents d ON d.id=e.document_id WHERE e.id=? AND (d.project_id=? OR (d.kind='case' AND d.shared=1)) AND d.status='ready'""",
            (identifier, project)).fetchone()
        if not row and allow_withdrawn:
            result.append({"id": identifier, "title": "证据共享已撤回", "label": "历史引用", "page": "—"})
            continue
        if not row or (kind and row["kind"] != kind):
            missing()
        item = dict(row)
        if item["kind"] == "case":
            item["guidance"] = reusable_guidance(db, identifier)
        result.append(item)
    return result


def layering_enabled_for(user):
    mode = os.environ.get("MARKUSH_ENABLE_LAYERING", "admin").strip().lower()
    if mode in {"1", "all", "true"}:
        return True
    if mode in {"0", "off", "false", "none"}:
        return False
    return bool(user and user.get("admin"))


def require_layering_access(user):
    if "MARKUSH_ENABLE_LAYERING" in os.environ and not layering_enabled_for(user):
        raise HTTPException(403, "分层撰写功能目前仅对管理员开放。")


def install_routes(api, store, worker, current):
    assessments = Stage1Assessments()
    from .feedback import install_feedback
    from .layering import install_layering
    from .materials import install_materials
    from .prior_art import evidence_signature, install_prior_art, prior_documents, scope_blocked
    from .review import install_review
    from .chain_advisor import LocalTrialCache, compare_chain_plans, compare_tools
    from .drawing_advisor import DrawingTools
    local_trials = LocalTrialCache()
    from .stage1_repair import RepairFeedback, evaluate_repair, preview_repair, repair_group, selected_classes
    from .work import calculate, compare_prior, coverage_snapshot, enqueue_total_formula, groups_for_claim, range_comparison
    install_feedback(api, store, current)
    install_materials(api, store, worker, current)
    install_review(api, store, worker, current)
    install_layering(api, store, current)
    install_prior_art(api, store, current)

    def revision_comparison(db, project, row, result):
        if row["stage"] < 2 or not row["parent_id"] or not result:
            return None
        records = decode(scoped(db, "batches", project, row["batch_id"])["records"])
        previous = scoped(db, "revisions", project, row["parent_id"])
        before = coverage_snapshot(db, project, previous, records)
        after = result if all("structures" in claim for claim in result["claim_ranges"]) else coverage_snapshot(
            db, project, row, records)
        return range_comparison(before, after, records) if before and after else None

    def review_note(db, project, row):
        if not row["reviewed_at"]:
            return ""
        prefix = row["id"] + " "
        item = db.execute(
            """SELECT target FROM audit WHERE project_id=? AND action='revision.review'
               AND substr(target,1,?)=? ORDER BY id DESC LIMIT 1""",
            (project, len(prefix), prefix),
        ).fetchone()
        return item["target"][len(prefix):] if item else ""

    @api.get("/api/projects")
    def projects(user=Depends(current)):
        with store.connection() as db:
            if user["admin"]:
                rows = db.execute(
                    """SELECT p.*,m.role,u.username AS owner FROM projects p
                       LEFT JOIN members m ON m.project_id=p.id AND m.user_id=?
                       LEFT JOIN users u ON u.id=p.created_by
                       WHERE p.deleted_at IS NULL
                       ORDER BY p.created DESC,p.rowid DESC""", (user["id"],))
            else:
                rows = db.execute(
                    """SELECT p.*,m.role FROM projects p
                       LEFT JOIN members m ON m.project_id=p.id AND m.user_id=?
                       WHERE p.deleted_at IS NULL AND m.role IS NOT NULL
                       ORDER BY p.created DESC,p.rowid DESC""", (user["id"],))
            return [dict(row) for row in rows]

    @api.post("/api/projects", status_code=201)
    def create_project(body: c.NewProject, user=Depends(current)):
        with store.connection(write=True) as db:
            identifier = uid()
            db.execute("INSERT INTO projects(id,name,description,created,created_by) VALUES(?,?,?,?,?)",
                       (identifier, body.name, body.description, now(), user["id"]))
            db.execute("INSERT INTO members VALUES(?,?,?)", (identifier, user["id"], "reviewer"))
            audit(db, identifier, user["id"], "project.create", identifier)
        return {"id": identifier}

    @api.delete("/api/projects/{project}", status_code=204)
    def delete_project(project: str, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user, review=True)
            db.execute("UPDATE projects SET deleted_at=? WHERE id=?", (now(), project))
            db.execute("UPDATE documents SET shared=0 WHERE project_id=? AND shared=1", (project,))
            db.execute("""UPDATE case_guidance SET withdrawn=1 WHERE withdrawn=0
                          AND opinion_id IN (SELECT id FROM opinions WHERE project_id=?)""", (project,))
            db.execute("""UPDATE jobs SET status='cancelled',progress='项目已删除'
                          WHERE project_id=? AND status IN ('queued','running')""", (project,))
            audit(db, project, user["id"], "project.delete", project)
        return Response(status_code=204)

    @api.put("/api/projects/{project}/members")
    def member(project: str, body: c.Member, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user, review=True)
            target = db.execute("SELECT id FROM users WHERE username=?", (body.username,)).fetchone()
            if not target:
                missing()
            db.execute("INSERT INTO members VALUES(?,?,?) ON CONFLICT(project_id,user_id) DO UPDATE SET role=excluded.role",
                       (project, target["id"], body.role))
            audit(db, project, user["id"], "member." + body.role, target["id"])
        return {"ok": True}

    @api.get("/api/projects/{project}")
    def project_detail(project: str, user=Depends(current)):
        with store.connection() as db:
            row = access(db, project, user)
            batch = scoped(db, "batches", project, row["batch_id"]) if row["batch_id"] else None
            versions = [version_view(item, False) for item in db.execute(
                """SELECT r.*, (SELECT json_extract(j.result,'$.validation.status') FROM jobs j
                       WHERE j.project_id=r.project_id AND j.target=r.id AND j.kind='coverage'
                         AND j.status='done' AND json_extract(j.result,'$.validation.version')=?
                         AND json_extract(j.result,'$.validation.render_version')=?
                       ORDER BY j.created DESC,j.rowid DESC LIMIT 1) AS validation_status
                   FROM revisions r WHERE r.project_id=? ORDER BY r.created DESC,r.rowid DESC""",
                (VALIDATION_VERSION, RENDER_VERSION, project))]
            scope_progress.apply_statuses(db, project, {v["id"]:v for v in versions})
            jobs = [job_view(item, False) for item in db.execute(
                "SELECT * FROM jobs WHERE project_id=? ORDER BY created DESC,rowid DESC LIMIT 40", (project,))]
            docs = [dict(item) for item in db.execute(
                """SELECT d.*,p.result AS parsed,p.status AS index_status,o.status AS ocr_status,o.progress AS ocr_progress,
                          o.error AS ocr_error,o.result AS ocr_result,
                          a.status AS ai_ocr_status,a.progress AS ai_ocr_progress,a.error AS ai_ocr_error
                   FROM documents d
                   LEFT JOIN jobs p ON p.project_id=d.project_id AND p.request_key='pdf:'||d.id
                   LEFT JOIN jobs o ON o.project_id=d.project_id AND o.request_key='pdf-ocr:'||d.id
                   LEFT JOIN jobs a ON a.project_id=d.project_id AND a.request_key='pdf-ai-ocr:'||d.id
                   WHERE d.project_id=? OR (d.kind='case' AND d.shared=1)
                   ORDER BY d.created ASC,d.rowid ASC""", (project,))]
            for item in docs:
                parsed = decode(item.pop("parsed")) or {}
                ocr = decode(item.pop("ocr_result")) or {}
                item["pages_without_text"] = parsed.get("pages_without_text", [])
                item["embedded_ocr_pages"] = parsed.get("embedded_ocr_pages", [])
                item["inline_figure_pages"] = parsed.get("inline_figure_pages", [])
                item["indexing"] = item.pop("index_status") in ("queued", "running")
                item["parser_version"] = parsed.get("parser_version", 0)
                item["ocr_page_count"] = len(parsed.get("ocr_pages", []))
                item["llm_ocr_page_count"] = len(parsed.get("llm_ocr_pages", []))
                item["ocr_failed_page_count"] = len(ocr.get("failed_pages", []))
            opinions = [{**dict(item), "body": decode(item["body"])} for item in db.execute(
                """SELECT o.*,p.task,(SELECT g.id FROM case_guidance g WHERE g.opinion_id=o.id AND g.withdrawn=0) AS guidance_id
                   FROM opinions o JOIN packets p ON p.id=o.packet_id WHERE o.project_id=? ORDER BY o.created DESC,o.rowid DESC LIMIT 200""", (project,))]
            layer_opinions = [item for item in opinions if item["task"] in ("layering", "upper_layering")]
            if layer_opinions:
                all_ref_ids = list(dict.fromkeys(
                    ref_id for item in layer_opinions for ref_id in item["body"].get("evidence_ids", ())
                ))
                refs_by_id = {
                    ref["id"]: ref for ref in evidence_rows(db, project, all_ref_ids, allow_withdrawn=True)
                } if all_ref_ids else {}
                for item in layer_opinions:
                    item["references"] = [
                        refs_by_id[ref_id] for ref_id in item["body"].get("evidence_ids", ()) if ref_id in refs_by_id
                    ]
            api_ready = workbuddy_api_available(store.root)
            sdk_ready = workbuddy_sdk.available()
            deepseek_ready = deepseek_available(batch, store.root)
            provider = ("workbuddy_api" if api_ready else "workbuddy_sdk" if sdk_ready
                        else "deepseek" if deepseek_ready else None)
            return {"project": dict(row), "batch": {**dict(batch), "records": decode(batch["records"])} if batch else None,
                    "versions": versions, "jobs": jobs, "documents": docs, "opinions": opinions,
                    "layering_enabled": layering_enabled_for(user),
                    "deepseek_layering": deepseek_ready,
                    "workbuddy_api": api_ready,
                    "layering_auto": api_ready or sdk_ready,
                    "layering_case_preview": True,
                    "layering_provider": provider,
                    "layering_models": layering_models.options() if provider == "workbuddy_sdk" else [],
                    "layering_default_model": layering_models.DEFAULT_MODEL if provider == "workbuddy_sdk" else None,
                    "chain_ai_auto": sdk_ready and (store.root / CHAIN_AI_SETTING).is_file(),
                    "pdf_vision_available": pdf_vision.enabled(),
                    "ai_queue": workbuddy_sdk.queue_status(),
                    "stage1_model_available": stage1_assist.available()}

    @api.get("/api/projects/{project}/batches/{batch}")
    def batch_detail(project: str, batch: str, user=Depends(current)):
        with store.connection() as db:
            access(db, project, user)
            row = scoped(db, "batches", project, batch)
            return {**dict(row), "records": decode(row["records"])}

    def activate_batch(db, project, filename, checksum, records, source_batch_id=None, draft_author=None, synthetic_demo=False):
        identifier = uid()
        db.execute("""INSERT INTO batches(id,project_id,filename,sha256,records,created,source_batch_id)
                      VALUES(?,?,?,?,?,?,?)""",
                   (identifier, project, filename, checksum, encode(records), now(), source_batch_id))
        db.execute("UPDATE projects SET batch_id=?,head_id=NULL WHERE id=?", (identifier, project))
        job = enqueue(db, project, "scaffolds", identifier,
                      {"records": records, "draft_author": draft_author, "synthetic_demo": synthetic_demo},
                      "scaffolds:" + identifier)
        return {"batch_id": identifier, "job_id": job}

    def save_batch(project, user, raw, filename, auto_draft, synthetic_demo=False):
        parser = {".csv": import_csv, ".xlsx": import_xlsx}.get(Path(filename).suffix.casefold())
        if parser is None:
            raise HTTPException(415, "请上传 Excel（.xlsx）或 CSV 文件。旧版 .xls 请先另存为 .xlsx。")
        records = parser(raw, retain_unspecified=True)
        with store.connection(write=True) as db:
            access(db, project, user)
            result = activate_batch(db, project, filename[:180], digest(raw), records,
                                    draft_author=user["id"] if auto_draft else None,
                                    synthetic_demo=synthetic_demo)
            audit(db, project, user["id"], "batch.import", result["batch_id"])
        worker.wake.set()
        return result

    @api.post("/api/projects/{project}/imports", status_code=202)
    def upload_molecules(project: str, file: UploadFile = File(...), auto_draft: bool = False, user=Depends(current)):
        with store.connection() as db:
            access(db, project, user)
        limit = 5 * 1024 * 1024
        raw = file.file.read(limit + 1)
        if len(raw) > limit:
            raise HTTPException(413, "分子文件超过 5 MB。")
        return save_batch(project, user, raw, file.filename or "input.csv", auto_draft)

    @api.post("/api/projects/{project}/demo", status_code=202)
    def demo(project: str, auto_draft: bool = False, user=Depends(current)):
        return save_batch(project, user, DEMO_CSV, "合成示例.csv", auto_draft, synthetic_demo=True)

    @api.post("/api/projects/{project}/batches/{batch}/regenerate-scaffolds", status_code=202)
    def regenerate_scaffolds(project: str, batch: str, user=Depends(current)):
        with store.connection(write=True) as db:
            current_project = access(db, project, user)
            if current_project["batch_id"] != batch:
                raise HTTPException(409, "当前批次已更新，请刷新后再操作。")
            source = scoped(db, "batches", project, batch)
            pending = db.execute("""SELECT id FROM jobs WHERE project_id=? AND target=? AND kind='scaffolds'
                                  AND status IN ('queued','running') LIMIT 1""", (project, batch)).fetchone()
            if pending:
                return {"job_id": pending["id"]}
            original = db.execute("""SELECT json_extract(payload, '$.synthetic_demo') AS synthetic FROM jobs
                                     WHERE project_id=? AND request_key=?""", (project, "scaffolds:" + batch)).fetchone()
            payload = {"records": decode(source["records"]), "synthetic_demo": bool(original and original["synthetic"])}
            job = enqueue(db, project, "scaffolds", batch, payload, "scaffolds:" + batch + ":" + uid())
            audit(db, project, user["id"], "batch.recalculate_scaffolds", batch)
        worker.wake.set()
        return {"job_id": job}

    @api.post("/api/projects/{project}/batches/{batch}/keep-unspecified-stereo", status_code=202)
    def keep_unspecified_stereo(project: str, batch: str, auto_draft: bool = False, user=Depends(current)):
        with store.connection(write=True) as db:
            current_project = access(db, project, user)
            source = scoped(db, "batches", project, batch)
            if current_project["batch_id"] != batch:
                existing = db.execute("""SELECT b.id AS batch_id,j.id AS job_id FROM batches b
                    JOIN jobs j ON j.project_id=b.project_id AND j.request_key='scaffolds:' || b.id
                    WHERE b.id=? AND b.project_id=? AND b.source_batch_id=?""",
                    (current_project["batch_id"], project, batch)).fetchone()
                if existing:
                    return dict(existing)
                raise HTTPException(409, "当前批次已更新，请刷新后再操作。")
            records = decode(source["records"])
            kept = 0
            for record in records:
                if record["problems"] == ["unspecified_stereo"]:
                    record["problems"] = []
                    record["warnings"] = ["unspecified_stereo"]
                    kept += 1
            if not kept:
                raise HTTPException(409, "当前批次没有可按原样核算的立体信息待确认记录。")
            result = activate_batch(db, project, source["filename"], source["sha256"], records, batch,
                                    draft_author=user["id"] if auto_draft else None)
            audit(db, project, user["id"], "batch.keep_unspecified_stereo", result["batch_id"])
        worker.wake.set()
        return result

    @api.post("/api/projects/{project}/batches/{batch}/decompose", status_code=202)
    def candidate(project: str, batch: str, body: c.Candidate, user=Depends(current)):
        normalized_core = normalize_markush_smiles(body.core)
        with store.connection(write=True) as db:
            access(db, project, user)
            records = decode(scoped(db, "batches", project, batch)["records"])
            kind = "decompose"
            parameters = {**body.model_dump(), "core": normalized_core}
            if body.input_ids is not None:
                selected = set(body.input_ids)
                if len(selected) != len(body.input_ids):
                    raise HTTPException(400, "所选分子编号有重复。")
                records = [record for record in records if record["id"] in selected and not record["problems"]]
                if len(records) != len(selected):
                    raise HTTPException(400, "所选分子编号不在当前批次，或输入仍待确认。")
                kind = "decompose_selection"
                parameters["input_ids"] = [record["id"] for record in records]
            job = enqueue(db, project, kind, batch, {"records": records, **parameters},
                          kind + ":" + batch + ":" + digest(encode(parameters).encode()))
        worker.wake.set()
        return {"job_id": job}

    @api.get("/api/projects/{project}/jobs/{job}")
    def job_status(project: str, job: str, user=Depends(current)):
        with store.connection() as db:
            access(db, project, user)
            return job_view(scoped(db, "jobs", project, job))

    @api.post("/api/projects/{project}/jobs/{job}/retry", status_code=202)
    def retry_job(project: str, job: str, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user)
            row = scoped(db, "jobs", project, job)
            if row["status"] != "failed":
                raise HTTPException(409, "仅失败任务可重新排队。")
            if row["kind"] == stage1_assist.JOB_KIND:
                revision = row["target"]
                rules, records, local = assisted_total_input(db, project, revision, user)
                require_model_available(revision, rules, records, local)
            db.execute("UPDATE jobs SET status='queued',error=NULL,timing=NULL,progress='重新排队' WHERE id=?", (job,))
            if row["kind"] == "pdf":
                db.execute("UPDATE documents SET status='queued',message='' WHERE id=?", (row["target"],))
            audit(db, project, user["id"], "job.retry", job)
        wakes = {"pdf_ocr": worker.ocr_wake, stage1_assist.JOB_KIND: worker.assist_wake, CHAIN_AI_JOB: worker.assist_wake}
        wakes.get(row["kind"], worker.wake).set()
        return {"job_id": job}

    @api.post("/api/projects/{project}/revisions", status_code=202)
    def create_revision(project: str, body: c.Revision, user=Depends(current)):
        rules = body.model_dump()
        for group in rules["groups"]:
            # Evidence is reconstructed from the saved parent, never from form / JSON input.
            group.pop("partial_evidence", None)
            core_text = group["core"]
            raw = molecule(core_text)
            needs_norm = raw is None or any(
                a.GetAtomicNum() == 0 and (not a.GetAtomMapNum() or a.HasProp("atomLabel"))
                for a in raw.GetAtoms()
            )
            if needs_norm:
                try:
                    group["core"] = normalize_markush_smiles(core_text)
                except ValueError:
                    pass
        if body.stage == 1 and body.parent_id is not None:
            return edit_stage1_form(project, body.parent_id, rules, user)
        with store.connection(write=True) as db:
            row = access(db, project, user)
            if body.batch_id != row["batch_id"] or body.parent_id != row["head_id"]:
                raise HTTPException(409, "批次或草稿已更新，请刷新后再保存。")
            batch = scoped(db, "batches", project, body.batch_id)
            parent = scoped(db, "revisions", project, body.parent_id) if body.parent_id else None
            if (not parent and body.stage != 1) or (parent and body.stage not in (parent["stage"], parent["stage"] + 1)):
                raise HTTPException(409, "请从当前草稿按阶段推进。")
            if parent and body.stage > parent["stage"] and not parent["reviewed_at"]:
                raise HTTPException(409, "请先确认上一阶段草稿。")
            if body.stage >= 2 and not (body.case_evidence_ids and body.reason):
                raise HTTPException(400, "分层和修订需关联参考案例及修改理由。")
            if body.stage == 2 and not body.support_evidence_ids:
                previous_rules = decode(parent["data"])

                def independent_scope(draft):
                    return [(claim["id"], [c.Group.model_validate(group).model_dump(exclude={"partial_evidence"})
                                           for group in groups_for_claim(draft, claim)])
                            for claim in draft["claims"] if not claim["parent"]]

                if body.scope != "finite" or previous_rules["scope"] != "finite" or independent_scope(rules) != independent_scope(previous_rules):
                    raise HTTPException(400, "手动改动独立项的限定时，请关联本案依据。")
            if body.stage == 3 and not body.support_evidence_ids:
                raise HTTPException(400, "第三阶段修订需关联本案依据。")
            evidence_rows(db, project, body.case_evidence_ids, "case")
            evidence_rows(db, project, body.support_evidence_ids, "support")
            if body.stage == 3 and not body.prior_document_ids:
                raise HTTPException(400, "请选择本次申请的现有技术材料。")
            if body.stage < 3 and body.prior_document_ids:
                raise HTTPException(400, "现有技术材料在第三阶段绑定。")
            if body.stage == 1 and rules.get("scheme") is None:
                rules["scheme"] = revision_scheme(rules)
            prior = prior_documents(db, project, body.prior_document_ids)
            records = decode(batch["records"])
            if prior:
                previous = coverage_snapshot(db, project, parent, records)
                if not previous:
                    raise HTTPException(409, "请等待改前草稿完成核算。")
                rules["prior_review"] = {"before": compare_prior(previous, prior),
                                         "evidence_signature": evidence_signature(prior)}
            result = save_revision(db, project, user["id"], rules, records, prior)
        worker.wake.set()
        return result

    @api.get("/api/projects/{project}/revisions/{revision}")
    def view_revision(project: str, revision: str, user=Depends(current), preview_only: bool = False):
        # preview_only remains a compatible flag. Both detail modes are read-only.
        assessment = None
        with store.connection() as db:
            proj = access(db, project, user)
            row = scoped(db, "revisions", project, revision)
            rules = decode(row["data"])
            job = db.execute("SELECT * FROM jobs WHERE project_id=? AND kind='coverage' AND target=?", (project, revision)).fetchone()
            if row["stage"] == 1 and job["status"] == "done" and job["result"]:
                raw_records = scoped(db, "batches", project, row["batch_id"])["records"]
                assessment = assessments.read(db, row, job, raw_records)
                result = assessment.result
            else:
                result = decode(job["result"]) or {}
            parent = db.execute("SELECT result FROM jobs WHERE project_id=? AND kind='coverage' AND target=?",
                                (project, row["parent_id"])).fetchone()
            baseline = decode(parent["result"]) if parent else None
            delta = None
            if result and baseline:
                keys, old_keys = set(result["generated_smiles"]), set(baseline["generated_smiles"])
                current_ids, old_ids = set(result["covered_ids"]), set(baseline["covered_ids"])
                delta = {"added_structures": sorted(keys - old_keys), "removed_structures": sorted(old_keys - keys),
                         "retained_ids": sorted(current_ids & old_ids), "newly_covered_ids": sorted(current_ids - old_ids),
                         "excluded_ids": sorted(old_ids - current_ids), "complete": result["complete"] and baseline["complete"]}
            comparison = revision_comparison(db, project, row, result)
            draft = _cached_stage1_preview(row["data"], row["stage"] >= 2)
            stage1_schemes = stage1_scheme_tracks(db, project, row["batch_id"], row) if row["stage"] == 1 else None
            if stage1_schemes and result and current_validation(result):
                active = stage1_schemes[stage1_schemes["active"]]
                if active and active["revision_id"] == revision:
                    active["validation_status"] = result["validation"]["status"]
            grouped_reference = None
            need_grouped_reference = (
                row["stage"] == 1 and row["parent_id"] and result.get("exact")
                and len(draft["structures"]) == 1
                and next(iter(draft["structures"].values()))["kind"] == "formula"
                and (proj["head_id"] != revision or not (stage1_schemes and stage1_schemes.get("grouped")))
            )
            if need_grouped_reference:
                grouped_reference = grouped_stage1_reference(db, row)
                if grouped_reference and any(item["kind"] == "fixed" for item in grouped_reference["stage1_draft"]["structures"].values()):
                    original = grouped_reference["revision"]["id"]
                    source = scoped(db, "revisions", project, original)
                    records = scoped(db, "batches", project, row["batch_id"])["records"]
                    preview = complete_grouped_preview(source["data"], records)
                    if preview:
                        adjusted_rules, adjusted_draft, adjusted_result = preview
                        grouped_reference["revision"]["data"] = adjusted_rules
                        grouped_reference["stage1_draft"] = adjusted_draft
                        grouped_reference["job"]["result"] = grouping_check(adjusted_result)
                        grouped_reference["automatic_grouping"] = True
            total_job = total_formula_job(db, project, revision) if row["stage"] == 1 else None
            assisted_job = total_formula_job(db, project, revision, assisted=True) if row["stage"] == 1 else None
            chain_report = linked_chain_report(db, row, rules) if row["stage"] == 1 else None
            display_result = result or None
            if row["stage"] == 1 and result:
                display_result = {**result, "validation": validation_summary(result)}
                if assessment and assessment.reassessment:
                    # Preserve the saved task disposition separately from the fresh chemistry assessment.
                    if saved := decode(job["result"]).get("drawing_summary"):
                        display_result["drawing_summary"] = saved
            decisions = decisions_for(db, revision) if row["stage"] == 1 else []
            options = []
            if (assessment and not row["reviewed_at"] and proj["head_id"] == revision
                    and proj["batch_id"] == row["batch_id"]):
                options = decision_options(decode(raw_records), rules, result, decisions)
            payload = {"revision": version_view(row), "job": {**job_view(job, False), "result": display_result}, "delta": delta,
                       "layering_comparison": comparison if row["stage"] == 2 else None,
                       "prior_comparison": comparison if row["stage"] == 3 else None,
                       "review_note": review_note(db, project, row),
                       "claims": [claim_content(rules, claim) for claim in rules["claims"]],
                       "stage1_draft": draft if row["stage"] == 1 else None,
                       "stage1_assessment": assessment.summary if assessment else None,
                       "can_continue_scope": bool(assessment and not row["reviewed_at"] and proj["head_id"]==revision
                                                  and proj["batch_id"]==row["batch_id"]
                                                  and scope_progress.can_resume(result["draft_scope"])),
                       "assignment_decisions": decisions, "assignment_decision_options": options,
                       "stage1_schemes": stage1_schemes,
                       "grouped_stage1_reference": grouped_reference,
                       "linked_chain_report": chain_report,
                       "total_formula_job": job_view(total_job, False) if total_job else None,
                       "assisted_total_formula_job": job_view(assisted_job, False) if assisted_job else None,
                       "can_save_total_formula": row["stage"] == 1 and can_save_total_formula(rules),
                       "layering_draft": draft if row["stage"] >= 2 else None,
                       "references": evidence_rows(db, project, rules["case_evidence_ids"] + rules["support_evidence_ids"], allow_withdrawn=True)}
        return payload

    @api.get("/api/projects/{project}/revisions/{revision}/input-traces/{line}")
    def view_input_trace(project: str, revision: str, line: int, user=Depends(current)):
        with store.connection() as db:
            proj = access(db, project, user)
            version = scoped(db, "revisions", project, revision)
            if version["stage"] != 1:
                missing()
            batch = scoped(db, "batches", project, version["batch_id"])
            records = decode(batch["records"])
            record = next((item for item in records if item["line"] == line), None)
            if record is None:
                missing()
            job = db.execute("""SELECT id,result FROM jobs WHERE project_id=? AND target=?
                                AND kind='coverage' AND status='done'""", (project, revision)).fetchone()
            check = assessments.read(db, version, job, batch["records"]).result if job and job["result"] else None
            decisions = decisions_for(db, revision)
            actions = []
            if (check and not version["reviewed_at"] and proj["head_id"] == revision and proj["batch_id"] == batch["id"]):
                actions = [d["action"] for d in decision_options([record], decode(version["data"]), check, decisions)]
            earlier = None
            if version["parent_id"] and not record["problems"]:
                earlier = db.execute("""
                    WITH RECURSIVE ancestors(id, parent_id, depth) AS (
                        SELECT id, parent_id, 1 FROM revisions WHERE project_id=? AND batch_id=? AND id=? AND stage=1
                        UNION ALL
                        SELECT r.id, r.parent_id, a.depth+1 FROM revisions r JOIN ancestors a ON r.id=a.parent_id
                        WHERE r.project_id=? AND r.batch_id=? AND r.stage=1
                    )
                    SELECT a.id, r.data, a.depth, EXISTS (
                        SELECT 1 FROM jobs j, json_each(j.result, '$.verified_ids') verified
                        WHERE j.project_id=? AND j.target=a.id AND j.kind='coverage' AND j.status='done'
                          AND verified.value=?
                    ) AS was_verified
                    FROM ancestors a JOIN revisions r ON r.id=a.id
                    WHERE a.depth=1 OR was_verified
                    ORDER BY was_verified DESC, a.depth LIMIT 1
                """, (project, batch["id"], version["parent_id"], project, batch["id"], project, record["id"])).fetchone()
        report = check["validation"] if check and current_validation(check) else None
        snapshot = next((r for r in report["rows"] if r["line"] == line and r["id"] == record["id"]), None) if report else None
        trace = input_assignment_trace(record, decode(version["data"]), decode(earlier["data"]) if earlier else None,
                                       check, snapshot=snapshot)
        if report:
            trace["issues"] = [issue for issue in report["issues"] if issue.get("line") == line]
        if check and (scope := check.get("draft_scope")) and not record["problems"]:
            trace["draft_coverage"] = ("covered" if record["id"] in scope["covered_ids"]
                                       else "missing" if record["id"] in scope["missing_ids"] else "unverified")
        if "previous_assignment" in trace:
            trace["previous_assignment"]["revision_id"] = earlier["id"]
            trace["previous_assignment"]["version_distance"] = earlier["depth"]
        return {**trace, "revision_id": revision, "batch_id": batch["id"],
                "decision": next((d for d in decisions if d["line"] == line), None),
                "decision_actions": actions}

    def linked_chain_report(db, revision, rules):
        result_row = db.execute("""
            SELECT id, target, payload, result FROM jobs WHERE project_id=? AND kind=? AND status='done'
              AND ((target=? AND json_extract(result,'$.status') IN ('ready','unresolved')) OR
                   (target=? AND json_extract(result,'$.revision_id')=?))
            ORDER BY created DESC LIMIT 1
        """, (revision["project_id"], CHAIN_AI_JOB, revision["id"], revision["parent_id"], revision["id"])).fetchone()
        if not result_row:
            return None
        result = decode(result_row["result"])
        group_name = decode(result_row["payload"])["group"]
        classes = result.get("classes")
        if classes is None:
            source = scoped(db, "revisions", revision["project_id"], result_row["target"])
            records = scoped(db, "batches", revision["project_id"], revision["batch_id"])
            previous = next(item for item in decode(source["data"])["groups"] if item["name"] == group_name)
            current = next(item for item in rules["groups"] if item["name"] == group_name)
            edges = linked_r_chain(molecule(current["core"]))
            classes = summarize_applied_chain_cuts(previous, current, decode(records["records"]), edges)
        return {"job_id": result_row["id"], "group": group_name, "status": result["status"],
                "skipped_families": result.get("skipped_families", 0),
                "deferred_classes": result.get("deferred_classes", []),
                "deferred_assignments": result.get("deferred_assignments", {}),
                "source": result.get("source", "workbuddy"), "assigned": result["assigned"], "classes": classes}

    def editable_stage1_rules(db, project, revision, user):
        current_project = access(db, project, user)
        previous = scoped(db, "revisions", project, revision)
        if (previous["stage"] != 1 or current_project["head_id"] != revision
                or current_project["batch_id"] != previous["batch_id"]):
            raise HTTPException(409, "请从当前基础草稿修改结构。")
        job = db.execute("SELECT status FROM jobs WHERE project_id=? AND kind='coverage' AND target=?",
                         (project, revision)).fetchone()
        if not job or job["status"] != "done":
            raise HTTPException(409, "请等当前草稿完成核算。")
        batch = scoped(db, "batches", project, previous["batch_id"])
        rules = decode(previous["data"])
        rules.setdefault("scheme", revision_scheme(rules))
        return rules, decode(batch["records"])

    @api.post("/api/projects/{project}/revisions/{revision}/scope/continue")
    def continue_scope(project: str, revision: str, body: c.ScopeContinuation, user=Depends(current)):
        def snapshot(db):
            project_row = access(db,project,user)
            row = scoped(db,"revisions",project,revision)
            if (row["stage"]!=1 or row["reviewed_at"] or project_row["head_id"]!=revision
                    or project_row["batch_id"]!=row["batch_id"]):
                raise HTTPException(409,"请在当前未审核的第一步稿件上继续核算。")
            job = completed_coverage(db,project,revision)
            records = scoped(db,"batches",project,row["batch_id"])["records"]
            return row,job,records

        with store.connection() as db:
            row, job, raw = snapshot(db)
            current_assessment = assessments.read(db,row,job,raw)
            if body.expected_result_digest!=current_assessment.summary["current"]["result_digest"]:
                raise HTTPException(409,"核验进度已更新，请刷新后继续。")
            evidence = scope_progress.load(db,revision,current_assessment)
        epoch,result,blob = scope_progress.advance(current_assessment,decode(row["data"]),decode(raw),evidence)
        with store.connection(write=True) as db:
            if snapshot(db)!=(row,job,raw):
                raise HTTPException(409,"另一窗口已核算或更新了稿件，未覆盖其结果。")
            scope_progress.persist(db,revision,current_assessment.key,epoch,result,blob)
            audit(db,project,user["id"],"revision.scope",revision)
        scope = current_assessment.result["draft_scope"]
        return dict(result_digest=fingerprint(encode([current_assessment.key,fingerprint(result)])),
                    resumable=scope_progress.can_resume(scope), complete=scope["complete"],
                    checked=scope["checked_combinations"], extras=scope["extra_count"],
                    progress=scope["continuation"], stop_reasons=scope["stop_reasons"])

    def calculate_limits(project, revision, enable, user):
        source, previous, records, prior, _ = edit_snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "该版本已审核，请先核对当前稿。")
        rules = deepcopy(previous)
        alignment = prior.get("alignment")
        rules.update(write_combination_limits=enable, parent_id=revision,
                     reason="写入关联限定" if enable else "取消关联限定")
        normalize_evidence(rules)
        outcome = calculate(records, rules, [], lambda _: None, alignment=alignment)
        return source, previous, rules, records, prior, outcome

    def limit_paragraphs(draft):
        return [{"group": block["fragment_edit"]["group"], "text": block["text"]}
                for block in draft["body"] if block.get("fragment_edit", {}).get("read_only")
                and block.get("text")]

    @api.get("/api/projects/{project}/revisions/{revision}/combination-limits")
    def preview_limits(project: str, revision: str, enable: bool, user=Depends(current)):
        source, previous, rules, records, prior, outcome = calculate_limits(project, revision, enable, user)
        draft = stage1_preview(rules)
        paragraphs = limit_paragraphs(draft)
        summary = summarize_change(previous, rules, prior, outcome, len(records))
        preview_id = None
        if not enable or outcome["draft_scope"]["limited_groups"]:
            owner = commits.owner(project, revision, user, "changes")
            plan = {"summary": summary, "rules": rules, "outcome": outcome}
            preview_id = commits.put(owner, source, "revision.limits", {"strict":plan})["preview_id"]
        return {"draft_scope": outcome["draft_scope"], "status": outcome["validation"]["status"],
                "paragraphs": paragraphs, "issues": draft["text_audit"]["issues"],
                "preview_id": preview_id, "risks": summary["risks"]}

    @api.post("/api/projects/{project}/revisions/{revision}/combination-limits", status_code=202)
    def save_limits(project: str, revision: str, enable: bool, user=Depends(current)):
        source, previous, rules, records, prior, outcome = calculate_limits(project, revision, enable, user)
        if enable and not outcome["draft_scope"]["limited_groups"]:
            raise HTTPException(409, "未能生成可核对的关联限定，请先核对变量和片段。")
        return submit_edit(project, revision, user, source, "revision.limits", previous, rules, records, prior,
                           outcome=outcome)

    def can_save_total_formula(rules):
        if rules["scope"] != "finite" or len(rules["claims"]) != 1:
            return False
        claim, = rules["claims"]
        return not claim.get("parent") and not claim.get("text") and not claim.get("combinations") and claim.get("groups") is None

    @lru_cache(maxsize=16)
    def complete_grouped_preview(serialized_rules, serialized_records):
        rules = decode(serialized_rules)
        if rules["stage"] != 1 or not can_save_total_formula(rules):
            return None
        records = decode(serialized_records)
        groups = absorb_fixed_structures(records, rules["groups"])
        if (groups is rules["groups"] or len(groups) < 2 or
                any(item["kind"] == "fixed" for item in structure_references(groups).values())):
            return None
        merged = {**rules, "groups": groups}
        outcome = calculate(records, merged, [], lambda _: None)
        if not outcome["exact"] or len(outcome["verified_ids"]) != len(records):
            return None
        draft = stage1_preview(merged)
        return (merged, draft, outcome) if draft["text_audit"]["ok"] else None

    @api.post("/api/projects/{project}/revisions/{revision}/total-formula", status_code=202)
    def start_total_formula(project: str, revision: str, refresh: bool = False, user=Depends(current)):
        with store.connection(write=True) as db:
            access(db, project, user)
            version = scoped(db, "revisions", project, revision)
            rules = decode(version["data"])
            if version["stage"] != 1:
                raise HTTPException(409, "仅可对第一步的基础草稿试算唯一通式。")
            base = db.execute("SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='coverage' AND status='done'",
                              (project, revision)).fetchone()
            if not base or not decode(base["result"]).get("exact"):
                raise HTTPException(409, "请先完成当前基础草稿的精确覆盖核算。")
            if decode(base["result"])["generated_count"] < 2:
                raise HTTPException(409, "当前批次只有一种结构，无需试算唯一通式。")
            batch = scoped(db, "batches", project, version["batch_id"])
            job = enqueue_total_formula(db, project, revision, decode(batch["records"]), rules["groups"], refresh=refresh)
        worker.wake.set()
        return {"job_id": job}

    def total_formula_job(db, project, revision, assisted=False):
        kind = stage1_assist.JOB_KIND if assisted else "total_formula"
        return db.execute("""SELECT * FROM jobs WHERE project_id=? AND target=? AND kind=?
                             ORDER BY created DESC,rowid DESC LIMIT 1""", (project, revision, kind)).fetchone()

    def total_formula_result(db, project, revision, expected_job=None, *, assisted=False):
        row = total_formula_job(db, project, revision, assisted)
        if expected_job is not None and (not row or row["id"] != expected_job):
            raise HTTPException(409, "总通式试算结果已更新，请刷新后重新打开画布。")
        return decode(row["result"]) if row and row["status"] == "done" else None

    def assisted_total_input(db, project, revision, user):
        rules, records = editable_stage1_rules(db, project, revision, user)
        base = db.execute("SELECT result FROM jobs WHERE project_id=? AND target=? AND kind='coverage'",
                          (project, revision)).fetchone()
        check = decode(base["result"])
        program_job = total_formula_job(db, project, revision)
        if not check.get("exact") or check["generated_count"] < 2:
            raise HTTPException(409, "请先核对本批的结构覆盖。")
        if not program_job or program_job["status"] not in {"done", "failed"}:
            raise HTTPException(409, "请等本地唯一通式试算结束。")
        return rules, records, decode(program_job["result"]) or {}

    def require_model_available(revision, rules, records, local):
        if program_total_blocks_model(revision, rules, records, local):
            raise HTTPException(409, "本地唯一通式已通过核对，无需再调用模型。")
        if not stage1_assist.available():
            raise HTTPException(409, "WorkBuddy 模型依赖或访问密钥尚未配置。")

    @api.post("/api/projects/{project}/revisions/{revision}/total-formula/assist", status_code=202)
    def start_assisted_total_formula(project: str, revision: str, user=Depends(current)):
        with store.connection(write=True) as db:
            rules, records, local = assisted_total_input(db, project, revision, user)
            existing = total_formula_job(db, project, revision, assisted=True)
            if existing:
                return {"job_id": existing["id"]}
            require_model_available(revision, rules, records, local)
            existing_formulas = list(rules["groups"]) if len(rules["groups"]) == 1 else []
            if local.get("status") == "verified":
                existing_formulas.append(local["group"])
            identifier = enqueue(db, project, stage1_assist.JOB_KIND, revision,
                                 {"batch_id": rules["batch_id"], "records": records, "existing_formulas": existing_formulas},
                                 f"{stage1_assist.JOB_KIND}:{revision}")
            audit(db, project, user["id"], "job.stage1_model", identifier)
        worker.assist_wake.set()
        return {"job_id": identifier}

    def verified_total_rules(revision, original, records, candidate):
        if not candidate or candidate.get("status") != "verified":
            raise HTTPException(409, "请先生成并核验总通式备选。")
        group = candidate["group"]
        check = coverage(records, [group])
        if not check["exact"] or len(check["verified_ids"]) != len(records):
            raise HTTPException(409, "总通式未通过整批核算。")
        alignment = candidate.get("alignment") or {"status": "unchecked", "message": "旧结果尚未核对参考位置，请重新试算总通式。"}
        check["alignment"] = alignment
        origin = "WorkBuddy 建议骨架，由本地程序提取整组取值并核对。" if candidate.get("model_call") else ""
        reason = origin + "整批结构按一张通式及已观察到的整组取值限定。" + alignment.get("message", "")
        for field, label in (("review_ids", "参考对齐待复核编号"), ("unassessed_ids", "参考匹配不足编号")):
            ids = alignment.get(field, [])
            if ids:
                reason += label + "：" + "、".join(ids[:20]) + (f"等 {len(ids)} 条。" if len(ids) > 20 else "。")
        rule = c.Revision(batch_id=original["batch_id"], stage=1, parent_id=revision, title="唯一通式草稿",
                          write_combination_limits=original.get("write_combination_limits", False),
                          groups=[group], reason=reason)
        return rule.model_dump(), check

    def total_formula_review_reason(candidate, draft):
        if not consistent_reference(candidate.get("alignment")):
            return "position_review"
        if not draft["text_audit"]["ok"]:
            return "text_review"
        return None

    def program_total_blocks_model(revision, rules, records, local):
        if not local or local.get("status") != "verified":
            return False
        try:
            candidate, _ = verified_total_rules(revision, rules, records, local)
        except HTTPException:
            return False
        return total_formula_review_reason(local, stage1_preview(candidate)) is None

    @api.get("/api/projects/{project}/revisions/{revision}/total-formula")
    def view_total_formula(project: str, revision: str, assisted: bool = False, user=Depends(current)):
        with store.connection() as db:
            access(db, project, user)
            base = scoped(db, "revisions", project, revision)
            candidate = total_formula_result(db, project, revision, assisted=assisted)
            if not candidate:
                raise HTTPException(409, "总通式试算尚未完成。")
            if candidate["status"] != "verified":
                if assisted and candidate.get("message") == "模型给出的骨架或连接位无法通过本地核对。":
                    return {**candidate, "message": "模型已返回骨架，但该次本地核对抛出异常。旧版未保留具体原因。"}
                layout = candidate.get("candidate_layout") if assisted else None
                if layout and candidate.get("diagnostic", {}).get("code") == "invalid_core":
                    error = stage1_assist.invalid_core_error(layout["core"])
                    return {**candidate, **stage1_assist.rejected(error.code, str(error))}
                return {**candidate, "model_reason": "no_verified_formula"} if not assisted else candidate
            batch = scoped(db, "batches", project, base["batch_id"])
            rules, _ = verified_total_rules(revision, decode(base["data"]), decode(batch["records"]), candidate)
        draft = stage1_preview(rules)
        checked = calculate(decode(batch["records"]), rules, [], lambda _: None,
                            alignment=candidate.get("alignment") or {"status": "unchecked"})
        needs_update = candidate.get("algorithm_version", 1) < ALIGNMENT_VERSION
        model_reason = total_formula_review_reason(candidate, draft)
        preferred = not needs_update and model_reason is None and clean_stage1(checked)
        return {**candidate, "needs_update": needs_update, "preferred": preferred, "model_reason": model_reason,
                "draft": draft, "check": {**candidate["check"], "draft_scope": checked["draft_scope"],
                                           "validation": validation_summary(checked)}}

    def total_formula_for_save(db, project, revision, rules, records, expected_job=None, *, assisted=False):
        if not can_save_total_formula(rules):
            raise HTTPException(409, "本稿有自定义限定，请先下载备选并由 IP 核对。")
        candidate = total_formula_result(db, project, revision, expected_job, assisted=assisted)
        alternative, _ = verified_total_rules(revision, rules, records, candidate)
        alternative.update(case_evidence_ids=rules["case_evidence_ids"], support_evidence_ids=rules["support_evidence_ids"],
                           claims=rules["claims"], scheme="unique")
        if candidate.get("algorithm_version", 1) < ALIGNMENT_VERSION:
            raise HTTPException(409, "旧试算尚未按当前规则核对连接位置，请重新试算。")
        if total_formula_review_reason(candidate, stage1_preview(alternative)):
            raise HTTPException(409, "请先核对唯一通式的连接位置和正文，再设为基础稿。")
        return alternative, candidate["alignment"]

    @api.post("/api/projects/{project}/stage1-scheme/switch")
    def switch_stage1_scheme(project: str, body: c.SchemeSwitch, user=Depends(current)):
        with store.connection() as db:
            current_project = access(db, project, user)
            batch_id = current_project["batch_id"]
            head_id = current_project["head_id"]
            if not batch_id or not head_id:
                raise HTTPException(409, "当前项目还没有可切换的基础草稿。")
            if body.expected_head is not None and body.expected_head != head_id:
                raise HTTPException(409, "预览后当前稿已更新，请刷新后重新比较。")
            head = scoped(db, "revisions", project, head_id)
            if head["stage"] != 1:
                raise HTTPException(409, "项目已进入后续阶段，不能直接切换第一阶段通式方案。")
            tracks = stage1_scheme_tracks(db, project, batch_id, head)
            target = tracks.get(body.scheme)
            switch_existing = target["revision_id"] if (target and not body.recreate) else None
            if body.expected_target is not None and body.expected_target != switch_existing:
                raise HTTPException(409, "目标方案已更新，请刷新后重新比较。")
            if body.expected_job is not None and switch_existing is not None:
                raise HTTPException(409, "已有新的独立草稿，请刷新后重新比较。")
            if switch_existing is None:
                if body.scheme != "unique":
                    raise HTTPException(409, "当前批次还没有分组通式草稿。")
                source_id = head_id
                job = total_formula_job(db, project, source_id, body.assisted)
                if (not job or job["status"] != "done") and tracks.get("grouped"):
                    alt_id = tracks["grouped"]["revision_id"]
                    alt_job = total_formula_job(db, project, alt_id, body.assisted)
                    if alt_job and alt_job["status"] == "done":
                        source_id, job = alt_id, alt_job
                if not job or job["status"] != "done":
                    raise HTTPException(409, "唯一通式尚未试算完成，请先点击试算唯一通式。")
                if body.expected_job is not None and job["id"] != body.expected_job:
                    raise HTTPException(409, "试算结果已更新，请重新预览。")
                # A prior job can supply a candidate, never the parent or the
                # current version's evidence, restrictions or user decisions.
                if source_id != head_id and decisions_for(db, head_id) != decisions_for(db, source_id):
                    raise HTTPException(409, "试算后人工归属决定已更新，请在当前稿重新试算唯一通式。")
                if source_id != head_id:
                    stage1_drawing.check_switch_history(db, head_id, source_id)
                records = decode(scoped(db, "batches", project, batch_id)["records"])
                alternative, alignment = total_formula_for_save(
                    db, project, source_id, decode(head["data"]), records, job["id"], assisted=body.assisted)
                alternative["parent_id"] = head_id
        if switch_existing is not None:
            if switch_existing != head_id:
                with store.connection(write=True) as wdb:
                    latest_project = access(wdb, project, user)
                    if latest_project["batch_id"] != batch_id or latest_project["head_id"] != head_id:
                        raise HTTPException(409, "批次或当前版本已更新，请刷新后重试。")
                    latest_head = scoped(wdb, "revisions", project, latest_project["head_id"])
                    latest_target = stage1_scheme_tracks(wdb, project, batch_id, latest_head).get(body.scheme)
                    if not latest_target or latest_target["revision_id"] != switch_existing:
                        raise HTTPException(409, "目标方案已更新，请重新预览。")
                    if latest_head["stage"] != 1:
                        raise HTTPException(409, "项目已进入后续阶段，不能直接切换第一阶段通式方案。")
                    if decisions_for(wdb, head_id) != decisions_for(wdb, switch_existing):
                        raise HTTPException(409, "两个方案的人工归属决定不同，请先核对分子追溯中的锁定与历史复用设置。")
                    stage1_drawing.check_switch_history(wdb, head_id, switch_existing)
                    wdb.execute("UPDATE projects SET head_id=? WHERE id=?", (switch_existing, project))
                    audit(wdb, project, user["id"], "project.switch_scheme", switch_existing)
            return {"revision_id": switch_existing, "scheme": body.scheme, "created": False}
        outcome = calculate(records, alternative, [], lambda _: None, alignment=alignment)
        with store.connection(write=True) as db:
            latest_project = access(db, project, user)
            if latest_project["batch_id"] != batch_id or latest_project["head_id"] != head_id:
                raise HTTPException(409, "批次或当前版本已更新，请刷新后重试。")
            latest_job = total_formula_job(db, project, source_id, body.assisted)
            if (not latest_job or latest_job["id"] != job["id"] or latest_job["status"] != "done"
                    or latest_job["result"] != job["result"]):
                raise HTTPException(409, "试算结果已更新，请重新预览。")
            latest_head = scoped(db, "revisions", project, latest_project["head_id"])
            if latest_head["stage"] != 1:
                raise HTTPException(409, "项目已进入后续阶段，不能直接切换第一阶段通式方案。")
            latest_tracks = stage1_scheme_tracks(db, project, batch_id, latest_head)
            if latest_tracks.get("unique") and not body.recreate:
                raise HTTPException(409, "已有新草稿，请重新预览。")
            saved = save_revision(db, project, user["id"], alternative, records, [], "revision.total_formula",
                                  outcome=outcome)
        return {"revision_id": saved["revision_id"], "scheme": "unique", "created": True}

    @api.post("/api/projects/{project}/revisions/{revision}/total-formula/save", status_code=202)
    def save_total_formula(project: str, revision: str, assisted: bool = False, confirm: bool = False,
                           total_job: str | None = None,
                           user=Depends(current)):
        with store.connection() as db:
            if confirm:
                access(db, project, user, review=True)
            rules, records = editable_stage1_rules(db, project, revision, user)
            job = total_formula_job(db, project, revision, assisted)
            expected_job = total_job or (job["id"] if job else None)
            alternative, alignment = total_formula_for_save(
                db, project, revision, rules, records, expected_job, assisted=assisted)
        outcome = calculate(records, alternative, [], lambda _: None, alignment=alignment)
        if confirm and not clean_stage1(outcome):
            raise HTTPException(409, "唯一通式存在变量归属或成文范围差异，请先保存为待核对草稿。")
        with store.connection(write=True) as db:
            if confirm:
                access(db, project, user, review=True)
            rules, records = editable_stage1_rules(db, project, revision, user)
            latest = total_formula_for_save(db, project, revision, rules, records, expected_job, assisted=assisted)
            if latest != (alternative, alignment):
                raise HTTPException(409, "试算结果已更新，请重新预览。")
            saved = save_revision(db, project, user["id"], alternative, records, [], "revision.total_formula",
                                  outcome=outcome)
            if confirm:
                reviewed = scoped(db, "revisions", project, saved["revision_id"])
                job = scoped(db, "jobs", project, saved["job_id"])
                assessments.assess(reviewed, job, encode(records)).bind(db, reviewed, job, False)
                db.execute("UPDATE revisions SET reviewed_by=?,reviewed_at=? WHERE id=?",
                           (user["id"], now(), saved["revision_id"]))
                audit(db, project, user["id"], "revision.review", saved["revision_id"])
                saved["confirmed"] = True
        return saved

    @api.get("/api/projects/{project}/revisions/{revision}/total-formula/word")
    def total_formula_word(project: str, revision: str, assisted: bool = False, chemdraw: bool = False,
                           image_fallback: bool = False,
                           user=Depends(current)):
        with store.connection() as db:
            p = dict(access(db, project, user))
            base = scoped(db, "revisions", project, revision)
            batch = scoped(db, "batches", project, base["batch_id"])
            candidate = total_formula_result(db, project, revision, assisted=assisted)
            records = decode(batch["records"])
            alternative, check = verified_total_rules(revision, decode(base["data"]), records, candidate)
        check = calculate(records, alternative, [], lambda _: None, alignment=check["alignment"])
        data, word_format = checked_draft_docx({**p, "name": p["name"] + " · 唯一通式"},
                                               {"id": revision + " · 比较稿", "stage": 1}, alternative, check, [],
                                               chemdraw=chemdraw, image_fallback=image_fallback)
        suffix = "assisted-total-formula" if assisted else "total-formula"
        if chemdraw and not image_fallback:
            suffix += "-chemdraw"
        return word_attachment(data, f"markush-{revision[:12]}-{suffix}", word_format)

    def editable_figure_rules(db, project, revision, user, total_job, assisted=False):
        rules, records = editable_stage1_rules(db, project, revision, user)
        if total_job is not None:
            rules, _ = total_formula_for_save(db, project, revision, rules, records, total_job, assisted=assisted)
        return rules, records

    def previous_formula_for_unsplit(db, project, revision, rules, records, group, edges, plan):
        pending = plan["pending_groups"]
        if (not pending or not (plan["preserved"] or plan["assignments"])
                or any(item["cuts"] or not item["original"] for item in pending)
                or rules["scope"] != "finite" or group.get("combinations") is not None
                or any(group["name"] in claim.get("combinations", {}) for claim in rules["claims"])):
            return None
        identifiers = {identifier for item in pending for identifier in item["ids"]}
        row = scoped(db, "revisions", project, revision)
        history = trace_sources(db, row, rules, {group["name"]})
        saved = next(g for g in rules["groups"] if g["name"] == group["name"])
        if (identifiers & history.rejected or any(d["id"] in identifiers for d in decisions_for(db, revision))
                or any(saved["assignments"].get(k) != group["assignments"][k] for k in identifiers)):
            return None
        source = history.sources.get(group["name"])
        if not source:
            return None
        original, = source[0]["groups"]
        if (original.get("combinations") is not None
                or not matches_before_chain_extension(group["core"], original["core"], edges)):
            return None
        keys = {record["id"]: record["key"] for record in records if not record["problems"]}
        assignments = {k: parts for k, parts in original["assignments"].items() if k in identifiers}
        try:
            if any(rebuild(original["core"], parts, x_sites=atom_variable_count(original),
                           atom_choices=original.get("atom_choices")) != keys.get(identifier)
                   for identifier, parts in assignments.items()):
                return None
        except (ValueError, RuntimeError):
            return None
        used_names = {item["name"] for item in rules["groups"]}
        stem = f"{group['name'][:80]}（原通式）"
        name = next(candidate for candidate in (stem, *(f"{stem} {i}" for i in range(2, len(used_names) + 2)))
                    if candidate not in used_names)
        retained = {**original, "name": name, "assignments": assignments}
        extended = {**group, "assignments": {identifier: plan["assignments"].get(identifier, parts)
                                           for identifier, parts in group["assignments"].items()
                                           if identifier not in identifiers}}
        for formula in (retained, extended):
            prune_group_sub_definitions(formula)
        return {"original": retained, "extended": extended}

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits")
    def preview_linked_r_splits(project: str, revision: str, body: c.LinkedRSplit, user=Depends(current)):
        with store.connection() as db:
            rules, records = editable_stage1_rules(db, project, revision, user)
            group = next((item for item in rules["groups"] if item["name"] == body.group), None)
            if group is None:
                raise HTTPException(404, "当前基础草稿未引用该通式。")
            saved_group = group
            saved_ids = group["assignments"].keys()
            if body.include_repair_structures and not body.review_exceptions:
                raise ValueError("仅生成异常建议时可附带示例结构。")
            if body.review_exceptions or body.ai_classify:
                if body.assignments is not None and not body.assignments.keys() <= saved_ids:
                    raise ValueError("建议只能使用当前通式已有的编号。")
                version = scoped(db, "revisions", project, revision)
                previous = coverage_snapshot(db, project, version, records)
            if body.assignments is not None:
                group = {**group, "assignments": body.assignments}
        core = molecule(group["core"])
        graph = linked_r_graph(core)
        edges = graph.edges if graph else linked_r_chain(core)
        if body.review_exceptions:
            if (not edges or not body.ai_assign or body.ai_classify or body.reference_id
                    or body.review_cut or body.summary_only or body.remerge or body.strategy or body.retained_fragment):
                raise ValueError("仅可对待处理的相连变量请求 AI 异常建议。")
            feedback = RepairFeedback(saved_group, records, previous, body.include_repair_structures)
            proposal = suggest_chain_cuts(group, records, edges, body.instruction, exceptions=True,
                                          feedback=feedback, graph=graph)
            return preview_repair(rules, records, previous, group, proposal)
        if graph:
            if (body.ai_assign or body.ai_classify or body.reference_id
                    or body.remerge or body.strategy or body.retained_fragment):
                raise ValueError("当前通式按实际连接端点拆分，请从候选中确认切法。")
            cut = tuple(body.review_cut) if body.review_cut is not None else None
            plan = graph_split_plan(group, records, graph, review_cut=cut)
            if body.summary_only:
                return chain_review_summary(group, records, graph.edges, plan=plan)
            eligible = any(len(p["cuts"]) > 1 and not p.get("more_segments") for p in plan["pending_groups"])
            return {**plan, "ai_available": eligible and workbuddy_sdk.available()}
        if body.reference_id is not None:
            if (not edges or not body.review_cut or body.summary_only or body.remerge
                    or body.ai_assign or body.ai_classify or body.strategy or body.retained_fragment):
                raise ValueError("请先选择一组相连变量的切法。")
            return preview_similar_chain_cuts(group, records, edges, body.reference_id, tuple(body.review_cut))
        if body.summary_only and len(edges) <= 1:
            return None
        if len(edges) > 1:
            if body.remerge or body.strategy or body.retained_fragment:
                raise ValueError("多个串联变量请按连接顺序拆分，并核对有歧义的分组。")
            if body.ai_classify:
                proposal = classify_chain_cuts(group, records, edges, body.instruction)
                return preview_repair(rules, records, previous, group, proposal)
            if body.ai_assign:
                return suggest_chain_cuts(group, records, edges, body.instruction)
            cut = tuple(body.review_cut) if body.review_cut is not None else None
            plan = chain_split_plan(group, records, edges, review_cut=cut)
            retained = None
            if cut is None and group["assignments"].keys() == saved_ids:
                with store.connection() as db:
                    retained = previous_formula_for_unsplit(db, project, revision, rules, records, group, edges, plan)
            if body.summary_only:
                summary = chain_review_summary(group, records, edges, plan=plan)
                if retained:
                    summary["retainable"] = len(retained["original"]["assignments"])
                return summary
            ai_available = workbuddy_sdk.available()
            return {**plan, "ai_available": ai_available, "retained_formula": retained,
                    "terminal_rule_available": ai_available and any(
                        pending_terminal_hydrogen_paths(entry, edges) for entry in plan["pending_groups"]
                    )}
        merged = None
        if body.remerge:
            merged = remerge_linked_r_assignments(group)
            group = {**group, "assignments": merged}
        if body.review_cut is not None:
            if len(body.review_cut) != 2:
                raise ValueError("请选择两个相连变量的片段。")
            return apply_review_cut(group, records, body.review_cut)
        if body.ai_assign:
            result = ai_split_linked_r(group, records, instruction=body.instruction)
            return {**result, **({"merged_assignments": merged} if merged is not None else {})}
        if body.strategy is not None:
            result = apply_position_split(group, records, body.strategy)
            return {**result, **({"merged_assignments": merged} if merged is not None else {})}
        result = batch_split(group, records, body.retained_fragment)
        return {**result, **({"merged_assignments": merged} if merged is not None else {})}

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/compare")
    def compare_chain(project: str, revision: str, body: c.ChainComparison, user=Depends(current)):
        began = perf_counter()
        def snapshot():
            with store.connection() as db:
                rules, records = editable_stage1_rules(db, project, revision, user)
                row = scoped(db, "revisions", project, revision)
                if row["reviewed_at"]:
                    raise HTTPException(409, "已审核的基础稿不能直接重新拆分。")
                job = completed_coverage(db, project, revision)
                source = Source.capture(row, records, job)
                decisions = decisions_for(db, revision)
                history = stage1_drawing.history_for(db, revision)
                locked = {d["id"] for d in decisions if d["kind"] == "lock"}
                held, taught = stage1_drawing.history_protection(repair_group(rules,body.group), history)
                protected = {d["id"] for d in decisions} | held
                raw = scoped(db, "batches", project, row["batch_id"])["records"]
                return (source, frozenset(protected), frozenset((locked-held) | taught)), rules, records, row, job, raw

        context, rules, records, version, job, raw = snapshot()
        with store.connection() as db:
            previous = assessments.read(db, version, job, raw).result
        request_key = digest(encode([body.group, body.assignments, sorted(body.excluded_ids)]).encode())
        key = (project, version["batch_id"], revision, user["id"], context, request_key)
        report = compare_chain_plans(rules, records, previous, body, protected_ids=context[1], taught_ids=context[2],
                                     cache=local_trials, snapshot=key)
        # No SQLite connection is held while the local tools or external model run.
        if snapshot()[0] != context:
            raise HTTPException(409, "草稿、示教或核验结果已更新，请重新比较。")
        report["timing"]["request_ms"] = round(1000*(perf_counter()-began))
        return report

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/save-repair", status_code=202)
    def save_linked_repair(project: str, revision: str, body: c.LinkedRRepairSave, user=Depends(current)):
        source, rules, records, previous, _ = edit_snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "该版本已审核，请刷新后重新核对。")
        original = repair_group(rules, body.group.name)
        if body.group.model_dump(exclude={"assignments"}) != c.Group.model_validate(original).model_dump(
                exclude={"assignments"}):
            raise ValueError("批量修正只能更新逐分子取值。通式或允许组合的改动请单独核对。")
        draft, outcome = evaluate_repair(rules, records, previous, body.group.name,
                                         body.group.assignments, body.repair_ids)
        draft.update(parent_id=revision, reason="采用相连变量修正建议并整批复核")
        return submit_edit(project, revision, user, source, "revision.repair", rules, draft,
                           records, previous, outcome=outcome)

    def saved_chain_selection(project, revision, body, user):
        with store.connection() as db:
            rules, records = editable_stage1_rules(db, project, revision, user)
            version = scoped(db, "revisions", project, revision)
            if version["reviewed_at"]:
                raise HTTPException(409, "该版本已审核，请从当前待核对的草稿重新试算。")
            job = scoped(db, "jobs", project, body.job_id)
            result = decode(job["result"]) or {}
            if (job["target"] != revision or job["kind"] != CHAIN_AI_JOB or job["status"] != "done"
                    or result.get("status") != "ready"):
                raise HTTPException(409, "建议已更新，请刷新草稿后再确认。")
            coverage = completed_coverage(db, project, revision)
            raw = scoped(db, "batches", project, version["batch_id"])["records"]
            previous = assessments.read(db, version, coverage, raw).result
        classes = result["classes"]
        if body.class_ids is not None and body.selected_ids is not None:
            raise ValueError("请选择类别或具体编号，不能同时提交两种选择。")
        if body.class_ids is not None:
            selected = set(body.class_ids)
            classes = [item for item in classes if item["ids"][0] in selected]
            if len(classes) != len(selected) or len(selected) != len(body.class_ids):
                raise ValueError("请选择当前建议中的类别。")
        if body.selected_ids is not None:
            selected = set(body.selected_ids)
            if len(selected) != len(body.selected_ids):
                raise ValueError("所选分子编号重复。")
            classes = selected_classes(classes, selected, result.get("recommendations", ()))
            if selected != {key for item in classes for key in item["ids"]}:
                raise ValueError("所选编号不属于该版本的建议，请刷新后再核对。")
        identifiers = [identifier for item in classes for identifier in item["ids"]]
        group = repair_group(rules, result["group"])
        if (len(set(identifiers)) != len(identifiers)
                or not set(identifiers) <= group["assignments"].keys() & result["assignments"].keys()):
            raise ValueError("建议中的编号重复或与当前通式不符。")
        assignments = {identifier: result["assignments"][identifier] for identifier in identifiers}
        source = Source.capture(version, records, coverage, ai=job)
        return rules, records, previous, source, result, group, classes, assignments

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/preview-ai")
    def preview_saved_chain(project: str, revision: str, body: c.LinkedRClassSelection, user=Depends(current)):
        # Reuse the saved model response, including jobs created before this endpoint.
        rules, records, previous, _, result, group, classes, assignments = saved_chain_selection(
            project, revision, body, user)
        proposal = {"assignments": assignments, "classes": classes,
                    "recommendations": selected_classes(result.get("recommendations", []), assignments),
                    "remaining_groups": result.get("remaining_groups", 0)}
        checked = preview_repair(rules, records, previous, group, proposal)
        preview = checked["repair_preview"]
        pending = set(preview["remaining_ids"]).intersection(group["assignments"])
        if preview["can_apply"] and pending:
            edges = linked_r_chain(molecule(group["core"]))
            if len(edges) > 1:
                trial = {**group, "assignments": {**group["assignments"], **checked["assignments"]}}
                plan = chain_split_plan(trial, records, edges)
                preview["pending_groups"] = [
                    {"ids": ids, "sites": item["sites"], "reason": item["reason"],
                     "ring_hydrogen": len(item.get("ring_hydrogen_cuts", ())),
                     "optional_bond": len(item.get("optional_bond_cuts", ()))}
                    for item in plan["pending_groups"]
                    if (ids := [key for key in item["ids"] if key in pending])
                ]
        return {"classes": checked["classes"], "repair_preview": preview}

    @api.post("/api/projects/{project}/revisions/{revision}/linked-r-splits/apply-ai", status_code=202)
    def apply_linked_r_classes(project: str, revision: str, body: c.LinkedRClassSelection, user=Depends(current)):
        rules, records, previous, source, result, group, classes, assignments = saved_chain_selection(
            project, revision, body, user)
        draft, outcome = evaluate_repair(rules, records, previous, group["name"],
                                         {**group["assignments"], **assignments}, list(assignments))
        draft.update(parent_id=revision, reason="确认串联变量的批量归类建议")
        deferred = {key: parts for key, parts in result["assignments"].items() if key not in assignments}
        result.update(status="applied", assigned=len(assignments),
                      deferred_classes=selected_classes(result["classes"], deferred, result.get("recommendations", ())),
                      deferred_assignments=deferred, classes=classes)
        return submit_edit(project, revision, user, source, "revision.chain_ai", rules, draft, records,
                           previous, outcome=outcome, ai_result=result)

    @api.post("/api/projects/{project}/revisions/{revision}/fragment", status_code=202)
    def replace_fragment(project: str, revision: str, body: c.FragmentEdit, total_job: str | None = None,
                         assisted: bool = False, user=Depends(current)):
        source, previous, records, prior, _ = edit_snapshot(project, revision, user, total_job, assisted)
        rules = deepcopy(previous)
        claim_body = stage1_claim_body(rules, stage1_draft(rules))
        known_smiles = {item["smiles"] for item in claim_body["fragments"]}
        for block in claim_body["body"]:
            for entry in (block.get("text_fragments") or {}).values():
                known_smiles.add(entry["smiles"])
        if body.original not in known_smiles:
            raise HTTPException(404, "当前基础草稿未引用该片段。")
        replacement = validate_draft_structure(body.original, body.replacement, replacement_format=body.format)
        if body.linked_site is not None or body.split_id:
            before = draft_attachment_atoms(molecule(body.original))
            after = draft_attachment_atoms(molecule(replacement))
            if before.keys() != after.keys() or any(atom.GetDegree() != 1 for atom in after.values()):
                raise ValueError("请保留全部原有连接端点及编号，每个端点只接一条键。")
            if body.split_id and any(before[port].GetBonds()[0].GetBondType() != atom.GetBonds()[0].GetBondType()
                                     for port, atom in after.items()):
                raise ValueError("请保留所有子变量连接端点原有的键型。")
        groups = [group for group in rules["groups"] if not body.group or group["name"] == body.group]
        if not body.group:
            groups = [g for g in groups if any(
                body.original in combo for combo in (
                    *g["assignments"].values(), *(g.get("combinations") or ()),
                    *(parts for c in rules["claims"] for parts in c["combinations"].get(g["name"], ()))
                )
            )]
            if len(groups) > 1:
                raise HTTPException(409, "多个通式引用这个片段，请指定要修改的通式。")
        found = False
        for group in groups:
            if body.split_id:
                definition = next((item for item in group.get("sub_definitions", [])
                                   if item.get("id") == body.split_id and item.get("source") == "manual"), None)
                if not definition or (body.original != definition["figure"] and
                                      not any(body.original in option_values(option) for option in definition["options"])):
                    raise HTTPException(404, "当前通式的子 R 位定义未引用该片段。")
                replacements = replace_sub_definition_structure(group, definition, body.original, replacement)
            elif body.linked_site is not None:
                prefix = f"R{body.linked_site}="
                updated = prefix + replacement
                if len(updated) > 4000:
                    raise ValueError("修改后的相连变量片段超出 SMILES 长度限制。")
                replacements = {prefix + body.original: updated}
            else:
                replacements = {body.original: replacement}
            found = update_group_fragment_references(group, rules["claims"], replacements) or found
        if not found:
            raise HTTPException(404, "当前编辑位置未引用该片段。")
        rules.update(parent_id=revision, reason="修改总通式备选的片段结构" if total_job else "修改基础稿片段结构")
        return submit_edit(project, revision, user, source, "revision.fragment_edit", previous, rules, records, prior)

    @api.post("/api/projects/{project}/revisions/{revision}/fragment-split/preview")
    def preview_split_fragment(project: str, revision: str, body: c.FragmentSplitEdit, total_job: str | None = None,
                               assisted: bool = False, user=Depends(current)):
        with store.connection() as db:
            rules, _ = editable_figure_rules(db, project, revision, user, total_job, assisted)
        return preview_fragment_split(
            rules, body.original, body.template,
            replacement_format=body.format, group_name=body.group, display_mode=body.display_mode, parent_id=body.parent_id,
        )

    @api.post("/api/projects/{project}/revisions/{revision}/fragment-split", status_code=202)
    def apply_split_fragment(project: str, revision: str, body: c.FragmentSplitEdit, total_job: str | None = None,
                             assisted: bool = False, user=Depends(current)):
        source, previous, records, prior, _ = edit_snapshot(project, revision, user, total_job, assisted)
        rules = deepcopy(previous)
        preview = preview_fragment_split(
            rules, body.original, body.template,
            replacement_format=body.format, group_name=body.group, display_mode=body.display_mode, parent_id=body.parent_id,
        )
        target = next((item for item in rules["groups"] if item["name"] == preview["group"]), None)
        if target is None:
            raise HTTPException(404, "当前基础草稿未找到对应的通式系列。")
        target.setdefault("sub_definitions", []).append(preview["definition"])
        label = "、".join(preview["variables"])
        rules.update(
            parent_id=revision,
            reason=f"将 {preview['site_label']} 片段拆分为子变量 {label}",
        )
        return submit_edit(project, revision, user, source, "revision.fragment_split", previous, rules, records, prior)

    @api.post("/api/projects/{project}/revisions/{revision}/fragment-split/remove", status_code=202)
    def remove_split_fragment(project: str, revision: str, body: c.FragmentSplitRemove, user=Depends(current)):
        source, previous, records, prior, _ = edit_snapshot(project, revision, user)
        rules = deepcopy(previous)
        target = next((item for item in rules["groups"] if item["name"] == body.group), None)
        if target is None:
            raise HTTPException(404, "当前基础草稿未找到对应的通式系列。")
        existing = target.get("sub_definitions", [])
        updated = [item for item in existing if item.get("id") != body.split_id]
        if len(updated) == len(existing):
            raise HTTPException(404, "未找到要撤销的子 R 位拆分。")
        target["sub_definitions"] = updated
        prune_group_sub_definitions(target)
        rules.update(parent_id=revision, reason="撤销片段子 R 位拆分")
        return submit_edit(project, revision, user, source, "revision.fragment_split_remove", previous, rules, records, prior)

    # Both the typed editor and the complete rules form commit the exact server-side plan.
    commits = Stage1Commits(store, worker, access, scoped, editable_stage1_rules, total_formula_job,
                            evidence_rows, lambda: monotonic())

    def edit_snapshot(project, revision, user, total_job=None, assisted=False, *, form=None, editing_group=None):
        with store.connection() as db:
            rules, records = editable_figure_rules(db, project, revision, user, total_job, assisted)
            row = scoped(db, "revisions", project, revision)
            if form is not None:
                if form["batch_id"] != row["batch_id"]:
                    raise HTTPException(409, "批次或草稿已更新，请刷新后再保存。")
                if form["prior_document_ids"]:
                    raise HTTPException(400, "现有技术材料在第三阶段绑定。")
                evidence_rows(db, project, form["case_evidence_ids"], "case")
                evidence_rows(db, project, form["support_evidence_ids"], "support")
            total = scoped(db, "jobs", project, total_job) if total_job is not None else None
            job = completed_coverage(db, project, revision)
            source = Source.capture(row, records, job, total=total, assisted=assisted)
            if total is not None:
                baseline = None
            else:
                raw = scoped(db, "batches", project, row["batch_id"])["records"]
                baseline = assessments.read(db, row, job, raw).result
            history = None
            if total_job is None and (editing_group or form):
                names = {editing_group} if editing_group else set()
                if form:
                    parents = {g["name"]:g["core"] for g in rules["groups"]}
                    names.update(g["name"] for g in form["groups"] if parents.get(g["name"]) != g["core"])
                verified = set(baseline["verified_ids"])
                pending = {g["name"] for g in rules["groups"] if g["assignments"].keys() - verified}
                history = trace_sources(db, row, rules, names & pending)
        if baseline is None:
            baseline = calculate(records, rules, [], lambda _: None, alignment=decode(total["result"]).get("alignment"))
        return source, rules, records, baseline, history

    def drawing_source(project, batch, head, user):
        with store.connection() as db:
            current_project = access(db, project, user)
            if current_project["head_id"] != head or current_project["batch_id"] != batch:
                raise HTTPException(409, "当前批次或基础稿已更新，请重新试算。")
            if head is None:
                records = decode(scoped(db,"batches",project,batch)["records"])
                return Source("",None,fingerprint(encode(records)),""), None, records, None, {}, []
            history = stage1_drawing.history_for(db,head)
            decisions = decisions_for(db,head)
        source, previous, records, prior, _ = edit_snapshot(project,head,user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核的基础稿不能直接整批重拆，请先建立新版本。")
        return source, previous, records, prior, history, decisions

    @api.post("/api/projects/{project}/batches/{batch}/drawing", status_code=202)
    def draw_batch(project: str, batch: str, body: c.Drawing, user=Depends(current)):
        core = normalize_markush_smiles(body.core)
        count = len(body.atom_choices or {})
        mol = molecule(core)
        if {a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomicNum() and a.GetAtomMapNum()} != set(range(1,count+1)):
            raise HTTPException(400, "请为每个标记的骨架原子设置对应的 X 取值。")
        atom_variable_positions(mol,count,atom_choices=body.atom_choices)
        formula = dict(core=core,x_sites=count or None,atom_choices=body.atom_choices)
        source, previous, records, _, history, decisions = drawing_source(project,batch,body.expected_head,user)
        context = stage1_drawing.drawing_context(previous,decisions,history)
        payload = dict(version=stage1_drawing.DRAW_VERSION, formula=formula, expected_head=body.expected_head,
                       check_cut_preference=body.check_cut_preference,
                       rules_digest=source.parent_digest, records=records, **context)
        with store.connection(write=True) as db:
            current = access(db,project,user)
            if current["batch_id"] != batch or current["head_id"] != body.expected_head:
                raise HTTPException(409, "当前批次或基础稿已更新，请重新试算。")
            job = enqueue(db,project,"stage1_draw",batch,payload,"stage1_draw:"+batch+":"+fingerprint(encode(payload)))
        worker.wake.set()
        return {"job_id":job, "ai_available":workbuddy_sdk.available()}

    def draw_owner(project, batch, head, user):
        return commits.owner(project,head,user,"drawing" if head else "drawing_first",batch)

    def drawing_snapshot(project,batch,body,user):
        source, previous, records, prior, history, decisions = drawing_source(project,batch,body.expected_head,user)
        with store.connection() as db:
            job = scoped(db,"jobs",project,body.job_id)
            if job["kind"] != "stage1_draw" or job["target"] != batch or job["status"] != "done":
                raise HTTPException(409, "请等待本批次手绘拆分完成。")
            payload = decode(job["payload"])
            context = stage1_drawing.drawing_context(previous,decisions,history)
            if (payload.get("version") != stage1_drawing.DRAW_VERSION or payload["records"] != records
                    or payload["expected_head"] != body.expected_head or payload["rules_digest"] != source.parent_digest
                    or any(payload[k] != value for k,value in context.items())):
                raise HTTPException(409, "拆分依据已更改，请重新试算。")
            source = replace(source, drawing_job=body.job_id, drawing_digest=fingerprint(job["payload"]+":"+job["result"]))
        return source, previous, records, prior, history, decisions, decode(job["result"])

    @api.get("/api/projects/{project}/batches/{batch}/drawing/draft")
    def read_drawing_draft(project: str, batch: str, user=Depends(current)):
        from .drawing_scratch import read
        with store.connection() as db:
            proj = access(db,project,user)
            if proj["batch_id"] != batch:
                raise HTTPException(409, "已切换批次，请重新加载。")
            return read(db,project,user["id"],batch,proj["head_id"])

    @api.post("/api/projects/{project}/batches/{batch}/drawing/draft")
    def save_drawing_draft(project: str, batch: str, body: c.DrawingScratch, user=Depends(current)):
        from .drawing_scratch import write
        source, *_, trial = drawing_snapshot(project,batch,body,user)
        with store.connection(write=True) as db:
            proj = access(db,project,user)
            if proj["batch_id"]!=batch or proj["head_id"]!=body.expected_head:
                raise HTTPException(409, "基础稿已更改，请重新加载。")
            if body.expected_head and scoped(db,"revisions",project,body.expected_head)["reviewed_at"]:
                raise HTTPException(409, "基础稿已审核，不能再暂存。")
            job = scoped(db,"jobs",project,body.job_id)
            if (job["status"]!="done" or not job["result"]
                    or fingerprint(job["payload"]+":"+job["result"])!=source.drawing_digest):
                raise HTTPException(409, "试算依据已更新，请重新核对。")
            return write(db,project,user["id"],batch,body,trial,source.drawing_digest)

    @api.post("/api/projects/{project}/batches/{batch}/drawing/assist")
    def assist_drawing(project: str, batch: str, body: c.DrawingAssist, user=Depends(current)):
        from .drawing_assist import assist

        source, previous, records, prior, history, decisions, trial = drawing_snapshot(project,batch,body,user)
        def compare(request):
            return drawing_comparison(project,batch,user,source,previous,records,prior,history,decisions,trial,request)
        report = assist(batch,previous,records,prior,history,decisions,trial,body,compare)
        if drawing_snapshot(project,batch,body,user)[0] != source:
            raise HTTPException(409, "整批试算依据已更新，请重新核对。")
        if plan := report.pop("ready_plan"):
            owner = draw_owner(project,batch,body.expected_head,user)
            report["preview_id"] = commits.put(owner,source,"revision.batch_drawing",{"strict":plan})["preview_id"]
        return report

    def drawing_comparison(project,batch,user,source,previous,records,prior,history,decisions,trial,body,request=None):
        if body.scope_option:
            raise HTTPException(409, "范围备选请单独预检，不能与切法比较混用。")
        if body.interpret and body.use_model and not (store.root / CHAIN_AI_SETTING).is_file():
            raise HTTPException(409, "自动建议已关闭，请继续使用本机核对。")
        began = monotonic()
        tools = DrawingTools(batch,previous,records,prior,history,decisions,trial,body)
        state = body.model_dump(exclude={"use_model","instruction","model_mode","include_structures","interpret"})
        if "excluded_ids" not in body.model_fields_set:
            state["excluded_ids"] = [k for k in trial["excluded_ids"] if k not in body.undo_ids]
        key = ("drawing",project,batch,user["id"],source,digest(encode(state).encode()))
        if request is not None and body.use_model:
            tools.cancelled = lambda: from_thread.run(request.is_disconnected)
        report = compare_tools(tools,body,began,fixed=True,cache=local_trials,snapshot=key)
        if body.interpret and report["model_status"]=="interpreted" and not tools.cancelled():
            from .drawing_advisor import combined_interpretation
            report["combined"] = combined_interpretation(tools,report,began)
        return report

    @api.post("/api/projects/{project}/batches/{batch}/drawing/compare")
    def compare_drawing(project: str, batch: str, body: c.DrawingComparison, request: Request, user=Depends(current)):
        started = perf_counter()
        source, previous, records, prior, history, decisions, trial = drawing_snapshot(project,batch,body,user)
        report = drawing_comparison(project,batch,user,source,previous,records,prior,history,decisions,trial,body,request)
        if drawing_snapshot(project,batch,body,user)[0] != source:
            raise HTTPException(409, "整批试算依据已更新，请重新比较。")
        for entry in report["trials"]:
            if entry["proposal"]:
                entry["proposal"] = {k:entry["proposal"][k] for k in ("choice","picks","repair_preview")}
        report["timing"]["request_ms"] = round(1000*(perf_counter()-started))
        return report

    @api.post("/api/projects/{project}/batches/{batch}/drawing/preview")
    def preview_drawing(project: str, batch: str, body: c.DrawingPreview, user=Depends(current)):
        source, previous, records, prior, history, decisions, trial = drawing_snapshot(project,batch,body,user)
        plan = stage1_drawing.make_plan(batch,previous,records,prior,history,trial,body,decisions=decisions)
        owner = draw_owner(project,batch,body.expected_head,user)
        plans = {"strict":plan}
        checked = plan["outcome"]
        scope = checked["draft_scope"]
        # Offer a second *fully checked* document only for a complete first drawing.
        # No saved limits, exclusions, custom clauses or historical choices are rewritten.
        if (previous is None and not body.scope_option and not body.excluded_ids
                and len(plan["rules"]["groups"])==1 and len(checked["verified_ids"])==len(records)
                and scope["extra_count"] and not scope["review"] and not scope["failed_combinations"]
                and not checked["validation"]["issues"] and not plan["summary"].get("preference_review")):
            limited = stage1_drawing.make_plan(batch,previous,records,prior,history,trial,body,
                                               decisions=decisions,limit_pairs=True)
            after = limited["outcome"]
            if (clean_stage1(after) and after["draft_scope"]["limited_groups"]
                    and limited["rules"]["groups"]==plan["rules"]["groups"]
                    and set(after["verified_ids"])==set(checked["verified_ids"])):
                paragraphs = limit_paragraphs(stage1_preview(limited["rules"]))
                if paragraphs:
                    limited["summary"].update(requires_confirmation=True,limit_paragraphs=paragraphs,
                                              original_extras=scope["extra_count"],original_complete=scope["complete"])
                    plans["limited"] = limited
        return commits.put(owner,source,"revision.batch_drawing",plans)

    @api.post("/api/projects/{project}/batches/{batch}/drawing/apply",status_code=202)
    def apply_drawing(project: str, batch: str, body: c.DrawingApply, user=Depends(current)):
        return commits.commit(draw_owner(project,batch,body.expected_head,user),user,body.preview_id,body.choice,body.confirmed)

    def submit_edit(project, revision, user, source, action, previous, draft, records, prior,
                    *, pending=(), outcome=None, ai_result=None, migration=None):
        normalize_evidence(draft)
        if outcome is None:
            alignment = edit_alignment(previous, draft, prior)
            outcome = calculate(records, draft, [], lambda _: None, alignment=alignment)
        summary = summarize_change(previous, draft, prior, outcome, len(records), pending=pending,
                                   migration=migration, records=records)
        plan = {"summary": summary, "rules": draft, "outcome": outcome}
        return commits.submit(project, revision, user, source, action, plan, ai_result=ai_result)

    def edit_stage1_form(project, revision, draft, user):
        source, previous, records, prior, history = edit_snapshot(project, revision, user, form=draft)
        if draft.get("scheme") is None:
            draft["scheme"] = revision_scheme(previous)
        pending, migration = prepare_form_changes(previous, draft, records, history, prior)
        return submit_edit(project, revision, user, source, "revision.save", previous, draft,
                           records, prior, pending=pending, migration=migration)

    @api.post("/api/projects/{project}/revisions/{revision}/changes/apply", status_code=202)
    def apply_changes(project: str, revision: str, body: c.CoreApply, user=Depends(current)):
        owner = commits.owner(project, revision, user, "changes")
        return commits.commit(owner, user, body.preview_id, body.choice, body.confirmed)

    @api.post("/api/projects/{project}/revisions/{revision}/assignment-decisions", status_code=202)
    def save_decisions(project: str, revision: str, body: c.AssignmentDecision, user=Depends(current)):
        source, previous, records, prior, _ = edit_snapshot(project, revision, user)
        if source.reviewed_at:
            raise HTTPException(409, "已审核版本不能直接更改归属决定。")
        label = {"lock":"锁定当前归属", "reject_history":"不复用历史归属", "clear":"撤销归属决定"}[body.action]
        rules = {**previous, "parent_id":revision, "reason":f"{label}（{len(body.lines)} 条）"}
        plan = {"rules":rules, "outcome":prior, "decision_change":body,
                "summary":{"requires_confirmation":False}}
        return commits.submit(project, revision, user, source, "assignment."+body.action, plan)

    def prepare_edit(project, revision, body, total_job, assisted, user):
        source, rules, records, prior, history = edit_snapshot(project, revision, user, total_job, assisted,
                                                               editing_group=body.group)
        if not any(g["name"] == body.group for g in rules["groups"]):
            raise HTTPException(404, "当前基础草稿未引用该结构。")
        plans = plan_edit(rules, records, body, history, prior=prior)
        for key, plan in plans.items():
            reason = "修改总通式备选的结构" if total_job else "修改基础稿结构"
            if body.retry_saved:
                reason = "重算已保存的母核与取值"
            if key == "alternative":
                reason += f"（确认新增 R{plan['summary']['port']} 接回原片段）"
            elif key == "include_unassigned":
                reason += f"（补入 {len(plan['summary']['include_ids'])} 条未归组分子）"
            if key != "alternative" and body.position_strategy:
                selected = next(s for s in plans["strict"]["summary"]["position_choices"]
                                if s["id"] == body.position_strategy)
                reason += "，确认" + selected["title"]
            plan["rules"].update(parent_id=revision, reason=reason)
        owner = commits.owner(project, revision, user, "core", total_job, assisted)
        return commits.put(owner, source, "revision.core_edit", plans)

    @api.post("/api/projects/{project}/revisions/{revision}/core/preview")
    def preview_core(project: str, revision: str, body: c.CoreEdit, total_job: str | None = None,
                     assisted: bool = False, user=Depends(current)):
        return prepare_edit(project, revision, body, total_job, assisted, user)

    @api.post("/api/projects/{project}/revisions/{revision}/core/apply", status_code=202)
    def apply_core(project: str, revision: str, body: c.CoreApply, total_job: str | None = None,
                   assisted: bool = False, user=Depends(current)):
        owner = commits.owner(project, revision, user, "core", total_job, assisted)
        return commits.commit(owner, user, body.preview_id, body.choice, body.confirmed)

    @api.post("/api/projects/{project}/revisions/{revision}/core", status_code=202)
    def replace_core(project: str, revision: str, body: c.CoreEdit, total_job: str | None = None,
                     assisted: bool = False, user=Depends(current)):
        preview = prepare_edit(project, revision, body, total_job, assisted, user)
        if preview["strict"]["requires_confirmation"]:
            raise HTTPException(409, detail=preview)
        action = c.CoreApply(preview_id=preview["preview_id"], choice="strict")
        return apply_core(project, revision, action, total_job, assisted, user)

    @api.post("/api/projects/{project}/revisions/{revision}/restore", status_code=202)
    def restore_revision(project: str, revision: str, expected_head: str | None = None, user=Depends(current)):
        with store.connection(write=True) as db:
            row = access(db, project, user)
            if not expected_head or row["head_id"] != expected_head:
                raise HTTPException(409, "当前草稿已更新，请刷新并重新确认要恢复的版本。")
            target = scoped(db, "revisions", project, revision)
            if target["batch_id"] != row["batch_id"]:
                raise HTTPException(409, "该历史版本属于之前的分子批次，无法直接恢复到当前批次。")
            if target["id"] == row["head_id"]:
                raise HTTPException(409, "当前已处于该版本，无需恢复。")
            batch = scoped(db, "batches", project, row["batch_id"])
            records = decode(batch["records"])
            rules = decode(target["data"])
            previous_reason = (rules.get("reason") or "").strip()
            restore_note = f"恢复至版本 {revision[:8]}"
            rules["reason"] = f"{restore_note}（原说明：{previous_reason}）"[:2000] if previous_reason else restore_note
            rules["batch_id"] = row["batch_id"]
            rules["parent_id"] = row["head_id"]
            rules["stage"] = target["stage"]
            alignment = None
            if target["stage"] == 1:
                rules["scheme"] = revision_scheme(rules)
                original = db.execute("""SELECT result,payload FROM jobs WHERE project_id=?
                                         AND target=? AND kind='coverage'""", (project, revision)).fetchone()
                if original:
                    alignment = (decode(original["result"] or original["payload"]) or {}).get("alignment")
            prior = prior_documents(db, project, rules.get("prior_document_ids") or []) if rules.get("prior_document_ids") else []
            result = save_revision(db, project, user["id"], rules, records, prior, "revision.restore", alignment=alignment)
        worker.wake.set()
        return result

    def review_source(db, project, revision, user):
        row = access(db, project, user, review=True)
        version = scoped(db, "revisions", project, revision)
        if row["head_id"] != revision or row["batch_id"] != version["batch_id"]:
            raise HTTPException(409, "请审核当前版本。")
        if version["reviewed_at"]:
            raise HTTPException(409, "该版本已确认。")
        task = db.execute("""SELECT id,status,result,
                          (SELECT generation FROM stage1_scope_progress WHERE revision_id=jobs.target) AS scope_generation
                          FROM jobs WHERE project_id=? AND target=? AND kind='coverage'""",
                          (project, revision)).fetchone()
        if not task or task["status"] != "done" or not task["result"]:
            raise HTTPException(409, "等待核算完成。")
        records = scoped(db, "batches", project, version["batch_id"])["records"] if version["stage"] == 1 else None
        return version, task, records

    @api.post("/api/projects/{project}/revisions/{revision}/review")
    def review_revision(project: str, revision: str, body: c.Review, user=Depends(current)):
        with store.connection() as db:
            version, task, raw_records = review_source(db, project, revision, user)
        assessment = None
        acknowledged = False
        if version["stage"] == 1:
            with store.connection() as db:
                assessment = assessments.read(db, version, task, raw_records)
            if body.expected_result_digest and body.expected_result_digest != assessment.summary["current"]["result_digest"]:
                raise HTTPException(409, "核验依据已更新，请刷新后重新确认。")
            result = assessment.result
            if not clean_stage1(result):
                if not body.acknowledge_differences:
                    raise HTTPException(409, "基础版本存在覆盖差异、待确认项或成文待核对项。请核对差异，或勾选确认差异后继续。")
                acknowledged = True
        else:
            result = decode(task["result"])
        with store.connection(write=True) as db:
            # Re-check permissions and the exact snapshot after any expensive reassessment.
            if review_source(db, project, revision, user) != (version, task, raw_records):
                raise HTTPException(409, "草稿或核验结果已更新，请刷新后重新确认。")
            if assessment:
                if assessment.summary["reassessed"] and not body.expected_result_digest:
                    raise HTTPException(409, "旧版核验已重新计算，请先查看当前复评结果再确认。")
                assessment.bind(db, version, task, acknowledged)
            if version["stage"] > 1 and scope_blocked(result):
                raise HTTPException(409, "请处理回拼、输入和有限条款范围问题后再确认。")
            if version["stage"] == 2:
                if result["missing_ids"]:
                    raise HTTPException(409, "分层拓展的独立项整体需覆盖基础输入；排除结构请进入现有技术修订阶段。")
                rules = decode(version["data"])
                evidence_rows(db, project, rules["case_evidence_ids"], "case")
                evidence_rows(db, project, rules["support_evidence_ids"], "support")
            if version["stage"] == 3:
                rules = decode(version["data"])
                snapshot = rules.get("prior_review", {}).get("evidence_signature")
                if snapshot and snapshot != evidence_signature(prior_documents(db, project, rules["prior_document_ids"])):
                    raise HTTPException(409, "指定材料的证据已更新，请重新对照并保存新版本。")
                if not snapshot:
                    records = decode(scoped(db, "batches", project, version["batch_id"])["records"])
                    if scope_blocked(calculate(records, rules, [], lambda _: None)):
                        raise HTTPException(409, "旧版本需重新核算并处理条款范围问题。")
            if version["stage"] == 3 and not body.note:
                raise HTTPException(400, "请记录该阶段的人工复核依据。")
            db.execute("UPDATE revisions SET reviewed_by=?,reviewed_at=? WHERE id=?", (user["id"], now(), revision))
            audit_note = body.note.strip()
            if acknowledged:
                audit_note = (audit_note + " [已知悉差异并确认]").strip()
            audit(db, project, user["id"], "revision.review", revision + (" " + audit_note if audit_note else ""))
        return {"ok": True}

    @api.get("/api/projects/{project}/revisions/{revision}/word")
    def word(project: str, revision: str, chemdraw: bool = False, image_fallback: bool = False,
             grouped_preview: bool = False, user=Depends(current)):
        with store.connection() as db:
            p = dict(access(db, project, user))
            row = dict(scoped(db, "revisions", project, revision))
            rules = decode(row["data"])
            result = db.execute("SELECT id,status,result FROM jobs WHERE kind='coverage' AND target=? AND project_id=?",
                                (revision, project)).fetchone()
            refs = evidence_rows(db, project, rules["case_evidence_ids"] + rules["support_evidence_ids"], allow_withdrawn=True)
            if row["stage"] >= 2 and (not result or result["status"] != "done"):
                raise HTTPException(409, "请等待草稿完成核算后再导出。")
            if chemdraw and (row["stage"] != 1 or not result or result["status"] != "done"):
                raise HTTPException(409, "ChemDraw Word 可在基础草稿核算完成后导出。")
            outcome = (decode(result["result"]) or {}) if result else {}
            if row["stage"] == 1 and result and result["status"] == "done":
                raw_records = scoped(db, "batches", project, row["batch_id"])["records"]
                assessment = assessments.read(db, row, result, raw_records)
                outcome = assessment.result
                reviewed = assessment.summary["reviewed"]
                row["review_matches"] = bool(reviewed and reviewed["result_digest"] ==
                                             assessment.summary["current"]["result_digest"])
            if grouped_preview:
                if row["stage"] != 1 or not outcome.get("exact"):
                    raise HTTPException(409, "当前没有通过核对的完整分组通式。")
                records = scoped(db, "batches", project, row["batch_id"])["records"]
                preview = complete_grouped_preview(row["data"], records)
                if not preview:
                    raise HTTPException(409, "当前没有通过核对的完整分组通式。")
                rules, _, outcome = preview
                row.update(reviewed_at=None, review_matches=False)
            comparison = revision_comparison(db, project, row, outcome)
            note = review_note(db, project, row) if row["stage"] == 3 else ""
        data, word_format = checked_draft_docx(p, row, rules, outcome, refs, comparison=comparison, review_note=note,
                                               chemdraw=chemdraw, image_fallback=image_fallback)
        with store.connection(write=True) as db:
            audit(db, project, user["id"], "revision.export", revision)
        suffix = ("-grouped" if grouped_preview else "") + ("-chemdraw" if chemdraw and not image_fallback else "")
        return word_attachment(data, f"markush-{revision[:12]}{suffix}", word_format)

