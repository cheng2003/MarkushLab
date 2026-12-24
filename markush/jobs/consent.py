"""One-operation authorization for background sends."""
from markush.storage import decode

MODEL_JOBS = ("total_formula_assisted", "linked_chain_ai", "upper_layering", "pdf_ai_ocr")
LOCAL_DOCUMENT_JOBS = ("pdf", "pdf_ocr")


def revoke_pending(db, reason):
    db.execute("""UPDATE jobs SET status='failed',progress='任务中断',error=?
                  WHERE status IN ('running','queued') AND kind IN (?,?,?,?)""", (reason, *MODEL_JOBS))
    # Local parsing/OCR may resume, but never replay optional vision consent.
    db.execute("""UPDATE jobs SET payload=json_remove(payload,'$.allow_external','$.actor','$.user')
                  WHERE kind IN (?,?,?,?,?,?) AND status IN ('running','queued','failed')
                  AND json_valid(payload)""", (*MODEL_JOBS, *LOCAL_DOCUMENT_JOBS))


def authorized_user(store, task):
    """Recheck the saved authorization, live membership and target after queue waits."""
    payload = decode(task["payload"])
    actor = payload.get("actor")
    if not actor or payload.get("allow_external") is not True:
        return None
    with store.connection() as db:
        row = db.execute("""SELECT u.id,u.username,u.admin,p.batch_id,p.head_id FROM jobs j
                          JOIN projects p ON p.id=j.project_id JOIN users u ON u.id=?
                          LEFT JOIN members m ON m.project_id=p.id AND m.user_id=u.id
                          WHERE j.id=? AND j.project_id=? AND j.kind=? AND j.target=? AND j.payload=?
                          AND j.status='running' AND p.deleted_at IS NULL AND (u.admin OR m.role IS NOT NULL)""",
                         (actor, task["id"], task["project_id"], task["kind"], task["target"], task["payload"])).fetchone()
        if not row:
            return None
        user = dict(row)
        if task["kind"] in ("pdf_ocr", "pdf_ai_ocr"):
            doc = db.execute("SELECT status FROM documents WHERE id=? AND project_id=?",
                             (task["target"], task["project_id"])).fetchone()
            return user if doc and doc["status"] == "ready" else None
        if row["head_id"] != task["target"] or row["batch_id"] != payload.get("batch_id"):
            return None
        if task["kind"] == "upper_layering":
            from markush.projects.access import layering_enabled_for
            return user if layering_enabled_for(user) else None
        if task["kind"] == "linked_chain_ai":
            from markush.linked_r_batch import CHAIN_AI_SETTING
            if not (store.root / CHAIN_AI_SETTING).is_file():
                return None
            if not db.execute("SELECT 1 FROM revisions WHERE id=? AND stage=1 AND reviewed_at IS NULL",
                              (task["target"],)).fetchone():
                return None
        elif task["kind"] != "total_formula_assisted":
            return None
        return user
