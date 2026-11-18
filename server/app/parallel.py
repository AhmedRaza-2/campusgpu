"""Parallel jobs (sweeps and split jobs): fault-tolerant re-execution and speed-up measurement.

A sweep or a split job is a *group* of independent parts (one booking each) that run at the same
time on different GPUs, often on different PCs. Two distributed-computing ideas live here:

1. Automatic continuation of lost jobs (as MapReduce re-runs the map task of a dead worker, and as
   HPC schedulers requeue a job whose node failed).
   A job is lost when its PC went offline, was shut down, or the job vanished from the PC. That is a
   failure of the *infrastructure*, not of the user's program, so the controller books the job
   again on whatever GPU is free (same command; for split jobs the same slice of the data), up to
   `max_part_retries` times. This holds for every script job, a single one as well as a part of a
   split or sweep job. A job whose program itself failed (non-zero exit code) is not retried:
   running deterministic code again would fail again. Interactive JupyterLab sessions are not
   re-run (nobody is on the other end any more): they end with a refund.
   - The user never pays twice: what the lost attempt had cost is refunded before the new one is
     charged, and the new attempt is queued as if it had already waited 30 minutes.
   - Checkpoint hand-over: the agent keeps uploading the job's output folder while it runs and
     once more when its agent is stopped. The new attempt starts with that folder restored
     (CAMPUSGPU_RESUME=1, CAMPUSGPU_ATTEMPT=n), so a script that saves checkpoints there continues
     where the old GPU stopped, and only the time still left of the booking is booked and paid.
   Each attempt is its own booking linked to the previous one (retry_of / retried_by), and the group
   view and the merged download only use the newest attempt of each part, so every slice of the data
   is counted exactly once.

2. Speed-up, efficiency and load imbalance of the finished group, measured from the real start and
   end times of the parts (see `group_stats`).
"""
from __future__ import annotations

import math
import shutil
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import events, files, ledger, pricing, scheduling, settings_store
from .config import Settings
from .models import OPEN, TERMINAL, Booking

# Only "the computer went away" is re-run. A PC that stays online but never starts the job
# ("did not start the job in time") is not: running it there again would only loop; the user gets a refund.
INFRA_FAILURES = ("The job disappeared from the lab PC",)
RETRY_WINDOW = timedelta(minutes=30)       # only recent losses are re-run, never old history
RETRY_HEAD_START = timedelta(minutes=30)   # a re-run queues as if it had already waited this long


def lost_to_infrastructure(b: Booking) -> bool:
    """True when the part ended because of the PC or the network, not because of the user's program."""
    if b.status == "node_lost":
        return True
    return b.status == "failed" and b.exit_code is None and (b.end_reason or "").startswith(INFRA_FAILURES)


def run_index(b: Booking) -> int:
    try:
        return int((b.env or {}).get("CAMPUSGPU_RUN_INDEX", "0"))
    except ValueError:
        return 0


def current_parts(rows: list[Booking]) -> list[Booking]:
    """The newest attempt of every part, in part order (earlier attempts were replaced by a re-run)."""
    return sorted((b for b in rows if not b.retried_by), key=lambda b: (run_index(b), b.created_at))


def resume_source(db: Session, settings: Settings, b: Booking) -> Optional[str]:
    """The booking whose saved checkpoint this attempt restores: the previous attempt's, or (if that
    one died before saving anything) the one before it, and so on."""
    cur, hops = b.retry_of, 0
    while cur and hops < 10:
        if files.checkpoint_path(settings, cur).is_file():
            return cur
        prev = db.get(Booking, cur)
        cur = prev.retry_of if prev else None
        hops += 1
    return None


def _has_checkpoint(db: Session, settings: Settings, old: Booking) -> bool:
    return files.checkpoint_path(settings, old.id).is_file() or resume_source(db, settings, old) is not None


