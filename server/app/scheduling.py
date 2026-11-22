"""Booking service: validation, placement, charging, the wait queue and migration.

Two kinds of requests share one placement engine (scheduler_core):
  reserve  firm slot at a chosen start time; confirmed immediately or rejected with a suggestion
  asap     "run as soon as possible": starts now if a GPU is free, otherwise waits in the queue
           (priority + aging, EASY backfilling, shadow reservations protect the queue head)
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import clock, events, fairshare, ledger, lifecycle, pricing, settings_store
from .config import Settings
from .models import LIVE, OCCUPYING, OPEN, Booking, Gpu, Node, User, new_id
from .scheduler_core import (GpuView, NodeView, QueueEntry, Request, ROLE_PRIORITY, affordable, affordable_rate,
                             commit, eligible_nodes, find_placement, max_price_rate, plan_queue)
from .security import new_token

SLOT_MIN = 15
IMMEDIATE = timedelta(seconds=2)
WALK_IN_GUARD = timedelta(minutes=5)
SHADOW_RESERVATIONS = 2


class BookingError(Exception):
    def __init__(self, status: int, message: str, extra: Optional[dict] = None):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra or {}


@dataclass
class BookingParams:
    mode: str = "asap"                      # asap | reserve
    gpus: int = 1
    minutes: int = 60
    start_at: Optional[datetime] = None     # reserve only
    workload_type: str = "script"           # script | jupyter
    title: str = ""
    command: str = ""
    image: str = ""
    min_memory_mb: int = 0
    model: str = ""
    node_id: Optional[int] = None
    env: dict = field(default_factory=dict)
    bundle_name: Optional[str] = None
    client_request_id: Optional[str] = None  # the same id never books twice (double click, retry)
    group_id: Optional[str] = None           # runs of one parallel-runs booking


TORCHRUN = "python -m torch.distributed.run --standalone --nproc_per_node={n} "
_PY_PREFIX = re.compile(r"^(python3?|py)\s+")


def one_process_per_gpu(command: str, gpus: int) -> str:
    """`python train.py ...` -> `python -m torch.distributed.run --standalone --nproc_per_node=N train.py ...`"""
    cmd = command.strip()
    if gpus < 2:
        return cmd
    if not _PY_PREFIX.match(cmd):
        raise BookingError(400, "One process per GPU needs a command that starts with python (for example: python train.py)")
    if "torch.distributed.run" in cmd or cmd.startswith("torchrun"):
        return cmd
    return _PY_PREFIX.sub(lambda m: TORCHRUN.format(n=gpus), cmd, count=1)


def find_by_request_id(db: Session, user: User, request_id: Optional[str]) -> Optional[Booking]:
    if not request_id:
        return None
    return db.scalar(select(Booking).where(Booking.user_id == user.id, Booking.client_request_id == request_id[:64]))


def open_booking_count(db: Session, user: User) -> int:
    """Open bookings of a user; all runs of one parallel-runs booking count as one."""
    single = db.scalar(select(func.count()).select_from(Booking).where(
        Booking.user_id == user.id, Booking.status.in_(OPEN), Booking.group_id.is_(None))) or 0
    groups = db.scalar(select(func.count(func.distinct(Booking.group_id))).where(
        Booking.user_id == user.id, Booking.status.in_(OPEN), Booking.group_id.is_not(None))) or 0
    return single + groups


def acquire_lock(db: Session) -> None:
    """SQLite already serialises writers (BEGIN IMMEDIATE); PostgreSQL needs an explicit lock."""
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(7461)"))


# ---- cluster view -----------------------------------------------------------
DAY_MIN = 24 * 60


def off_hours(start_min: Optional[int], end_min: Optional[int], now: datetime, days: int) -> list[tuple[datetime, datetime]]:
    """Periods in which a PC is NOT shared, from yesterday to `days` ahead, for a daily window
    [start, end) in minutes after midnight UTC (the window may wrap past midnight).

    The scheduler sees these periods as already booked, so no booking can overlap them - the same
    interval check that prevents double booking also enforces the owner's sharing hours.
    """
    if start_min is None or end_min is None or start_min % DAY_MIN == end_min % DAY_MIN:
        return []
    start_min, end_min = start_min % DAY_MIN, end_min % DAY_MIN
    closed_len = timedelta(minutes=(start_min - end_min) % DAY_MIN)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for d in range(-1, days + 1):
        begin = midnight + timedelta(days=d, minutes=end_min)
        out.append((begin, begin + closed_len))
    return out


def shared_now(node: Node, now: datetime) -> bool:
    return not any(s <= now < e for s, e in off_hours(node.share_start_min, node.share_end_min, now, 0))


def build_view(db: Session, now: datetime, exclude: frozenset | set = frozenset()) -> list[NodeView]:
    busy: dict[int, list] = defaultdict(list)
    for b in db.scalars(select(Booking).where(Booking.status.in_(OCCUPYING))):
        if b.id in exclude or b.start_at is None or b.end_at is None:
            continue
        end = b.end_at
        if b.status in LIVE:
            end = max(end, now + timedelta(seconds=60))  # still holds the GPU while it winds down
        for g in b.gpus:
            busy[g.id].append((b.start_at, end))
    views = []
    horizon = settings_store.get_int(db, "max_advance_days") + 1
    for n in db.scalars(select(Node).order_by(Node.id)):
        closed = off_hours(n.share_start_min, n.share_end_min, now, horizon)
        gv = [GpuView(g.id, n.id, g.index, g.name, g.memory_mb, list(busy.get(g.id, [])) + closed, g.healthy,
                      g.unmanaged_busy) for g in n.gpus]
        views.append(NodeView(n.id, n.name, gv, online=n.online, admin_active=n.admin_state == "active",
                              isolated=n.allow_external, rate=n.rate, department_id=n.department_id,
                              owner_id=n.owner_id))
    return views


def need_isolation(settings: Settings, role: str) -> bool:
    return settings.external_requires_isolation and role == "external"


def _spec(p) -> tuple[int, int, int, str, Optional[int]]:
    """(gpus, minutes, min_memory_mb, model filter, pinned node) of a BookingParams or a Booking."""
    if isinstance(p, Booking):
        return p.gpu_count, p.duration_min, p.min_memory_mb, p.model_filter, p.node_filter
    return p.gpus, p.minutes, p.min_memory_mb, p.model, p.node_id


def _request(p, role: str, settings: Settings, earliest: datetime, now: datetime, *, exact: bool = False,
             latest_start: Optional[datetime] = None, guard: bool = False, user: Optional[User] = None,
             max_rate: Optional[int] = None) -> Request:
    gpus, minutes, mem, model, node_id = _spec(p)
    if max_rate is None and isinstance(p, Booking):
        max_rate = p.max_rate  # a queued request only waits for GPUs it could afford when it asked
    return Request(
        gpus=gpus, duration=timedelta(minutes=minutes), earliest=earliest, exact=exact, min_memory_mb=mem,
        model_substr=model, node_id=node_id, need_isolation=need_isolation(settings, role),
        latest_start=latest_start, now=now, walk_in_guard=WALK_IN_GUARD if guard else timedelta(0),
        department_id=user.department_id if user else None, user_id=user.id if user else None,
        unrestricted=bool(user and user.role == "admin"), max_rate=max_rate)


def budget_cap(db: Session, user: User, p, pct: int) -> Optional[int]:
    """Highest price per GPU-hour this person can afford for this booking right now."""
    gpus, minutes, *_ = _spec(p)
    return affordable_rate(ledger.available(db, user), gpus, minutes, pct)


def _too_expensive(db: Session, user: User, p, nodes: list[NodeView], probe: Request, pct: int) -> BookingError:
    """Some GPU could serve the request, but none the person can afford."""
    gpus, minutes, *_ = _spec(p)
    cheapest = min(n.rate for n in eligible_nodes(nodes, probe))
    needed = pricing.compute_price(cheapest, gpus, minutes, pct)
    have = ledger.available(db, user)
    return BookingError(402, f"Not enough credits: the cheapest GPU that fits costs {needed} credits for this "
                             f"booking and you have {have}. Ask for credits on the Credits page.",
                        {"needed": needed, "available": have})


# ---- validation -------------------------------------------------------------
def validate(db: Session, user: User, p: BookingParams, now: datetime, *, check_open_limit: bool = True) -> None:
    g = lambda k: settings_store.get_int(db, k)  # noqa: E731
    if user.status != "active":
        raise BookingError(403, "Your account is not active")
    if p.mode not in ("asap", "reserve"):
        raise BookingError(400, "mode must be 'asap' or 'reserve'")
    if p.workload_type not in ("script", "jupyter"):
        raise BookingError(400, "workload must be 'script' or 'jupyter'")
    if not 1 <= p.gpus <= g("max_gpus_per_booking"):
        raise BookingError(400, f"You can book 1 to {g('max_gpus_per_booking')} GPUs at a time")
    if p.minutes % SLOT_MIN != 0 or not g("min_booking_minutes") <= p.minutes <= g("max_booking_minutes"):
        raise BookingError(400, f"Duration must be a multiple of {SLOT_MIN} minutes between "
                                f"{g('min_booking_minutes')} and {g('max_booking_minutes')}")
    if p.mode == "reserve":
        if p.start_at is None:
            raise BookingError(400, "start_at is required for a reservation")
        if p.start_at.minute % SLOT_MIN or p.start_at.second or p.start_at.microsecond:
            raise BookingError(400, f"Start time must be on a {SLOT_MIN}-minute boundary")
        if p.start_at < now - timedelta(seconds=1):
            raise BookingError(400, "Start time is in the past")
        if p.start_at > now + timedelta(days=g("max_advance_days")):
            raise BookingError(400, f"You can reserve at most {g('max_advance_days')} days ahead")
    if p.workload_type == "script" and not p.command.strip():
        raise BookingError(400, "Enter the command to run (for example: python train.py)")
    if check_open_limit:
        open_count = open_booking_count(db, user)
        already_in_group = p.group_id is not None and db.scalar(
            select(Booking.id).where(Booking.group_id == p.group_id).limit(1)) is not None
        if not already_in_group and open_count >= g("max_open_bookings_per_user"):
            raise BookingError(429, f"You already have {open_count} open bookings (limit {g('max_open_bookings_per_user')})")


# ---- quote ------------------------------------------------------------------
def quote(db: Session, settings: Settings, user: User, p: BookingParams, now: Optional[datetime] = None) -> dict:
    now = now or clock.now()
    validate(db, user, p, now, check_open_limit=False)
    nodes = build_view(db, now)
    strategy = settings_store.get(db, "scheduler_strategy")
    pct = pricing.multiplier_pct(db, user.role)
    out: dict = {"ok": False, "price": 0, "message": "", "start_at": None, "end_at": None, "node": None,
                 "starts_now": False, "queued": False, "multiplier_pct": pct,
                 "no_show_minutes": settings_store.get_int(db, "no_show_minutes")}
    probe = _request(p, user.role, settings, now, now, user=user)
    if not eligible_nodes(nodes, probe):
        out["message"] = "No lab PC can take this booking: too many GPUs or too much memory, or that model or PC is not available to you"
        return out
    cap = budget_cap(db, user, p, pct)
    capped = replace(probe, max_rate=cap)
    if not any(affordable(n, capped) for n in eligible_nodes(nodes, probe)):
        err = _too_expensive(db, user, p, nodes, probe, pct)
        out.update(message=err.message, **err.extra)
        return out
    if p.mode == "reserve":
        pl = find_placement(nodes, _request(p, user.role, settings, p.start_at, now, exact=True, user=user,
                                            max_rate=cap), strategy)
        if pl is None:
            alt = find_placement(nodes, _request(p, user.role, settings, p.start_at, now, user=user, max_rate=cap),
                                 strategy)
            out["message"] = "That time is not available"
            if alt:
                out["suggestion"] = {"start_at": clock.iso(alt.start), "node": _node_name(nodes, alt.node_id)}
            return out
    else:
        pl, starts_now = _plan_for_new(db, settings, user, p, nodes, now, strategy, cap)
        hold = pricing.compute_price(max_price_rate(nodes, capped), p.gpus, p.minutes, pct)
        if pl is None:
            out.update(ok=True, queued=True, message="All matching GPUs are busy - you will join the queue",
                       price=hold)
            return out
        if not starts_now:
            out.update(ok=True, queued=True, start_at=clock.iso(pl.start), end_at=clock.iso(pl.end),
                       node=_node_name(nodes, pl.node_id), gpu_ids=pl.gpu_ids, message="Estimated start (queue)",
                       price=hold)
            return out
    rate = next(n.rate for n in nodes if n.id == pl.node_id)
    out.update(ok=True, price=pricing.compute_price(rate, p.gpus, p.minutes, pct), rate=rate,
               start_at=clock.iso(pl.start), end_at=clock.iso(pl.end), node=_node_name(nodes, pl.node_id),
               gpu_ids=pl.gpu_ids, starts_now=p.mode == "asap", queued=False,
               message="Starts immediately" if p.mode == "asap" else "Slot available")
    return out


def _plan_for_new(db: Session, settings: Settings, user: User, p: BookingParams, nodes: list[NodeView],
                  now: datetime, strategy: str, cap: Optional[int] = None):
    """Where would a NEW as-soon-as-possible request land, given everybody already waiting?"""
    bonus = fairshare.bonuses(db, now)
    entries = _queue_entries(db, settings, now, bonus)
    entries.append(QueueEntry("__new__", user.role, now,
                              _request(p, user.role, settings, now, now, guard=True, user=user, max_rate=cap),
                              bonus.get(user.department_id, 0.0)))
    plan = plan_queue(nodes, entries, now, settings_store.get(db, "queue_policy"),
                      float(settings_store.get(db, "queue_aging_per_min") or 0), strategy, SHADOW_RESERVATIONS, IMMEDIATE)
    return plan["__new__"]


def _queue_entries(db: Session, settings: Settings, now: datetime,
                   bonus: Optional[dict] = None) -> list[QueueEntry]:
    bonus = fairshare.bonuses(db, now) if bonus is None else bonus
    return [QueueEntry(b.id, b.user.role, b.created_at,
                       _request(b, b.user.role, settings, now, now, guard=True, user=b.user),
                       bonus.get(b.user.department_id, 0.0))
            for b in db.scalars(select(Booking).where(Booking.status == "queued"))]


def _node_name(nodes: list[NodeView], node_id: int) -> str:
    return next((n.name for n in nodes if n.id == node_id), "")


# ---- creation -----------------------------------------------------------------
def create_booking(db: Session, settings: Settings, user: User, p: BookingParams) -> Booking:
    now = clock.now()
    acquire_lock(db)
    db.refresh(user)
    # Idempotency: checked under the write lock, so two copies of the same request (double click,
    # browser retry) are serialised and the second one finds the first one's booking.
    existing = find_by_request_id(db, user, p.client_request_id)
    if existing is not None:
        return existing
    validate(db, user, p, now)
    nodes = build_view(db, now)
    strategy = settings_store.get(db, "scheduler_strategy")
    pct = pricing.multiplier_pct(db, user.role)
    probe = _request(p, user.role, settings, now, now, user=user)
    if not eligible_nodes(nodes, probe):
        raise BookingError(409, "No lab PC can take this booking: too many GPUs or too much memory, or that model or PC is not available to you")
    # Budget-aware placement: only GPUs this person can pay for are considered at all.
    cap = budget_cap(db, user, p, pct)
    capped = replace(probe, max_rate=cap)
    if not any(affordable(n, capped) for n in eligible_nodes(nodes, probe)):
        raise _too_expensive(db, user, p, nodes, probe, pct)

    if p.mode == "reserve":
        pl = find_placement(nodes, _request(p, user.role, settings, p.start_at, now, exact=True, user=user,
                                            max_rate=cap), strategy)
        if pl is None:
            alt = find_placement(nodes, _request(p, user.role, settings, p.start_at, now, user=user, max_rate=cap),
                                 strategy)
            extra = {"suggestion": {"start_at": clock.iso(alt.start), "node": _node_name(nodes, alt.node_id)}} if alt else {}
            raise BookingError(409, "That time slot is no longer available", extra)
        return _materialize(db, user, p, pl, pct, nodes)

    # "as soon as possible": every request joins the queue, then the planner decides (priority, aging,
    # backfilling, fair share) - so a newcomer can never barge in front of people who are already waiting.
    top = max_price_rate(nodes, capped)
    hold = pricing.compute_price(top, p.gpus, p.minutes, pct)
    if ledger.available(db, user) < hold:
        raise BookingError(402, "Not enough credits", {"needed": hold, "available": ledger.available(db, user)})
    b = _new_booking(user, p, status="queued")
    b.price_hold = hold
    b.max_rate = top if cap is not None else None  # the hold covers any GPU up to this price
    db.add(b)
    db.flush()
    events.record(db, "job", f"'{b.title}' requested by {user.email}", booking_id=b.id, user_id=user.id)
    schedule_queue(db, settings, now)
    return b


def _new_booking(user: User, p: BookingParams, status: str) -> Booking:
    title = p.title.strip() or ("JupyterLab" if p.workload_type == "jupyter" else "Training job")
    return Booking(
        id=new_id("b"), user_id=user.id, title=title[:200], mode=p.mode, status=status, gpu_count=p.gpus,
        min_memory_mb=p.min_memory_mb, model_filter=p.model, node_filter=p.node_id, duration_min=p.minutes,
        priority=ROLE_PRIORITY.get(user.role, 0), workload_type=p.workload_type, command=p.command.strip(),
        image=p.image.strip(), env=p.env or {}, bundle_name=p.bundle_name,
        jupyter_token=new_token(16) if p.workload_type == "jupyter" else None, created_at=clock.now(),
        client_request_id=(p.client_request_id or None) and p.client_request_id[:64], group_id=p.group_id)


def _materialize(db: Session, user: User, p: BookingParams, pl, pct: int, nodes: list[NodeView]) -> Booking:
    node = db.get(Node, pl.node_id)
    price = pricing.compute_price(node.rate, p.gpus, p.minutes, pct)
    if price > 0 and ledger.available(db, user) < price:
        raise BookingError(402, "Not enough credits", {"needed": price, "available": ledger.available(db, user)})
    b = _new_booking(user, p, status="scheduled")
    b.node, b.start_at, b.end_at, b.planned_end_at, b.price = node, pl.start, pl.end, pl.end, price
    b.gpus = [db.get(Gpu, gid) for gid in pl.gpu_ids]
    db.add(b)
    db.flush()
    if price > 0:
        try:
            ledger.post(db, user.id, -price, "charge", booking_id=b.id,
                        note=f"{p.gpus} GPU x {p.minutes} min on {node.name}")
        except ledger.InsufficientCredits:
            raise BookingError(402, "Not enough credits", {"needed": price})
    commit(nodes, pl)
    events.record(db, "job", f"'{b.title}' booked on {node.name} for {user.email}" +
                  (" (starts now)" if p.mode == "asap" else ""), node_id=node.id, booking_id=b.id, user_id=user.id)
    return b


# ---- the wait queue (EASY backfilling) -----------------------------------------
def schedule_queue(db: Session, settings: Settings, now: datetime) -> int:
    """Start queued bookings that fit now. Returns how many were started."""
    queued = db.scalars(select(Booking).where(Booking.status == "queued")).all()
    if not queued:
        return 0
    acquire_lock(db)
    max_wait = timedelta(minutes=settings_store.get_int(db, "queue_max_wait_minutes"))
    live = []
    for b in queued:
        if now - b.created_at > max_wait:
            lifecycle.finish(db, b, now, "expired", "Waited too long in the queue - nothing was charged", refund=0)
        else:
            live.append(b)
    if not live:
        return 0
    nodes = build_view(db, now)
    by_id = {b.id: b for b in live}
    bonus = fairshare.bonuses(db, now)
    entries = [QueueEntry(b.id, b.user.role, b.created_at,
                          _request(b, b.user.role, settings, now, now, guard=True, user=b.user),
                          bonus.get(b.user.department_id, 0.0))
               for b in live]
    plan = plan_queue(nodes, entries, now, settings_store.get(db, "queue_policy"),
                      float(settings_store.get(db, "queue_aging_per_min") or 0),
                      settings_store.get(db, "scheduler_strategy"), SHADOW_RESERVATIONS, IMMEDIATE)
    started = 0
    for key, (pl, starts_now) in plan.items():
        b = by_id[key]
        if pl is None:
            if b.eta_at is not None:
                b.eta_at = None
        elif starts_now:
            started += 1 if _start_queued(db, b, pl, now) else 0
        elif b.eta_at is None or abs((b.eta_at - pl.start).total_seconds()) > 60:
            b.eta_at = pl.start  # only write when the estimate really moved
    return started


def _start_queued(db: Session, b: Booking, pl, now: datetime) -> bool:
    node = db.get(Node, pl.node_id)
    pct = pricing.multiplier_pct(db, b.user.role)
    price = pricing.compute_price(node.rate, b.gpu_count, b.duration_min, pct)
    b.price_hold = 0
    if price > 0 and ledger.available(db, b.user) < price:
        lifecycle.finish(db, b, now, "expired", "Not enough credits when a GPU became free", refund=0)
        return False
    b.status, b.node, b.start_at, b.end_at, b.planned_end_at = "scheduled", node, pl.start, pl.end, pl.end
    b.price, b.eta_at = price, None
    b.gpus = [db.get(Gpu, gid) for gid in pl.gpu_ids]
    db.flush()
    if price > 0:
        ledger.post(db, b.user_id, -price, "charge", booking_id=b.id, note=f"{b.gpu_count} GPU x {b.duration_min} min on {node.name}")
    events.record(db, "job", f"'{b.title}' left the queue and starts on {node.name}", node_id=node.id, booking_id=b.id,
                  user_id=b.user_id)
    return True


# ---- someone at the PC in person -------------------------------------------------------
def move_away_from_walk_in(db: Session, settings: Settings, b: Booking, now: datetime) -> bool:
    """A booking is about to start, but a person sitting at that PC is using one of its GPUs.

    Take free GPUs of the same kind instead (same PC or another one), for the same time slot. The
    booking is already paid, so its price stays. Nothing moves when the user chose this PC, or when
    no other GPU is free: then it starts where it was and shares the GPU.
    """
    if b.node_filter is not None or b.start_at is None:
        return False
    strategy = settings_store.get(db, "scheduler_strategy")
    nodes = build_view(db, now, exclude={b.id})
    req = replace(_request(b, b.user.role, settings, b.start_at, now, exact=True, guard=True, user=b.user),
                  max_rate=None)
    pl = find_placement(nodes, req, strategy)
    if pl is None or set(pl.gpu_ids) == {g.id for g in b.gpus}:
        events.record(db, "job", f"'{b.title}': someone at {b.node.name} is using its GPU in person and no other "
                                 "GPU is free, so it starts there anyway", level="warn", node_id=b.node_id,
                      booking_id=b.id, user_id=b.user_id)
        return False
    old = b.node.name
    new_node = db.get(Node, pl.node_id)
    b.node = new_node
    b.gpus = [db.get(Gpu, gid) for gid in pl.gpu_ids]
    db.flush()
    events.record(db, "job", f"'{b.title}' moved from {old} to {new_node.name}: someone at {old} was using "
                             "the booked GPU in person", level="warn", node_id=new_node.id, booking_id=b.id,
                  user_id=b.user_id)
    return True


# ---- add time to a session or reservation ------------------------------------------------
EXTEND_STEPS = (15, 30, 60, 120)


def extension_options(db: Session, b: Booking, now: datetime) -> list[dict]:
    """How much longer the booking can get on the same GPUs, and what each step costs."""
    if b.status not in ("scheduled", "starting", "running") or b.end_at is None or b.node is None:
        return []
    longest = settings_store.get_int(db, "max_booking_minutes") - b.duration_min
    nodes = build_view(db, now, exclude={b.id})
    views = {g.id: g for n in nodes for g in n.gpus}
    pct = pricing.multiplier_pct(db, b.user.role)
    out = []
    for step in EXTEND_STEPS:
        if step > longest:
            break
        new_end = b.end_at + timedelta(minutes=step)
        if not all(views.get(g.id) is not None and views[g.id].is_free(b.end_at, new_end) for g in b.gpus):
            break  # a longer step would cross the same next booking or the owner's own hours
        out.append({"minutes": step, "price": pricing.compute_price(b.node.rate, b.gpu_count, step, pct),
                    "end_at": clock.iso(new_end)})
    return out


def extend(db: Session, b: Booking, minutes: int, seen_end_at: Optional[str], now: datetime) -> int:
    """Add time to a booking. Returns the extra credits charged.

    Compare-and-set on the end time: the request carries the end time the person saw, so a double
    click (or two tabs) cannot add, and pay for, the same extension twice.
    """
    acquire_lock(db)
    db.refresh(b)
    if b.status not in ("scheduled", "starting", "running"):
        raise BookingError(409, "Only a booking that has not ended can get more time")
    if seen_end_at is not None and seen_end_at != clock.iso(b.end_at):
        raise BookingError(409, f"This booking already ends at a new time ({clock.iso(b.end_at)}). Check it and try again.",
                           {"end_at": clock.iso(b.end_at)})
    if b.status in ("starting", "running") and b.node is not None:
        from .agent_build import is_outdated
        if is_outdated(b.node.agent_version):
            raise BookingError(409, f"{b.node.name} needs the CampusGPU update before its sessions can get more time")
    option = next((o for o in extension_options(db, b, now) if o["minutes"] == minutes), None)
    if option is None:
        raise BookingError(409, "The GPU is not free for that long after your booking (someone booked it, "
                                "or it is the owner's own time). Try a shorter extension.")
    price = option["price"]
    if price > 0:
        try:
            ledger.post(db, b.user_id, -price, "charge", booking_id=b.id, note=f"{minutes} more minutes on {b.node.name}")
        except ledger.InsufficientCredits:
            raise BookingError(402, "Not enough credits for more time", {"needed": price})
    b.price += price
    b.duration_min += minutes
    b.end_at = b.end_at + timedelta(minutes=minutes)
    b.planned_end_at = b.end_at
    events.record(db, "job", f"'{b.title}' extended by {minutes} min, now until {clock.iso(b.end_at)}",
                  node_id=b.node_id, booking_id=b.id, user_id=b.user_id)
    return price


# ---- fault tolerance: move reservations away from unavailable nodes -----------------
def migrate_reservations(db: Session, settings: Settings, node: Node, now: datetime) -> int:
    """Re-place future reservations of an unavailable node on other nodes (same time, same size)."""
    moved = 0
    bookings = db.scalars(select(Booking).where(Booking.node_id == node.id, Booking.status == "scheduled")).all()
    if not bookings:
        return 0
    strategy = settings_store.get(db, "scheduler_strategy")
    for b in sorted(bookings, key=lambda x: x.start_at):
        if b.node_filter is not None:
            continue  # the user insisted on this node
        nodes = [n for n in build_view(db, now, exclude={b.id}) if n.id != node.id]
        start = max(b.start_at, now)
        end_len = timedelta(minutes=b.duration_min)
        # already paid: may move to any GPU the person is allowed to use, whatever its price
        req = replace(_request(b, b.user.role, settings, start, now, exact=True, user=b.user), max_rate=None)
        pl = find_placement(nodes, req, strategy)
        if pl is None:
            continue
        new_node = db.get(Node, pl.node_id)
        old = node.name
        b.node, b.start_at, b.end_at, b.planned_end_at = new_node, pl.start, pl.start + end_len, pl.start + end_len
        b.gpus = [db.get(Gpu, gid) for gid in pl.gpu_ids]
        db.flush()
        events.record(db, "failover", f"Booking '{b.title}' moved from {old} to {new_node.name}", level="warn",
                      node_id=new_node.id, booking_id=b.id, user_id=b.user_id)
        moved += 1
    return moved
