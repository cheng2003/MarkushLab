"""Project membership, management and evidence boundaries used by all API groups."""
from contextlib import contextmanager
import os
from fastapi import HTTPException
from markush.revisions.citations import visible_page
from markush.storage import reusable_guidance


def missing():
    raise HTTPException(404, "记录不存在或当前账号无权访问。")


def live_user(db, actor):
    """Re-read privileges rather than trusting cached request or task roles."""
    row = db.execute("SELECT id,username,admin FROM users WHERE id=?", (actor,)).fetchone()
    if not row:
        missing()
    return dict(row)


def stable_read(store, read):
    """A WAL reader can see an old grant even after another connection revoked it.

    Compare versions on the same connection, outside the snapshot on both sides.
    Unrelated commits prompt a fresh read, never a decision about the grant.
    """
    with store.connection() as db:
        for _ in range(3):
            before = db.execute("PRAGMA data_version").fetchone()[0]
            db.execute("BEGIN")
            result = read(db)
            db.commit()
            if db.execute("PRAGMA data_version").fetchone()[0] == before:
                return result
    raise HTTPException(409, "复核期间项目持续更新，请重新确认后重试。")


# Read membership and account privileges in the same statement, including on
# the final write connection. A cached session only identifies the actor.
_VISIBLE = """
    FROM projects p JOIN users u ON u.id=?
    LEFT JOIN members m ON m.project_id=p.id AND m.user_id=u.id
    WHERE p.deleted_at IS NULL AND (u.admin OR m.user_id IS NOT NULL)
"""


def _project_view(row, actor):
    view = dict(row)
    view["can_manage"] = bool(view.pop("actor_admin")) or view["created_by"] == actor
    return view


def visible_projects(db, user):
    rows = db.execute(
        f"""SELECT p.*,m.role,u.admin AS actor_admin,
                   CASE WHEN u.admin THEN (SELECT username FROM users WHERE id=p.created_by) END AS owner
            {_VISIBLE} ORDER BY p.created DESC,p.rowid DESC""",
        (user["id"],),
    )
    result = []
    for row in rows:
        view = _project_view(row, user["id"])
        if not row["actor_admin"]:
            view.pop("owner")
        result.append(view)
    return result


def access(db, project, user, review=False):
    # Older Python clients used review=True for privileged project operations.
    return action_access(db, project, user, "manage" if review else "draft")


def require_management(head):
    if not head["can_manage"]:
        raise HTTPException(403, "此操作仅限项目负责人或系统管理员。")


def scoped(db, table, project, identifier):
    row = db.execute(f"SELECT * FROM {table} WHERE project_id=? AND id=?", (project, identifier)).fetchone()
    if not row:
        missing()
    return row


def evidence_rows(db, project, ids, kind=None, allow_withdrawn=False):
    result = []
    for identifier in dict.fromkeys(ids):
        row = visible_page(db, project, identifier)
        if not row and allow_withdrawn:
            result.append({"id": identifier, "title": "证据共享已撤回", "label": "历史引用", "page": "—"})
            continue
        if not row or (kind and row["kind"] != kind):
            missing()
        item = dict(row)
        if item["kind"] == "case":
            item["guidance"] = reusable_guidance(db, identifier)
        result.append(item)
    return result


def layering_enabled_for(user):
    mode = os.environ.get("MARKUSH_ENABLE_LAYERING", "admin").strip().lower()
    if mode in {"1", "all", "true"}:
        return True
    if mode in {"0", "off", "false", "none"}:
        return False
    return bool(user and user.get("admin"))


def require_layering_access(user):
    if not layering_enabled_for(user):
        raise HTTPException(403, "分层撰写功能目前仅对管理员开放。")


# Minimum authority by operation, independent of which endpoint initiated it.
_ACTIONS = {
    "draft": "member", "layer_draft": "member", "layer_preview": "member",
    "layer_apply": "member", "layer_rules": "admin", "layer_guidance": "manager",
    "prior_preview": "member", "prior_save": "member", "review": "member",
    "manage": "manager",
}


def action_access(db, project, user, action):
    required = _ACTIONS[action]
    row = db.execute(
        f"SELECT p.*,m.role,u.admin AS actor_admin {_VISIBLE} AND p.id=?",
        (user["id"], project),
    ).fetchone()
    if not row:
        missing()
    head = _project_view(row, user["id"])
    if action.startswith("layer_"):
        require_layering_access({"admin": row["actor_admin"]})
    if required == "manager":
        require_management(head)
    if required == "admin" and not row["actor_admin"]:
        raise HTTPException(403, "仅管理员可发布全局规则。")
    return head


def word_access(db, project, actor, revision, refs, *, upper_opinion=None):
    """Check the rendered draft in the audit transaction. History need not be the current head."""
    user = live_user(db, actor)
    head = access(db, project, user)
    if not db.execute("SELECT 1 FROM revisions WHERE project_id=? AND id=?", (project, revision)).fetchone():
        missing()
    if upper_opinion is not None and not db.execute(
        """SELECT 1 FROM opinions o JOIN packets p ON p.id=o.packet_id AND p.project_id=o.project_id
           WHERE o.project_id=? AND o.id=? AND o.revision_id=? AND p.task='upper_layering'""",
        (project, upper_opinion, revision),
    ).fetchone():
        missing()
    # Historical placeholders expose no source. A previously visible citation must still be readable.
    ids = [ref["id"] for ref in refs if ref.get("document_id")]
    if any(not ref.get("document_id") for ref in evidence_rows(db, project, ids, allow_withdrawn=True)):
        raise HTTPException(409, "导出时引用已撤回，请刷新后重新核对。")
    if upper_opinion is not None:
        # The process setting is independent of SQLite's write lock.
        require_layering_access(user)
    return head


@contextmanager
def task_access_errors():
    """Keep the public reason when a task loses access to a project or shared page."""
    try:
        yield
    except HTTPException as exc:
        raise ValueError(str(exc.detail)) from None
