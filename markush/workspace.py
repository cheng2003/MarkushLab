"""Workspace navigation and explicit, non-adopting scaffold calculations."""
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import Field

from .contracts import Revision, Strict
from .stage1_api.selection import Choices, StructurePin
from .storage import audit, decode, encode, enqueue, now, save_revision, uid


class Cursor(Strict):
    step: Literal["import", "design", "check", "scope", "document"]
    mode: Literal["provided", "representative", "auto"]
    line: int | None = Field(default=None, strict=True, ge=1)
    expected_head: str | None
    generation: int = Field(ge=0, strict=True)


class SaveIdea(Strict):
    name: str = Field(min_length=1, max_length=80)
    expected_head: str | None
    job_id: str = Field(min_length=1, max_length=80)


class CanvasDraft(Strict):
    editor: str = Field(pattern=r"^[a-f0-9-]{36}$")
    sequence: int = Field(strict=True, ge=1, le=2_147_483_647)
    expected_head: str | None
    molfile: str = Field(min_length=1, max_length=100000)
    choices: Choices = Field(max_length=12)
    pins: list[StructurePin] = Field(max_length=16)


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
        db.execute("""CREATE TABLE IF NOT EXISTS workspace_canvases(
            project_id TEXT NOT NULL REFERENCES projects(id), batch_id TEXT NOT NULL REFERENCES batches(id),
            actor TEXT NOT NULL REFERENCES users(id), editor TEXT NOT NULL, sequence INTEGER NOT NULL,
            basis TEXT, updated INTEGER NOT NULL, snapshot TEXT NOT NULL,
            PRIMARY KEY(project_id,batch_id,actor,editor))""")
        db.execute("""CREATE TABLE IF NOT EXISTS workspace_ideas(
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            batch_id TEXT NOT NULL REFERENCES batches(id), actor TEXT NOT NULL REFERENCES users(id),
            name TEXT NOT NULL, created INTEGER NOT NULL, basis TEXT, snapshot TEXT NOT NULL,
            UNIQUE(project_id,batch_id,actor,name))""")
        db.execute("""CREATE TABLE IF NOT EXISTS workspace_manuscripts(
            serial INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL REFERENCES projects(id),
            batch_id TEXT NOT NULL REFERENCES batches(id), revision_id TEXT NOT NULL REFERENCES revisions(id),
            actor TEXT NOT NULL REFERENCES users(id), created INTEGER NOT NULL, edits TEXT NOT NULL)""")
        db.execute("""CREATE INDEX IF NOT EXISTS workspace_manuscripts_version
                      ON workspace_manuscripts(project_id,batch_id,revision_id,serial)""")


def _cursor(db, project, batch, actor):
    saved = db.execute("""SELECT generation,step,mode,line FROM workspace_cursors
                          WHERE project_id=? AND batch_id=? AND actor=?""", (project, batch, actor)).fetchone()
    return dict(saved) if saved else dict(generation=0, step="design", mode="provided", line=None)


def _valid(row):
    return bool(row.get("key") and not row.get("problems"))


def _key(batch):
    return "workspace:scaffolds:" + batch


