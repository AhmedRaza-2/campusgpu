"""The controller: a loop that keeps reality (nodes, jobs, money) consistent with the plan.

Every tick (default 2 s):
  1. failure detection     nodes silent for `offline_after_seconds` become offline
  2. fault handling        after a grace period: fail jobs on dead nodes (refund), move reservations elsewhere
  3. deadlines             stop jobs at their end time; time out jobs that never started or never stopped
     idle sessions         booked but not using the GPU: warn, then release (refund) so others get it
     lost parts            a part of a parallel job lost with its PC is re-run on another GPU (parallel.py)
  4. queue                start waiting requests that now fit (priority + aging + EASY backfilling)
  5. dispatch              scheduled bookings whose time has come become 'starting' (agents see them as
                           desired state on their next heartbeat)
  6. housekeeping          prune old metrics / results
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import clock, events, files, lifecycle, parallel, scheduling, settings_store
from .deps import Context
from .models import LIVE, TERMINAL, Booking, Event, MetricSample, Node

log = logging.getLogger("campusgpu.controller")

HOUSEKEEPING_EVERY = timedelta(minutes=10)
METRIC_DAYS = 3
EVENT_DAYS = 30
RESULT_DAYS = 7
CHECKPOINT_DAYS = 2


def update_liveness(db: Session, ctx: Context, now: datetime) -> None:
    limit = now - timedelta(seconds=ctx.settings.offline_after_seconds)
    for node in db.scalars(select(Node).where(Node.online.is_(True))):
        if node.last_seen is None or node.last_seen < limit:
            node.online = False
            node.offline_since = node.last_seen or now
            events.record(db, "node", f"Node '{node.name}' went OFFLINE (no heartbeat)", level="warn", node_id=node.id)


def handle_unavailable_nodes(db: Session, ctx: Context, now: datetime) -> None:
    grace = timedelta(seconds=ctx.settings.node_grace_seconds)
    for node in db.scalars(select(Node)):
        dead = (not node.online) and node.offline_since is not None and now - node.offline_since >= grace
        if dead:
            for b in db.scalars(select(Booking).where(Booking.node_id == node.id, Booking.status.in_(LIVE))):
                lifecycle.finish(db, b, now, "node_lost", f"Lab PC '{node.name}' went offline")
        if dead or node.admin_state != "active":
            scheduling.migrate_reservations(db, ctx.settings, node, now)


def enforce_deadlines(db: Session, ctx: Context, now: datetime) -> None:
    s = ctx.settings
    vanish = timedelta(seconds=3 * s.heartbeat_interval + 15)
    for b in db.scalars(select(Booking).where(Booking.status.in_(LIVE))):
        if b.status in ("starting", "running") and b.end_at is not None and b.end_at <= now:
            lifecycle.request_stop(db, b, now, "Time limit reached")
        elif b.status == "starting" and b.starting_since and now - b.starting_since > timedelta(seconds=s.start_timeout_seconds):
            lifecycle.finish(db, b, now, "failed", "The lab PC did not start the job in time", refund=b.price - b.refunded)
        elif b.status == "stopping" and b.stop_requested_at and now - b.stop_requested_at > timedelta(seconds=s.stop_timeout_seconds):
            lifecycle.finish(db, b, now, "completed", (b.end_reason or "Stopped") + " (forced)")
        elif (b.status == "running" and b.node is not None and b.node.online and b.last_agent_report_at
              and now - b.last_agent_report_at > vanish):
            lifecycle.finish(db, b, now, "failed", "The job disappeared from the lab PC (agent restarted?)")


def reclaim_idle(db: Session, ctx: Context, now: datetime) -> None:
    """Booked but not used: give the GPU back to the pool (with a refund of the unused time).

    Only on PCs with real GPUs, because only nvidia-smi gives a meaningful utilization. A session
    whose GPUs stayed below `idle_util_pct` for `idle_warn_minutes` is warned (the user sees the
    deadline and an "I'm still using it" button); after `idle_release_minutes` it is stopped.
    """
    release_min = settings_store.get_int(db, "idle_release_minutes")
    if release_min <= 0:
        return
    release = timedelta(minutes=release_min)
    warn = timedelta(minutes=min(settings_store.get_int(db, "idle_warn_minutes"), release_min))
    for b in db.scalars(select(Booking).where(Booking.status == "running")):
        node = b.node
        if node is None or not node.online or node.gpu_source == "simulated" or b.started_at is None:
            continue
        since = max(b.last_active_at or b.started_at, b.started_at)
        idle = now - since
        if idle >= release:
            lifecycle.request_stop(db, b, now, f"Released: the GPU was not used for {release_min} minutes")
        elif idle >= warn:
            if b.idle_release_at is None:
                b.idle_release_at = since + release
                events.record(db, "job", f"'{b.title}' has not used its GPU for {int(idle.total_seconds() // 60)} min; "
                              f"it will be released at {clock.iso(b.idle_release_at)} unless used",
                              level="warn", node_id=b.node_id, booking_id=b.id, user_id=b.user_id)
        elif b.idle_release_at is not None:
            b.idle_release_at = None  # busy again


def dispatch_starts(db: Session, ctx: Context, now: datetime) -> None:
    due = db.scalars(select(Booking).where(Booking.status == "scheduled", Booking.start_at <= now)
                     .order_by(Booking.start_at)).all()
    if not due:
        return
    busy = {g.id for b in db.scalars(select(Booking).where(Booking.status.in_(LIVE))) for g in b.gpus}
    for b in due:
        node = b.node
        if node is None or not node.online or node.admin_state != "active":
            if now - b.start_at > timedelta(seconds=ctx.settings.start_timeout_seconds):
                lifecycle.finish(db, b, now, "node_lost", "The lab PC was not available at the start time",
                                 refund=b.price - b.refunded)
            continue
        if any(g.id in busy for g in b.gpus):
            continue  # the previous job on these GPUs is still winding down
        b.status, b.starting_since = "starting", now
        busy.update(g.id for g in b.gpus)
        events.record(db, "job", f"Starting '{b.title}' on {node.name}", node_id=node.id, booking_id=b.id,
                      user_id=b.user_id)


def housekeeping(db: Session, ctx: Context, now: datetime) -> None:
    last = ctx.state.get("housekeeping")
    if last is not None and now - last < HOUSEKEEPING_EVERY:
        return
    ctx.state["housekeeping"] = now
    db.execute(delete(MetricSample).where(MetricSample.ts < now - timedelta(days=METRIC_DAYS)))
    db.execute(delete(Event).where(Event.ts < now - timedelta(days=EVENT_DAYS)))
    old_ckpt = now - timedelta(days=CHECKPOINT_DAYS)
    for b in db.scalars(select(Booking).where(Booking.status.in_(TERMINAL), Booking.finished_at < old_ckpt)):
        files.checkpoint_path(ctx.settings, b.id).unlink(missing_ok=True)
    cutoff = now - timedelta(days=RESULT_DAYS)
    for b in db.scalars(select(Booking).where(Booking.status.in_(TERMINAL), Booking.finished_at < cutoff)):
        if b.has_artifacts:
            files.artifact_path(ctx.settings, b.id).unlink(missing_ok=True)
            b.has_artifacts = False
        shutil.rmtree(files.uploads_dir(ctx.settings, b.id), ignore_errors=True)


def tick(ctx: Context) -> None:
    with ctx.session() as db:
        now = clock.now()
        update_liveness(db, ctx, now)
        handle_unavailable_nodes(db, ctx, now)
        enforce_deadlines(db, ctx, now)
        reclaim_idle(db, ctx, now)
        parallel.retry_lost_parts(db, ctx.settings, now)
        scheduling.schedule_queue(db, ctx.settings, now)
        dispatch_starts(db, ctx, now)
        housekeeping(db, ctx, now)
        db.commit()


async def loop(ctx: Context) -> None:
    log.info("controller started (interval %.1fs)", ctx.settings.controller_interval)
    while True:
        try:
            await asyncio.to_thread(tick, ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("controller tick failed")
        await asyncio.sleep(ctx.settings.controller_interval)
