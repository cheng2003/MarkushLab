"""One-operation authorization for background sends."""
from markush.storage import decode, encode

MODEL_JOBS = ("total_formula_assisted", "linked_chain_ai", "upper_layering", "pdf_ai_ocr")
LOCAL_DOCUMENT_JOBS = ("pdf", "pdf_ocr")


def local_document_payload(raw):
    """Keep local parameters, never an upload or legacy user grant."""
    try:
        payload = decode(raw)
    except ValueError:
        return "{}"
    if not isinstance(payload, dict):
        return "{}"
    for key in ("allow_external", "actor", "user"):
        payload.pop(key, None)
    return encode(payload)


def take_upload_consent(db, row, payload):
    """Consume a fresh upload grant in the transaction publishing its first parse."""
    actor = payload.get("actor")
    if not actor or payload.get("allow_external") is not True:
        return {}
    # The worker may have claimed this job before its consent was withdrawn.
    consumed = db.execute(
        """UPDATE jobs SET payload=?
           WHERE id=? AND project_id=? AND target=? AND kind='pdf' AND status='running'
             AND payload=? AND result IS NULL
             AND EXISTS (SELECT 1 FROM documents d WHERE d.id=jobs.target
                         AND d.project_id=jobs.project_id AND d.status='queued')""",
        (local_document_payload(row["payload"]), row["id"], row["project_id"], row["target"], row["payload"]),
    ).rowcount
    return {"allow_external": True, "actor": actor} if consumed else {}


def revoke_pending(db, reason):
    db.execute("""UPDATE jobs SET status='failed',progress='任务中断',error=?
                  WHERE status IN ('running','queued') AND kind IN (?,?,?,?)""", (reason, *MODEL_JOBS))
    db.execute("""UPDATE jobs SET payload=json_remove(payload,'$.allow_external','$.actor','$.user')
                  WHERE kind IN (?,?,?,?) AND status IN ('running','queued','failed')
                  AND json_valid(payload)""", MODEL_JOBS)
    # Local parsing/OCR may resume, but never replay optional vision consent.
    pending = db.execute("""SELECT id,payload FROM jobs WHERE kind IN (?,?)
                            AND status IN ('running','queued','failed')""", LOCAL_DOCUMENT_JOBS).fetchall()
    db.executemany("UPDATE jobs SET payload=? WHERE id=?",
                   ((local_document_payload(raw), job) for job, raw in pending))


def authorized_user(store, task, *, connection=None):
    """Recheck the saved authorization, live membership and target after queue waits."""
    payload = decode(task["payload"])
    actor = payload.get("actor")
    if not actor or payload.get("allow_external") is not True:
        return None

    def read(db):
        row = db.execute("""SELECT u.id,u.username,u.admin,p.batch_id,p.head_id FROM jobs j
                          JOIN projects p ON p.id=j.project_id JOIN users u ON u.id=?
                          LEFT JOIN members m ON m.project_id=p.id AND m.user_id=u.id
                          WHERE j.id=? AND j.project_id=? AND j.kind=? AND j.target=? AND j.payload=?
                          AND j.status='running' AND p.deleted_at IS NULL AND (u.admin OR m.role IS NOT NULL)
                          AND (j.kind NOT IN ('pdf_ocr','pdf_ai_ocr') OR EXISTS (
                              SELECT 1 FROM documents d WHERE d.id=j.target AND d.project_id=j.project_id
                              AND d.status='ready'))""",
                         (actor, task["id"], task["project_id"], task["kind"], task["target"], task["payload"])).fetchone()
        if not row:
            return None
        user = dict(row)
        if task["kind"] in ("pdf_ocr", "pdf_ai_ocr"):
            return user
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

    if task["kind"] in ("pdf_ocr", "pdf_ai_ocr"):
        if connection is not None:
            return read(connection)
        # A concurrent reindex or revocation can invalidate even a single
        # statement's snapshot while the final delivery check is in progress.
        from markush.projects.access import stable_read
        return stable_read(store, read)
    with store.connection() as db:
        return read(db)