def install_workspace(api, store, worker, current, access, scoped, job_view, layering_enabled_for):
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
            result = {"project": dict(state), "batch": None, "design": None, "cursor": None,
                      "layering_enabled": layering_enabled_for(user)}
            if not batch:
                return result
            source = scoped(db, "batches", project, batch)
            records = decode(source["records"])
            job = db.execute("SELECT * FROM jobs WHERE project_id=? AND request_key=?",
                             (project, _key(batch))).fetchone()
            coverage = db.execute("""SELECT * FROM jobs WHERE project_id=? AND target=?
                                     AND kind='coverage'""", (project, state["head_id"])).fetchone()
            valid = [row for row in records if _valid(row)]
            ancestry = db.execute("""WITH RECURSIVE trail(id,parent_id,n) AS (
                SELECT id,parent_id,0 FROM revisions WHERE project_id=? AND batch_id=? AND id=? AND stage=1
                UNION ALL SELECT r.id,r.parent_id,n+1 FROM revisions r JOIN trail ON r.id=trail.parent_id
                WHERE r.project_id=? AND r.batch_id=? AND r.stage=1 AND n<50
            ) SELECT id FROM trail WHERE n>0 ORDER BY n""", (project,batch,state["head_id"],project,batch))
            return {**result, "previous": [a["id"] for a in ancestry],
                    "batch": dict(id=batch, records=records, filename=source["filename"],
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

    canvases = "/api/projects/{project}/batches/{batch}/workspace/canvases"

    @api.get(canvases)
    def list_canvases(project: str, batch: str, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            state = active(db, project, batch, user)
            items = db.execute("""SELECT * FROM workspace_canvases WHERE project_id=? AND batch_id=? AND actor=?
                                  ORDER BY updated DESC, rowid DESC LIMIT 5""", (project, batch, user["id"]))
            return [dict(editor=row["editor"], updated=row["updated"], stale=state["head_id"] != row["basis"],
                         **decode(row["snapshot"])) for row in items]

    @api.put(canvases)
    def save_canvas(project: str, batch: str, body: CanvasDraft, user=Depends(current)):
        from .chemistry import atom_variable_positions, draft_formula_molfile_to_smiles, molecule
        from .structure_locks import validate

        with store.connection() as db:
            if active(db, project, batch, user)["head_id"] != body.expected_head:
                raise HTTPException(409, "基础稿已更新，请刷新后重新打开画布。")
        core = draft_formula_molfile_to_smiles(body.molfile)
        count = len(body.choices)
        mol = molecule(core)
        if {a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomicNum() and a.GetAtomMapNum()} != set(range(1, count+1)):
            raise ValueError("请补全 X 位及取值。")
        atom_variable_positions(mol, count, atom_choices=body.choices or None)
        group = dict(core=core, x_sites=count, atom_choices=body.choices or None)
        pins = [validate(pin.model_dump(), group) for pin in body.pins]
        owner = (project, batch, user["id"])
        with store.connection(write=True) as db:
            if active(db, project, batch, user)["head_id"] != body.expected_head:
                raise HTTPException(409, "基础稿已更新，本次未暂存。")
            changed = db.execute("""INSERT INTO workspace_canvases
                (project_id,batch_id,actor,editor,sequence,basis,updated,snapshot)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(project_id,batch_id,actor,editor) DO UPDATE
                SET sequence=excluded.sequence,updated=excluded.updated,snapshot=excluded.snapshot
                WHERE workspace_canvases.sequence<excluded.sequence AND workspace_canvases.basis IS excluded.basis""",
                (*owner, body.editor, body.sequence, body.expected_head, now(), encode(dict(group=group, pins=pins))))
            if not changed.rowcount:
                raise HTTPException(409, "暂存已有更新，已忽略较早的请求。")
            # Keep five distinct editing sessions. Explicitly named ideas and revisions are never rotated.
            db.execute("""DELETE FROM workspace_canvases WHERE rowid IN (
                          SELECT rowid FROM workspace_canvases WHERE project_id=? AND batch_id=? AND actor=?
                          ORDER BY updated DESC, rowid DESC LIMIT -1 OFFSET 5)""", owner)
        return {"sequence": body.sequence}

    ideas = "/api/projects/{project}/batches/{batch}/workspace/ideas"

    @api.get(ideas)
    def personal_ideas(project: str, batch: str, user=Depends(current)):
        with store.connection() as db:
            db.execute("BEGIN")
            state = active(db, project, batch, user)
            rows = db.execute("""SELECT id,name,created,basis,snapshot FROM workspace_ideas
                WHERE project_id=? AND batch_id=? AND actor=? ORDER BY created DESC,rowid DESC""",
                              (project, batch, user["id"]))
            return [dict(id=row["id"], name=row["name"], created=row["created"],
                         stale=row["basis"] != state["head_id"], **decode(row["snapshot"])) for row in rows]

    @api.post(ideas)
    def save_idea(project: str, batch: str, body: SaveIdea, user=Depends(current)):
        from .drawing_scratch import job_key
        from .stage1_drawing import catalog_version
        with store.connection(write=True) as db:
            state = active(db, project, batch, user)
            job = scoped(db, "jobs", project, body.job_id)
            if (body.expected_head != state["head_id"] or job["kind"] != "stage1_draw"
                    or job["target"] != batch or job["status"] != "done"):
                raise HTTPException(409, "请先用当前稿和这批输入完成一次整批试算。")
            payload = decode(job["payload"])
            if (payload.get("expected_head") != body.expected_head
                    or payload.get("version") != catalog_version(payload["formula"])
                    or job["request_key"] != job_key(batch, payload)
                    or payload["records"] != decode(scoped(db, "batches", project, batch)["records"])):
                raise HTTPException(409, "试算依据已改变，请重新匹配。")
            trial = decode(job["result"])
            # Preserve only the chemical input and diagnostics. No approval or
            # manual assignment may be replayed when loading a private drawing.
            snapshot = dict(group=payload["formula"], pins=payload.get("pins", []),
                            matched=trial["auto_ids"],
                            pending=[r["id"] for r in payload["records"] if _valid(r) and r["id"] not in trial["auto"]],
                            invalid=[r["line"] for r in payload["records"] if not _valid(r)])
            identifier = uid()
            saved = db.execute("""INSERT INTO workspace_ideas
                (id,project_id,batch_id,actor,name,created,basis,snapshot)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(project_id,batch_id,actor,name) DO NOTHING""",
                               (identifier, project, batch, user["id"], body.name, now(), body.expected_head,
                                encode(snapshot)))
            if not saved.rowcount:
                raise HTTPException(409, "已有同名个人方案，请使用其他名称。")
            audit(db, project, user["id"], "workspace.idea.save", identifier)
            return {"id": identifier}

    @api.post("/api/projects/{project}/batches/{batch}/design-runs", status_code=202)
    def preview_designs(project: str, batch: str, user=Depends(current)):
        with store.connection(write=True) as db:
            active(db, project, batch, user)
            source = scoped(db, "batches", project, batch)
            records = decode(source["records"])
            if not any(map(_valid, records)):
                raise HTTPException(422, "没有可用于计算的有效输入。")
            # Intentionally omit draft_author. A late result can never adopt itself.
            job = enqueue(db, project, "scaffolds", batch, {"records": records, "workspace_compare": True}, _key(batch))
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
