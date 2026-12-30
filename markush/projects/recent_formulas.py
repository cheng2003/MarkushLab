"""Private import history. It does not share revisions, canvases or drawing scratch."""

import json
import sqlite3
import time

from fastapi import Depends, File, Form, HTTPException, Query, Request, UploadFile

from markush.projects.access import stable_read
from markush.storage import decode, digest, encode, fingerprint, now, uid


PAGE = 5
DDL = """CREATE TABLE IF NOT EXISTS workspace_formula_imports(
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    batch_id TEXT NOT NULL REFERENCES batches(id), actor TEXT NOT NULL REFERENCES users(id),
    identity TEXT NOT NULL, received INTEGER NOT NULL, name TEXT NOT NULL, snapshot TEXT NOT NULL,
    UNIQUE(project_id,batch_id,actor,identity))"""


def _name(filename, pasted):
    if pasted:
        return "粘贴的通式"
    leaf = filename.replace("\\", "/").split("/")[-1]
    return "".join(c for c in leaf if c.isprintable()).strip()[:255] or "导入的通式"


def _scope(db, request, access, user, project, batch):
    if user.get("local_preview"):
        raise HTTPException(403, "请登录个人账号后再使用最近导入。")
    token = request.cookies.get(request.app.state.session_cookie, "")
    if (
        not token
        or not db.execute(
            "SELECT 1 FROM sessions WHERE token=? AND user_id=? AND expires>?",
            (digest(token.encode()), user["id"], now()),
        ).fetchone()
    ):
        raise HTTPException(401, "请重新登录。")
    if access(db, project, user)["batch_id"] != batch:
        raise HTTPException(409, "输入批次已更新，请重新打开项目。")
    return project, batch, user["id"]


def install(api, store, current, access, recognize):
    path = "/api/projects/{project}/batches/{batch}/workspace/formulas"

    @api.get(path)
    def recent_formulas(
        request: Request,
        project: str,
        batch: str,
        offset: int = Query(0, ge=0, le=2147483647),
        item: str | None = Query(None, max_length=64),
        user=Depends(current),
    ):
        def read(db):
            scope = _scope(db, request, access, user, project, batch)
            rows = db.execute(
                """SELECT id,received,name,snapshot FROM workspace_formula_imports
                WHERE project_id=? AND batch_id=? AND actor=? AND (? IS NULL OR id=?)
                ORDER BY received DESC,rowid DESC LIMIT ? OFFSET ?""",
                (*scope, item, item, PAGE + 1, offset),
            ).fetchall()
            if item is not None and not rows:
                raise HTTPException(404, "这条通式已更新，请刷新后再试。")
            return {
                "items": [
                    dict(
                        id=row["id"],
                        name=row["name"],
                        created=row["received"] // 10**9,
                        **decode(row["snapshot"]),
                    )
                    for row in rows[:PAGE]
                ],
                "more": len(rows) > PAGE,
            }

        return stable_read(store, read)

    @api.post(path)
    def import_formula(
        request: Request,
        project: str,
        batch: str,
        file: UploadFile = File(...),
        atom_choices: str | None = Form(None, max_length=2048),
        pasted: bool = Form(False),
        user=Depends(current),
    ):
        received = time.time_ns()
        with store.connection() as db:
            _scope(db, request, access, user, project, batch)
        source = {}
        preview = recognize(file, atom_choices, source)
        # Retain only the recognized structure and its review data. No raw
        # CDX/XML, clipboard contents, instructions or desktop paths.
        text = source.get("text", preview["core"])
        identity = fingerprint(json.dumps([text, preview["atom_choices"]], sort_keys=True))
        snapshot = encode(dict(preview=preview, text=text))
        name = _name(file.filename or "", pasted)
        try:
            with store.connection(write=True) as db:
                scope = _scope(db, request, access, user, project, batch)
                # A slower parse cannot promote or rename an older request.
                db.execute(
                    """INSERT INTO workspace_formula_imports
                    (id,project_id,batch_id,actor,identity,received,name,snapshot)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(project_id,batch_id,actor,identity) DO UPDATE SET
                    id=excluded.id,received=excluded.received,name=excluded.name,snapshot=excluded.snapshot
                    WHERE excluded.received>workspace_formula_imports.received""",
                    (uid(), *scope, identity, received, name, snapshot),
                )
        except sqlite3.Error:
            # Never claim that a failed commit is durable. Check membership
            # again before offering the volatile preview.
            with store.connection() as db:
                _scope(db, request, access, user, project, batch)
            return dict(preview=preview, saved=False)
        return dict(preview=preview, saved=True)
