"""Price and refund arithmetic (integers only, credits)."""
from __future__ import annotations

import math
from datetime import datetime

from sqlalchemy.orm import Session

from . import settings_store

BLOCK_MIN = 15


def multiplier_pct(db: Session, role: str) -> int:
    key = f"price_multiplier_{role}"
    try:
        return settings_store.get_int(db, key)
    except KeyError:
        return 100


def compute_price(rate_per_gpu_hour: int, gpus: int, minutes: int, pct: int) -> int:
    """credits = rate x gpus x hours x pct/100, rounded up."""
    return math.ceil(rate_per_gpu_hour * gpus * minutes * pct / 6000)


def refund_unused(price: int, planned_minutes: int, used_minutes: float) -> int:
    """Refund unused full 15-minute blocks, proportionally to what was paid."""
    total_blocks = max(1, math.ceil(planned_minutes / BLOCK_MIN))
    used_blocks = min(total_blocks, math.ceil(max(0.0, used_minutes) / BLOCK_MIN))
    unused = total_blocks - used_blocks
    return (price * unused) // total_blocks


def minutes_between(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 60.0
