"""Only explicitly opted-in, read-only endpoints can be interrupted."""
import asyncio
from collections import OrderedDict
from contextlib import suppress
import re
from time import monotonic

from anyio import from_thread
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from markush.infrastructure import ai_preview
from markush.agents.providers import workbuddy_sdk


def _key(request, user, token):
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise HTTPException(400, "预览标识格式无效。")
    # The project and revision stay on the original, authorized request. A tab
    # cannot address a preview by project, revision, job id or a different login.
    from markush.storage import digest
    return user["id"], digest(request.cookies.get(request.app.state.session_cookie, "").encode()), token


async def _watch(disconnected, preview):
    while not preview.stopped.is_set():
        if await disconnected():
            preview.stopped.set()
            return
        await asyncio.sleep(0.15)


def preview_user(current):
    """FastAPI parses the body before this dependency starts watching disconnects."""
    async def active(request: Request, user=Depends(current)):
        registry = request.app.state.ai_previews
        token = request.headers.get("x-markush-preview")
        key = _key(request, user, token) if token is not None else None
        read_lock = asyncio.Lock()

        async def disconnected():
            async with read_lock:
                return await request.is_disconnected()

        preview = ai_preview.Preview(disconnected=lambda: from_thread.run(disconnected))
        if key:
            if key in registry:
                raise HTTPException(409, "本次预览正在进行，请勿重复提交。")
            if request.app.state.early_stops.get(key, 0) > monotonic():
                raise ai_preview.PreviewCancelled()
            registry[key] = preview
        monitor = asyncio.create_task(_watch(disconnected, preview))
        try:
            with ai_preview.bind(preview):
                yield user
        finally:
            preview.stopped.set()
            if key:
                registry.pop(key, None)
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor
    return active


def install_previews(api, current):
    # All registry access is on the app's event loop. Only the Event and stage
    # cross into the synchronous endpoint via the copied ContextVar.
    registry = api.state.ai_previews = {}
    early = api.state.early_stops = OrderedDict()

    @api.exception_handler(ai_preview.PreviewCancelled)
    async def stopped(_, exc):
        return JSONResponse({"detail": "已停止本次预览。"}, 409)

    @api.get("/api/ai/previews/{token}")
    async def status(request: Request, token: str, user=Depends(current)):
        preview = registry.get(_key(request, user, token))
        return {"stage": preview.stage if preview and not preview.stopped.is_set() else "idle"}

    @api.post("/api/ai/previews/{token}/cancel")
    async def cancel(request: Request, token: str, user=Depends(current)):
        key = _key(request, user, token)
        if preview := registry.get(key):
            preview.stopped.set()
        else:
            # A fast close can win the race with multipart/body parsing.
            early[key] = monotonic() + 30
            early.move_to_end(key)
            while len(early) > 256 or (early and next(iter(early.values())) <= monotonic()):
                early.popitem(last=False)
        return {"ok": True}

    @api.post("/api/ai/prepare/{profile}")
    def prepare(profile: str, user=Depends(current)):
        return {"ok": workbuddy_sdk.prepare(profile)}
