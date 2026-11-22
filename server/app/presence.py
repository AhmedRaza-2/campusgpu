"""Is the person who booked a JupyterLab session actually there?

A booking is a promise of a GPU, but the person may never come (no-show), or may leave with the
notebook still open (walked away). Both keep a GPU that someone else is waiting for. The server
can see presence without anything installed on the student's laptop, because every byte between
the browser and JupyterLab passes through its tunnel (tunnel.py):

  opened       the first request for /s/<booking>/... from the booking's owner
  user action  something only a person does: save a file (PUT/POST/PATCH/DELETE), run a cell or ask
               for completions (execute_request / complete_request / inspect_request / input_reply on
               the kernel WebSocket), type in a terminal ("stdin"), click a widget (comm_msg)
               JupyterLab's own background polling (GET, kernel heartbeats, status) does not count.

The controller then applies two rules to running JupyterLab sessions (controller.check_presence):
  no-show   never opened within `no_show_minutes` of starting   -> released, unused time refunded
  idle      GPU below `idle_util_pct` AND no user action for     -> warned at `idle_warn_minutes`,
            `idle_release_minutes`                                  released at `idle_release_minutes`

Writes are throttled (one per booking per THROTTLE) and run in a worker thread, so a busy notebook
never turns into a stream of database writes.
"""
from __future__ import annotations

import threading
import time

from . import clock
from .models import Booking

THROTTLE = 30.0  # seconds between two presence writes for the same booking

# Markers of a person acting, as they appear in kernel / terminal WebSocket frames (text or binary).
USER_ACTION_MARKERS = (b"execute_request", b"complete_request", b"inspect_request", b"input_reply",
                       b"comm_msg", b'["stdin"')
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def is_user_action_frame(data: bytes) -> bool:
    return any(m in data for m in USER_ACTION_MARKERS)


class PresenceTracker:
    """Remembers, per booking, when presence was last written, to throttle the writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._opened: set[str] = set()
        self._last_action: dict[str, float] = {}

    def due(self, booking_id: str, action: bool) -> bool:
        """Should this request be written? Claims the slot when it should."""
        now = time.monotonic()
        with self._lock:
            if booking_id not in self._opened:
                self._opened.add(booking_id)
                if action:
                    self._last_action[booking_id] = now
                return True
            if action and now - self._last_action.get(booking_id, 0.0) >= THROTTLE:
                self._last_action[booking_id] = now
                return True
            return False


def record(ctx, booking_id: str, action: bool) -> None:
    """Note that the owner opened the session (and, with `action`, did something in it)."""
    if ctx.presence.due(booking_id, action):
        write(ctx, booking_id, action)


def write(ctx, booking_id: str, action: bool) -> None:
    with ctx.session() as db:
        b = db.get(Booking, booking_id)
        if b is None or b.status != "running":
            return
        now = clock.now()
        if b.opened_at is None:
            b.opened_at = now
        if action:
            b.user_active_at = now
        if b.idle_reason == "no_show" or action:
            b.idle_release_at, b.idle_reason = None, None  # they are here: cancel the warning at once
        db.commit()
