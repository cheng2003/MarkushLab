import contextlib
import json
import logging
import os
import secrets
import time
from threading import Lock
from pathlib import Path

from fastapi import Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import contracts as c
from .errors import InvalidInput
from markush.agents.providers import workbuddy_sdk
from markush.exports.chemdraw import cdxml
from .linked_r_batch import chain_sites, linked_r_chain, linked_r_graph
from .chemistry import (core_site_labels, draft_figure_molfile_with_labels, draft_formula_molfile_to_smiles, draft_smiles_molecule,
                        linked_r_layout, molecule, svg, svg_cache_info)
from markush.substituents.fragments.split import molfile_to_mapped_smiles
from markush.documents.formula_image import IMAGE_LIMIT, recognize_formula_image
from .routes import install_routes
from markush.api.formulas.previews import install_previews, preview_user
from markush.api.formulas.selection import install_selection
from markush.agents.model_policy import local_only
from markush.revisions.changes import Stage1Conflict
from markush.projects.preview_permission import project_controls, retire_admin_grants
from markush.projects.spreadsheet import molecule_template_xlsx
from .storage import LOCAL_PREVIEW_USER, Store, audit, digest, instance_lock, make_secret, now, uid, verify_password
from .work import Worker
from .workspace_advice import capabilities as workspace_agents

BASE = Path(__file__).resolve().parents[1]
COOKIE = "markush_session"