def retry_lost_parts(db: Session, settings: Settings, now: datetime) -> int:
    """Book a new attempt for every script job lost to a PC or network failure. Returns how many."""
    limit = settings_store.get_int(db, "max_part_retries")
    lost = db.scalars(select(Booking).where(Booking.retried_by.is_(None), Booking.status.in_(("node_lost", "failed")),
                                            Booking.finished_at >= now - RETRY_WINDOW)).all()
    made = 0
    for old in lost:
        if not lost_to_infrastructure(old) or old.workload_type != "script":
            continue
        if (old.attempt or 1) > limit:
            old.retried_by = ""   # gave up: shown as failed in the group
            events.record(db, "job", f"'{old.title}' was lost {old.attempt} times; not trying again",
                          level="warn", booking_id=old.id, user_id=old.user_id)
            continue
        resume = _has_checkpoint(db, settings, old)
        minutes = old.duration_min
        if resume and old.started_at and old.finished_at:   # only the time still left of the booking
            left = old.duration_min - pricing.minutes_between(old.started_at, old.finished_at)
            floor = settings_store.get_int(db, "min_booking_minutes")
            minutes = min(old.duration_min, max(floor, int(math.ceil(left / 15.0)) * 15))
        env = dict(old.env or {})
        env["CAMPUSGPU_ATTEMPT"] = str((old.attempt or 1) + 1)
        env.pop("CAMPUSGPU_RESUME", None)
        if resume:
            env["CAMPUSGPU_RESUME"] = "1"
        # The user is not at fault: whatever the lost attempt still cost is refunded first, so they
        # never pay twice (the new attempt is charged for the time that is left).
        extra = old.price - (old.refunded or 0)
        if extra > 0:
            ledger.post(db, old.user_id, extra, "refund", booking_id=old.id,
                        note="The computer went away: you do not pay twice, the job continues on another GPU")
            old.refunded = old.price
        params = scheduling.BookingParams(
            mode="asap", gpus=old.gpu_count, minutes=minutes, workload_type="script", title=old.title,
            command=old.command, image=old.image, min_memory_mb=old.min_memory_mb, model=old.model_filter,
            env=env, bundle_name=old.bundle_name, group_id=old.group_id,
            client_request_id=f"retry:{old.id}")   # idempotent: never two re-runs of the same attempt
        try:
            new = scheduling.create_booking(db, settings, old.user, params)
        except scheduling.BookingError as exc:
            old.retried_by = ""
            events.record(db, "job", f"Could not re-run '{old.title}': {exc}", level="warn",
                          booking_id=old.id, user_id=old.user_id)
            continue
        new.attempt, new.retry_of = (old.attempt or 1) + 1, old.id
        new.created_at = now - RETRY_HEAD_START   # does not go to the back of the queue
        old.retried_by = new.id
        src = files.uploads_dir(settings, old.id)
        if old.bundle_name and (src / old.bundle_name).exists():
            dest = files.uploads_dir(settings, new.id)
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / old.bundle_name, dest / old.bundle_name)
        events.record(db, "job", f"Continuing '{old.title}' on another GPU (attempt {new.attempt}"
                                 f"{', from its last checkpoint' if resume else ', from the start'}): {old.end_reason}",
                      level="warn", booking_id=new.id, user_id=old.user_id)
        made += 1
    return made


def _seconds(a: Optional[datetime], b: Optional[datetime]) -> float:
    return max(0.0, (b - a).total_seconds()) if a and b else 0.0


def group_stats(rows: list[Booking], now: datetime) -> dict:
    """How well did the parallel run go? Measured from the parts' real start and end times.

    busy_s      GPU time of the useful attempts (what one GPU would need doing all parts in turn)
    wall_s      first part started -> last part finished (or now, while parts still run)
    speedup     busy_s / wall_s       ideal: the number of parts that ran side by side
    efficiency  speedup / parts       1.0 = perfect; lower = waiting, start-up and stragglers
    imbalance   longest part / average part     1.0 = perfectly even slices
    wasted_s    GPU time of attempts lost to failures (re-done by a re-run)
    """
    parts = current_parts(rows)
    states = [b.status for b in parts]
    out = {
        "parts": len(parts),
        "completed": states.count("completed"),
        "running": sum(s in ("starting", "running", "stopping") for s in states),
        "waiting": sum(s in ("queued", "scheduled") for s in states),
        "failed": sum(s in TERMINAL and s != "completed" for s in states),
        "retries": sum(1 for b in rows if b.retried_by),
        "busy_s": 0.0, "wall_s": 0.0, "wasted_s": 0.0, "wait_s": 0.0,
        "speedup": None, "efficiency": None, "imbalance": None,
        "done": all(s in TERMINAL for s in states),
    }
    ran = [b for b in parts if b.started_at]
    durations = [_seconds(b.started_at, b.finished_at or now) for b in ran]
    out["busy_s"] = round(sum(durations), 1)
    out["wasted_s"] = round(sum(_seconds(b.started_at, b.finished_at) for b in rows if b.retried_by), 1)
    if ran:
        first = min(b.started_at for b in ran)
        last = max((b.finished_at or now) for b in ran)
        out["wall_s"] = round(_seconds(first, last), 1)
        out["wait_s"] = round(_seconds(min(b.created_at for b in rows), first), 1)
    if out["wall_s"] > 0 and len(ran) >= 2:
        out["speedup"] = round(out["busy_s"] / out["wall_s"], 2)
        out["efficiency"] = round(out["speedup"] / len(parts), 2)
        mean = sum(durations) / len(durations)
        out["imbalance"] = round(max(durations) / mean, 2) if mean > 0 else None
    out["open"] = sum(s in OPEN for s in states)
    return out
