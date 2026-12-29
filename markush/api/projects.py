"""Projects, membership and project snapshots."""
from unicodedata import normalize

from fastapi import Depends, HTTPException, Request, Response
from markush import contracts as c
from markush.agents.providers import layering_models
from markush.documents import pdf_vision
from markush.agents import scaffold_assist as stage1_assist
from markush.claims import scope_progress
from markush.agents.providers import workbuddy_sdk
from markush.agents.providers.deepseek_layering import available as deepseek_available
from markush.linked_r_batch import chain_advice_enabled
from markush.revisions.validation import RENDER_VERSION, VERSION as VALIDATION_VERSION
from markush.claims.generalization_rules import upper_opinion_basis
from markush.storage import audit, decode, now, uid
from markush.projects.preview_permission import permission
from markush.projects.access import (
    missing, access, action_access, scoped, evidence_rows, layering_enabled_for, live_user, stable_read, visible_projects,
)
from markush.revisions.queries import add_review_flags, job_view, version_view
from markush.formulas.display import version_caption


def _project_name_key(name):
    return " ".join(normalize("NFC", name).split()).lower()


def install_projects(api, store, current, workbuddy_api_available):
    @api.get("/api/projects")
    def projects(user=Depends(current)):
        with store.connection() as db:
            return visible_projects(db, user)

    @api.post("/api/projects", status_code=201)
    def create_project(body: c.NewProject, user=Depends(current)):
        with store.connection(write=True) as db:
            # The write transaction serializes concurrent creates from separate tabs.
            names = db.execute("SELECT name FROM projects WHERE created_by=? AND deleted_at IS NULL",
                               (user["id"],))
            requested = _project_name_key(body.name)
            if any(_project_name_key(row["name"]) == requested for row in names):
                raise HTTPException(409, "你已创建同名项目，请换一个名称，或从“切换项目”打开原项目。")
            identifier = uid()
            db.execute("INSERT INTO projects(id,name,description,created,created_by) VALUES(?,?,?,?,?)",
                       (identifier, body.name, body.description, now(), user["id"]))
            db.execute("INSERT INTO members VALUES(?,?,?)", (identifier, user["id"], "reviewer"))
            audit(db, identifier, user["id"], "project.create", identifier)
        return {"id": identifier}

    @api.delete("/api/projects/{project}", status_code=204)
    def delete_project(project: str, user=Depends(current)):
        with store.connection(write=True) as db:
            action_access(db, project, user, "manage")
            db.execute("UPDATE projects SET deleted_at=? WHERE id=?", (now(), project))
            db.execute("UPDATE documents SET shared=0 WHERE project_id=? AND shared=1", (project,))
            db.execute("""UPDATE case_guidance SET withdrawn=1 WHERE withdrawn=0
                          AND opinion_id IN (SELECT id FROM opinions WHERE project_id=?)""", (project,))
            db.execute("""UPDATE jobs SET status='cancelled',progress='项目已删除'
                          WHERE project_id=? AND status IN ('queued','running')""", (project,))
            audit(db, project, user["id"], "project.delete", project)
        return Response(status_code=204)

    @api.get("/api/projects/{project}/preview-permission")
    def preview_permission(project: str, request: Request, user=Depends(current)):
        return stable_read(store, lambda db: permission(db, project, user, request))

    @api.put("/api/projects/{project}/preview-permission")
    def set_preview_permission(project: str, request: Request, body: c.ProjectPreviewPermission,
                               user=Depends(current)):
        with store.connection(write=True) as db:
            return permission(db, project, user, request, body)

    @api.get("/api/projects/{project}/members")
    def members(project: str, user=Depends(current)):
        def read(db):
            head = action_access(db, project, user, "manage")
            return [dict(row, is_owner=bool(row["is_owner"])) for row in db.execute(
                """SELECT u.username,m.role,u.id IS ? AS is_owner
                   FROM members m JOIN users u ON u.id=m.user_id
                   WHERE m.project_id=? ORDER BY is_owner DESC,u.username""", (head["created_by"], project))]

        return stable_read(store, read)

    @api.put("/api/projects/{project}/members")
    def member(project: str, body: c.Member, user=Depends(current)):
        with store.connection(write=True) as db:
            action_access(db, project, user, "manage")
            target = db.execute("SELECT id FROM users WHERE username=?", (body.username,)).fetchone()
            if not target:
                missing()
            # Both legacy request values mean "invite". Never rewrite an existing
            # membership or grant a new reviewer role to an older installation.
            added = db.execute(
                """INSERT INTO members(project_id,user_id,role) VALUES(?,?,'editor')
                   ON CONFLICT(project_id,user_id) DO NOTHING""", (project, target["id"]))
            if added.rowcount:
                audit(db, project, user["id"], "member.add", target["id"])
        return {"ok": True}

    @api.get("/api/projects/{project}")
    def project_detail(project: str, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            row = access(db, project, user)
            batch = scoped(db, "batches", project, row["batch_id"]) if row["batch_id"] else None
            labels = {}

            def list_entry(item):
                view = version_view(item)
                data = view.pop("data")
                if view["stage"] == 1:
                    view["formula_view"] = version_caption(data, labels)
                return {**view, "data": None}

            versions = [list_entry(item) for item in db.execute(
                """SELECT r.*, (SELECT json_extract(j.result,'$.validation.status') FROM jobs j
                       WHERE j.project_id=r.project_id AND j.target=r.id AND j.kind='coverage'
                         AND j.status='done' AND json_extract(j.result,'$.validation.version')=?
                         AND json_extract(j.result,'$.validation.render_version')=?
                       ORDER BY j.created DESC,j.rowid DESC LIMIT 1) AS validation_status
                   FROM revisions r WHERE r.project_id=? ORDER BY r.created DESC,r.rowid DESC""",
                (VALIDATION_VERSION, RENDER_VERSION, project))]
            add_review_flags(db, project, versions)
            scope_progress.apply_statuses(db, project, {v["id"]:v for v in versions})
            jobs = [job_view(item, False, db=db) for item in db.execute(
                "SELECT * FROM jobs WHERE project_id=? ORDER BY created DESC,rowid DESC LIMIT 40", (project,))]
            docs = [dict(item) for item in db.execute(
                """SELECT d.*,p.result AS parsed,p.status AS index_status,o.status AS ocr_status,o.progress AS ocr_progress,
                          o.error AS ocr_error,o.result AS ocr_result,
                          a.status AS ai_ocr_status,a.progress AS ai_ocr_progress,a.error AS ai_ocr_error
                   FROM documents d
                   JOIN projects source ON source.id=d.project_id AND source.deleted_at IS NULL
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
                    if item["task"] == "upper_layering":
                        item["opinion_token"], _ = upper_opinion_basis(db, item["body"])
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
                    "layering_enabled": layering_enabled_for(live_user(db, user["id"])),
                    "deepseek_layering": deepseek_ready,
                    "workbuddy_api": api_ready,
                    "layering_auto": api_ready or sdk_ready,
                    "layering_case_preview": True,
                    "layering_provider": provider,
                    "layering_models": layering_models.options() if provider == "workbuddy_sdk" else [],
                    "layering_default_model": layering_models.DEFAULT_MODEL if provider == "workbuddy_sdk" else None,
                    "chain_ai_auto": chain_advice_enabled(store.root),
                    "pdf_vision_available": pdf_vision.enabled(),
                    "ai_queue": workbuddy_sdk.queue_status(),
                    "stage1_model_available": stage1_assist.available()}

    @api.get("/api/projects/{project}/batches/{batch}")
    def batch_detail(project: str, batch: str, user=Depends(current)):
        def read(db):
            access(db, project, user)
            return scoped(db, "batches", project, batch)

        row = stable_read(store, read)
        return {**dict(row), "records": decode(row["records"])}
