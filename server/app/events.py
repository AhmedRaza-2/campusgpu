"""Activity feed (shown to admins, handy for the demo)."""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

from . import clock
from .models import Event

log = logging.getLogger("campusgpu")


def record(db: Session, kind: str, message: str, *, level: str = "info", node_id: Optional[int] = None,
           booking_id: Optional[str] = None, user_id: Optional[int] = None) -> None:
    db.add(Event(ts=clock.now(), kind=kind, message=message[:500], level=level, node_id=node_id,
                 booking_id=booking_id, user_id=user_id))
    getattr(log, "warning" if level == "warn" else "error" if level == "error" else "info")("[%s] %s", kind, message)
