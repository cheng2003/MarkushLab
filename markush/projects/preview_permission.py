"""Signed-in anonymous ranking and coaching, with explicit legacy allowlist support."""

import json
import os

from fastapi import HTTPException
from markush import workspace_advice
from markush.projects.access import action_access
from markush.storage import audit, digest, now

ACTION = "preview.permission"
ALLOW = "anonymous-v1"


def project_controls():
    """An explicitly configured allowlist keeps its restrictions, even when empty or invalid."""
    return "MARKUSH_APPROVED_PREVIEWS" in os.environ


def _legacy():
    try:
        entries = json.loads(os.getenv("MARKUSH_APPROVED_PREVIEWS", "[]"))
    except (ValueError, RecursionError):
        return []
    if not isinstance(entries, list):
        return []
    return [
        item
        for item in entries
        if isinstance(item, list)
        and len(item) == 3
        and all(isinstance(value, str) and value and value != "*" for value in item)
    ]


def _state(db, project):
    # Only the latest event applies. The audit id also invalidates an in-flight
    # request when permission was turned off and back on during the same call.
    row = db.execute(
        """SELECT a.id,a.target, u.admin OR (p.created_by=u.id AND m.user_id IS NOT NULL) AS manager
           FROM audit a JOIN projects p ON p.id=a.project_id AND p.deleted_at IS NULL
           LEFT JOIN users u ON u.id=a.user_id
           LEFT JOIN members m ON m.project_id=p.id AND m.user_id=u.id
           WHERE a.project_id=? AND a.action=? ORDER BY a.id DESC LIMIT 1""",
        (project, ACTION),
    ).fetchone()
    if not row:
        return 0, False
    return row["id"], bool(row["manager"] and row["target"] == ALLOW)


def retire_admin_grants(db, actor):
    """A subsequent promotion must not revive permission lost upon demotion."""
    rows = db.execute(
        """SELECT a.project_id FROM audit a JOIN projects p ON p.id=a.project_id
           LEFT JOIN members m ON m.project_id=p.id AND m.user_id=a.user_id
           WHERE a.user_id=? AND a.action=? AND a.target=?
             AND (p.created_by IS NOT a.user_id OR m.user_id IS NULL)
             AND NOT EXISTS (SELECT 1 FROM audit newer WHERE newer.project_id=a.project_id
                             AND newer.action=a.action AND newer.id>a.id)""",
        (actor, ACTION, ALLOW),
    ).fetchall()
    for row in rows:
        audit(db, row["project_id"], actor, ACTION, "off")


def grant(db, project, batch, user):
    """The caller checks the actor's current membership and batch on the same connection."""
    if user.get("local_preview"):
        return None
    if not project_controls():
        # A distinct policy identifier keeps the existing session/job binding mandatory.
        # No project mutation, manager approval or stale project grant is required.
        return "workspace-anonymous-v1"
    version, enabled = _state(db, project)
    if not version:
        enabled = [user["id"], project, batch] in _legacy()
    return version if enabled else None


def permission(db, project, user, request, update=None):
    if user.get("local_preview"):
        raise HTTPException(403, "请登录后管理项目设置。")
    action_access(db, project, user, "manage")
    session = digest(request.cookies.get(request.app.state.session_cookie, "").encode())
    if not db.execute(
        "SELECT 1 FROM sessions WHERE token=? AND user_id=? AND expires>?", (session, user["id"], now())
    ).fetchone():
        raise HTTPException(401, "请重新登录。")
    available = workspace_advice.can_advise("assignments")
    if not project_controls():
        if update is not None:
            raise HTTPException(409, "当前工作台不使用项目级自动预览设置，请刷新页面。")
        return dict(mode="automatic" if available else "off", version=0, available=available)
    version, enabled = _state(db, project)
    if update is not None:
        if not request.headers.get("X-Markush-Preview-Session") or update.expected_version != version:
            raise HTTPException(409, "会话或设置已变化，请重新打开项目设置。")
        enabled = update.allow_anonymous
        if enabled and not available:
            raise HTTPException(403, "当前无法使用外部模型，未开启自动预览。")
        version = audit(db, project, user["id"], ACTION, ALLOW if enabled else "off")
    mode = "project" if enabled else "off"
    if not version and any(entry[1] == project for entry in _legacy()):
        mode = "batch"
    return dict(mode=mode, version=version, available=available)
