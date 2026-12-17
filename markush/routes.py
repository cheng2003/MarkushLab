import logging
import os
from functools import lru_cache
from time import monotonic
from pathlib import Path
from typing import Literal

from fastapi import Depends, File, HTTPException, Response, UploadFile

from . import contracts as c
from . import layering_models
from . import pdf_vision
from . import stage1_assist
from . import scope_progress
from . import structure_locks
from . import workbuddy_sdk
from .assignment_trace import input_assignment_trace
from .candidate_comparison import DEMO_CSV
from .chemdraw import EditableFigures, word_available
from .chemistry import import_csv, molecule, normalize_markush_smiles
from .deepseek_layering import available as deepseek_available
from .export import DraftRenderingError, claim_content, draft_docx, structure_references
from .fragment_split import prune_group_sub_definitions
from .linked_r_batch import CHAIN_AI_JOB, CHAIN_AI_SETTING, linked_r_chain, summarize_applied_chain_cuts
from .stage1_commit import Stage1Commits
from .stage1_decisions import decision_options, decisions_for
from .managed_agents import available as workbuddy_api_available
from .spreadsheet import import_xlsx
from .stage1_assessments import Stage1Assessments
from .stage1_validation import (
    RENDER_VERSION, VERSION as VALIDATION_VERSION, clean_stage1, current_validation, stage1_preview,
)
from .storage import (
    LOCAL_PREVIEW_USER, audit, decode, digest, encode, enqueue, now, reusable_guidance,
    save_revision, uid,
)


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
    result = decode(row["result"]) if full else None
    if result and row["kind"] in ("total_formula", stage1_assist.JOB_KIND):
        from .formula_design import public_result
        result = public_result(result)
    return {**{key: row[key] for key in ("id", "kind", "status", "target", "progress", "error", "created")},
            "timing": {key: value for key, value in (decode(row["timing"]) or {}).items() if key != "workload"} or None,
            "result": result}


def _formula_job_view(job):
    """Display the stored drawing immediately. A thumbnail alone never enables adoption."""
    if not job:
        return None
    view = job_view(job, False)
    if job["status"] == "done":
        result = decode(job["result"]) or {}
        group = result.get("group")
        if result.get("status") == "verified" and group and group.get("core"):
            view["thumbnail"] = {key: group.get(key) for key in ("name", "core", "x_sites", "x1")}
    return view


