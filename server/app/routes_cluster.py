"""Read-only views of the GPU pool, plus price quotes."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from . import clock, scheduling
from .clock import iso, parse_iso
from .deps import DB, ActiveUser, Ctx, CurrentUser
from .models import LIVE, OCCUPYING, Booking, Gpu, Node
from .scheduling import off_hours
from .serializers import node_dict

router = APIRouter(prefix="/api", tags=["cluster"])


def gpu_states(db, now: datetime) -> dict[int, tuple[str, Optional[datetime]]]:
    """gpu id -> ('allocated', until) while a booking holds it, else ('free', next booking start)."""
    allocated: dict[int, datetime] = {}
    upcoming: dict[int, datetime] = {}
    for b in db.scalars(select(Booking).where(Booking.status.in_(OCCUPYING))):
        if b.start_at is None or b.end_at is None:
            continue
        active = b.status in LIVE or b.start_at <= now < b.end_at
        for g in b.gpus:
            if active:
                allocated[g.id] = max(b.end_at, allocated.get(g.id, b.end_at))
            elif b.start_at > now:
                upcoming[g.id] = min(b.start_at, upcoming.get(g.id, b.start_at))
    out: dict[int, tuple[str, Optional[datetime]]] = {}
    for g in db.scalars(select(Gpu)):
        if g.id in allocated:
            out[g.id] = ("allocated", allocated[g.id])
        else:
            out[g.id] = ("free", upcoming.get(g.id))
    return out


def totals(nodes_json: list[dict]) -> dict:
    gpus = [g for n in nodes_json for g in n["gpus"]]
    return {"nodes": len(nodes_json), "nodes_online": sum(1 for n in nodes_json if n["status"] == "online"),
            "gpus": len(gpus), "free": sum(1 for g in gpus if g["state"] == "free"),
            "allocated": sum(1 for g in gpus if g["state"] == "allocated"),
            "unavailable": sum(1 for g in gpus if g["state"] not in ("free", "allocated"))}


@router.get("/cluster/overview")
def overview(user: CurrentUser, db: DB, ctx: Ctx):
    now = clock.now()
    states = gpu_states(db, now)
    hub = ctx.tunnel
    nodes = [node_dict(n, states, tunnel_connected=bool(hub and hub.connected(n.id)), admin=user.role == "admin",
                       viewer=user)
             for n in db.scalars(select(Node).order_by(Node.name))]
    queue = db.scalar(select(func.count()).select_from(Booking).where(Booking.status == "queued")) or 0
    return {"nodes": nodes, "totals": totals(nodes), "queue_length": queue, "server_time": iso(now)}


@router.get("/public/status")
def public_status(db: DB):
    """Anonymous summary for the university website widget."""
    now = clock.now()
    states = gpu_states(db, now)
    nodes = [node_dict(n, states) for n in db.scalars(select(Node))]
    t = totals(nodes)
    queue = db.scalar(select(func.count()).select_from(Booking).where(Booking.status == "queued")) or 0
    return {"gpus_total": t["gpus"], "gpus_free": t["free"], "gpus_busy": t["allocated"],
            "nodes_online": t["nodes_online"], "queue_length": queue}


@router.get("/cluster/timeline")
def timeline(user: CurrentUser, db: DB, hours: int = Query(24, ge=1, le=168), back: int = Query(1, ge=0, le=24)):
    """Busy intervals per GPU. Other people's bookings are anonymous; yours are labelled."""
    now = clock.now()
    start, end = now - timedelta(hours=back), now + timedelta(hours=hours)
    rows = db.scalars(select(Booking).where(Booking.status.in_(OCCUPYING + ("completed", "failed", "node_lost")),
                                            Booking.start_at.is_not(None), Booking.start_at < end,
                                            Booking.end_at > start)).all()
    busy: dict[int, list] = {}
    for b in rows:
        for g in b.gpus:
            busy.setdefault(g.id, []).append({
                "start": iso(b.start_at), "end": iso(b.end_at), "mine": b.user_id == user.id,
                "title": b.title if b.user_id == user.id else "", "status": b.status, "booking_id": b.id if b.user_id == user.id else None})
    gpus = []
    days = hours // 24 + 2
    for n in db.scalars(select(Node).order_by(Node.name)):
        # hours the owner keeps for themselves: shown like a booking, so people see why a slot is not free
        closed = [{"start": iso(s), "end": iso(e), "mine": False, "title": "", "status": "closed", "booking_id": None,
                   "closed": True}
                  for s, e in off_hours(n.share_start_min, n.share_end_min, now, days) if s < end and e > start]
        for g in n.gpus:
            gpus.append({"gpu_id": g.id, "node_id": n.id, "node": n.name, "index": g.index, "name": g.name,
                         "memory_mb": g.memory_mb, "node_status": n.status,
                         "busy": sorted(busy.get(g.id, []) + closed, key=lambda x: x["start"])})
    return {"from": iso(start), "to": iso(end), "now": iso(now), "gpus": gpus}


class QuoteIn(BaseModel):
    mode: str = "asap"
    gpus: int = 1
    minutes: int = 60
    start_at: Optional[str] = None
    workload_type: str = "script"
    min_memory_gb: int = 0
    model: str = ""
    node_id: Optional[int] = None


@router.post("/quote")
def get_quote(body: QuoteIn, user: ActiveUser, db: DB, ctx: Ctx):
    try:
        start = parse_iso(body.start_at) if body.start_at else None
    except ValueError:
        return {"ok": False, "message": "Invalid start time"}
    p = scheduling.BookingParams(mode=body.mode, gpus=body.gpus, minutes=body.minutes, start_at=start,
                                 workload_type=body.workload_type, command="x", min_memory_mb=body.min_memory_gb * 1024,
                                 model=body.model, node_id=body.node_id)
    try:
        return scheduling.quote(db, ctx.settings, user, p)
    except scheduling.BookingError as exc:
        return {"ok": False, "message": exc.message, **exc.extra}
