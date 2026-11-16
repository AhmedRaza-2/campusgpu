"""Prices by GPU model.

The admin keeps a price list: "a GPU whose model name contains <pattern> costs <rate> credits per
GPU-hour" (for example "RTX 3060" = 20, "4090" = 60). A PC in "auto" mode costs what its GPU model
costs (its most expensive GPU, if it has different ones); GPUs not on the list cost the default
price (setting `default_node_rate`). An admin can still fix the price of one PC ("manual").

The booking price is then: rate x GPUs x hours x role multiplier (pricing.compute_price).
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import settings_store
from .models import GpuPrice, Node

PriceList = list[tuple[str, int]]

_NOISE = re.compile(r"\b(nvidia|geforce|graphics|laptop gpu|laptop|gpu)\b", re.I)


def model_key(name: str) -> str:
    """'NVIDIA GeForce RTX 3060 Laptop GPU' -> 'RTX 3060' (what people call the model)."""
    short = _NOISE.sub(" ", (name or "").replace("(simulated)", " "))
    return re.sub(r"\s+", " ", short).strip() or (name or "").strip()


def load(db: Session) -> PriceList:
    """Most specific pattern first, so 'RTX 4090' wins over '4090' and over 'RTX'."""
    rows = db.scalars(select(GpuPrice)).all()
    return sorted(((r.pattern.strip().lower(), r.rate) for r in rows if r.pattern.strip()),
                  key=lambda x: (-len(x[0]), x[0]))


def match(prices: PriceList, gpu_name: str) -> Optional[tuple[str, int]]:
    name = (gpu_name or "").lower()
    for pattern, rate in prices:
        if pattern in name:
            return pattern, rate
    return None


def rate_for(prices: PriceList, gpu_name: str, default: int) -> int:
    hit = match(prices, gpu_name)
    return hit[1] if hit else default


def node_rate(prices: PriceList, gpu_names: Iterable[str], default: int) -> int:
    rates = [rate_for(prices, n, default) for n in gpu_names if n]
    return max(rates) if rates else default


def refresh_node(db: Session, node: Node, prices: Optional[PriceList] = None) -> None:
    """Re-price an 'auto' PC from its GPU models (after a heartbeat or a price-list change)."""
    if (node.rate_mode or "auto") != "auto":
        return
    prices = load(db) if prices is None else prices
    rate = node_rate(prices, (g.name for g in node.gpus), settings_store.get_int(db, "default_node_rate"))
    if node.rate != rate:
        node.rate = rate  # bookings already made keep the price they were booked at


def refresh_all(db: Session) -> None:
    prices = load(db)
    for node in db.scalars(select(Node)):
        refresh_node(db, node, prices)


# GPU memory -> suggested price, relative to the default price (credits per GPU-hour).
_TIERS = [(4, 0.5), (8, 0.75), (12, 1.0), (16, 1.5), (24, 2.0), (48, 3.0), (10**6, 5.0)]


def suggest(memory_mb: int, default: int) -> int:
    """A starting price from the GPU's memory: more memory = bigger models = scarcer GPU."""
    gb = (memory_mb or 0) / 1024
    for limit, factor in _TIERS:
        if gb <= limit + 0.5:
            return max(5, int(round(default * factor / 5.0)) * 5)
    return default
