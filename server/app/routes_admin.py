"""Admin API: nodes, enrolment codes, users, settings, activity and metrics."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from . import accounts, clock, cluster, events, ledger, lifecycle, prices, routes_join, scheduling, settings_store
from .clock import iso
from .deps import DB, AdminUser, Ctx
from .models import (OCCUPYING, TERMINAL, Booking, Department, EnrollmentCode, Event, Gpu, GpuPrice, LedgerEntry,
                     MetricSample, Node, User)
from .routes_cluster import gpu_states
from .serializers import booking_dict, node_dict, user_dict

router = APIRouter(prefix="/api/admin", tags=["admin"])


# ---- nodes & enrolment ------------------------------------------------------------
@router.get("/nodes")
def list_nodes(admin: AdminUser, db: DB, ctx: Ctx):
    states = gpu_states(db, clock.now())
    hub = ctx.tunnel
    return [node_dict(n, states, tunnel_connected=bool(hub and hub.connected(n.id)), admin=True)
            for n in db.scalars(select(Node).order_by(Node.name))]


class NodePatch(BaseModel):
    name: Optional[str] = None
    lab: Optional[str] = None
    rate: Optional[int] = None          # a fixed price for this PC (rate_mode becomes "manual")
    rate_mode: Optional[str] = None     # "auto" = follow the GPU price list again
    admin_state: Optional[str] = None
    allow_external: Optional[bool] = None
    notes: Optional[str] = None
    department_id: Optional[int] = None  # only this department may use it; 0 = everyone


@router.patch("/nodes/{node_id}")
def patch_node(node_id: int, body: NodePatch, admin: AdminUser, db: DB):
    node = db.get(Node, node_id)
    if node is None:
        raise HTTPException(404, "Node not found")
    if body.name is not None:
        name = body.name.strip()[:80]
        if not name:
            raise HTTPException(400, "Name cannot be empty")
        if db.scalar(select(Node.id).where(Node.name == name, Node.id != node.id)) is not None:
            raise HTTPException(409, "Another node already has this name")
        node.name = name
    if body.lab is not None:
        node.lab = body.lab.strip()[:100]
    if body.rate is not None:
        if not 0 <= body.rate <= 100000:
            raise HTTPException(400, "Rate must be between 0 and 100000")
        node.rate, node.rate_mode = body.rate, "manual"
    if body.rate_mode is not None:
        if body.rate_mode not in ("auto", "manual"):
            raise HTTPException(400, "rate_mode must be auto or manual")
        node.rate_mode = body.rate_mode
        prices.refresh_node(db, node)
    if body.department_id is not None:
        dept = db.get(Department, body.department_id) if body.department_id else None
        if body.department_id and dept is None:
            raise HTTPException(404, "Department not found")
        node.department = dept
    if body.admin_state is not None:
        if body.admin_state not in ("active", "maintenance", "disabled"):
            raise HTTPException(400, "State must be active, maintenance or disabled")
        if body.admin_state != node.admin_state:
            events.record(db, "node", f"Admin set node '{node.name}' to {body.admin_state}", node_id=node.id, user_id=admin.id)
        node.admin_state = body.admin_state
    if body.allow_external is not None:
        node.allow_external = body.allow_external
    if body.notes is not None:
        node.notes = body.notes[:1000]
    return node_dict(node, admin=True)


class CodeIn(BaseModel):
    label: str = ""
    hours: int = 24
    install_ml: bool = True    # also set up PyTorch + JupyterLab for the jobs (large download)
    no_admin: bool = False     # the PC has no administrator rights: share while a window stays open


@router.post("/enrollment-codes")
def create_code(body: CodeIn, request: Request, admin: AdminUser, db: DB, ctx: Ctx):
    code = cluster.enrollment_code(db, body.label, admin.id, clock.now(), max(1, min(body.hours, 24 * 14)))
    return routes_join.code_response(request, ctx.settings, code, body.install_ml, body.no_admin)


@router.get("/enrollment-codes/{code}")
def code_status(code: str, admin: AdminUser, db: DB):
    """waiting | connected | expired, so the 'Add a lab PC' page can show when the PC has joined."""
    row = db.get(EnrollmentCode, code.strip().upper())
    if row is None:
        raise HTTPException(404, "Unknown code")
    return routes_join.code_status(db, row)


@router.get("/enrollment-codes")
def list_codes(admin: AdminUser, db: DB):
    now = clock.now()
    rows = db.scalars(select(EnrollmentCode).where(EnrollmentCode.used_at.is_(None), EnrollmentCode.expires_at > now)
                      .order_by(EnrollmentCode.created_at.desc())).all()
    return [{"code": c.code, "label": c.label, "expires_at": iso(c.expires_at)} for c in rows]


# ---- users ----------------------------------------------------------------------------
@router.get("/users")
def list_users(admin: AdminUser, db: DB, q: str = "", status: str = "", department: int = -1):
    stmt = select(User).order_by(User.created_at.desc()).limit(500)
    if q:
        stmt = stmt.where(User.email.contains(q.lower()) | User.name.contains(q))
    if status:
        stmt = stmt.where(User.status == status)
    if department == 0:
        stmt = stmt.where(User.department_id.is_(None))
    elif department > 0:
        stmt = stmt.where(User.department_id == department)
    return [user_dict(u) for u in db.scalars(stmt)]


class UserPatch(BaseModel):
    role: Optional[str] = None
    status: Optional[str] = None
    credit_limit: Optional[int] = None
    reset_password: bool = False  # public site: the user chooses a new one with the invite key
    department_id: Optional[int] = None  # move to this department; 0 = no department
    is_manager: Optional[bool] = None    # manager of their department


@router.patch("/users/{user_id}")
def patch_user(user_id: int, body: UserPatch, admin: AdminUser, db: DB):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if body.role is not None:
        if body.role not in ("student", "faculty", "external", "admin"):
            raise HTTPException(400, "Unknown role")
        if user.id == admin.id and body.role != "admin":
            raise HTTPException(400, "You cannot remove your own admin role")
        user.role = body.role
    if body.credit_limit is not None:
        user.credit_limit = max(0, body.credit_limit)
    if body.status is not None:
        if body.status not in ("active", "pending", "blocked"):
            raise HTTPException(400, "Unknown status")
        if user.id == admin.id and body.status != "active":
            raise HTTPException(400, "You cannot block yourself")
        was = user.status
        user.status = body.status
        if body.status == "active" and was != "active":
            accounts.grant_welcome(db, user)
        events.record(db, "user", f"Admin set {user.email} to {body.status}", user_id=user.id)
    if body.reset_password and user.password_hash:
        user.password_hash = None
        events.record(db, "user", f"Admin {admin.email} reset the password of {user.email}", user_id=user.id)
    if body.department_id is not None:
        new = None if body.department_id == 0 else body.department_id
        if new is not None and db.get(Department, new) is None:
            raise HTTPException(404, "Department not found")
        if new != user.department_id:
            user.department_id, user.is_manager = new, False  # a manager of the old department is not one of the new
            db.flush()
            db.refresh(user)
            events.record(db, "user", f"Admin moved {user.email} to "
                                      f"{user.department.name if user.department else 'no department'}", user_id=user.id)
    if body.is_manager is not None:
        if body.is_manager and user.department_id is None:
            raise HTTPException(400, "Put the person in a department first")
        if bool(user.is_manager) != body.is_manager:
            user.is_manager = body.is_manager
            events.record(db, "user", f"Admin {'made' if body.is_manager else 'removed'} {user.email} "
                                      f"{'a manager of' if body.is_manager else 'as manager of'} "
                                      f"{user.department.name if user.department else 'their department'}", user_id=user.id)
    return user_dict(user)


class CreditsIn(BaseModel):
    amount: int
    note: str = ""


@router.post("/users/{user_id}/credits")
def adjust_credits(user_id: int, body: CreditsIn, admin: AdminUser, db: DB):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    if body.amount == 0 or abs(body.amount) > 1_000_000:
        raise HTTPException(400, "Enter a non-zero amount")
    try:
        if body.amount > 0:   # new credits from the university, shown to the person as a grant
            ledger.post(db, user.id, body.amount, "grant", ref=f"admin_{admin.id}", note=body.note or f"From {admin.email}")
        else:
            ledger.post(db, user.id, body.amount, "adjust", note=body.note or f"Adjusted by {admin.email}", enforce=False)
    except ledger.InsufficientCredits:
        raise HTTPException(409, "Not enough credits")
    events.record(db, "user", f"Admin {admin.email} adjusted {user.email} by {body.amount:+d} credits", user_id=user.id)
    return user_dict(user)


@router.get("/users/{user_id}/ledger")
def user_ledger(user_id: int, admin: AdminUser, db: DB):
    rows = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user_id).order_by(LedgerEntry.id.desc()).limit(100))
    return [{"id": e.id, "amount": e.amount, "kind": e.kind, "note": e.note, "balance_after": e.balance_after,
             "booking_id": e.booking_id, "created_at": iso(e.created_at)} for e in rows]


# ---- GPU prices -----------------------------------------------------------------------------
@router.get("/prices")
def get_prices(admin: AdminUser, db: DB):
    """The price list, plus every GPU model in the pool with the price it gets and a suggestion."""
    default = settings_store.get_int(db, "default_node_rate")
    plist = prices.load(db)
    rows = db.scalars(select(GpuPrice).order_by(GpuPrice.pattern)).all()
    shown = {r.pattern.strip().lower(): r.pattern for r in rows}   # show the pattern as the admin typed it
    models: dict[str, dict] = {}
    for g in db.scalars(select(Gpu)):
        key = prices.model_key(g.name)
        m = models.setdefault(key, {"model": key, "example": g.name, "memory_mb": 0, "gpus": 0})
        m["gpus"] += 1
        m["memory_mb"] = max(m["memory_mb"], g.memory_mb or 0)
    for m in models.values():
        hit = prices.match(plist, m["example"])
        m.update(rate=hit[1] if hit else default, matched_by=shown.get(hit[0], hit[0]) if hit else None,
                 suggested=prices.suggest(m["memory_mb"], default))
    return {"prices": [{"id": r.id, "pattern": r.pattern, "rate": r.rate} for r in rows], "default_rate": default,
            "models": sorted(models.values(), key=lambda m: m["model"])}


class PriceRow(BaseModel):
    pattern: str
    rate: int


@router.put("/prices")
def put_prices(body: list[PriceRow], admin: AdminUser, db: DB):
    """Replace the whole price list; every PC in 'auto' mode is re-priced at once
    (bookings already made keep their price)."""
    seen: set[str] = set()
    clean = []
    for row in body:
        pattern = row.pattern.strip()[:100]
        if not pattern:
            continue
        if pattern.lower() in seen:
            raise HTTPException(400, f"'{pattern}' is on the list twice")
        if not 0 <= row.rate <= 100000:
            raise HTTPException(400, "Prices must be between 0 and 100000 credits per GPU-hour")
        seen.add(pattern.lower())
        clean.append((pattern, row.rate))
    for old in db.scalars(select(GpuPrice)).all():
        db.delete(old)
    db.flush()
    for pattern, rate in clean:
        db.add(GpuPrice(pattern=pattern, rate=rate, created_at=clock.now()))
    db.flush()
    prices.refresh_all(db)
    events.record(db, "admin", f"{admin.email} changed the GPU prices: " +
                  (", ".join(f"{p} = {r}" for p, r in clean) or "none (every GPU costs the default)"), user_id=admin.id)
    return get_prices(admin, db)


# ---- settings -----------------------------------------------------------------------------
@router.get("/settings")
def get_settings(admin: AdminUser, db: DB):
    values = settings_store.get_all(db)
    return {"values": values, "meta": {k: {"default": v[0], "label": v[1], "kind": v[2], "help": v[3]}
                                       for k, v in settings_store.META.items()}}


@router.put("/settings")
def put_settings(body: dict[str, str], admin: AdminUser, db: DB):
    try:
        settings_store.set_many(db, body)
    except (ValueError, KeyError) as exc:
        raise HTTPException(400, f"Invalid setting: {exc}")
    events.record(db, "admin", f"{admin.email} changed settings: {', '.join(sorted(body))}", user_id=admin.id)
    return get_settings(admin, db)


# ---- activity ---------------------------------------------------------------------------------
@router.get("/events")
def list_events(admin: AdminUser, db: DB, limit: int = Query(100, ge=1, le=500), kind: str = ""):
    stmt = select(Event).order_by(Event.id.desc()).limit(limit)
    if kind:
        stmt = stmt.where(Event.kind == kind)
    return [{"id": e.id, "ts": iso(e.ts), "level": e.level, "kind": e.kind, "message": e.message,
             "node_id": e.node_id, "booking_id": e.booking_id} for e in db.scalars(stmt)]


@router.get("/bookings")
def all_bookings(admin: AdminUser, db: DB, status: str = "", limit: int = Query(100, ge=1, le=500)):
    stmt = select(Booking).order_by(Booking.created_at.desc()).limit(limit)
    if status == "open":
        stmt = stmt.where(Booking.status.not_in(TERMINAL))
    elif status:
        stmt = stmt.where(Booking.status == status)
    return [booking_dict(b, owner_view=False, with_user=True) for b in db.scalars(stmt)]


@router.post("/bookings/{booking_id}/stop")
def admin_stop(booking_id: str, admin: AdminUser, db: DB):
    b = db.get(Booking, booking_id)
    if b is None:
        raise HTTPException(404, "Booking not found")
    scheduling.acquire_lock(db)
    now = clock.now()
    try:
        if b.status in ("queued", "scheduled"):
            lifecycle.finish(db, b, now, "cancelled", f"Cancelled by admin {admin.email}", refund=b.price - b.refunded)
        elif b.status in ("starting", "running"):
            lifecycle.request_stop(db, b, now, f"Stopped by admin {admin.email}")
        else:
            raise ValueError(f"Booking is already {b.status}")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return booking_dict(b, owner_view=False, with_user=True)


# ---- metrics ---------------------------------------------------------------------------------------
def _overlap_minutes(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    lo, hi = max(a0, b0), min(a1, b1)
    return max(0.0, (hi - lo).total_seconds() / 60.0)


@router.get("/overview")
def overview(admin: AdminUser, db: DB, hours: int = Query(24, ge=1, le=168)):
    now = clock.now()
    start = (now - timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0)
    gpu_total = db.scalar(select(func.count()).select_from(Gpu).join(Node).where(Node.admin_state == "active")) or 0
    rows = db.scalars(select(Booking).where(Booking.started_at.is_not(None),
                                            (Booking.finished_at.is_(None)) | (Booking.finished_at > start))).all()
    series, t = [], start
    while t < now + timedelta(minutes=1):
        nxt = t + timedelta(hours=1)
        minutes = 0.0
        for b in rows:
            end = b.finished_at or now
            minutes += _overlap_minutes(b.started_at, end, t, nxt) * max(1, len(b.gpus))
        cap = gpu_total * 60.0
        series.append({"ts": iso(t), "gpu_hours": round(minutes / 60.0, 2),
                       "utilization": round(100.0 * minutes / cap, 1) if cap else 0.0})
        t = nxt
    day = now - timedelta(days=1)
    week = now - timedelta(days=7)

    def money(since):
        charged = db.scalar(select(func.coalesce(func.sum(-LedgerEntry.amount), 0)).where(LedgerEntry.kind == "charge", LedgerEntry.created_at >= since)) or 0
        refunded = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(LedgerEntry.kind == "refund", LedgerEntry.created_at >= since)) or 0
        return charged - refunded

    counts = dict(db.execute(select(Booking.status, func.count()).group_by(Booking.status)).all())
    role_counts = dict(db.execute(select(User.role, func.count()).group_by(User.role)).all())
    waits = [(b.started_at - b.created_at).total_seconds() / 60.0 for b in rows if b.started_at and b.created_at >= start]
    allocated = sum(1 for state, _ in gpu_states(db, now).values() if state == "allocated")
    return {
        "gpus": gpu_total, "series": series,
        "revenue_24h": money(day), "revenue_7d": money(week),
        "bookings": {"queued": counts.get("queued", 0), "running": counts.get("running", 0) + counts.get("starting", 0),
                     "scheduled": counts.get("scheduled", 0), "completed": counts.get("completed", 0),
                     "failed": counts.get("failed", 0) + counts.get("node_lost", 0)},
        "users": {"total": sum(role_counts.values()), "by_role": role_counts,
                  "pending": db.scalar(select(func.count()).select_from(User).where(User.status == "pending")) or 0},
        "avg_wait_min": round(sum(waits) / len(waits), 1) if waits else 0.0,
        "utilization_now": round(100.0 * allocated / gpu_total, 1) if gpu_total else 0.0,
    }


@router.get("/node-metrics/{node_id}")
def node_metrics(node_id: int, admin: AdminUser, db: DB, minutes: int = Query(60, ge=5, le=1440)):
    since = clock.now() - timedelta(minutes=minutes)
    out = []
    for g in db.scalars(select(Gpu).where(Gpu.node_id == node_id).order_by(Gpu.index)):
        samples = db.scalars(select(MetricSample).where(MetricSample.gpu_id == g.id, MetricSample.ts >= since)
                             .order_by(MetricSample.ts)).all()
        out.append({"gpu_id": g.id, "index": g.index, "name": g.name,
                    "samples": [{"ts": iso(s.ts), "util": s.util, "mem_used_mb": s.mem_used_mb, "temp_c": s.temp_c} for s in samples]})
    return out
