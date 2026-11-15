"""Booking state transitions and the money that goes with them."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from . import events, ledger, pricing, settings_store
from .models import LIVE, TERMINAL, Booking


def finish(db: Session, b: Booking, now: datetime, status: str, reason: str, *,
           exit_code: int | None = None, refund: int | None = None) -> int:
    """Move a booking to a terminal state, free its GPUs and settle the refund. Returns credits refunded."""
    if b.status in TERMINAL:
        return 0
    used = pricing.minutes_between(b.started_at, now) if b.started_at else 0.0
    b.status, b.finished_at, b.end_reason = status, now, reason[:300]
    if exit_code is not None:
        b.exit_code = exit_code
    if b.end_at is not None and now < b.end_at:
        b.end_at = now  # the GPU is free for others from now on
    b.price_hold = 0
    if refund is None:
        if b.price <= 0:
            refund = 0
        elif status == "node_lost" and used < 5:
            refund = b.price  # it barely ran: give everything back
        else:
            refund = pricing.refund_unused(b.price, b.duration_min, used)
    refund = max(0, min(refund, b.price - b.refunded))
    if refund > 0:
        ledger.post(db, b.user_id, refund, "refund", booking_id=b.id, note=f"{status}: {reason}")
        b.refunded += refund
    pay_owner(db, b, status)
    level = "warn" if status in ("failed", "node_lost", "expired") else "info"
    events.record(db, "job", f"'{b.title or b.id}' {status}: {reason}" + (f" (refunded {refund})" if refund else ""),
                  level=level, node_id=b.node_id, booking_id=b.id, user_id=b.user_id)
    return refund


def pay_owner(db: Session, b: Booking, status: str) -> int:
    """The owner of a shared PC earns a share of what the user finally paid (price minus refunds).

    Runs exactly once per booking, inside the same transaction that settles the user's refund, so
    the two can never disagree. Nothing for the owner's own sessions, or when the PC dropped out.
    """
    node = b.node
    if node is None or node.owner_id is None or node.owner_id == b.user_id or status == "node_lost":
        return 0
    paid = b.price - b.refunded
    amount = paid * settings_store.get_int(db, "owner_share_pct") // 100
    if amount <= 0:
        return 0
    ledger.post(db, node.owner_id, amount, "earning", booking_id=b.id, note=f"{node.name}: {b.title}"[:300])
    return amount


def request_stop(db: Session, b: Booking, now: datetime, reason: str) -> None:
    """Ask the agent to stop a running job (desired state flips from run to stop)."""
    if b.status in ("starting", "running"):
        b.status, b.stop_requested_at, b.end_reason = "stopping", now, reason[:300]
        events.record(db, "job", f"Stopping '{b.title or b.id}': {reason}", node_id=b.node_id, booking_id=b.id,
                      user_id=b.user_id)


def cancel(db: Session, b: Booking, now: datetime) -> int:
    """User cancels a booking that has not started. Free until N minutes before start, partial after."""
    if b.status == "queued":
        return finish(db, b, now, "cancelled", "Cancelled while waiting in the queue", refund=0)
    if b.status != "scheduled":
        raise ValueError("Only queued or scheduled bookings can be cancelled; use release for running ones")
    lead = (b.start_at - now).total_seconds() / 60 if b.start_at else 0
    if lead >= settings_store.get_int(db, "cancel_free_minutes"):
        pct, why = 100, "Cancelled by user"
    else:
        pct = settings_store.get_int(db, "cancel_late_refund_pct")
        why = f"Late cancellation ({pct}% refund)"
    return finish(db, b, now, "cancelled", why, refund=b.price * pct // 100)


def release(db: Session, b: Booking, now: datetime) -> None:
    """User gives the GPUs back early."""
    if b.status in ("queued", "scheduled"):
        cancel(db, b, now)
    elif b.status in ("starting", "running"):
        request_stop(db, b, now, "Released by user")
    elif b.status != "stopping":
        raise ValueError(f"Booking is already {b.status}")


def agent_running(db: Session, b: Booking, now: datetime, port: int | None) -> None:
    b.last_agent_report_at = now
    if port:
        b.port = port
    if b.status == "starting":
        b.status, b.started_at = "running", b.started_at or now
        events.record(db, "job", f"'{b.title or b.id}' is running", node_id=b.node_id, booking_id=b.id, user_id=b.user_id)


def agent_finished(db: Session, b: Booking, now: datetime, exit_code: int | None, message: str = "",
                   lost: bool = False) -> None:
    if b.status not in LIVE:
        return
    if lost and b.status != "stopping":
        # The computer went away (agent shut down or restarted), not a bug in the user's program:
        # treat it like a lost PC (refund rules of node_lost; a part of a parallel job is re-run).
        finish(db, b, now, "node_lost", message or "The GPU computer stopped the job", exit_code=exit_code)
    elif b.status == "stopping":
        finish(db, b, now, "completed", b.end_reason or "Stopped", exit_code=exit_code)
    elif exit_code in (0, None):
        finish(db, b, now, "completed", "Finished successfully", exit_code=exit_code)
    else:
        finish(db, b, now, "failed", message or f"Exited with code {exit_code}", exit_code=exit_code)


def agent_failed_to_start(db: Session, b: Booking, now: datetime, message: str) -> None:
    if b.status in LIVE:
        finish(db, b, now, "failed", f"Could not start: {message}", refund=b.price - b.refunded)
