"""Fair share of the GPU pool between departments (the idea of Slurm's fair-share factor).

Every department has a share (weight) of the pool. Its recent usage is the GPU-hours its members
used, where older use counts less: an hour used `half_life` ago counts half, two half-lives ago a
quarter, and so on (exponential decay, so the past is forgotten smoothly instead of at a cut-off).

    U = department's part of all recent usage         (0..1)
    S = department's part of all shares               (0..1)
    F = 2 ^ (-U / S)                                   (0..1]

F = 1 for a department that used nothing; 0.5 when it used exactly its share; lower when it used
more. The queue adds `fairshare_weight * F` priority points, so when the pool is full a department
that used less than its share goes first. Nothing is ever refused: fair share only changes the
order of the queue, and aging still guarantees everybody starts eventually.

People without a department form one more group ("no department") with a share of 1.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import settings_store
from .models import Booking, Department, User

NO_DEPARTMENT_SHARE = 1


def decayed_hours(gpu_hours: float, age_hours: float, half_life_hours: float) -> float:
    if half_life_hours <= 0:
        return gpu_hours
    return gpu_hours * 0.5 ** (max(0.0, age_hours) / half_life_hours)


def factor(usage_part: float, share_part: float) -> float:
    if share_part <= 0:
        return 0.0
    return 2.0 ** (-(usage_part / share_part))


def usage(db: Session, now: datetime, half_life_hours: float) -> dict[Optional[int], float]:
    """Decayed GPU-hours per department id (None = people without a department)."""
    since = now - timedelta(hours=max(1.0, half_life_hours) * 8)   # older use weighs < 0.4 %
    rows = db.execute(select(Booking.gpu_count, Booking.started_at, Booking.finished_at, Booking.end_at,
                             User.department_id)
                      .join(User, User.id == Booking.user_id)
                      .where(Booking.started_at.is_not(None),
                             (Booking.finished_at.is_(None)) | (Booking.finished_at >= since))).all()
    out: dict[Optional[int], float] = {}
    for gpus, started, finished, end_at, dept in rows:
        end = finished or min(now, end_at or now)
        if end <= started:
            continue
        hours = (gpus or 1) * (end - started).total_seconds() / 3600.0
        age = (now - end).total_seconds() / 3600.0
        out[dept] = out.get(dept, 0.0) + decayed_hours(hours, age, half_life_hours)
    return out


def standings(db: Session, now: datetime) -> dict[Optional[int], dict]:
    """Per department (and None): usage, share, both as parts of the whole, factor F and bonus points."""
    half_life = float(settings_store.get_int(db, "fairshare_half_life_hours"))
    weight = float(settings_store.get_int(db, "fairshare_weight"))
    used = usage(db, now, half_life)
    shares: dict[Optional[int], int] = {d.id: max(0, d.share or 0) for d in db.scalars(select(Department))}
    shares[None] = NO_DEPARTMENT_SHARE
    total_share = sum(shares.values()) or 1
    total_used = sum(used.values())
    out = {}
    for dept, share in shares.items():
        u = used.get(dept, 0.0)
        u_part = u / total_used if total_used > 0 else 0.0
        s_part = share / total_share
        f = factor(u_part, s_part)
        out[dept] = {"usage_gpu_hours": round(u, 2), "usage_pct": round(100 * u_part, 1),
                     "share": share, "share_pct": round(100 * s_part, 1), "factor": round(f, 3),
                     "bonus": round(weight * f, 1)}
    return out


def bonuses(db: Session, now: datetime) -> dict[Optional[int], float]:
    """Queue priority points per department id (0 for all when fair share is switched off)."""
    if settings_store.get_int(db, "fairshare_weight") <= 0:
        return {}
    return {dept: s["bonus"] for dept, s in standings(db, now).items()}