@lru_cache(maxsize=64)
def _cached_stage1_preview(serialized_rules, inherit):
    return stage1_preview(decode(serialized_rules), inherit=inherit)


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
    if rules.get("title") in ("唯一通式草稿", "单一通式草稿"):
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
    from .chain_advisor import LocalTrialCache
    from .stage1_api.drawing import drawing_router
    from .stage1_api.edits import Stage1Edits, edit_router
    from .stage1_api.formulas import (can_save_total_formula, complete_grouped_preview, editable_stage1_rules,
                                      formula_router, total_formula_job, require_model_available, assisted_total_input)
    from .stage1_api.linked import linked_router
    local_trials = LocalTrialCache()
    from .work import calculate, compare_prior, coverage_snapshot, groups_for_claim, range_comparison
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

    @api.get("/api/projects/{project}/members")
    def members(project: str, user=Depends(current)):
        with store.connection() as db:
            access(db, project, user, review=True)
            return [dict(row) for row in db.execute(
                """SELECT u.username,m.role FROM members m JOIN users u ON u.id=m.user_id
                   WHERE m.project_id=? ORDER BY m.role DESC,u.username""", (project,))]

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

    from .workspace import install_workspace
    install_workspace(api, store, worker, current, access, scoped, job_view, layering_enabled_for)
    from .workspace_compare import install_compare
    install_compare(api, store, current, access, scoped)

    def activate_batch(db, project, filename, checksum, records, source_batch_id=None, draft_author=None,
                       synthetic_demo=False, validate_only=False):
        identifier = uid()
        db.execute("""INSERT INTO batches(id,project_id,filename,sha256,records,created,source_batch_id)
                      VALUES(?,?,?,?,?,?,?)""",
                   (identifier, project, filename, checksum, encode(records), now(), source_batch_id))
        db.execute("UPDATE projects SET batch_id=?,head_id=NULL WHERE id=?", (identifier, project))
        if validate_only:
            return {"batch_id": identifier, "job_id": None}
        job = enqueue(db, project, "scaffolds", identifier,
                      {"records": records, "draft_author": draft_author, "synthetic_demo": synthetic_demo},
                      "scaffolds:" + identifier)
        return {"batch_id": identifier, "job_id": job}

    def save_batch(project, user, raw, filename, auto_draft, synthetic_demo=False, *, validate_only=False):
        parser = {".csv": import_csv, ".xlsx": import_xlsx}.get(Path(filename).suffix.casefold())
        if parser is None:
            raise HTTPException(415, "请上传 Excel（.xlsx）或 CSV 文件。旧版 .xls 请先另存为 .xlsx。")
        records = parser(raw, retain_unspecified=True)
        with store.connection(write=True) as db:
            existing = access(db, project, user)
            if validate_only and existing["batch_id"]:
                raise HTTPException(409, "项目已有输入。请新建项目，保留原批次和已保存方案。")
            result = activate_batch(db, project, filename[:180], digest(raw), records,
                                    draft_author=user["id"] if auto_draft else None,
                                    synthetic_demo=synthetic_demo, validate_only=validate_only)
            audit(db, project, user["id"], "batch.import", result["batch_id"])
        if result["job_id"]:
            worker.wake.set()
        return result

    @api.post("/api/projects/{project}/imports", status_code=202)
    def upload_molecules(project: str, file: UploadFile = File(...), auto_draft: bool = False,
                         start: Literal["validate_only"] | None = None, user=Depends(current)):
        if start and auto_draft:
            raise HTTPException(409, "仅导入与自动成稿不能同时使用。")
        with store.connection() as db:
            access(db, project, user)
        limit = 5 * 1024 * 1024
        raw = file.file.read(limit + 1)
        if len(raw) > limit:
            raise HTTPException(413, "分子文件超过 5 MB。")
        return save_batch(project, user, raw, file.filename or "input.csv", auto_draft,
                          validate_only=start == "validate_only")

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
            if row["kind"] in ("pdf_ai_ocr", CHAIN_AI_JOB):
                raise HTTPException(409, "上次授权仅限当次操作。请从原页精读或切分归属重新确认。")
            if row["kind"] in ("pdf", "pdf_ocr"):
                db.execute("UPDATE jobs SET payload=json_remove(payload,'$.allow_external') WHERE id=?", (job,))
            if row["kind"] == stage1_assist.JOB_KIND:
                if decode(row["payload"]).get("refine"):
                    raise HTTPException(409, "请从当前通式重新确认发送调整要求。")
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
            return edits.save_form(project, body.parent_id, rules, user)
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
            serial, manual = saved_manuscript(db, project, row["batch_id"], revision) if row["stage"] == 1 else (0, {})
            payload = {"manuscript": {"serial": serial, "edits": len(manual)}, "revision": version_view(row), "job": {**job_view(job, False), "result": display_result}, "delta": delta,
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
                       "structure_locks": structure_locks.public(structure_locks.for_revision(db, revision))
                                          if row["stage"] == 1 else [],
                       "stage1_schemes": stage1_schemes,
                       "grouped_stage1_reference": grouped_reference,
                       "linked_chain_report": chain_report,
                       "total_formula_job": _formula_job_view(total_job),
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

    # Both the typed editor and the complete rules form commit the exact server-side plan.
    commits = Stage1Commits(store, worker, access, scoped, editable_stage1_rules, total_formula_job,
                            evidence_rows, lambda: monotonic())
    edits = Stage1Edits(store, assessments, commits)
    from .workspace_cut import install_cuts
    from .workspace_review import install_review
    install_cuts(api, edits, current)
    install_review(api, edits, current, access, scoped, word_attachment)
    from .workspace_assignments import install_assignments
    install_assignments(api, edits, current)
    from .workspace_merge import install_merge
    install_merge(api, edits, current)
    from .workspace_manuscript import install_manuscript
    from .workspace_manuscript import _saved as saved_manuscript
    working_copy = install_manuscript(api, edits, current, access, scoped, word_attachment)
    api.include_router(formula_router(store, worker, current, assessments))
    api.include_router(edit_router(edits, current))
    api.include_router(linked_router(edits, current, local_trials))
    api.include_router(drawing_router(edits, worker, current, local_trials))

    @api.post("/api/projects/{project}/revisions/{revision}/restore", status_code=202)
    def restore_revision(project: str, revision: str, expected_head: str | None = None,
                         keep_text: bool = False, user=Depends(current)):
        return copy_revision(project, revision, expected_head, user, editable=False, keep_text=keep_text)

    @api.post("/api/projects/{project}/revisions/{revision}/editable-copy", status_code=202)
    def editable_copy(project: str, revision: str, user=Depends(current)):
        # The URL identifies the exact reviewed head shown at confirmation time.
        return copy_revision(project, revision, revision, user, editable=True)

    def copy_revision(project, revision, expected_head, user, *, editable, keep_text=False):
        with store.connection(write=True) as db:
            row = access(db, project, user)
            if not expected_head or row["head_id"] != expected_head:
                raise HTTPException(409, "当前草稿已更新，请刷新并重新确认要恢复的版本。")
            target = scoped(db, "revisions", project, revision)
            if target["batch_id"] != row["batch_id"]:
                raise HTTPException(409, "该历史版本属于之前的分子批次，无法直接恢复到当前批次。")
            if editable and (target["stage"] != 1 or not target["reviewed_at"]):
                raise HTTPException(409, "仅可从当前已审核的基础稿建立修订版。")
            if not editable and target["id"] == row["head_id"]:
                raise HTTPException(409, "当前已处于该版本，无需恢复。")
            batch = scoped(db, "batches", project, row["batch_id"])
            records = decode(batch["records"])
            rules = decode(target["data"])
            previous_reason = (rules.get("reason") or "").strip()
            restore_note = f"从已审核版本 {revision[:8]} 建立修订稿" if editable else f"恢复至版本 {revision[:8]}"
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
            action = "revision.editable_copy" if editable else "revision.restore"
            result = save_revision(db, project, user["id"], rules, records, prior, action, alignment=alignment, disposition_source=revision)
            if not editable and target["stage"] == 1:
                # Parent stays the current head for history and lock checks. Even an empty
                # snapshot must stop text inheritance at the chosen historical version.
                text_version = expected_head if keep_text else revision
                _, snapshot = saved_manuscript(db, project, row["batch_id"], text_version)
                db.execute("""INSERT INTO workspace_manuscripts(project_id,batch_id,revision_id,actor,created,edits)
                              VALUES(?,?,?,?,?,?)""", (project, row["batch_id"], result["revision_id"],
                                                       user["id"], now(), encode(snapshot)))
                result["text_source"] = text_version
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
                serial, manual = saved_manuscript(db, project, version["batch_id"], revision)
                if body.manuscript_serial is not None and serial != body.manuscript_serial:
                    raise HTTPException(409, "正文已在另一窗口更新，请重新核对。")
                if manual:
                    if not body.acknowledge_differences or body.manuscript_serial != serial:
                        raise HTTPException(409, "当前版本另有人工正文。请核对后明确仅确认系统基础稿。")
                    acknowledged = True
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
            if assessment and manual:
                audit_note += f" [仅系统基础稿，未确认人工稿 {serial}]"
            if acknowledged:
                audit_note = (audit_note + " [已知悉差异并确认]").strip()
            audit(db, project, user["id"], "revision.review", revision + (" " + audit_note if audit_note else ""))
        return {"ok": True}

    @api.get("/api/projects/{project}/revisions/{revision}/word")
    def word(project: str, revision: str, chemdraw: bool = False, image_fallback: bool = False,
             grouped_preview: bool = False, system_only: bool = False, user=Depends(current)):
        with store.connection() as db:
            p = dict(access(db, project, user))
            row = dict(scoped(db, "revisions", project, revision))
            rules = decode(row["data"])
            result = db.execute("SELECT id,status,result FROM jobs WHERE kind='coverage' AND target=? AND project_id=?",
                                (revision, project)).fetchone()
            refs = evidence_rows(db, project, rules["case_evidence_ids"] + rules["support_evidence_ids"], allow_withdrawn=True)
            serial, manual = saved_manuscript(db, project, row["batch_id"], revision) if row["stage"] == 1 else (0, {})
            if manual and not grouped_preview and not system_only:
                if p["head_id"] != revision:
                    raise HTTPException(409, "历史版含人工正文，请先恢复为新版本，或明确选择系统基础稿。")
                return working_copy(project, revision, user, chemdraw, image_fallback, serial)
            if (row["stage"] >= 2 or chemdraw) and (not result or result["status"] != "done"):
                raise HTTPException(409, "请等待草稿完成核算后再导出。")
            outcome = (decode(result["result"]) or {}) if result else {}
            if row["stage"] == 1 and result and result["status"] == "done":
                raw_records = scoped(db, "batches", project, row["batch_id"])["records"]
                assessment = assessments.read(db, row, result, raw_records)
                outcome = assessment.result
                reviewed = assessment.summary["reviewed"]
                row["review_matches"] = bool(not manual and reviewed and reviewed["result_digest"] ==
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
        return word_attachment(data, f"markush-{revision[:12]}{suffix}"+("-system" if manual else ""), word_format)
