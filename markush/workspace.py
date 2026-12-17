"""Opt-in workspace navigation and explicit, non-adopting scaffold calculations."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import Field

from .contracts import Revision, Strict
from .storage import audit, decode, enqueue, save_revision


class Cursor(Strict):
    step: Literal["import", "design", "check", "scope", "document"]
    mode: Literal["provided", "representative", "auto"]
    line: int | None = Field(default=None, strict=True, ge=1)
    expected_head: str | None
    generation: int = Field(ge=0, strict=True)


class Adopt(Strict):
    job_id: str = Field(min_length=1, max_length=80)
    confirmed: bool = Field(strict=True)


def initialize(store):
    with store.connection(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS workspace_cursors(
            project_id TEXT NOT NULL REFERENCES projects(id),
            batch_id TEXT NOT NULL REFERENCES batches(id),
            actor TEXT NOT NULL REFERENCES users(id),
            generation INTEGER NOT NULL, step TEXT NOT NULL, mode TEXT NOT NULL, line INTEGER,
            PRIMARY KEY(project_id,batch_id,actor))""")


def _cursor(db, project, batch, actor):
    saved = db.execute("""SELECT generation,step,mode,line FROM workspace_cursors
                          WHERE project_id=? AND batch_id=? AND actor=?""", (project, batch, actor)).fetchone()
    return dict(saved) if saved else dict(generation=0, step="design", mode="provided", line=None)


def _valid(row):
    return bool(row.get("key") and not row.get("problems"))


def _key(batch):
    return "workspace:scaffolds:" + batch


def install_workspace(api, store, worker, current, access, scoped, job_view):
    def active(db, project, batch, user):
        state = access(db, project, user)
        if state["batch_id"] != batch:
            raise HTTPException(409, "输入批次已更新，请重新打开项目。")
        return state

    @api.get("/api/projects/{project}/workspace")
    def workspace(project: str, user=Depends(current)):
        with store.connection() as db:
            # Keep the project head, active batch and personal location from the same read.
            db.execute("BEGIN")
            state = access(db, project, user)
            batch = state["batch_id"]
            result = {"project": dict(state), "batch": None, "design": None, "cursor": None}
            if not batch:
                return result
            source = scoped(db, "batches", project, batch)
            records = decode(source["records"])
            job = db.execute("SELECT * FROM jobs WHERE project_id=? AND request_key=?",
                             (project, _key(batch))).fetchone()
            coverage = db.execute("""SELECT * FROM jobs WHERE project_id=? AND target=?
                                     AND kind='coverage'""", (project, state["head_id"])).fetchone()
            valid = [row for row in records if _valid(row)]
            return {**result, "batch": dict(id=batch, records=records, filename=source["filename"],
                                            valid=len(valid), unique=len({r["key"] for r in valid})),
                    "cursor": _cursor(db, project, batch, user["id"]),
                    "design": job_view(job) if job else None,
                    "coverage": job_view(coverage, False) if coverage else None}

    @api.put("/api/projects/{project}/batches/{batch}/workspace/cursor")
    def update_cursor(project: str, batch: str, body: Cursor, user=Depends(current)):
        with store.connection(write=True) as db:
            state = active(db, project, batch, user)
            actor = user["id"]
            if (body.expected_head != state["head_id"] or
                    _cursor(db, project, batch, actor)["generation"] != body.generation):
                raise HTTPException(409, "当前稿或浏览位置已变化，请刷新工作台。")
            if body.line is not None:
                records = decode(scoped(db, "batches", project, batch)["records"])
                if not any(r["line"] == body.line for r in records):
                    raise HTTPException(422, "找不到这条输入。")
            db.execute("""INSERT INTO workspace_cursors(project_id,batch_id,actor,generation,step,mode,line)
                          VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id,batch_id,actor)
                          DO UPDATE SET generation=excluded.generation,step=excluded.step,
                                        mode=excluded.mode,line=excluded.line""",
                       (project, batch, actor, body.generation + 1, body.step, body.mode, body.line))
            return _cursor(db, project, batch, actor)

    @api.post("/api/projects/{project}/batches/{batch}/design-runs", status_code=202)
    def preview_designs(project: str, batch: str, user=Depends(current)):
        with store.connection(write=True) as db:
            active(db, project, batch, user)
            source = scoped(db, "batches", project, batch)
            records = decode(source["records"])
            if not any(map(_valid, records)):
                raise HTTPException(422, "没有可用于计算的有效输入。")
            # Intentionally omit draft_author. A late result can never adopt itself.
            job = enqueue(db, project, "scaffolds", batch, {"records": records}, _key(batch))
        worker.wake.set()
        return {"job_id": job}

    @api.post("/api/projects/{project}/batches/{batch}/design-runs/adopt", status_code=202)
    def adopt_first_design(project: str, batch: str, body: Adopt, user=Depends(current)):
        """The initial grouping only. Later edits must pass the existing preview/commit checks."""
        with store.connection(write=True) as db:
            state = active(db, project, batch, user)
            job = scoped(db, "jobs", project, body.job_id)
            if (not body.confirmed or state["head_id"] is not None or job["target"] != batch
                    or job["request_key"] != _key(batch) or job["kind"] != "scaffolds"
                    or job["status"] != "done"):
                raise HTTPException(409, "只能明确采用本批已完成的首次预览。当前稿已变化时请在原稿上编辑。")
            records = decode(scoped(db, "batches", project, batch)["records"])
            groups = [group for item in decode(job["result"])["candidates"] for group in item["groups"]]
            if not groups or records != decode(job["payload"])["records"]:
                raise HTTPException(409, "没有可用的本批候选，请检查输入或手绘通式。")
            rules = Revision(batch_id=batch, stage=1, title="自动生成的基础通式", groups=groups)
            result = save_revision(db, project, user["id"], rules.model_dump(), records, [],
                                   "revision.adopt_first_design", auto_total=True)
            audit(db, project, user["id"], "workspace.adopt_source", body.job_id)
        worker.wake.set()
        return result
