"""Parallel jobs (sweeps and split jobs): fault-tolerant re-execution and speed-up measurement.

A sweep or a split job is a *group* of independent parts (one booking each) that run at the same
time on different GPUs, often on different PCs. Two distributed-computing ideas live here:

1. Re-execution of lost parts (as MapReduce re-runs the map task of a dead worker).
   A part is lost when its PC went offline, or the job vanished from the PC. That is a failure of
   the *infrastructure*, not of the user's program, so the controller books the same part again
   (same command, same slice of the data: CAMPUSGPU_SHARD_INDEX stays the same) on whatever GPU is
   free, up to `max_part_retries` times. A part whose program itself failed (non-zero exit code) is
   not retried: running deterministic code again would fail again.
   Each attempt is its own booking linked to the previous one (retry_of / retried_by), and the group
   view and the merged download only use the newest attempt of each part, so every slice of the data
   is counted exactly once.

2. Speed-up, efficiency and load imbalance of the finished group, measured from the real start and
   end times of the parts (see `group_stats`).
"""
from __future__ import annotations

import shutil
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import events, files, scheduling, settings_store
from .config import Settings
from .models import OPEN, TERMINAL, Booking

INFRA_FAILURES = ("The job disappeared from the lab PC", "The lab PC did not start the job in time")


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


def retry_lost_parts(db: Session, settings: Settings, now: datetime) -> int:
    """Book a new attempt for every group part lost to a PC or network failure. Returns how many."""
    limit = settings_store.get_int(db, "max_part_retries")
    lost = db.scalars(select(Booking).where(Booking.group_id.is_not(None), Booking.retried_by.is_(None),
                                            Booking.status.in_(("node_lost", "failed")))).all()
    made = 0
    for old in lost:
        if not lost_to_infrastructure(old) or old.workload_type != "script":
            continue
        if (old.attempt or 1) > limit:
            old.retried_by = ""   # gave up: shown as failed in the group
            events.record(db, "job", f"'{old.title}' was lost {old.attempt} times; not trying again",
                          level="warn", booking_id=old.id, user_id=old.user_id)
            continue
        params = scheduling.BookingParams(
            mode="asap", gpus=old.gpu_count, minutes=old.duration_min, workload_type="script", title=old.title,
            command=old.command, image=old.image, min_memory_mb=old.min_memory_mb, model=old.model_filter,
            env=dict(old.env or {}), bundle_name=old.bundle_name, group_id=old.group_id,
            client_request_id=f"retry:{old.id}")   # idempotent: never two re-runs of the same attempt
        try:
            new = scheduling.create_booking(db, settings, old.user, params)
        except scheduling.BookingError as exc:
            old.retried_by = ""
            events.record(db, "job", f"Could not re-run '{old.title}': {exc}", level="warn",
                          booking_id=old.id, user_id=old.user_id)
            continue
        new.attempt, new.retry_of = (old.attempt or 1) + 1, old.id
        old.retried_by = new.id
        src = files.uploads_dir(settings, old.id)
        if old.bundle_name and (src / old.bundle_name).exists():
            dest = files.uploads_dir(settings, new.id)
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / old.bundle_name, dest / old.bundle_name)
        events.record(db, "job", f"Re-running '{old.title}' on another GPU (attempt {new.attempt}): {old.end_reason}",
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
