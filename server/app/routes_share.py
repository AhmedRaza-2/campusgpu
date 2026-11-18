"""'Share a GPU': people add their own computer to the pool from the website and manage it.

    GET    /api/share/info               may I share? what do owners earn?
    POST   /api/share/codes              setup link for a computer that will belong to me
    GET    /api/share/codes/{code}       has it joined yet?
    GET    /api/share/nodes              my computers, with live state and earnings
    PATCH  /api/share/nodes/{id}         name, sharing on / paused / off, sharing hours, who may use it

Prices are not set by owners: a PC costs what its GPU model costs on the university's price list
(prices.py), and the owner earns `owner_share_pct` of what people pay.

Sharing state maps onto the admin state the scheduler already understands:
    on      -> active        bookable
    paused  -> maintenance   running sessions continue, no new bookings, reservations move elsewhere
    off     -> disabled      the same, for good: running sessions finish, then the computer is the
                             owner's again. Nobody is ever cut off in the middle of a session.

Whatever a computer's state, a session that is already running is never stopped by its owner
(connection draining, like cordon-and-drain in Kubernetes). Bookings that have not started yet
move to another computer; the ones that cannot move are cancelled at once with a full refund.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from . import clock, cluster, events, lifecycle, routes_join, scheduling, settings_store
from .clock import iso
from .deps import DB, ActiveUser, Ctx
from .models import LIVE, TERMINAL, Booking, EnrollmentCode, LedgerEntry, Node, User
from .routes_cluster import gpu_states
from .serializers import dept_brief, node_dict

router = APIRouter(prefix="/api/share", tags=["share"])

SHARING_TO_STATE = {"on": "active", "paused": "maintenance", "off": "disabled"}
STATE_TO_SHARING = {v: k for k, v in SHARING_TO_STATE.items()}


def can_share(db, user: User) -> bool:
    if user.role == "admin":
        return True
    who = settings_store.get(db, "who_can_share")
    return who == "everyone" or (who == "university" and user.is_internal)


@router.get("/info")
def info(request: Request, user: ActiveUser, db: DB, ctx: Ctx):
    return {"can_share": can_share(db, user), "owner_share_pct": settings_store.get_int(db, "owner_share_pct"),
            "default_rate": settings_store.get_int(db, "default_node_rate"),
            "department": dept_brief(user.department),
            # how a shared PC gets the agent this server hands out (shown when a PC is out of date)
            **routes_join.update_links(routes_join.server_url(request, ctx.settings))}


class ShareCodeIn(BaseModel):
    label: str = ""
    install_ml: bool = True
    no_admin: bool = False


@router.post("/codes")
def make_code(body: ShareCodeIn, request: Request, user: ActiveUser, db: DB, ctx: Ctx):
    if not can_share(db, user):
        raise HTTPException(403, "Sharing your own computer is not enabled for your account. Ask a lab admin.")
    label = body.label.strip() or f"{user.name or user.email.split('@')[0]}'s PC"
    code = cluster.enrollment_code(db, label, user.id, clock.now(), 24, owner_id=user.id)
    return routes_join.code_response(request, ctx.settings, code, body.install_ml, body.no_admin)


@router.get("/codes/{code}")
def code_status(code: str, user: ActiveUser, db: DB):
    row = db.get(EnrollmentCode, code.strip().upper())
    if row is None or row.owner_id != user.id:
        raise HTTPException(404, "Unknown setup link")
    return routes_join.code_status(db, row)


def _own(db, user: User, node_id: int) -> Node:
    node = db.get(Node, node_id)
    if node is None or node.owner_id != user.id:
        raise HTTPException(404, "Not one of your computers")
    return node


@router.get("/nodes")
def my_nodes(user: ActiveUser, db: DB, ctx: Ctx):
    nodes = list(db.scalars(select(Node).where(Node.owner_id == user.id).order_by(Node.created_at)))
    if not nodes:
        return []
    ids = [n.id for n in nodes]
    earned = dict(db.execute(
        select(Booking.node_id, func.sum(LedgerEntry.amount)).join(Booking, Booking.id == LedgerEntry.booking_id)
        .where(LedgerEntry.kind == "earning", LedgerEntry.user_id == user.id, Booking.node_id.in_(ids))
        .group_by(Booking.node_id)).all())
    served: dict[int, list] = {i: [0, 0.0] for i in ids}
    for b in db.scalars(select(Booking).where(Booking.node_id.in_(ids), Booking.status.in_(TERMINAL),
                                              Booking.started_at.is_not(None), Booking.user_id != user.id)):
        end = b.finished_at or b.end_at
        served[b.node_id][0] += 1
        if end:
            served[b.node_id][1] += b.gpu_count * max(0.0, (end - b.started_at).total_seconds()) / 3600
    states = gpu_states(db, clock.now())
    hub = ctx.tunnel
    out = []
    for n in nodes:
        d = node_dict(n, states, tunnel_connected=bool(hub and hub.connected(n.id)), admin=True)
        live = db.scalars(select(Booking).where(Booking.node_id == n.id, Booking.status.in_(LIVE))).all()
        ends = [b.end_at for b in live if b.end_at]
        d.update(sharing=STATE_TO_SHARING.get(n.admin_state, "off"), earned=int(earned.get(n.id) or 0),
                 sessions_served=served[n.id][0], gpu_hours_served=round(served[n.id][1], 1),
                 running_now=len(live), returns_at=iso(max(ends)) if ends else None)
        out.append(d)
    return out


class Hours(BaseModel):
    start_min: int  # minutes after midnight UTC (the browser converts from local time)
    end_min: int


class NodeEdit(BaseModel):
    name: Optional[str] = None
    rate: Optional[int] = None       # refused: prices follow the GPU model (kept to answer old clients clearly)
    sharing: Optional[Literal["on", "paused", "off"]] = None
    always: Optional[bool] = None    # True = share at any hour
    hours: Optional[Hours] = None    # only these hours every day
    department_only: Optional[bool] = None  # True = only people of my department may use it


@router.patch("/nodes/{node_id}")
def edit_node(node_id: int, body: NodeEdit, user: ActiveUser, db: DB, ctx: Ctx):
    node = _own(db, user, node_id)
    scheduling.acquire_lock(db)
    now = clock.now()
    if body.name is not None:
        name = body.name.strip()[:80]
        if not name:
            raise HTTPException(400, "The name cannot be empty")
        if name != node.name and db.scalar(select(Node.id).where(Node.name == name)) is not None:
            raise HTTPException(409, "Another computer already has that name")
        node.name = name
    if body.rate is not None and body.rate != node.rate:
        raise HTTPException(400, "Prices are set by the university for each GPU model. Ask an admin to change them.")
    if body.department_only is not None:
        if body.department_only:
            if user.department_id is None:
                raise HTTPException(400, "Choose your department first (on the Credits page)")
            node.department = user.department
        else:
            node.department = None
        # bookings already made stay; only new bookings are limited (like a price change)
    if body.always:
        node.share_start_min = node.share_end_min = None
    elif body.hours is not None:
        h = body.hours
        if not (0 <= h.start_min < 1440 and 0 <= h.end_min < 1440) or h.start_min == h.end_min:
            raise HTTPException(400, "Choose a start and an end time that differ")
        node.share_start_min, node.share_end_min = h.start_min, h.end_min
    if body.sharing is not None:
        state = SHARING_TO_STATE[body.sharing]
        if state != node.admin_state:
            events.record(db, "node", f"Owner set '{node.name}' to sharing {body.sharing}", node_id=node.id, user_id=user.id)
        node.admin_state = state
        if state != "active":  # reservations move to other PCs now, not on the next controller tick
            scheduling.migrate_reservations(db, ctx.settings, node, now)
            for b in db.scalars(select(Booking).where(Booking.node_id == node.id, Booking.status == "scheduled")):
                lifecycle.finish(db, b, now, "cancelled",
                                 "The owner took the computer back and no other GPU was free at that time",
                                 refund=b.price - b.refunded)
    return node_dict(node, admin=True) | {"sharing": STATE_TO_SHARING.get(node.admin_state, "off")}