def create_app(data_dir=None, static_dir=None, run_worker=True, secure_cookie=False, require_wal=False, local_preview=False,
               mailbox=None, session_cookie=COOKIE):
    if local_preview and secure_cookie:
        raise ValueError("本机预览与 TLS 发布需分别启动。")
    if local_preview and mailbox:
        raise ValueError("本机预览与邮箱登录需分别启动。")
    store = Store(data_dir or os.environ.get("MARKUSH_DATA", BASE / "instance"))
    worker = Worker(store)
    static = Path(static_dir or BASE / "frontend" / "dist")
    attempts = {}
    auth_lock = Lock()
    session_cache = {}
    session_lock = Lock()
    SESSION_CACHE_TTL = 15.0

    @contextlib.asynccontextmanager
    async def lifespan(_):
        with instance_lock(store.root):
            store.initialize()
            from markush.projects.navigation import initialize
            initialize(store)
            if local_preview:
                with store.connection(write=True) as db:
                    if not db.execute("SELECT 1 FROM users WHERE id=?", (LOCAL_PREVIEW_USER,)).fetchone():
                        db.execute("INSERT INTO users VALUES (?,?,?,1)", (
                            LOCAL_PREVIEW_USER, LOCAL_PREVIEW_USER, make_secret(secrets.token_urlsafe(32)),
                        ))
            if require_wal and store.journal != 'wal':
                raise RuntimeError('内网发布需要已修复 WAL 问题的 SQLite 运行时。')
            if run_worker:
                logging.getLogger("uvicorn.error").info("Workspace AI: %s", workspace_agents())
                worker.start()
            try:
                yield
            finally:
                worker.shutdown()
                workbuddy_sdk.close_idle()

    from .api.schema import WorkspaceAPI
    api = WorkspaceAPI(title="MarkushLab", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    api.state.store = store
    api.state.worker = worker
    if local_preview:
        api.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @api.middleware("http")
    async def safe_requests(request, call_next):
        if local_preview and (not request.client or request.client.host != "127.0.0.1"):
            return JSONResponse({"detail": "本机预览仅允许从本机访问。"}, 403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("x-markush-request") != "1":
                return JSONResponse({"detail": "缺少工作台请求标记。"}, 403)
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > 252 * 1024 * 1024:
                return JSONResponse({"detail": "上传超过 250 MB。"}, 413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        if request.url.path.startswith("/api/") and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path in ("/", "/index.html") and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-cache"
        return response

    def session_actor(request: Request):
        if local_preview:
            return {"id": LOCAL_PREVIEW_USER, "username": "本机预览", "admin": 1, "local_preview": True}
        token = request.cookies.get(session_cookie)
        if not token:
            raise HTTPException(401, "请登录。")
        token_hash = digest(token.encode())
        moment = time.monotonic()
        current_time = now()
        with session_lock:
            cached = session_cache.get(token_hash)
            if cached and cached[2] > moment and cached[1] > current_time:
                return dict(cached[0])
            if cached:
                session_cache.pop(token_hash, None)
        with store.connection() as db:
            row = db.execute("""SELECT u.id,u.username,u.admin,s.expires FROM sessions s JOIN users u ON u.id=s.user_id
                                WHERE s.token=? AND s.expires>?""", (token_hash, current_time)).fetchone()
        if not row:
            raise HTTPException(401, "会话已过期，请重新登录。")
        user = {key: row[key] for key in ("id", "username", "admin")}
        with session_lock:
            if len(session_cache) > 512:
                session_cache.clear()
            session_cache[token_hash] = (user, row["expires"], moment + SESSION_CACHE_TTL)
        return dict(user)

    def preview_session(token):
        # A veto for old tabs, never a credential or the session table key.
        return digest(b"preview-session:" + token.encode())

    def current(request: Request):
        user = session_actor(request)
        # Tabs share a cookie jar. The page can only veto a change of actor,
        # never select an identity or grant access to a project.
        expected = request.headers.getlist("X-Markush-Actor")
        if expected and expected != [user["id"]]:
            raise HTTPException(409, "当前登录账号已变化，请刷新页面后重新核对。")
        generation = request.headers.getlist("X-Markush-Preview-Session")
        if generation and generation != [preview_session(request.cookies.get(session_cookie, ""))]:
            raise HTTPException(409, "当前登录会话已变化，请刷新页面后重新授权。")
        return user

    @api.exception_handler(Stage1Conflict)
    async def stage1_conflict(_, exc):
        return JSONResponse({"detail": exc.detail}, 409)

    @api.exception_handler(InvalidInput)
    async def invalid_input(_, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @api.exception_handler(ValueError)
    async def unexpected_value(_, exc):
        # A malformed stored value or broken invariant is never client input.
        return JSONResponse({"detail": "内部数据校验失败，请保留当前操作并联系管理员。"}, 500)

    @api.get("/api/health")
    def health():
        return {"status": "ok", "ai_queue": workbuddy_sdk.queue_status(), "svg_cache": svg_cache_info()}

    @api.get("/api/config")
    def public_config():
        return {"mailbox": bool(mailbox), "domains": list(mailbox["domains"]) if mailbox else []}

    def client_user(user):
        return {**user, "local_only": local_only(), "workspace_v2": True,
                **({"preview_controls": True} if project_controls() else {}),
                "workspace_agents": workspace_agents()}

    def start_session(db, user_id, response):
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now(),))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token.encode()), user_id, now() + 43_200))
        response.headers["X-Markush-Preview-Session"] = preview_session(token)
        response.set_cookie(session_cookie, token, httponly=True, secure=secure_cookie, samesite="strict", max_age=43_200)

    @api.post("/api/mailbox-login")
    def mailbox_login(body: c.MailboxLogin, response: Response):
        if not mailbox:
            raise HTTPException(404, "当前启动方式未启用邮箱登录。")
        email = body.email.strip().lower()
        local, _, domain = email.partition("@")
        if not local or domain not in mailbox["domains"]:
            raise HTTPException(400, "请使用公司邮箱登录。")
        admin = int(email in mailbox["admins"])
        with store.connection(write=True) as db:
            row = db.execute("SELECT id,admin FROM users WHERE username=?", (email,)).fetchone()
            if row:
                user_id = row["id"]
                db.execute("UPDATE users SET admin=? WHERE id=?", (admin, user_id))
                if row["admin"] and not admin:
                    retire_admin_grants(db, user_id)
            else:
                user_id = uid()
                db.execute("INSERT INTO users VALUES(?,?,?,?)",
                           (user_id, email, make_secret(secrets.token_urlsafe(32)), admin))
            start_session(db, user_id, response)
        return client_user({"id": user_id, "username": email, "admin": admin})

    @api.post("/api/login")
    def login(body: c.Credentials, response: Response, request: Request):
        peer = request.client.host if request.client else "local"
        timestamp = time.monotonic()
        with auth_lock:
            if len(attempts) > 2048:
                for key in list(attempts):
                    if not attempts[key] or timestamp - attempts[key][-1] > 300:
                        attempts.pop(key, None)
            recent = attempts.setdefault(peer, [])
            recent[:] = [item for item in recent if timestamp - item < 60]
            if len(recent) >= 12:
                raise HTTPException(429, "登录尝试过多，请稍后再试。")
            recent.append(timestamp)
        with store.connection() as db:
            row = db.execute("SELECT * FROM users WHERE username=? AND id<>?", (body.username, LOCAL_PREVIEW_USER)).fetchone()
        fallback = "0" * 32 + ":" + "0" * 64
        if not verify_password(body.password, row["secret"] if row else fallback):
            raise HTTPException(401, "账号或密码不正确。")
        with store.connection(write=True) as db:
            start_session(db, row["id"], response)
        with auth_lock:
            recent.clear()
        return client_user({key: row[key] for key in ("id", "username", "admin")})

    @api.post("/api/register", status_code=201)
    def register(body: c.Register, response: Response, request: Request):
        peer = request.client.host if request.client else "local"
        timestamp = time.monotonic()
        with auth_lock:
            recent = attempts.setdefault(peer, [])
            recent[:] = [item for item in recent if timestamp - item < 60]
            if len(recent) >= 12:
                raise HTTPException(429, "注册尝试过多，请稍后再试。")
            recent.append(timestamp)
        username = body.username.strip()
        if username != username.lower() or not username.endswith("@simcere.com"):
            raise HTTPException(400, "请使用全小写的公司邮箱（@simcere.com）注册。")
        with store.connection(write=True) as db:
            count = db.execute("SELECT COUNT(*) FROM users WHERE id<>?", (LOCAL_PREVIEW_USER,)).fetchone()[0]
            if count >= 50:
                raise HTTPException(403, "账号数量已达上限（50 个），请联系管理员清理后再注册。")
            if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise HTTPException(409, "该账号已被注册。")
            user_id = uid()
            db.execute("INSERT INTO users VALUES(?,?,?,?)",
                       (user_id, username, make_secret(body.password), 0))
            audit(db, None, user_id, "user.register", user_id)
            start_session(db, user_id, response)
        return client_user({"id": user_id, "username": username, "admin": 0})

    @api.get("/api/me")
    def me(request: Request, response: Response, user=Depends(current)):
        response.headers["X-Markush-Preview-Session"] = preview_session(request.cookies.get(session_cookie, ""))
        return client_user(user)

    @api.post("/api/logout")
    def logout(request: Request, response: Response, user=Depends(current)):
        if token := request.cookies.get(session_cookie):
            token_hash = digest(token.encode())
            with session_lock:
                session_cache.pop(token_hash, None)
            with store.connection(write=True) as db:
                db.execute("DELETE FROM sessions WHERE token=?", (token_hash,))
        response.delete_cookie(session_cookie)
        return {"ok": True}

    @api.get("/api/templates/molecules.xlsx")
    def download_molecule_template(user=Depends(current)):
        return Response(
            molecule_template_xlsx(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.document",
            headers={"Content-Disposition": "attachment; filename=markush-molecules-template.xlsx"},
        )

    @api.get("/api/structure")
    def render_structure(smiles: str, highlight: str = "", fragment: str = "", anchors: str = "", monochrome: bool = False, x1: bool = False,
                         x_sites: int = Query(0, ge=0, le=12), substituent: bool = False, user=Depends(current)):
        if len(smiles) > 4000 or len(highlight) > 800 or max(len(fragment), len(anchors)) > 4000:
            raise HTTPException(400, "结构过长。")
        def indices(value):
            return [int(index) for index in value.split(",") if index.isdecimal() and len(index) < 5]
        return Response(svg(smiles, indices(highlight), monochrome=monochrome, x1=x1, x_sites=x_sites,
                            substituent=substituent, fragment=indices(fragment), anchors=indices(anchors)),
                        media_type="image/svg+xml",
                        headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                                 "Cache-Control": "private, max-age=3600"})

    @api.post("/api/structure/cut-map")
    def structure_cut_map(body: c.CutMap, user=Depends(current)):
        from markush.chem.depiction import cut_map
        try:
            return cut_map(body.smiles, body.mode, body.x_sites)
        except (ValueError, RuntimeError, IndexError, OverflowError):
            raise HTTPException(400, "结构图绘制失败，请重试或对照原分子核对。") from None

    @api.get("/api/structure/cdxml")
    def export_structure(smiles: str = Query(min_length=1, max_length=4000),
                         x_sites: int = Query(0, ge=0, le=12), substituent: bool = False, user=Depends(current)):
        if (mol := molecule(smiles) or draft_smiles_molecule(smiles, auto_number=True)) is None:
            raise HTTPException(400, "无法导出结构。")
        return Response(cdxml(mol, x_sites=x_sites, substituent=substituent), media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment; filename=structure.cdxml"})

    @api.get("/api/structure/molfile")
    def structure_molfile(smiles: str = Query(min_length=1, max_length=4000),
                          x_sites: int = Query(0, ge=0, le=12), substituent: bool = False, user=Depends(current)):
        if (mol := draft_smiles_molecule(smiles, auto_number=True)) is None:
            raise HTTPException(400, "无法解析 SMILES。请检查原子和键的写法，R 位可写作 [*:1]、[R1]、R1、* 或直接粘贴 ChemDraw SMILES。")
        molfile, custom_labels = draft_figure_molfile_with_labels(mol, x_sites, substituent=substituent)
        headers = {"X-Custom-Labels": json.dumps(custom_labels, ensure_ascii=True)} if custom_labels else {}
        return Response(molfile, media_type="text/plain", headers=headers)

    @api.get("/api/structure/linked-r")
    def structure_linked_r(smiles: str = Query(min_length=1, max_length=4000), user=Depends(current)):
        if (mol := molecule(smiles) or draft_smiles_molecule(smiles, auto_number=True)) is None:
            raise HTTPException(400, "请先填写有效的通式 SMILES。")
        layout = linked_r_layout(mol)
        site_labels = {f"R{num}": name for num, name in core_site_labels(mol).items()}
        edges = linked_r_chain(mol)
        graph = linked_r_graph(mol)
        return {"sites": layout, "site_labels": site_labels, "chain": chain_sites(edges) if edges else [],
                "graph": bool(graph),
                "components": [chain_sites(part.edges) for part in getattr(graph, "components", ())]}

    @api.post("/api/structure/molfile-to-smiles")
    def structure_molfile_to_smiles(body: c.MolfileToSmiles, user=Depends(current)):
        convert = draft_formula_molfile_to_smiles if body.formula else molfile_to_mapped_smiles
        return {"smiles": convert(body.molfile)}

    api.state.session_cookie = session_cookie
    install_previews(api, current)
    install_selection(api, current)

    @api.post("/api/structure/image-to-formula")
    def structure_image(file: UploadFile = File(...), x_sites: int = Query(0, ge=0, le=12), user=Depends(preview_user(current))):
        return recognize_formula_image(file.file.read(IMAGE_LIMIT + 1), x_sites)

    install_routes(api, store, worker, current)
    if static.is_dir():
        api.mount("/", StaticFiles(directory=static, html=True), name="workbench")
    return api

