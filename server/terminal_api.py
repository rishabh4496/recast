"""The local terminal view. Share one observer and compose a frame per viewport."""
import asyncio
import ipaddress
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import screen
from .launcher import Launcher
from .terminal import FAST
from .terminal_logs import file_list, redact, tail_lines


class Key(BaseModel):
    key: Literal["o", "p", "s", "r", "t", "d"]


async def local_only(request: Request, response: Response):
    # The main listener binds loopback. The phone listener has its own allow-list,
    # but never grant a phone desktop privileges even if that list changes.
    if "recast.device" in request.scope or request.scope.get("recast.phone"):
        raise HTTPException(403, "Available only on this computer")
    if request.client:
        try:
            remote = not ipaddress.ip_address(request.client.host).is_loopback
        except ValueError:  # in-process transports need not supply an IP address
            remote = False
        if remote:
            raise HTTPException(403, "Available only on this computer")
    response.headers["Cache-Control"] = "no-store"


def _safe(value):
    # Redact before layout, where ANSI colours or clipping could split a token.
    if isinstance(value, str):
        return screen.clean_text(redact(value))
    if isinstance(value, dict):
        return {key: _safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_safe(item) for item in value]
    return value


def _event(name, data):
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8", "replace")


def frame(snap, cols, rows, theme, detailed):
    lines = screen.compose(_safe(snap), cols, rows, theme, "true", detailed)
    return _event("frame", {"frame": "\r\n".join(lines), "cols": cols, "rows": rows})


async def events(terminal, launcher, cols, rows):
    cursor, previous = None, None
    while not (launcher.stopping or terminal.closing):
        first = cursor is None
        cursor, lines = terminal.console.history.since(cursor or 0)
        if lines or first:
            yield await asyncio.to_thread(_event, "log", {"lines": lines})
        snap = terminal.latest
        if snap is not None and snap is not previous:
            yield await asyncio.to_thread(frame, snap, cols, rows, terminal.theme, terminal.detailed)
            previous = snap
        # A slow socket holds at most one batch. Resume at the latest snapshot
        # and whatever remains in the ring instead of queuing up missed frames.
        await asyncio.sleep(FAST)


def add_routes(ctx, terminal, engine_info):
    launcher = Launcher(ctx, terminal, engine_info)
    ctx.app.state.launcher = launcher
    ctx.app.state.terminal = terminal
    router = APIRouter(prefix="/api", dependencies=[Depends(local_only)])

    @router.get("/terminal/stream")
    async def stream(cols: int = Query(120, ge=1, le=500), rows: int = Query(36, ge=1, le=200)):
        terminal.bell.set()
        return StreamingResponse(events(terminal, launcher, cols, rows), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @router.post("/terminal/key")
    def press(body: Key):
        return {"ok": True, "message": terminal.press(body.key)}

    @router.get("/terminal/logs")
    def logs():
        return {"files": file_list(ctx.data)}

    @router.get("/terminal/logs/{name}")
    def log(name: str, tail: int = Query(2000, ge=1, le=10000)):
        try:
            return {"name": name, "lines": tail_lines(ctx.data, name, tail)}
        except (OSError, RuntimeError):
            raise HTTPException(404, "Log file unavailable") from None

    @router.get("/launcher")
    def menu():
        return launcher.menu()

    @router.post("/launcher/{action}")
    def launch(action: str):
        return launcher.run(action)

    ctx.app.include_router(router)
