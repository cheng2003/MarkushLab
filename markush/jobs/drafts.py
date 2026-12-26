"""A project owns its candidate groups. Only a live, uninterrupted request can sign a first draft."""

from markush.jobs.structures import save_first_groups
from markush.projects.access import action_access, live_user, stable_read, task_access_errors
from markush.storage import LOCAL_PREVIEW_USER, audit, decode, encode, fingerprint, save_revision


_REASONS = {
    "revoked": "原发起人曾失去起草权限，自动建稿已停止。",
    "restored": "已从备份恢复，原自动建稿委托已停止。",
    "legacy": "旧任务缺少可核实的连续授权，请重新确认建稿。",
}


def _current_source(db, job, payload, head=None):
    """Only the original import, with exactly its ordered records, can supply a draft."""
    actor = payload.get("draft_author")
    if (
        not isinstance(actor, str)
        or not actor
        or job["kind"] != "scaffolds"
        or job["request_key"] != "scaffolds:" + job["target"]
        or payload.get("workspace_compare")
        or payload.get("design")
    ):
        return None
    source = db.execute(
        """SELECT b.records,u.username FROM projects p
           JOIN batches b ON b.project_id=p.id AND b.id=p.batch_id
           JOIN users u ON u.id=?
           WHERE p.id=? AND b.id=? AND p.deleted_at IS NULL AND p.head_id IS ?
             AND EXISTS (SELECT 1 FROM audit a WHERE a.project_id=p.id AND a.target=b.id
                         AND a.user_id=u.id AND a.action IN ('batch.import','batch.keep_unspecified_stereo'))
             AND NOT EXISTS (SELECT 1 FROM revisions r WHERE r.project_id=p.id AND r.batch_id=b.id
                             AND r.id IS NOT p.head_id)""",
        (actor, job["project_id"], job["target"], head),
    ).fetchone()
    if source and payload.get("records") == decode(source["records"]):
        return source
    return None


def _stopped(db, job, actor):
    events = {
        row["action"]
        for row in db.execute(
            """SELECT action FROM audit WHERE project_id=? AND target=?
           AND (action IN ('draft.revoked','draft.restored') OR (action='draft.request' AND user_id=?))""",
            (job["project_id"], job["id"], actor),
        )
    }
    if "draft.restored" in events:
        return "restored"
    if "draft.revoked" in events:
        return "revoked"
    if "draft.request" not in events:
        return "legacy"
    try:
        with task_access_errors():
            action_access(db, job["project_id"], live_user(db, actor), "draft")
    except ValueError:
        return "revoked"
    return None


def demo_active(db, job, payload):
    """Recheck the actual requester of this comparison, including a recalculation."""
    actor = payload.get("demo_actor")
    if (
        not actor
        or not db.execute(
            """SELECT 1 FROM jobs j JOIN projects p ON p.id=j.project_id AND p.batch_id=j.target
           JOIN users u ON u.id=? LEFT JOIN members m ON m.project_id=p.id AND m.user_id=u.id
           WHERE j.id=? AND j.project_id=? AND j.kind='scaffolds' AND j.target=? AND j.payload=?
             AND j.status='running' AND p.deleted_at IS NULL AND (u.admin OR m.user_id IS NOT NULL)
             AND NOT EXISTS (SELECT 1 FROM audit a WHERE a.project_id=p.id AND a.target=j.id
                             AND a.action IN ('draft.revoked','draft.restored'))""",
            (actor, job["id"], job["project_id"], job["target"], job["payload"]),
        ).fetchone()
    ):
        return False
    return not payload.get("draft_author") or (
        payload["draft_author"] == actor
        and _current_source(db, job, payload) is not None
        and not _stopped(db, job, actor)
    )


class _AccessLost(Exception):
    """An observed loss in any committed snapshot permanently ends this request."""


def allow_demo_comparison(store, job, payload):
    def inspect(db):
        if demo_active(db, job, payload):
            return True
        # Distinguish an observed loss from cancellation, a changed head or a
        # transient read conflict. Only an actual loss ends the personal grant.
        actor = payload.get("draft_author") or payload.get("demo_actor")
        if actor:
            try:
                with task_access_errors():
                    action_access(db, job["project_id"], live_user(db, actor), "draft")
            except ValueError:
                # Do not let stable_read replace this denial with a later grant.
                raise _AccessLost from None
        return False

    try:
        with task_access_errors():
            return stable_read(store, inspect)
    except ValueError:
        return False
    except _AccessLost:
        # A legacy writer may re-add the account between this read and commit.
        # Record the observed gap for this request, not the later membership.
        with store.connection(write=True) as db:
            db.execute(
                """INSERT INTO audit(project_id,user_id,action,target,created)
                   SELECT project_id,NULL,'draft.revoked',id,unixepoch() FROM jobs j
                   WHERE id=? AND project_id=? AND status='running' AND payload=?
                     AND NOT EXISTS (SELECT 1 FROM audit a WHERE a.project_id=j.project_id
                                     AND a.target=j.id AND a.action='draft.revoked')""",
                (job["id"], job["project_id"], job["payload"]),
            )
        return False


