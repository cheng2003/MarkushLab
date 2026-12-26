"""Molecule imports, scaffold runs and job control."""
from pathlib import Path
from typing import Literal
from fastapi import Depends, File, HTTPException, UploadFile
from markush import contracts as c
from markush.agents import scaffold_assist as stage1_assist
from markush.agents.candidate_comparison import DEMO_CSV
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.jobs.consent import LOCAL_DOCUMENT_JOBS, MODEL_JOBS, local_document_payload
from markush.projects.spreadsheet import import_xlsx
from markush.storage import audit, decode, digest, encode, enqueue, now, revoke_inactive_drafts, uid
from markush.api.formulas.drawing import drawing_read
from markush.api.formulas.schemes import require_model_available, assisted_total_input
from markush.projects.access import access, action_access, scoped
from markush.revisions.queries import job_view


def install_batches(api, store, worker, current):
    def activate_batch(db, project, filename, checksum, records, source_batch_id=None, draft_author=None,
                       demo_actor=None, validate_only=False):
        identifier = uid()
        db.execute("""INSERT INTO batches(id,project_id,filename,sha256,records,created,source_batch_id)
                      VALUES(?,?,?,?,?,?,?)""",
                   (identifier, project, filename, checksum, encode(records), now(), source_batch_id))
        db.execute("UPDATE projects SET batch_id=?,head_id=NULL WHERE id=?", (identifier, project))
        if validate_only:
            return {"batch_id": identifier, "job_id": None}
        payload = {"records": records, "draft_author": draft_author, "synthetic_demo": bool(demo_actor)}
        if demo_actor:
            payload["demo_actor"] = demo_actor
        job = enqueue(db, project, "scaffolds", identifier, payload, "scaffolds:" + identifier)
        if draft_author:
            audit(db, project, draft_author, "draft.request", job)
        return {"batch_id": identifier, "job_id": job}

    def save_batch(project, user, raw, filename, auto_draft, synthetic_demo=False, *, validate_only=False):
        parser = {".csv": import_csv, ".xlsx": import_xlsx}.get(Path(filename).suffix.casefold())
        if parser is None:
            raise HTTPException(415, "请上传 Excel（.xlsx）或 CSV 文件。旧版 .xls 请先另存为 .xlsx。")
        records = parser(raw, retain_unspecified=True)
        with store.connection(write=True) as db:
            existing = action_access(db, project, user, "draft")
            if validate_only and existing["batch_id"]:
                raise HTTPException(409, "项目已有输入。请新建项目，保留原批次和已保存方案。")
            result = activate_batch(db, project, filename[:180], digest(raw), records,
                                    draft_author=user["id"] if auto_draft else None,
                                    demo_actor=user["id"] if synthetic_demo else None, validate_only=validate_only)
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
                                  AND request_key NOT LIKE 'workspace:%'
                                  AND status IN ('queued','running') LIMIT 1""", (project, batch)).fetchone()
            if pending:
                return {"job_id": pending["id"]}
            original = db.execute("""SELECT json_extract(payload, '$.synthetic_demo') AS synthetic FROM jobs
                                     WHERE project_id=? AND request_key=?""", (project, "scaffolds:" + batch)).fetchone()
            payload = {"records": decode(source["records"]), "synthetic_demo": bool(original and original["synthetic"])}
            if payload["synthetic_demo"]:
                payload["demo_actor"] = user["id"]
            job = enqueue(db, project, "scaffolds", batch, payload, "scaffolds:" + batch + ":" + uid())
            audit(db, project, user["id"], "batch.recalculate_scaffolds", batch)
        worker.wake.set()
        return {"job_id": job}

    @api.post("/api/projects/{project}/batches/{batch}/keep-unspecified-stereo", status_code=202)
    def keep_unspecified_stereo(project: str, batch: str, auto_draft: bool = False, user=Depends(current)):
        with store.connection(write=True) as db:
            current_project = action_access(db, project, user, "draft")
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
            # A result published after membership loss cannot join an earlier access check.
            db.execute("BEGIN")
            access(db, project, user)
            return job_view(scoped(db, "jobs", project, job), db=db)

    @api.get("/api/projects/{project}/jobs/{job}/drawing-fragments")
    def drawing_fragments(project: str, job: str, site: str | None = None, fragment: str | None = None,
                          identifier: str | None = None, user=Depends(current)):
        from markush.substituents.fragments.index import SCHEMA, fragment_index, select

        with drawing_read(store, project, user, access) as (db, current_project):
            task = scoped(db, "jobs", project, job)
            if task["kind"] != "stage1_draw":
                raise HTTPException(404, "未找到手绘匹配任务。")
            if task["status"] != "done":
                raise HTTPException(409, "请等待手绘拆分完成。")
            payload, trial = decode(task["payload"]), decode(task["result"])
        index = trial.get("_fragment_index")
        rebuilt = not index or index.get("schema") != SCHEMA
        if rebuilt:
            # Read old immutable evidence without recomputing the cuts or writing to the job.
            index = fragment_index(payload, trial)
        head = payload.get("expected_head")
        stale = current_project["batch_id"] != task["target"] or current_project["head_id"] != head
        return dict(project=project, batch=task["target"], job=job, revision=head, historical=stale,
                    reconstructed=rebuilt, **select(index, site=site, fragment=fragment, identifier=identifier))

    @api.get("/api/projects/{project}/revisions/{revision}/drawing-fragments")
    def revision_fragments(project: str, revision: str, site: str | None = None, fragment: str | None = None,
                           identifier: str | None = None, diagrams: bool = False, user=Depends(current)):
        from markush.substituents.fragments.index import saved_index, select
        from markush.revisions.decisions import decisions_for

        with drawing_read(store, project, user, access) as (db, current_project):
            row = scoped(db, "revisions", project, revision)
            if row["stage"] != 1:
                raise HTTPException(409, "请从对应的基础稿核对取代基。")
            rules = decode(row["data"])
            records = decode(scoped(db, "batches", project, row["batch_id"])["records"])
            decisions = decisions_for(db, revision)
        locked = {item["id"] for item in decisions}
        groups, assigned = [], set()
        for group in rules["groups"]:
            assigned.update(group["assignments"])
            index = saved_index(group, records, locked)
            selected = select(index, site=site, fragment=fragment, identifier=identifier)
            if diagrams:
                from markush.substituents.fragments.choices import saved_gallery
                selected = saved_gallery(selected, group, records, locked)
            groups.append(dict(name=group["name"], **selected))
        return dict(project=project, batch=row["batch_id"], revision=revision, reconstructed=True,
                    historical=current_project["head_id"] != revision, formulas=groups,
                    inputs=len(records), assigned=sum(r["id"] in assigned for r in records),
                    unassigned=[dict(id=r["id"], line=r["line"]) for r in records if r["id"] not in assigned
                                and (not identifier or r["id"] == identifier)])

    @api.get("/api/projects/{project}/jobs/{job}/drawing-diagnostics")
    def drawing_diagnostics(project: str, job: str, line: int | None = None, user=Depends(current)):
        from markush.revisions.decisions import decisions_for
        with drawing_read(store, project, user, access) as (db, _):
            task = scoped(db, "jobs", project, job)
            if task["kind"] != "stage1_draw":
                raise HTTPException(404, "未找到手绘匹配任务。")
            saved = db.execute("SELECT evidence FROM drawing_diagnostics WHERE job_id=?", (job,)).fetchone()
            if not saved:
                return dict(available=False, status=task["status"])
            report = decode(saved["evidence"])
            decisions = {d["id"]: d for d in decisions_for(db, report["revision"])}
            if line is not None:
                report["rows"] = [r for r in report["rows"] if r["line"] == line]
            for row in report["rows"]:
                if row["stages"][-1]["state"] == "protected":
                    decision = decisions.get(row["id"])
                    row["protection"] = (dict(kind=decision["kind"], revision=decision["source_revision"])
                                         if decision else dict(kind="prior_scope", revision=report["revision"]))
            return dict(available=True, job=job, **report)

    @api.post("/api/projects/{project}/jobs/{job}/retry", status_code=202)
    def retry_job(project: str, job: str, user=Depends(current)):
        with store.connection(write=True) as db:
            state = access(db, project, user)
            row = scoped(db, "jobs", project, job)
            if row["status"] != "failed":
                raise HTTPException(409, "仅失败任务可重新排队。")
            if row["kind"] == "scaffolds":
                if row["target"] != state["batch_id"]:
                    raise HTTPException(409, "原始输入已变更，不能重试旧批次。")
                revoke_inactive_drafts(db, job)
                # Retrying a local calculation does not authorize a second model comparison.
                db.execute("""UPDATE jobs SET payload=json_set(
                                  json_remove(payload,'$.synthetic_demo','$.demo_actor'),'$.demo_timing',1)
                              WHERE id=? AND json_extract(payload,'$.synthetic_demo')""", (job,))
            if row["kind"]=="scaffolds" and (row["request_key"] or "").startswith("workspace:"):
                from markush.formulas.designs.runs import identify, identities
                batch = state["batch_id"]
                records = decode(scoped(db,"batches",project,batch)["records"])
                if not identify(row,batch,records,identities(batch,records)):
                    raise HTTPException(409, "搜索条件已更新，请重新计算候选。")
            if row["kind"] in LOCAL_DOCUMENT_JOBS:
                db.execute("UPDATE jobs SET payload=? WHERE id=?", (local_document_payload(row["payload"]), job))
            if row["kind"] == stage1_assist.JOB_KIND:
                if decode(row["payload"]).get("refine"):
                    raise HTTPException(409, "请从当前通式重新确认发送调整要求。")
                revision = row["target"]
                rules, records, local = assisted_total_input(db, project, revision, user)
                require_model_available(revision, rules, records, local)
                raise HTTPException(409, "请从当前通式重新确认整批结构发送。")
            if row["kind"] in MODEL_JOBS:
                raise HTTPException(409, "上次授权仅限当次操作。请回到原功能重新确认。")
            db.execute("UPDATE jobs SET status='queued',error=NULL,timing=NULL,progress='重新排队' WHERE id=?", (job,))
            if row["kind"] == "pdf":
                db.execute("UPDATE documents SET status='queued',message='' WHERE id=?", (row["target"],))
            audit(db, project, user["id"], "job.retry", job)
        (worker.ocr_wake if row["kind"] == "pdf_ocr" else worker.wake).set()
        return {"job_id": job}
