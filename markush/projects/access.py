"""Project, role and evidence boundaries used by all API groups."""
from contextlib import contextmanager
import os
from fastapi import HTTPException
from markush.storage import reusable_guidance


def missing():
    raise HTTPException(404, "记录不存在或当前账号无权访问。")


def access(db, project, user, review=False):
    row = db.execute("""SELECT p.*,m.role FROM projects p LEFT JOIN members m ON m.project_id=p.id AND m.user_id=?
                        WHERE p.id=? AND p.deleted_at IS NULL""", (user["id"], project)).fetchone()
    if not row or (not user["admin"] and not row["role"]):
        missing()
    if review and not (user["admin"] or row["role"] == "reviewer"):
        raise HTTPException(403, "此操作需要项目审核权限。")
    return row


def scoped(db, table, project, identifier):
    row = db.execute(f"SELECT * FROM {table} WHERE project_id=? AND id=?", (project, identifier)).fetchone()
    if not row:
        missing()
    return row


def evidence_rows(db, project, ids, kind=None, allow_withdrawn=False):
    result = []
    for identifier in dict.fromkeys(ids):
        row = db.execute(
            """SELECT e.*,d.title,d.kind,d.publication,d.published,d.tags FROM evidence e
               JOIN documents d ON d.id=e.document_id WHERE e.id=? AND (d.project_id=? OR (d.kind='case' AND d.shared=1)) AND d.status='ready'""",
            (identifier, project)).fetchone()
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
    "layer_apply": "reviewer", "layer_rules": "admin", "layer_guidance": "reviewer",
    "prior_preview": "member", "prior_save": "reviewer", "review": "reviewer",
}


def action_access(db, project, user, action):
    role = _ACTIONS[action]
    if action.startswith("layer_"):
        require_layering_access(user)
    head = access(db, project, user, review=role == "reviewer")
    if role == "admin" and not user["admin"]:
        raise HTTPException(403, "仅管理员可发布全局规则。")
    return head


@contextmanager
def task_access_errors():
    """Keep the public reason when a task loses access to a project or shared page."""
    try:
        yield
    except HTTPException as exc:
        raise ValueError(str(exc.detail)) from None