def _proof(job, payload, value):
    return fingerprint(
        encode(
            [job["id"], job["project_id"], job["target"], payload["draft_author"], payload["records"], value]
        )
    )


def _record(db, job, payload, **fields):
    db.execute("UPDATE jobs SET payload=? WHERE id=?", (encode({**payload, **fields}), job["id"]))


def publish(db, job, payload, result):
    """Called in the same write transaction as publication of the claimed calculation."""
    project, batch, actor = job["project_id"], job["target"], payload["draft_author"]
    if not _current_source(db, job, payload):
        audit(db, project, None, "draft.skipped_stale", job["id"])
        return
    if not any(item["groups"] for item in result["candidates"]):
        audit(db, project, None, "draft.skipped_empty", job["id"])
        return
    if reason := _stopped(db, job, actor):
        _record(db, job, payload, draft_handoff=reason, draft_proof=_proof(job, payload, encode(result)))
        audit(db, project, None, "draft.pending." + reason, job["id"])
        return
    saved = save_first_groups(
        db,
        project,
        batch,
        result,
        payload["records"],
        author=actor,
        title="基础马库什权利要求草稿",
        action="revision.auto_save",
    )
    revision = saved["revision_id"]
    rules = db.execute("SELECT data FROM revisions WHERE id=?", (revision,)).fetchone()[0]
    _record(db, job, payload, draft_revision=revision, draft_proof=_proof(job, payload, [revision, rules]))


def pending(db, job):
    """Use identical checks for the read model and the confirmed adoption transaction."""
    if (
        job["status"] != "done"
        or job["kind"] != "scaffolds"
        or job["request_key"] != "scaffolds:" + job["target"]
        or not job["result"]
    ):
        return {}
    payload = decode(job["payload"])
    reason = payload.get("draft_handoff")
    if reason not in _REASONS or payload.get("draft_revision"):
        return {}
    source = _current_source(db, job, payload)
    if not source or payload.get("draft_proof") != _proof(job, payload, job["result"]):
        return {}
    if not db.execute(
        "SELECT 1 FROM audit WHERE project_id=? AND target=? AND action=?",
        (job["project_id"], job["id"], "draft.pending." + reason),
    ).fetchone():
        return {}
    username = "本机预览" if payload["draft_author"] == LOCAL_PREVIEW_USER else source["username"]
    return dict(draft_pending=True, draft_reason=_REASONS[reason], draft_requested_by=username)


def record_adoption(db, job, revision):
    _record(db, job, decode(job["payload"]), draft_revision=revision)


_OPEN_DRAFTS = """
    SELECT r.* FROM projects p JOIN revisions r ON r.id=p.head_id AND r.project_id=p.id
    WHERE p.deleted_at IS NULL AND r.batch_id=p.batch_id AND r.stage=1
      AND r.reviewed_at IS NULL AND r.reviewed_by IS NULL AND json_extract(r.data,'$.scope')='open'
      AND EXISTS (SELECT 1 FROM audit a WHERE a.project_id=p.id AND a.target=r.id
                  AND a.action='revision.auto_save')
"""


def scope_warning(db, project):
    if db.execute(_OPEN_DRAFTS + " AND p.id=?", (project,)).fetchone():
        return "旧自动稿仍为开放范围，请核对实际列出的组合后再保存或确认。"
    return None


def correct_auto_scope(db):
    """Reproduce only the original finite rules. No new grant is inferred from an old author."""
    for draft in db.execute(_OPEN_DRAFTS).fetchall():
        job = db.execute(
            """SELECT * FROM jobs WHERE project_id=? AND request_key=? AND status='done'""",
            (draft["project_id"], "scaffolds:" + draft["batch_id"]),
        ).fetchone()
        if not job:
            continue
        payload = decode(job["payload"])
        rules = {**decode(draft["data"]), "scope": "finite"}
        revision = draft["id"]
        if (
            payload.get("draft_revision") != revision
            or payload.get("draft_author") != draft["author"]
            or not _current_source(db, job, payload, revision)
            or _stopped(db, job, draft["author"])
            or payload.get("draft_proof") != _proof(job, payload, [revision, encode(rules)])
        ):
            continue
        if db.execute(
            """SELECT 1 FROM workspace_manuscripts WHERE revision_id=?
               UNION ALL SELECT 1 FROM stage1_assignment_decisions WHERE revision_id=?
               UNION ALL SELECT 1 FROM stage1_drawing_history WHERE revision_id=?
               UNION ALL SELECT 1 FROM stage1_structure_locks WHERE revision_id=?""",
            (revision,) * 4,
        ).fetchone():
            continue
        save_revision(
            db,
            draft["project_id"],
            draft["author"],
            {**rules, "parent_id": revision},
            payload["records"],
            [],
            "revision.correct_auto_scope",
        )
