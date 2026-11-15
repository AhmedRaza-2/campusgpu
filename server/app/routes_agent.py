"""Endpoints used by the lab-PC agents (they always call us; we never call them)."""
from __future__ import annotations

import base64
import os
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import clock, cluster, events, files, lifecycle
from .clock import iso
from .deps import DB, AgentNode, Ctx
from .models import LIVE, Booking

router = APIRouter(prefix="/api/agent", tags=["agent"])


@router.post("/register")
def register(body: cluster.RegisterIn, db: DB, ctx: Ctx):
    try:
        node, token = cluster.register_node(db, body, clock.now())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"node_id": node.id, "name": node.name, "node_token": token,
            "heartbeat_interval": ctx.settings.heartbeat_interval}


@router.get("/whoami")
def whoami(node: AgentNode):
    """Lets the installer ask 'does this server still know my token?' (401 if not)."""
    return {"node_id": node.id, "name": node.name}


@router.post("/heartbeat")
def heartbeat(body: cluster.HeartbeatIn, node: AgentNode, db: DB, ctx: Ctx):
    now = clock.now()
    cluster.process_heartbeat(db, node, body, now)
    db.flush()
    return {"server_time": iso(now), "heartbeat_interval": ctx.settings.heartbeat_interval,
            "node_state": node.admin_state, "desired": cluster.desired_state(db, node)}


# ---- job protocol ------------------------------------------------------------
def _own(db, node, booking_id: str) -> Booking:
    b = db.get(Booking, booking_id)
    if b is None or b.node_id != node.id:
        raise HTTPException(404, "Booking not found on this node")
    return b


class StatusIn(BaseModel):
    state: str                       # running | finished | failed_to_start
    exit_code: Optional[int] = None
    message: str = ""
    port: Optional[int] = None
    lost: bool = False               # the agent/PC ended it (shutdown, restart), not the user's program
    leaving: bool = False            # the agent is shutting down: this PC is going offline right now


@router.post("/bookings/{booking_id}/status")
def post_status(booking_id: str, body: StatusIn, node: AgentNode, db: DB):
    b = _own(db, node, booking_id)
    now = clock.now()
    if body.leaving and node.online:
        # Graceful leave: the agent says goodbye, so we know at once instead of waiting for the
        # heartbeat timeout. In the same transaction, so no re-run can be placed back on this PC.
        node.online, node.offline_since = False, now
        events.record(db, "node", f"Node '{node.name}' is going offline (its agent was stopped)", level="warn",
                      node_id=node.id)
    if body.state == "running":
        lifecycle.agent_running(db, b, now, body.port)
    elif body.state == "finished":
        lifecycle.agent_finished(db, b, now, body.exit_code, body.message, lost=body.lost)
    elif body.state == "failed_to_start":
        lifecycle.agent_failed_to_start(db, b, now, body.message or "unknown error")
    else:
        raise HTTPException(400, "unknown state")
    return {"ok": True, "status": b.status}


class LogChunk(BaseModel):
    offset: int
    b64: str


@router.post("/bookings/{booking_id}/logs")
def post_logs(booking_id: str, body: LogChunk, node: AgentNode, db: DB, ctx: Ctx):
    """Idempotent append: the agent says at which byte offset the chunk starts."""
    b = _own(db, node, booking_id)
    path = files.log_path(ctx.settings, booking_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    size = path.stat().st_size if path.exists() else 0
    data = base64.b64decode(body.b64)
    if body.offset > size:
        return {"size": size}  # gap: the agent must resend from `size`
    skip = size - body.offset
    if skip >= len(data) or size >= files.MAX_LOG_BYTES:
        return {"size": size}
    with path.open("ab") as fh:
        fh.write(data[skip:])
    b.log_size = path.stat().st_size
    return {"size": b.log_size}


@router.get("/bookings/{booking_id}/bundle")
def get_bundle(booking_id: str, node: AgentNode, db: DB, ctx: Ctx):
    b = _own(db, node, booking_id)
    if not b.bundle_name:
        raise HTTPException(404, "No upload for this booking")
    path = files.uploads_dir(ctx.settings, booking_id) / b.bundle_name
    if not path.is_file():
        raise HTTPException(404, "Upload missing on server")
    return FileResponse(path, filename=b.bundle_name)


@router.put("/bookings/{booking_id}/artifacts")
async def put_artifacts(booking_id: str, request: Request, node: AgentNode, db: DB, ctx: Ctx):
    # Database work must never run on the event loop: waiting there for the write lock would freeze
    # the whole server, including the request that holds the lock (a deadlock under concurrent uploads).
    def check() -> None:
        _own(db, node, booking_id)
        db.commit()  # release the database before the (possibly long) upload

    def mark() -> None:
        db.get(Booking, booking_id).has_artifacts = True

    await run_in_threadpool(check)
    limit = ctx.settings.max_artifact_mb * 1024 * 1024
    dest = files.artifact_path(ctx.settings, booking_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(f".{uuid.uuid4().hex}.part")
    size = 0
    try:
        with tmp.open("wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "Results are larger than the allowed size")
                await run_in_threadpool(fh.write, chunk)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    await run_in_threadpool(mark)
    return {"ok": True, "size": size}
