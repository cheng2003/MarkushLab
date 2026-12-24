"""Triage only. Leave saved validation, input stereochemistry and approvals untouched."""
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, StrictInt

from ...contracts import Strict
from ...storage import audit, decode, encode


class StereoPreference(Strict):
    generation: int = Field(ge=0, strict=True)
    skip: bool = Field(strict=True)
    scope: Literal["batch", "project", "records"] = "batch"
    lines: list[StrictInt] = Field(default_factory=list, max_length=1000)
    reset: bool = Field(False, strict=True)


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workspace_stereo_defaults(
        project_id TEXT PRIMARY KEY REFERENCES projects(id),
        generation INTEGER NOT NULL, skip INTEGER NOT NULL CHECK(skip IN (0,1)))""")
    db.execute("""CREATE TABLE IF NOT EXISTS workspace_stereo_overrides(
        project_id TEXT NOT NULL REFERENCES projects(id), batch_id TEXT NOT NULL REFERENCES batches(id),
        inherit INTEGER NOT NULL CHECK(inherit IN (0,1)), overrides TEXT NOT NULL,
        PRIMARY KEY(project_id,batch_id))""")


def stereo_preference(db, project, batch):
    general = db.execute("SELECT generation,skip FROM workspace_stereo_defaults WHERE project_id=?",
                         (project,)).fetchone()
    local = db.execute("""SELECT generation,skip FROM workspace_stereo_preferences
                          WHERE project_id=? AND batch_id=?""", (project, batch)).fetchone()
    settings = db.execute("""SELECT inherit,overrides FROM workspace_stereo_overrides
                            WHERE project_id=? AND batch_id=?""", (project, batch)).fetchone()
    # A pre-existing batch record is explicit, even when it says False.
    fallback = bool(general and general[1])
    inherit = bool(settings[0]) if settings else not local
    return dict(generation=(general[0] if general else 0)+(local[0] if local else 0),
                skip=fallback if inherit else bool(local[1]), project=fallback, inherit=inherit,
                records=decode(settings[1]) if settings else {})


def update(db, project, batch, actor, body, read_rows):
    pref = stereo_preference(db, project, batch)
    if pref["generation"] != body.generation:
        raise HTTPException(409, "构型提醒已由其他窗口调整，请刷新后重试。")
    records = body.scope == "records"
    if bool(body.lines) != records or len(set(body.lines)) != len(body.lines) or (body.reset and body.skip):
        raise HTTPException(409, "请核对设置范围及选定的原始行。")
    if body.scope == "project":
        db.execute("""INSERT INTO workspace_stereo_defaults VALUES(?,1,?)
                      ON CONFLICT(project_id) DO UPDATE SET generation=generation+1,skip=excluded.skip""",
                   (project, body.skip))
    else:
        overrides = pref["records"]
        if records:
            allowed = {r["line"] for r in read_rows() if r.get("stereo_only") or
                       (body.reset and str(r["line"]) in overrides)}
            if not set(body.lines) <= allowed:
                raise HTTPException(409, "选择中有不属于单一未标构型提醒的行，请重新核对。")
            for line in body.lines:
                if body.reset:
                    overrides.pop(str(line), None)
                else:
                    overrides[str(line)] = body.skip
        db.execute("""INSERT INTO workspace_stereo_preferences VALUES(?,?,1,?)
                      ON CONFLICT(project_id,batch_id) DO UPDATE SET generation=generation+1,skip=excluded.skip""",
                   (project, batch, pref["skip"] if records else body.skip))
        db.execute("""INSERT INTO workspace_stereo_overrides VALUES(?,?,?,?)
                      ON CONFLICT(project_id,batch_id) DO UPDATE SET inherit=excluded.inherit,
                      overrides=excluded.overrides""",
                   (project, batch, pref["inherit"] if records else body.reset, encode(overrides)))
    action = "inherit_stereo" if body.reset else "skip_stereo" if body.skip else "restore_stereo"
    audit(db, project, actor, body.scope+"."+action, encode([batch, body.lines]) if records else batch)
