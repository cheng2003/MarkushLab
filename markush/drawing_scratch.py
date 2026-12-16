"""Private, explicitly saved selections. No revision, teaching, model permission or approval."""
from .stage1_changes import Stage1Conflict

from .stage1_commit import fingerprint
from .stage1_drawing import catalog_version
from .storage import decode, encode, now, uid


def _get(db, key):
    return db.execute("""SELECT * FROM stage1_drawing_scratch
        WHERE project_id=? AND actor=? AND batch_id=? AND parent_id=?""",key).fetchone()


def read(db,project,actor,batch,head):
    saved = _get(db, (project,actor,batch,head or ""))
    if not saved:
        return {"draft":None,"token":None}
    body = decode(saved["body"])
    job = db.execute("""SELECT payload,result FROM jobs WHERE id=? AND project_id=?
                     AND target=? AND status='done' AND kind='stage1_draw'""",
                     (body["job_id"],project,batch)).fetchone()
    payload = decode(job["payload"]) if job else {}
    if (not job or not job["result"] or payload.get("version") != catalog_version(payload.get("formula", {}))
            or fingerprint(job["payload"]+":"+job["result"])!=saved["drawing_digest"]):
        body = None
    return dict(draft=body,token=saved["token"],created=saved["created"])


def write(db,project,actor,batch,body,trial,drawing_digest):
    key = (project,actor,batch,body.expected_head or "")
    saved = _get(db,key)
    if (saved["token"] if saved else None)!=body.previous_token:
        raise Stage1Conflict("另一窗口已暂存新选择。当前选择仍在这里，请先核对，未覆盖另一窗口。")
    options = {k:{o["key"] for o in f["options"]} for f in trial["families"] for k in f["ids"]}
    excluded, undo = set(body.excluded_ids), set(body.undo_ids)
    if (len(dict(body.individual))!=len(body.individual)
            or any(k not in options or (v and v not in options[k]) for k,v in body.individual)
            or (body.position and not any(r["id"]==body.position for r in trial["position_choices"]))
            or not excluded<=options.keys()|set(trial["auto_ids"])
            or not undo<=set(trial["undoable_ids"]) or len(excluded)!=len(body.excluded_ids)
            or len(undo)!=len(body.undo_ids)):
        raise Stage1Conflict("暂存的选择与本次试算不符。")
    token = uid()
    db.execute("""INSERT INTO stage1_drawing_scratch VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(project_id,actor,batch_id,parent_id) DO UPDATE SET token=excluded.token,
        drawing_digest=excluded.drawing_digest, body=excluded.body, created=excluded.created""",
        (*key,token,drawing_digest,encode(body.model_dump(exclude={"previous_token"})),now()))
    return {"token":token}
